#!/usr/bin/env python3
"""Bounded native desktop operations. JSON stdin; one JSON response on stdout.

This is an outer operations facade, not a business service. Mutations use Control
or the documented offline administrator, and only Plugin Host spawns plugins.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.parse
import uuid
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout as lm
import config
import install as installation_module
import supervisor
import state
import messaging
import provision
import plugin
import host
import adapter
import delegations
import reply_context
import importlib.util
_launcher_spec = importlib.util.spec_from_file_location('desktop_launcher_cli', Path(__file__).with_name('kiarabot.py'))
kiarabot = importlib.util.module_from_spec(_launcher_spec)
_launcher_spec.loader.exec_module(kiarabot)

ACTIONS = frozenset(('status', 'install', 'start', 'stop', 'doctor', 'diagnostics',
                    'backup', 'restore', 'admin-password', 'trust-ca', 'plugin-list',
                    'plugin-import', 'plugin-enable', 'plugin-disable', 'plugin-uninstall',
                    'plugin-config', 'model-config', 'model-status', 'model-catalog', 'model-switch',
                    'qq-detect', 'qq-install',
                    'qq-start', 'qq-stop', 'qq-status', 'qq-connect', 'qq-login-view',
                    'qq-logout', 'qq-save-adapter', 'qq-start-adapter', 'qq-stop-adapter',
                    'message-list', 'persona-list', 'persona-import', 'persona-save', 'persona-select'))
READ_ACTIONS = frozenset(('status', 'doctor', 'diagnostics', 'admin-password',
                         'plugin-list', 'qq-detect', 'qq-status', 'qq-login-view', 'message-list',
                         'model-status', 'model-catalog'))
MAX_REQUEST = 1024 * 1024
MAX_PACKAGE = 64 * 1024 * 1024
BUILTINS = ('local-reply', 'ai-reply', 'reminder')


class ProductError(Exception):
    def __init__(self, code, message='', *, data=None):
        self.code, self.detail, self.data = code, message, data or {}
        super().__init__(message)


def text(value, name, *, maximum=4096, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or (required and not value) or len(value) > maximum or '\0' in value:
        raise ProductError('input_invalid', '%s is invalid' % name)
    return value


def model_catalog_address(endpoint):
    endpoint = text(endpoint, 'base_url', maximum=2048)
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ProductError('input_invalid', 'Invalid model catalog address') from None
    if (not host or port == 0 or '@' in parsed.netloc or re.search(r'[^!-~]|[?#\\]', endpoint)
            or not (parsed.scheme == 'https' or
                    (parsed.scheme == 'http' and host in ('127.0.0.1', 'localhost')))):
        raise ProductError('input_invalid', 'Model catalog requires HTTPS or local HTTP')
    path = parsed.path.rstrip('/').removesuffix('/chat/completions')
    return parsed.scheme, host, port or (443 if parsed.scheme == 'https' else 80), path + '/models'


def fetch_provider_models(address, api_key):
    scheme, host, port, path = address
    connection_type = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    connection = connection_type(host, port, timeout=4)
    try:
        connection.request('GET', path, headers={'Authorization': 'Bearer ' + api_key,
                                                 'Accept': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise ProductError('model_catalog_unavailable', 'Provider model catalog is unavailable')
        size_limit = 1024 * 1024
        raw = response.read(size_limit + 1)
        document = json.loads(raw) if len(raw) <= size_limit else None
        entries = document.get('data') if isinstance(document, dict) else None
        if not isinstance(entries, list):
            raise ProductError('model_catalog_unavailable', 'Invalid provider model catalog')
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise ProductError('model_catalog_unavailable', 'Provider model catalog is unavailable') from None
    finally:
        connection.close()
    ids = (entry.get('id') for entry in entries if isinstance(entry, dict))
    return sorted({model for model in ids if isinstance(model, str) and
                   re.fullmatch(r'[!-~]{1,128}', model)})[:512]


def qq_number(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{5,20}', value):
        raise ProductError('input_invalid', '请输入有效的 QQ 号码。')
    return value


def require_bootstrap_delivery(response):
    delivery = response.get('delivery') or {}
    if delivery.get('state') == 'BOOTSTRAP_DELIVERY_DELIVERED':
        return
    instance = response.get('instance') or {}
    raise ProductError('plugin_bootstrap_pending',
                       'Plugin bootstrap delivery is not confirmed; retry this import with the same package',
                       data={'instance_id': instance.get('instance_id'),
                             'installation_id': instance.get('installation_id'),
                             'delivery_id': delivery.get('delivery_id'),
                             'delivery_state': delivery.get('state', 'BOOTSTRAP_DELIVERY_STATE_UNSPECIFIED')})


def private_json(path, fallback):
    result = lm.read_private_json(path, required=False)
    return fallback if result is None else result


def safe_member(name):
    path = Path(name)
    if not name or path.is_absolute() or '\\' in name or any(x in ('', '.', '..') for x in name.split('/')):
        raise ProductError('archive_path_unsafe', 'Archive contains an unsafe path')
    return path


def copy_package(source, destination):
    """Copy data-only entries; never follow a link or extract executable archives."""
    source = Path(source)
    total = 0
    count = 0
    if source.is_symlink():
        raise ProductError('package_symlink', 'Plugin source cannot be a symbolic link')
    if source.is_dir():
        for entry in source.rglob('*'):
            relative = entry.relative_to(source)
            if any(part in ('.git', '__pycache__', '.venv') for part in relative.parts):
                continue
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ProductError('package_symlink', 'Plugin packages contain regular files only')
            total += info.st_size
            count += 1
            if total > MAX_PACKAGE or count > 4096:
                raise ProductError('package_too_large', 'Plugin package exceeds its size or file limit')
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(entry, target)
            target.chmod(0o600)
    elif source.is_file() and zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                relative = safe_member(member.filename)
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                    raise ProductError('package_symlink', 'Archive links are forbidden')
                total += member.file_size
                count += 1
                if total > MAX_PACKAGE or count > 4096:
                    raise ProductError('package_too_large', 'Plugin archive exceeds its size or file limit')
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open(member) as incoming, target.open('xb') as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                target.chmod(0o600)
    else:
        raise ProductError('package_invalid', 'Choose a plugin directory or ZIP archive')
    if not (destination / 'plugin.json').is_file():
        raise ProductError('plugin_manifest_missing', 'plugin.json must be at the package root')


def tree_digest(directory):
    value = hashlib.sha256()
    for file in sorted(Path(directory).rglob('*')):
        if file.is_file():
            value.update(str(file.relative_to(directory)).encode())
            value.update(b'\0')
            value.update(file.read_bytes())
    return value.hexdigest()


class Product:
    def __init__(self, layout):
        self.layout = layout
        self.path = layout.config_dir / 'desktop-product.json'
        self._client = None

    def registry(self):
        document = private_json(self.path, {'schema': 1, 'plugins': [], 'qq': None})
        if 'qq_accounts' not in document:
            legacy = document.get('qq')
            document['qq_accounts'] = {legacy['account_id']: legacy} if legacy else {}
            if legacy and legacy.get('managed_native'):
                document['native_qq_account'] = legacy['account_id']
        return document

    def save(self, document):
        lm.write_private_json(self.path, document)

    def save_qq_account(self, document, qq, *, default=False):
        account = qq['account_id']
        document['qq_accounts'][account] = qq
        if default or not document.get('qq') or document['qq']['account_id'] == account:
            document['qq'] = qq
        self.save(document)

    def qq_account(self, document, account):
        account = qq_number(account)
        try:
            return document['qq_accounts'][account]
        except KeyError:
            raise ProductError('qq_account_not_found', '当前工作台没有保存这个 QQ 账号。') from None

    def public_qq_account(self, qq):
        return {key: qq[key] for key in ('account_id', 'resource_id', 'adapter_instance_id',
                'ws_url', 'managed_native', 'enabled', 'auto_connect') if key in qq}

    def client(self):
        if self._client is None:
            self._client = messaging.ControlClient(
                messaging.Installation(self.layout.data_dir), share_session=True)
        return self._client

    def require_installed(self):
        self.layout.ensure()
        current = state.InstallState.load(self.layout.state_file)
        if current is None or not current.is_complete():
            raise ProductError('install_incomplete', 'Complete first-run installation first')

    @contextmanager
    def lock(self):
        self.layout.data_dir.parent.mkdir(parents=True, exist_ok=True)
        path = self.layout.data_dir.parent / ('.%s.product.lock' % self.layout.data_dir.name)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ProductError('operation_in_progress', 'Another installation or maintenance action is running') from None
            yield
        finally:
            os.close(descriptor)

    def status(self, payload=None):
        current = state.InstallState.load(self.layout.state_file)
        observed = supervisor.Supervisor(self.layout).status()
        document = self.registry()
        accounts = document['qq_accounts']
        default = document.get('qq')
        account_rows = [dict(self.public_qq_account(row), connection=self.qq_connection(row))
                        for _, row in sorted(accounts.items())]
        result = {'installed': bool(current and current.is_complete()),
                  'phase': current.phase if current else 'not_installed',
                  'running': bool(observed.get('running')),
                  'data_dir': str(self.layout.data_dir),
                  'gateway_url': (observed.get('endpoints') or {}).get('gateway_url'),
                  'services': observed.get('services', {}),
                  'postgres': observed.get('postgres'), 'gateway': observed.get('gateway'),
                  'plugins': document['plugins'], 'qq': self.public_qq_account(default) if default else None,
                  'qq_accounts': account_rows, 'native_qq_account': document.get('native_qq_account'),
                  'limits': ['真实 QQ 收发与付费模型由用户验收', '单机内测，未公证签名']}
        result['delegations'] = delegations.status(self.layout)
        result['qq_connection'] = next((row['connection'] for row in account_rows
                                        if row['account_id'] == (default or {}).get('account_id')),
                                       self.qq_connection({}))
        result['reply_mode'] = self.reply_mode_status(running=result['running'])
        if self.layout.config_file('host').is_file():
            result['host'] = host.HostProcess(messaging.Installation(self.layout.data_dir)).status()
        return result

    def install(self, payload):
        self.layout.ensure()
        password = payload.get('password')
        if password is not None:
            text(password, 'password', maximum=128)
            if len(password) < 8 or '\n' in password or '\r' in password:
                raise ProductError('password_invalid', 'Use 8–128 characters without newlines')
            if not self.layout.state_file.exists() and not self.layout.admin_password.exists():
                lm.write_private_file(self.layout.admin_password, password)
        if (self.layout.repo_root / 'release.json').is_file():
            import resources
            resources.verify(self.layout.repo_root)
        result = installation_module.Installer(self.layout).run(
            retry_blocked=payload.get('retry_blocked') is True)
        return {'installation': result, 'username': 'administrator',
                'data_dir': str(self.layout.data_dir), 'next': 'start'}

    def start(self, payload):
        self.require_installed()
        # A relocated .app changes only deployment paths, never business IDs/data.
        config.publish_configs(self.layout, config.load_installation(self.layout),
                               self.layout.load_endpoints())
        result = supervisor.Supervisor(self.layout).start()
        document = self.registry()
        for qq in document['qq_accounts'].values():
            if qq.get('resource_id'):
                reply_context.AccountContext(self.layout, qq['resource_id']).initialize()
        for item in document['plugins']:
            if not item.get('uninstalled') and not item.get('delete_operation') and not item.get('principal_id'):
                manifest = plugin.load_package(item['root']).manifest
                if any(name in manifest.get('permissions', []) for name in ('task.schedule', 'model.chat')):
                    self.ensure_plugin_identity(item)
                    self.save(document)
        if plugin.load_packages(self.layout.data_dir):
            delegations.start(self.layout)
            self.start_host()
            self.resume_plugins()
            for item in self.registry()['plugins']:
                if not item.get('uninstalled'):
                    self.ensure_plugin_configuration(item)
        enabled = [row for row in self.registry()['qq_accounts'].values() if row.get('enabled', True)]
        if enabled or document.get('model_id'):
            self.ensure_reply_mode()
        result['adapters'] = {}
        for qq in enabled:
            account = qq['account_id']
            try:
                if qq.get('managed_native'):
                    result['native_qq'] = self.qq('start', {})
                    if not self.native_login_matches(result['native_qq'], account):
                        result['adapters'][account] = {'running': False, 'code': 'qq_login_required'}
                        continue
                result['adapters'][account] = self.start_adapter(qq)
            except Exception as error:
                result['adapters'][account] = {'running': False, 'code': getattr(error, 'code', 'adapter_start_failed')}
        result['delegations'] = delegations.start(self.layout)
        result['gateway_url'] = self.layout.load_endpoints()['gateway_url']
        return result

    def stop(self, payload):
        self.layout.ensure()
        result, failures = {}, []
        def attempt(name, callback):
            try:
                result[name] = callback()
                if isinstance(result[name], dict) and result[name].get('outcome') == 'failed':
                    failures.append({'component': name, 'code': result[name].get('code', 'stop_failed')})
            except Exception as error:
                failure_code = getattr(error, 'code', 'stop_failed')
                if callable(failure_code): failure_code = getattr(failure_code(), 'name', 'rpc_failed')
                failures.append({'component': name, 'code': str(failure_code)})
        attempt('delegations', lambda: delegations.stop(self.layout))
        if config.load_installation(self.layout) and self.registry()['plugins']:
            existing_host = host.HostProcess(messaging.Installation(self.layout.data_dir))
            if existing_host.running():
                attempt('plugins', self.pause_plugins)
        for qq in self.registry()['qq_accounts'].values():
            if qq.get('adapter_instance_id'):
                attempt('adapter-' + qq['account_id'], lambda: self.adapter_process(qq).stop())
        attempt('native_qq', lambda: self.qq('stop', {}))
        if self.layout.installation_file.is_file():
            process = host.HostProcess(messaging.Installation(self.layout.data_dir))
            if process.config_path.exists():
                attempt('host', process.stop)
        attempt('stack', lambda: supervisor.Supervisor(self.layout).stop())
        if failures:
            raise ProductError('stop_incomplete', 'Some components could not confirm a clean stop',
                               data={'components': result, 'failures': failures})
        return result

    def resource_state(self, item):
        return delegations.resource_state(self.layout, self.client(), item['instance_id'])

    def transition(self, item, enabled):
        desired = 'DESIRED_RUNNING' if enabled else 'DESIRED_STOPPED'
        deadline = time.monotonic() + 25
        prior_connection = None
        changed = False
        while True:
            current = self.instance(item)
            facts = current['state']
            if facts.get('desired') == desired:
                if enabled or not facts.get('fence'):
                    break
                observed = self.resource_state(item)
                if observed.get('desired') == desired and observed.get('process_outcome') == 'EXECUTION_KNOWN_SUCCEEDED':
                    return {'instance': current, 'state': observed}
                # The previous Stop may have lost or aged out its receipt. Reassert the
                # same intent once to ask Host about this generation, never restart it.
            try:
                prior_fence = current['state'].get('fence') or {}
                prior_connection = (prior_fence.get('runtime_epoch'), prior_fence.get('connection_generation'))
                self.client().set_plugin_state(item['id'], item['instance_id'], desired,
                                              expected_version=current['state']['version'])
                changed = True
                break
            except messaging.ControlError as error:
                if error.code != 'CONFLICT' or time.monotonic() >= deadline:
                    raise
                time.sleep(.2)
        if enabled:
            self.start_host()
        while time.monotonic() < deadline:
            current = self.instance(item)
            observed = self.resource_state(item)
            # A current fence alone is historical registration, not process liveness.
            if not enabled and observed.get('desired') == desired and (
                    not current['state'].get('fence') or
                    observed.get('process_outcome') == 'EXECUTION_KNOWN_SUCCEEDED'):
                return {'instance': current, 'state': observed}
            if enabled and current['state'].get('registered') and (not changed or prior_connection is None or
                    ((current['state'].get('fence') or {}).get('runtime_epoch'),
                     (current['state'].get('fence') or {}).get('connection_generation')) != prior_connection):
                return {'instance': current, 'state': observed}
            time.sleep(.2)
        raise ProductError('plugin_transition_pending', 'Runtime intent is saved; Host confirmation is pending',
                           data={'instance_id': item['instance_id'], 'desired': desired})

    def pause_plugins(self):
        results = []
        for item in self.registry()['plugins']:
            if not item.get('uninstalled') and not item.get('delete_operation'):
                results.append(self.transition(item, False))
        return results

    def resume_plugins(self):
        results = []
        for item in self.registry()['plugins']:
            if not item.get('uninstalled') and not item.get('delete_operation') and item.get('desired') == 'DESIRED_RUNNING':
                results.append(self.transition(item, True))
        return results

    def start_host(self):
        installation = messaging.Installation(self.layout.data_dir)
        process = host.HostProcess(installation)
        if not process.running():
            host.write_host_config(installation)
            process.start()
        process.wait_ready()
        return process

    def grant(self, resources):
        helper = provision.Provisioner(self.layout.data_dir)
        rows = []
        installation = helper.installation.installation
        for principal in (installation['administrator_id'], installation['control_id']):
            for kind, identifier, permissions in resources:
                rows.append(ScopedAssignment(principal, kind, identifier, permissions))
        try:
            return helper._with_identity_offline(lambda: provision.AssignmentsTool(self.layout.data_dir).apply(rows))
        finally:
            self._client = None

    def ensure_plugin_configuration(self, item):
        if item.get('desired') != 'DESIRED_RUNNING' or item.get('delete_operation'):
            return
        base = '/api/v1/installations/%s/instances/%s/configuration' % (item['id'], item['instance_id'])
        try:
            self.client().request_authenticated('GET', base)
            return
        except messaging.ControlError as error:
            if error.code != 'NOT_FOUND': raise
        values = {'local-reply': {'prefix': '收到：'},
                  'reminder': {'max_seconds': '86400'}}.get(item['plugin_type_id'])
        if item['plugin_type_id'] == 'ai-reply' and self.registry().get('model_id'):
            values = {'model': self.registry()['model_id']}
        if values:
            self.plugin_config({'id': item['id'], 'values': values})

    def grant_principal(self, principal_id, resources):
        helper = provision.Provisioner(self.layout.data_dir)
        rows = [ScopedAssignment(principal_id, kind, identifier, permissions)
                for kind, identifier, permissions in resources]
        try:
            return helper._with_identity_offline(lambda: provision.AssignmentsTool(self.layout.data_dir).apply(rows))
        finally:
            self._client = None

    def ensure_plugin_identity(self, item):
        if item.get('principal_id'):
            return item['principal_id']
        from instance_identity import register_instance_identity
        self.grant([('RESOURCE_INSTANCE', item['instance_id'],
                     ('identity.principal.manage', 'identity.principal.read'))])
        identity = register_instance_identity(self.layout, self.client(), item['instance_id'])
        principal = identity['principal_id']
        manifest = plugin.load_package(item['root']).manifest
        tasks = tuple(name for name in ('task.schedule', 'task.read') if name in manifest.get('permissions', []))
        resources = [('RESOURCE_INSTANCE', item['instance_id'], ('resource.read',) + tasks)]
        if tasks: resources.append(('RESOURCE_INSTALLATION', item['id'], tasks))
        model_id = self.registry().get('model_id')
        if model_id and 'model.chat' in manifest.get('permissions', []):
            resources.append(('RESOURCE_MODEL', model_id, ('model.chat',)))
        self.grant_principal(principal, resources)
        item['principal_id'] = principal
        saved = self.registry()
        for existing in saved['plugins']:
            if existing['id'] == item['id']:
                existing['principal_id'] = principal
                self.save(saved)
                break
        return principal

    def import_plugin(self, payload):
        self.require_installed()
        builtin = payload.get('builtin')
        if builtin is not None:
            if builtin not in BUILTINS:
                raise ProductError('input_invalid', 'Unknown bundled plugin')
            source = self.layout.repo_root / 'plugins' / builtin
        else:
            source = Path(text(payload.get('path'), 'path'))
        package_root = self.layout.data_dir / 'packages'
        lm.ensure_private_directory(package_root)
        with tempfile.TemporaryDirectory(prefix='.import-', dir=package_root) as temporary:
            stage = Path(temporary)
            copy_package(source, stage)
            staged = plugin.load_package(stage)
            digest = tree_digest(stage)
            target = package_root / digest
            if not target.exists():
                shutil.copytree(stage, target)
            package = plugin.load_package(target, launch_profile='python-' + digest[:16])
        document = self.registry()
        for item in document['plugins']:
            if item['content_sha256'] == digest and not item.get('uninstalled'):
                if item.get('delete_operation'):
                    raise ProductError('plugin_uninstall_pending', 'Complete the pending uninstall before importing this package', data={'operation': item['delete_operation']})
                if any(name in package.manifest.get('permissions', []) for name in ('task.schedule', 'model.chat')):
                    self.ensure_plugin_identity(item)
                    self.save(document)
                self.ensure_plugin_configuration(item)
                return item
        # Stop the Host before changing its immutable deployment allowlist. It is
        # the only process allowed to stop/spawn its managed plugin children.
        installation = messaging.Installation(self.layout.data_dir)
        process = host.HostProcess(installation)
        if process.running():
            self.pause_plugins()
            process.stop()
        previous = [item for item in document['plugins']
                    if item['plugin_type_id'] == package.manifest['id'] and not item.get('uninstalled') and not item.get('delete_operation')]
        for item in previous:
            self.set_plugin({'id': item['id']}, False)
            item['desired'] = 'DESIRED_STOPPED'
        plugin.record_package(self.layout.data_dir, package)
        messaging.ensure_instance_recipient(installation=installation)
        config.publish_configs(self.layout, config.load_installation(self.layout), self.layout.load_endpoints())
        client = self.client()
        generation = sum(1 for item in document['plugins']
                         if item['content_sha256'] == digest and item.get('uninstalled'))
        identity = 'beta-package:' + digest + ':' + str(self.layout.data_dir)
        if generation:
            identity += ':reinstall:' + str(generation)
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
        created = client.create_installation(package.manifest['id'], package.manifest, idempotency_key=key)
        installation_id = created['installation_id']
        self.grant([('RESOURCE_INSTALLATION', installation_id,
                     ('plugin.manage', 'plugin.read', 'resource.read', 'resource.manage') + tuple(name for name in ('task.schedule', 'task.read') if name in package.manifest.get('permissions', [])))])
        client = self.client()
        created_instance = client.create_instance(installation_id, host_id=installation.host_id,
                          bootstrap_recipient_id=provision.INSTANCE_RECIPIENT_ID,
                          idempotency_key=str(uuid.uuid5(uuid.NAMESPACE_URL, 'beta-instance:' + installation_id)))
        # The deterministic create keys survive retries even before the local row is saved.
        # Never start Host before Control confirms its fixed-recipient credential delivery.
        require_bootstrap_delivery(created_instance)
        instance = created_instance['instance']
        instance_id = instance['instance_id']
        self.grant([('RESOURCE_INSTANCE', instance_id,
                     ('plugin.manage', 'plugin.read', 'plugin.config.read',
                      'resource.read', 'resource.manage') + tuple(name for name in ('task.schedule', 'task.read') if name in package.manifest.get('permissions', [])))])
        item = {'id': installation_id, 'instance_id': instance_id,
                'plugin_type_id': package.manifest['id'], 'name': package.manifest['name'],
                'version': package.manifest['version'], 'root': str(target),
                'content_sha256': digest, 'manifest_sha256': package.sha256,
                'desired': 'DESIRED_RUNNING', 'uninstalled': False}
        if any(name in package.manifest.get('permissions', []) for name in ('task.schedule', 'model.chat')):
            self.ensure_plugin_identity(item)
        document['plugins'].append(item)
        self.save(document)
        delegations.start(self.layout)
        self.start_host()
        self.resume_plugins()
        self.ensure_plugin_configuration(item)
        delegations.start(self.layout)
        return item

    def plugin_item(self, identifier):
        text(identifier, 'id', maximum=128)
        document = self.registry()
        for item in document['plugins']:
            if item['id'] == identifier and not item.get('uninstalled'):
                return document, item
        raise ProductError('plugin_not_found', 'Plugin is not installed')

    def instance(self, item):
        values = self.client().list_instances(
            scope={'kind': 'RESOURCE_INSTANCE', 'id': item['instance_id']}, page_size=100)
        for value in values:
            if value.get('instance_id') == item['instance_id']:
                return value
        raise ProductError('plugin_instance_missing', 'The Runtime did not return this plugin instance')

    def set_plugin(self, payload, enabled):
        document, item = self.plugin_item(payload.get('id'))
        response = self.transition(item, enabled)
        item['desired'] = 'DESIRED_RUNNING' if enabled else 'DESIRED_STOPPED'
        self.save(document)
        return response

    def plugin_list(self, payload):
        items = []
        for item in self.registry()['plugins']:
            row = dict(item)
            if not item.get('uninstalled'):
                try:
                    row['current'] = self.instance(item)
                except Exception as error:
                    row['code'] = getattr(error, 'code', 'status_unavailable')
            items.append(row)
        return {'plugins': items, 'builtins': list(BUILTINS)}

    @contextmanager
    def scheduler_cleanup_scope(self, item):
        path = self.layout.config_file('scheduler')
        original = lm.read_private_json(path)
        selected = dict(original)
        peer = {'certificate_sha256': config.certificate_sha256(self.layout.openssl,
                    self.layout.tls('runtime.pem')), 'instance_id': item['instance_id'],
                'installation_id': item['id'], 'permissions': ['task.read', 'task.schedule']}
        bound = [row['resource_id'] for row in self.registry()['qq_accounts'].values() if row.get('resource_id')]
        if len(bound) == 1: peer['account_id'] = bound[0]
        selected['runtime_peers'] = [peer]
        stack = supervisor.Supervisor(self.layout)
        stack._stop_service('scheduler')
        try:
            lm.write_private_json(path, selected)
            stack._start_one('scheduler')
            yield
        finally:
            stack._stop_service('scheduler')
            lm.write_private_json(path, original)
            stack._start_one('scheduler')

    def uninstall_plugin(self, payload):
        _, item = self.plugin_item(payload.get('id'))
        with self.scheduler_cleanup_scope(item):
            return self._uninstall_plugin(payload)

    def _uninstall_plugin(self, payload):
        document, item = self.plugin_item(payload.get('id'))
        operation = item.get('delete_operation')
        if not operation:
            self.set_plugin(payload, False)
            document, item = self.plugin_item(payload.get('id'))
            current = self.instance(item)
            response = self.client().request_authenticated(
                'POST', '/api/v1/resources/RESOURCE_INSTANCE/' + item['instance_id'] + '/delete',
                body={'resource': {'kind': 'RESOURCE_INSTANCE', 'id': item['instance_id']},
                      'expected_version': current['state']['version']},
                idempotency_key=str(uuid.uuid4()), expected=(200, 202), allow_accepted=True)
            operation = response['operation']
            item['delete_operation'] = operation
            self.save(document)
        query = urllib.parse.urlencode({'scope': json.dumps({'resources': [
            {'kind': 'RESOURCE_INSTANCE', 'id': item['instance_id']}]})})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            response = self.client().request_authenticated('GET', '/api/v1/operations/runtime/' +
                operation['operation_id'] + '?' + query)
            observed = response.get('operation', response)
            if observed.get('state') == 'OPERATION_SUCCEEDED':
                item['uninstalled'] = True
                item['desired'] = 'DESIRED_STOPPED'
                self.save(document)
                return {'plugin': item, 'operation': observed}
            if observed.get('state') == 'OPERATION_FAILED':
                break
            time.sleep(.3)
        raise ProductError('plugin_uninstall_pending', 'Deletion is accepted; inspect the owner operation',
                           data={'operation': observed, 'instance_id': item['instance_id']})

    def plugin_config(self, payload, *, recovering=False):
        document, item = self.plugin_item(payload.get('id'))
        values = payload.get('values')
        if not isinstance(values, dict) or not values or any(not isinstance(k, str) for k in values):
            raise ProductError('input_invalid', 'Configuration must be a non-empty JSON object')
        client = self.client()
        base = '/api/v1/installations/%s/instances/%s/configuration' % (item['id'], item['instance_id'])
        previous_values = item.get('last_applied_values', {})
        try:
            previous = client.request_authenticated('GET', base)
            if previous.get('plugin', {}).get('apply_state') == 'CONFIG_APPLY_APPLIED':
                previous_values = previous.get('runtime', {}).get('configuration', {})
        except messaging.ControlError as error:
            if error.code != 'NOT_FOUND': raise
        current = self.instance(item)
        result = client.request_authenticated('PUT', base,
            body={'configuration': values,
                  'expected_version': current['state']['version']},
            idempotency_key=str(uuid.uuid4()))
        if item.get('desired') == 'DESIRED_RUNNING':
            self.transition(item, False)
            self.transition(item, True)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                result = client.request_authenticated('GET', base)
                facts = result.get('plugin', {})
                if facts.get('apply_state') in ('CONFIG_APPLY_APPLIED', 'CONFIG_APPLY_REJECTED'):
                    break
                time.sleep(.2)
        application_state = result.get('plugin', {}).get('apply_state')
        if application_state == 'CONFIG_APPLY_REJECTED':
            rollback = None
            if not recovering and previous_values:
                rollback = self.plugin_config({'id': item['id'], 'values': previous_values}, recovering=True)
            raise ProductError('plugin_config_rejected', 'Plugin rejected this configuration; previous values were restored' if rollback and rollback.get('plugin', {}).get('apply_state') == 'CONFIG_APPLY_APPLIED' else
                               'Plugin rejected configuration and recovery requires attention',
                               data={'rejected': result, 'rollback': rollback})
        if application_state == 'CONFIG_APPLY_APPLIED':
            latest, updated = self.plugin_item(item['id'])
            updated['last_applied_values'] = values
            self.save(latest)
        if item.get('desired') == 'DESIRED_RUNNING' and application_state != 'CONFIG_APPLY_APPLIED':
            raise ProductError('plugin_config_pending', 'Configuration is saved; current process application remains pending', data=result)
        return result

    def adapter_process(self, qq):
        installation = messaging.Installation(self.layout.data_dir)
        cfg = adapter.AdapterConfig.from_installation(installation,
            adapter_instance_id=qq['adapter_instance_id'], account_id=qq['resource_id'],
            onebot_ws_url=qq['ws_url'], onebot_token_file=self.qq_token_file(qq),
            onebot_self_id=qq['account_id'])
        return adapter.AdapterProcess(cfg)

    def qq_token_file(self, qq):
        if qq.get('managed_native'):
            from native_qq import NativeQQ
            return NativeQQ(self.layout).onebot_token_file
        if qq.get('has_account_token'):
            return self.layout.secret('onebot-token-' + qq_number(qq['account_id']))
        return self.layout.secret('onebot-token')  # beta.2 binding

    def start_adapter(self, qq):
        process = self.adapter_process(qq)
        if not process.running():
            process.start()
        result = process.wait_ready()
        return {'status': process.status(), 'readiness': result}

    def qq_connection(self, qq=None):
        if qq is None:
            qq = self.registry().get('qq')
        result = {'connected': False, 'account_id': qq.get('account_id') if qq else None,
                  'code': 'qq_not_connected', 'readiness': {}}
        if not qq or not qq.get('adapter_instance_id') or not qq.get('enabled', True):
            return result
        try:
            process = self.adapter_process(qq)
            if not process.running():
                result['code'] = 'adapter_stopped'
                return result
            state = process.status()
            result['readiness'] = state.get('readiness', {})
            result['connected'] = result['readiness'].get('ready') is True
            result['code'] = 'ok' if result['connected'] else 'adapter_not_ready'
        except Exception as error:
            result['code'] = getattr(error, 'code', 'adapter_status_unavailable')
        return result

    def account_provisioner(self, account):
        # Keep identities and delivery receipts scoped to each platform account;
        # switching after logout must never reuse another account's trial state.
        name = 'product-qq-' + hashlib.sha256(account.encode()).hexdigest() + '.json'
        target = self.layout.config_dir / name
        if not target.exists():
            legacy = provision.TrialState(self.layout.data_dir)
            if legacy.get('platform_account_id') == account and legacy.get('account_id'):
                lm.write_private_json(target, legacy.document)
        return provision.Provisioner(self.layout.data_dir, state_name=name)

    def logout_qq(self, payload):
        self.require_installed()
        document = self.registry()
        qq = document['qq_accounts'].get(document.get('native_qq_account'))
        if qq:
            self.disconnect_qq(document, qq, auto_connect=True)
        from native_qq import NativeQQ
        result = NativeQQ(self.layout).logout()
        result['connection'] = self.qq_connection(qq or {})
        return result

    def stop_native_qq(self, payload):
        document = self.registry()
        qq = document['qq_accounts'].get(document.get('native_qq_account'))
        if qq:
            self.disconnect_qq(document, qq, auto_connect=True)
        return self.qq('stop', payload)

    @staticmethod
    def native_login_matches(native, account):
        login = native.get('login', {})
        return login.get('online') is True and login.get('self_id') == account

    def message_list(self, payload):
        self.require_installed()
        direction = payload.get('direction') or 'all'
        status = payload.get('status') or ''
        if direction not in ('all', 'received', 'sent') or status not in (
                '', 'received', 'accepted', 'dispatched', 'succeeded', 'failed',
                'expired', 'cancelled', 'unknown'):
            raise ProductError('input_invalid', 'Invalid message direction or status')
        limit = payload.get('limit', 50)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ProductError('input_invalid', 'Message page size must be 1–100')
        conversation = text(payload.get('conversation_id') or '', 'conversation_id', maximum=256, required=False)
        cursor = text(payload.get('cursor') or '', 'cursor', maximum=8192, required=False)
        document = self.registry()
        account = payload.get('account_id')
        qq = self.qq_account(document, account) if account is not None else document.get('qq')
        if not qq or not qq.get('resource_id'):
            return {'items': [], 'next_cursor': '', 'retention_days': 7,
                    'connected': False, 'account_id': account, 'code': 'qq_not_connected'}
        connection = self.qq_connection(qq)
        values = {'direction': direction, 'limit': str(limit)}
        if status: values['status'] = status
        if conversation: values['conversation_id'] = conversation
        if cursor: values['cursor'] = cursor
        result = self.client().request_authenticated('GET',
            '/api/v1/accounts/' + qq['resource_id'] + '/messages?' + urllib.parse.urlencode(values))
        result['connected'] = connection['connected']
        result['account_id'] = qq['account_id']
        return result

    def reply_plugin_ready(self, item):
        facts = self.instance(item).get('state', {})
        configuration = self.client().request_authenticated('GET',
            '/api/v1/installations/%s/instances/%s/configuration' % (item['id'], item['instance_id']))
        return (item.get('desired') == 'DESIRED_RUNNING' and
                facts.get('registered') is True and facts.get('desired') == 'DESIRED_RUNNING' and
                configuration.get('plugin', {}).get('apply_state') == 'CONFIG_APPLY_APPLIED')

    def reply_mode_status(self, *, running=True):
        saved = self.registry().get('reply_mode', {})
        mode = saved.get('mode', 'none')
        result = {'mode': mode, 'label': {'local': '固定回复', 'ai': 'AI 回复'}.get(mode, '尚未接入'),
                  'ready': False}
        identifier = saved.get('installation_id')
        if not running or not identifier:
            return result
        try:
            _, item = self.plugin_item(identifier)
            result['ready'] = self.reply_plugin_ready(item)
            if not result['ready']: result['code'] = 'reply_plugin_not_ready'
        except Exception as error:
            result['code'] = getattr(error, 'code', 'reply_status_unavailable')
        return result

    def reply_handlers(self):
        return [item for item in self.registry()['plugins'] if
                item['plugin_type_id'] in ('local-reply', 'ai-reply') and
                not item.get('uninstalled') and not item.get('delete_operation')]

    def ensure_reply_mode(self):
        document = self.registry()
        ai = bool(document.get('model_id') and document.get('model_alias'))
        mode, selected = ('ai', 'ai-reply') if ai else ('local', 'local-reply')
        active = [item for item in self.reply_handlers() if item.get('desired') == 'DESIRED_RUNNING']
        previous_id = document.get('reply_mode', {}).get('installation_id')
        previous = next((item for item in active if item['id'] == previous_id), active[0] if active else None)
        replacement = None
        changed = False
        try:
            # Confirm the old mode stopped before the replacement can accept ordinary text.
            for item in active:
                if item['plugin_type_id'] != selected:
                    changed = True
                    self.set_plugin({'id': item['id']}, False)
            changed = True
            replacement = self.import_plugin({'builtin': selected})
            # An import can reuse one generation while older manually enabled instances exist.
            for item in self.reply_handlers():
                if item['id'] != replacement['id'] and item.get('desired') == 'DESIRED_RUNNING':
                    self.set_plugin({'id': item['id']}, False)
            if replacement.get('desired') != 'DESIRED_RUNNING':
                self.set_plugin({'id': replacement['id']}, True)
            _, replacement = self.plugin_item(replacement['id'])
            values = dict(replacement.get('last_applied_values', {}))
            if previous and previous['id'] != replacement['id'] and previous['plugin_type_id'] == selected:
                values.update(previous.get('last_applied_values', {}))
            # Ignore messages from configured bot accounts to prevent reply loops.
            accounts = sorted(self.registry()['qq_accounts'])
            values['self_user_id'] = ''
            values['self_user_ids'] = ','.join(accounts)
            if ai:
                values.update({'model': self.registry()['model_id'], 'auto_reply': True,
                               'desktop_context': str(reply_context.socket_path(self.layout))})
                principal = self.ensure_plugin_identity(replacement)
                self.grant_principal(principal, [('RESOURCE_MODEL', document['model_id'], ('model.chat',))])
            else:
                values.setdefault('prefix', '收到：')
            if values != replacement.get('last_applied_values'):
                self.plugin_config({'id': replacement['id'], 'values': values})
            delegations.start(self.layout)
            _, replacement = self.plugin_item(replacement['id'])
            if not self.reply_plugin_ready(replacement):
                raise ProductError('reply_plugin_not_ready', '回复插件尚未就绪，请重试连接。')
            latest = self.registry()
            latest['reply_mode'] = {'mode': mode, 'installation_id': replacement['id']}
            self.save(latest)
            return {'mode': mode, 'label': 'AI 回复' if ai else '固定回复', 'ready': True}
        except Exception as original:
            if changed:
                try:
                    # import_plugin may persist/start an instance before raising. Discover it
                    # from the registry; do not restore the old mode until every candidate stops.
                    for item in self.reply_handlers():
                        self.set_plugin({'id': item['id']}, False)
                    if previous:
                        self.set_plugin({'id': previous['id']}, True)
                except Exception:
                    raise ProductError('reply_mode_recovery_pending',
                        '回复模式切换未完成，旧模式未自动恢复；请检查插件状态后重试。') from original
            raise

    def save_qq_adapter(self, payload):
        self.require_installed()
        account = qq_number(payload.get('account_id'))
        ws_url = text(payload.get('ws_url'), 'ws_url', maximum=2048)
        try:
            parsed = urllib.parse.urlsplit(ws_url)
            valid = (parsed.scheme in ('ws', 'wss') and parsed.hostname and
                     parsed.username is None and parsed.password is None and
                     '?' not in ws_url and '#' not in ws_url and
                     not any(char.isspace() for char in ws_url) and parsed.port != 0)
        except ValueError:
            valid = False
        if not valid:
            raise ProductError('input_invalid', '请输入不含凭据、查询参数或片段的 WebSocket 地址。')
        token = text(payload.get('token', ''), 'token', maximum=512, required=False)
        if any(char.isspace() for char in token):
            raise ProductError('input_invalid', '访问令牌不能包含空白。')
        document = self.registry()
        old = document['qq_accounts'].get(account, {})
        if not token and (not old or old.get('managed_native')):
            raise ProductError('input_invalid', '请填写这个 OneBot 服务的访问令牌。')
        if not old and len(document['qq_accounts']) >= 126:
            raise ProductError('qq_account_limit', '已达到工作台的 QQ 账号上限。')
        if old.get('adapter_instance_id'):
            self.stop_qq_adapter({'account_id': account})
            document = self.registry()
        qq = dict(old, account_id=account, ws_url=ws_url, managed_native=False,
                  enabled=False, auto_connect=False)
        if token:
            qq['has_account_token'] = True
            lm.write_private_file(self.qq_token_file(qq), token)
        if document.get('native_qq_account') == account:
            document.pop('native_qq_account')
        self.save_qq_account(document, qq)
        return {'qq': self.public_qq_account(qq)}

    def stop_qq_adapter(self, payload):
        self.require_installed()
        document = self.registry()
        qq = self.qq_account(document, payload.get('account_id'))
        self.disconnect_qq(document, qq)
        return {'qq': self.public_qq_account(qq), 'connection': self.qq_connection(qq)}

    def disconnect_qq(self, document, qq, *, auto_connect=False):
        qq['enabled'] = False
        qq['auto_connect'] = auto_connect
        self.save_qq_account(document, qq)
        if qq.get('adapter_instance_id'):
            self.adapter_process(qq).stop()

    def start_qq_adapter(self, payload):
        self.require_installed()
        qq = self.qq_account(self.registry(), payload.get('account_id'))
        if qq.get('managed_native'):
            return self.connect_qq({'native': True, 'account_id': qq['account_id']})
        return self.provision_qq_adapter(qq)

    def provision_qq_adapter(self, qq):
        account = qq['account_id']
        if not qq.get('adapter_instance_id'):
            helper = self.account_provisioner(account)
            resource_id = helper.ensure_account(account)
            adapter_id, _ = helper.ensure_adapter_identity()
            helper.ensure_recipients(resource_id, adapter_id)
            helper.ensure_grants({'account': resource_id}, 'beta-account')
            self.grant([('RESOURCE_ACCOUNT', resource_id, ('message.read',))])
            helper.ensure_adapter_binding(resource_id, adapter_id)
            qq.update(resource_id=resource_id, adapter_instance_id=adapter_id)
        document = self.registry()
        self.save_qq_account(document, qq, default=qq.get('managed_native', False))
        reply_context.AccountContext(self.layout, qq['resource_id']).initialize()
        reply = self.ensure_reply_mode()
        try:
            result = self.start_adapter(qq)
        except adapter.AdapterError:
            if not qq['enabled']:
                self.adapter_process(qq).stop()
            raise
        qq['enabled'] = True
        self.save_qq_account(self.registry(), qq)
        return {'qq': self.public_qq_account(qq), 'adapter': result, 'reply_mode': reply}

    def connect_qq(self, payload):
        self.require_installed()
        account = payload.get('account_id')
        if account is not None and payload.get('native') is not True:
            self.save_qq_adapter(payload)
            return self.start_qq_adapter({'account_id': account})

        native = self.qq('status', {})
        actual = native.get('login', {}).get('self_id')
        if not actual or not self.native_login_matches(native, actual):
            raise ProductError('qq_login_required', '请先在本机完成 QQ 扫码登录。')
        if account is not None and qq_number(account) != actual:
            raise ProductError('qq_login_mismatch', '本机当前登录的 QQ 与请求接入的账号不同。')
        document = self.registry()
        active = document.get('native_qq_account')
        previous = document['qq_accounts'].get(active)
        if previous and active != actual and previous.get('enabled', True):
            raise ProductError('account_switch_requires_logout', '请先退出内置 QQ，再接入另一个账号。')
        old = document['qq_accounts'].get(actual, {})
        if old and not old.get('managed_native') and payload.get('automatic') is True:
            raise ProductError('qq_adapter_already_configured', '该 QQ 已配置外部 OneBot，请手动选择是否改用本机登录。')
        if old.get('auto_connect') is False and payload.get('automatic') is True:
            raise ProductError('qq_auto_connect_paused', '该账号已断开，请手动重新接入。')
        if not old and len(document['qq_accounts']) >= 126:
            raise ProductError('qq_account_limit', '已达到工作台的 QQ 账号上限。')
        ws_url = native['onebot_ws_url']
        if old.get('adapter_instance_id') and (not old.get('managed_native') or old.get('ws_url') != ws_url):
            self.stop_qq_adapter({'account_id': actual})
            document = self.registry()
        qq = dict(old, account_id=actual, managed_native=True, ws_url=ws_url, auto_connect=True)
        qq['enabled'] = bool(old.get('enabled') and old.get('managed_native') and old.get('ws_url') == ws_url)
        document['native_qq_account'] = actual
        self.save_qq_account(document, qq, default=True)
        return self.provision_qq_adapter(qq)

    def qq(self, action, payload):
        from native_qq import NativeQQ
        result = getattr(NativeQQ(self.layout), action.replace('-', '_'))()
        if result.get('outcome') == 'failed':
            raise ProductError(result.get('code', 'qq_failed'), 'QQ component operation failed', data=result)
        return result

    def doctor(self, payload):
        resource_result = None
        if self.layout.release is not None:
            import resources
            resource_result = resources.verify(self.layout.repo_root)
        checks, blocked = kiarabot.doctor_checks(self.layout)
        return {'checks': checks, 'blocked': blocked, 'data_dir': str(self.layout.data_dir), 'resources': resource_result}

    def plugin_failure_summaries(self):
        summaries = []
        codes = {'ERROR_CODE_UNSPECIFIED', 'INVALID_ARGUMENT', 'UNAUTHENTICATED',
                 'PERMISSION_DENIED', 'NOT_FOUND', 'CONFLICT', 'CAPABILITY_NOT_SUPPORTED',
                 'RATE_LIMITED', 'TIMEOUT', 'UPSTREAM_UNAVAILABLE', 'PLUGIN_UNAVAILABLE', 'INTERNAL'}
        try:
            directory = os.open(self.layout.data_dir / 'logs' / 'plugin-events',
                                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return summaries
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                return summaries
            for item in self.registry()['plugins']:
                identifier = item.get('instance_id')
                try:
                    if str(uuid.UUID(identifier)) != identifier:
                        continue
                    descriptor = os.open(identifier + '.jsonl', os.O_RDONLY | os.O_NOFOLLOW,
                                         dir_fd=directory)
                    with os.fdopen(descriptor, 'rb') as stream:
                        info = os.fstat(stream.fileno())
                        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 1024 * 1024):
                            continue
                        lines = stream.read(1024 * 1024).splitlines()
                    for line in reversed(lines):
                        try:
                            record = json.loads(line)
                        except (ValueError, UnicodeError):
                            continue
                        if (not isinstance(record, dict) or record.get('operation') != 'plugin_event_hook'
                                or record.get('error_code') not in codes):
                            continue
                        summary = {'instance_id': identifier, 'operation': 'plugin_event_hook',
                                   'error_code': record['error_code']}
                        # Trace IDs are correlation identifiers, never arbitrary free text.
                        trace = record.get('trace_id')
                        if isinstance(trace, str) and re.fullmatch(r'[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', trace):
                            summary['trace_id'] = trace
                        summaries.append(summary)
                        break
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
        finally:
            os.close(directory)
        return summaries

    def diagnostics(self, payload):
        self.layout.ensure()
        # Export only known fields, never arbitrary logs, credentials, provider
        # configuration, message bodies or process environments.
        status = self.status()
        status['plugins'] = [{key: item.get(key) for key in ('id', 'instance_id', 'desired', 'uninstalled')}
                             for item in self.registry()['plugins']]
        qq = self.registry().get('qq')
        status['qq'] = {'configured': bool(qq)}
        status['qq_accounts'] = {'configured_count': len(status['qq_accounts'])}
        status.pop('native_qq_account', None)
        status['qq_connection'].pop('account_id', None)
        result = {'schema': 1, 'created_at': int(time.time()), 'status': status,
                  'doctor': self.doctor({}), 'plugin_failures': self.plugin_failure_summaries()}
        path = self.layout.data_dir / 'diagnostics' / ('diagnostics-%d.json' % int(time.time()))
        lm.ensure_private_directory(path.parent)
        lm.write_private_json(path, result)
        return {'path': str(path), 'contains_secrets': False}

    def backup(self, payload):
        self.require_installed()
        self.stop({})
        destination = self.layout.data_dir / 'backups'
        lm.ensure_private_directory(destination)
        path = destination / ('kiarabot-%s.tar.gz' % uuid.uuid4().hex[:16])
        skipped = []
        def regular_only(member):
            if not (member.isfile() or member.isdir()):
                skipped.append(member.name)
                return None
            member.mode = 0o700 if member.isdir() else 0o600
            return member
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, 'wb') as stream, tarfile.open(fileobj=stream, mode='w:gz') as archive:
                marker = json.dumps({'schema': 1, 'data_dir': str(self.layout.data_dir),
                                     'install_id': config.load_installation(self.layout)['install_id']}).encode()
                info = tarfile.TarInfo('backup.json'); info.size = len(marker); info.mode = 0o600
                archive.addfile(info, io.BytesIO(marker))
                for child in self.layout.data_dir.iterdir():
                    if child.name in ('backups', 'diagnostics', 'logs', 'run', 'delegations'):
                        continue
                    if child.name == 'native-qq':
                        for name in ('qq-data', 'work/config', 'onebot-token', 'webui-password', 'ports.json'):
                            data = child / name
                            if data.exists():
                                archive.add(data, arcname='data/native-qq/' + name, filter=regular_only)
                    else:
                        archive.add(child, arcname='data/' + child.name, filter=regular_only)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return {'path': str(path), 'stopped': True, 'contains_secrets': True,
                'skipped_links': skipped, 'message': '备份包含凭据，请保存在可信位置。'}

    def restore(self, payload):
        self.require_installed()
        source = Path(text(payload.get('path'), 'path'))
        if source.is_symlink() or not source.is_file():
            raise ProductError('backup_invalid', 'Backup must be a regular archive')
        with tarfile.open(source, 'r:gz') as archive:
            members = archive.getmembers()
            if len(members) > 100000:
                raise ProductError('backup_too_large', 'Backup exceeds file count limit')
            names, total = set(), 0
            for member in members:
                safe_member(member.name)
                if member.name in names or (member.name != 'backup.json' and not member.name.startswith('data/')):
                    raise ProductError('backup_unsafe', 'Backup contains duplicate or unexpected paths')
                names.add(member.name)
                if not member.isfile() and not member.isdir():
                    raise ProductError('backup_unsafe', 'Backup contains links or device files')
                total += member.size
                if total > 64 * 1024 ** 3:
                    raise ProductError('backup_too_large', 'Backup exceeds 64 GiB')
                if member.name.startswith('data/') and member.name.split('/')[1] in ('backups', 'diagnostics', 'run', 'logs', 'delegations'):
                    raise ProductError('backup_unsafe', 'Backup contains transient state')
            metadata_member = archive.getmember('backup.json')
            if not metadata_member.isfile() or metadata_member.size > 4096:
                raise ProductError('backup_invalid', 'Invalid backup metadata')
            metadata = json.load(archive.extractfile(metadata_member))
            current = config.load_installation(self.layout)
            if not isinstance(metadata, dict) or metadata.get('schema') != 1 or metadata.get('data_dir') != str(self.layout.data_dir) or metadata.get('install_id') != current['install_id']:
                raise ProductError('backup_instance_mismatch', 'Restore requires a backup of this installation')
            # Fully extract/validate before stopping or replacing any live data.
            with tempfile.TemporaryDirectory(prefix='.restore-', dir=self.layout.data_dir.parent) as temporary:
                os.chmod(temporary, 0o700)
                archive.extractall(temporary, members=members, filter='data')
                restored = Path(temporary) / 'data'
                # The data filter drops archived ownership; newly extracted files can
                # inherit a foreign group from the staging parent (macOS /private/tmp).
                # Normalize only this validated, fresh tree, never existing live files.
                os.chown(restored, os.geteuid(), os.getegid(), follow_symlinks=False)
                restored.chmod(0o700)
                for entry in restored.rglob('*'):
                    os.chown(entry, os.geteuid(), os.getegid(), follow_symlinks=False)
                    entry.chmod(0o700 if entry.is_dir() else 0o600)
                marker = lm.read_private_json(restored / 'config' / 'installation.json')
                if marker.get('install_id') != current['install_id']:
                    raise ProductError('backup_instance_mismatch', 'Restored installation identity differs')
                required = ('desktop-owner.json', 'install-state.json', 'config/endpoints.json',
                    'config/installation.json', 'postgres/cluster/PG_VERSION',
                    'secrets/admin-password', 'secrets/pg-admin-password', 'secrets/tls/ca.pem',
                    'secrets/tls/ca.key', 'secrets/tls/control.pem', 'secrets/tls/control.key')
                if any(not (restored / name).is_file() for name in required):
                    raise ProductError('backup_incomplete', 'Backup lacks required installed data')
                saved_state = state.InstallState.load(restored / 'install-state.json')
                if saved_state is None or not saved_state.is_complete() or saved_state.install_id != current['install_id']:
                    raise ProductError('backup_incomplete', 'Backup installation is not complete')
                recovery = Path(temporary) / 'previous'
                recovery.mkdir(mode=0o700)
                units = [child.relative_to(restored) for child in restored.iterdir() if child.name != 'native-qq']
                native = restored / 'native-qq'
                if native.exists():
                    allowed = ('qq-data', 'work/config', 'onebot-token', 'webui-password', 'ports.json')
                    for entry in native.rglob('*'):
                        rel = str(entry.relative_to(native))
                        if not any(rel == name or rel.startswith(name + '/') or name.startswith(rel + '/') for name in allowed):
                            raise ProductError('backup_unsafe', 'Backup contains immutable QQ components')
                    units.extend(Path('native-qq') / name for name in allowed if (native / name).exists())
                rescue = self.backup({})
                replaced = []
                try:
                    for relative in units:
                        target, incoming, old = self.layout.data_dir / relative, restored / relative, recovery / relative
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        old.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        had_old = target.exists()
                        if had_old:
                            target.rename(old)
                        replaced.append((target, old, had_old))
                        incoming.rename(target)
                except BaseException:
                    for target, old, had_old in reversed(replaced):
                        if target.exists():
                            if target.is_dir(): shutil.rmtree(target)
                            else: target.unlink()
                        if had_old: old.rename(target)
                    raise
        return {'restored': True, 'stopped': True, 'recovery_backup': rescue['path']}

    def read_model_configuration(self, model_id, *, include_balance=False, include_models=False):
        scope = {'resources': [{'kind': 'RESOURCE_MODEL', 'id': model_id}]}
        query = {'scope': json.dumps(scope)}
        if include_balance:
            query['include_balance'] = 'true'
        if include_models:
            query['include_models'] = 'true'
        try:
            return self.client().request_authenticated(
                'GET', '/api/v1/models/' + model_id + '/configuration?' + urllib.parse.urlencode(query))
        except messaging.ControlError as error:
            if error.code != 'NOT_FOUND':
                raise
            return None

    def model_status(self, payload):
        include_balance = payload.get('include_balance', False)
        if not isinstance(include_balance, bool):
            raise ProductError('input_invalid', 'include_balance must be a boolean')
        model_id = self.registry().get('model_id')
        result = self.read_model_configuration(model_id, include_balance=include_balance) if model_id else None
        if result is None:
            return {'configuration': None, 'account_balance': []}
        config = result['config']
        return {'configuration': {'alias': config['alias'], 'endpoint': config['endpoint'],
                                  'model': config['provider_model'], 'version': config['version'],
                                  'secret_configured': result['secret_configured'] is True},
                'account_balance': [{'currency': entry['currency'], 'amount': entry['amount']}
                                    for entry in result.get('account_balance', [])]}

    def model_catalog(self, payload):
        address = model_catalog_address(payload.get('base_url'))
        api_key = text(payload.get('api_key'), 'api_key', required=False)
        if api_key:
            if not re.fullmatch(r'[!-~]+', api_key):
                raise ProductError('input_invalid', 'Invalid model API Key')
            return {'model_ids': fetch_provider_models(address, api_key)}
        model_id = self.registry().get('model_id')
        existing = self.read_model_configuration(model_id) if model_id else None
        if not existing or not existing['secret_configured'] or address != model_catalog_address(
                existing['config']['endpoint']):
            raise ProductError('model_catalog_key_required', 'Enter the API Key for this endpoint')
        result = self.read_model_configuration(model_id, include_models=True)
        if (not result or result.get('provider_catalog') is None or
                address != model_catalog_address(result['config']['endpoint'])):
            raise ProductError('model_catalog_unavailable', 'Provider model catalog is unavailable')
        return result['provider_catalog']

    def model_switch(self, payload):
        self.require_installed()
        model = text(payload.get('model'), 'model', maximum=128)
        expected = payload.get('expected_version')
        if not isinstance(expected, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', expected):
            raise ProductError('input_invalid', 'Invalid model configuration version')
        model_id = self.registry().get('model_id')
        result = self.read_model_configuration(model_id) if model_id else None
        if not result or not result['secret_configured']:
            raise ProductError('model_not_configured', '请先在模型服务保存模型和 API Key。')
        config = result['config']
        if config['version'] != expected:
            raise ProductError('CONFLICT', '模型配置已更新，请重新打开切换窗口。')
        if config['provider_model'] != model:
            update = {**config, 'provider_model': model}
            self.client().request_authenticated(
                'PUT', '/api/v1/models/' + model_id,
                body={'config': update, 'expected_version': expected},
                idempotency_key=str(uuid.uuid4()))
        return {'model': model}

    def model_config(self, payload):
        self.require_installed()
        name = text(payload.get('name') or 'default', 'name', maximum=128)
        endpoint = text(payload.get('base_url'), 'base_url', maximum=2048)
        parsed = urllib.parse.urlsplit(endpoint)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ProductError('input_invalid', 'Model endpoint cannot contain credentials or query strings')
        if not endpoint.rstrip('/').endswith('/chat/completions'):
            endpoint = endpoint.rstrip('/') + '/chat/completions'
        model = text(payload.get('model'), 'model', maximum=128)
        secret = text(payload.get('api_key'), 'api_key', maximum=4096)
        document = self.registry()
        model_id = document.get('model_id') or str(uuid.uuid4())
        document['model_id'] = model_id
        self.save(document)
        self.grant([('RESOURCE_MODEL', model_id, ('model.manage', 'model.read', 'model.chat', 'resource.read'))])
        client = self.client()
        existing = self.read_model_configuration(model_id) or {}
        version = (existing.get('config') or {}).get('version')
        body = {'config': {'model_id': model_id, 'alias': name, 'provider_kind': 'openai_chat_completions',
                           'endpoint': endpoint, 'provider_model': model, 'timeout_ms': 30000,
                           'version': version or '1', 'max_concurrency': 4}}
        if version: body['expected_version'] = version
        result = client.request_authenticated('PUT', '/api/v1/models/' + model_id,
                         body=body, idempotency_key=str(uuid.uuid4()))
        client.request_authenticated('PUT', '/api/v1/models/' + model_id + '/secret',
                         body={'model_id': model_id, 'new_secret': __import__('base64').b64encode(secret.encode()).decode()}, idempotency_key=str(uuid.uuid4()))
        updated_version = (result.get('model') or {}).get('config_version', '1')
        client.request_authenticated('POST', '/api/v1/models/' + model_id + '/enable',
            body={'expected_version': updated_version}, idempotency_key=str(uuid.uuid4()))
        document = self.registry(); document['model_id'] = model_id; document['model_alias'] = name; self.save(document)
        for item in document['plugins']:
            if item['plugin_type_id'] == 'ai-reply' and not item.get('uninstalled') and not item.get('delete_operation'):
                principal = self.ensure_plugin_identity(item)
                self.grant_principal(principal, [('RESOURCE_MODEL', model_id, ('model.chat',))])
                values = dict(item.get('last_applied_values', {})); values['model'] = model_id
                self.plugin_config({'id': item['id'], 'values': values})
        delegations.refresh(self.layout)
        reply = self.ensure_reply_mode()
        return {'model_id': model_id, 'configured': True, 'real_provider_tested': False,
                'result': result, 'reply_mode': reply}

    def persona_action(self, action, payload):
        self.require_installed()
        qq = self.qq_account(self.registry(), payload.get('account_id'))
        account = reply_context.AccountContext(self.layout, qq.get('resource_id'))
        if not account.active_path.is_file():
            account.initialize()
        if action == 'persona-import':
            account.import_file(payload.get('path'))
        elif action == 'persona-save':
            account.save(payload)
        elif action == 'persona-select':
            account.select(payload)
        return account.list()

    def dispatch(self, action, payload):
        if action in ('persona-list', 'persona-import', 'persona-save', 'persona-select'):
            return self.persona_action(action, payload)
        direct = {'status': self.status, 'install': self.install, 'start': self.start,
                  'stop': self.stop, 'doctor': self.doctor, 'diagnostics': self.diagnostics,
                  'plugin-import': self.import_plugin, 'plugin-list': self.plugin_list,
                  'plugin-uninstall': self.uninstall_plugin, 'plugin-config': self.plugin_config,
                  'model-config': self.model_config, 'model-status': self.model_status,
                  'model-catalog': self.model_catalog, 'model-switch': self.model_switch,
                  'qq-connect': self.connect_qq,
                  'qq-save-adapter': self.save_qq_adapter, 'qq-start-adapter': self.start_qq_adapter,
                  'qq-stop-adapter': self.stop_qq_adapter,
                  'qq-stop': self.stop_native_qq, 'qq-logout': self.logout_qq, 'message-list': self.message_list,
                  'backup': self.backup, 'restore': self.restore}
        if action in direct:
            return direct[action](payload)
        if action in ('plugin-enable', 'plugin-disable'):
            return self.set_plugin(payload, action == 'plugin-enable')
        if action == 'admin-password':
            self.require_installed()
            return {'username': 'administrator',
                    'password': lm.read_private_file(self.layout.admin_password).strip()}
        if action == 'trust-ca':
            self.require_installed()
            return kiarabot.trust_ca(self.layout, timeout=60)
        if action.startswith('qq-'):
            return self.qq(action[3:], payload)
        raise ProductError('action_invalid', 'Unsupported desktop operation')


class ScopedAssignment(provision.AssignmentRow):
    @property
    def scope(self):
        return [{'kind': self.kind, 'id': self.resource_id}]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=sorted(ACTIONS))
    parser.add_argument('--data-dir', required=True)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read(MAX_REQUEST + 1)
        if len(raw.encode('utf-8')) > MAX_REQUEST: raise ProductError('input_too_large', 'Request exceeds 1 MiB')
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict): raise ProductError('input_invalid', 'Request must be a JSON object')
        product = Product(lm.Layout(data_dir=args.data_dir))
        with redirect_stdout(io.StringIO()):
            if args.action in READ_ACTIONS:
                data = product.dispatch(args.action, payload)
            else:
                with product.lock(): data = product.dispatch(args.action, payload)
        result = {'ok': True, 'code': 'ok', 'data': data}
        code = 0
    except Exception as error:
        stable = getattr(error, 'code', 'operation_failed')
        if callable(stable): stable = getattr(stable(), 'name', 'rpc_failed')
        if not isinstance(stable, str): stable = 'operation_failed'
        # Errors from local services carry paths/status, never provider payloads.
        message = getattr(error, 'detail', error.__class__.__name__)
        result = {'ok': False, 'code': stable, 'message': str(message)[:1000],
                  'data': getattr(error, 'data', {})}
        if isinstance(error, messaging.ControlError) and error.retry_after_seconds is not None:
            result['data'] = {'retry_after_seconds': error.retry_after_seconds}
        code = 3 if stable in ('install_blocked', 'unknown_outcome', 'operation_in_progress') else 1
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
