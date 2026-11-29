#!/usr/bin/env python3
"""Pinned, user-owned macOS QQ/NapCat installation. No Docker or system QQ edits.

The platform component remains replaceable behind OneBot V11. This module only
supplies/launches its private copy; it never reads business databases or sends
messages. Status is redacted. login_view is an explicit local-only secret view.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import layout as layout_module
import services

RESOURCE_MANIFEST = Path(__file__).resolve().parents[2] / 'deploy/desktop/qq-resources.json'
HOST_RESOURCE = Path(__file__).resolve().parents[2] / 'native/kiarabot-qq-host'
SIGN_URL = 'https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign'
MAX_DOWNLOAD_SECONDS = 1200
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
ALLOWED_HOSTS = frozenset(('github.com', 'release-assets.githubusercontent.com',
                           'objects.githubusercontent.com', 'raw.githubusercontent.com',
                           'qqdl.gtimg.cn', 'dldir1.qq.com', 'im.qq.com'))


class NativeQQError(Exception):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(detail)

    def as_dict(self):
        return {'outcome': 'failed', 'state': 'failed', 'code': self.code, 'detail': self.detail}


def _fail(code, detail):
    raise NativeQQError('qq_' + code, detail)


def _private_dir(path):
    layout_module.ensure_private_directory(path)
    return path


def _read_json(path, required=False):
    return layout_module.read_private_json(path, required=required)


def _write_json(path, value):
    layout_module.write_private_json(path, value)


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _safe_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname not in ALLOWED_HOSTS or parsed.username or parsed.password:
        _fail('source_invalid', 'Download URL is outside the pinned HTTPS sources.')
    return url


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        _safe_url(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(_CheckedRedirect())


def _signed_qq_url(url):
    """Use Tencent's public download signature API, as used by its own site."""
    payload = json.dumps({'url': _safe_url(url)}).encode()
    request = urllib.request.Request(SIGN_URL, data=payload, headers={
        'Content-Type': 'application/json',
        'x-oidb': json.dumps({'uint32_command': '0x9b8e', 'uint32_service_type': 1}),
    })
    with _opener().open(request, timeout=20) as response:
        document = json.loads(response.read(65536))
    signed = _safe_url(document['data']['url'])
    before, after = urllib.parse.urlsplit(url), urllib.parse.urlsplit(signed)
    if (before.hostname, before.path) != (after.hostname, after.path):
        _fail('source_invalid', 'QQ download signature changed the pinned resource.')
    return signed


def download_resource(resource, destination, *, opener=None):
    """Verify cached/downloaded bytes, stage atomically, never execute downloads."""
    destination = Path(destination)
    expected_size, expected_hash = resource.get('size'), resource.get('sha256', '')
    if not isinstance(expected_size, int) or not 0 < expected_size <= 1024 ** 3 or not re.fullmatch('[a-f0-9]{64}', expected_hash):
        _fail('source_invalid', 'Resource needs a pinned SHA-256 and positive size.')
    _safe_url(resource.get('url', ''))
    if destination.is_symlink():
        _fail('source_invalid', 'Download cache must not be a symbolic link.')
    if destination.is_file() and destination.stat().st_size == expected_size and _sha256(destination) == expected_hash:
        return destination
    _private_dir(destination.parent)
    temporary = destination.with_name('.download-' + secrets.token_hex(8))
    started = time.monotonic()
    url = resource['url']
    try:
        if urllib.parse.urlsplit(url).hostname == 'qqdl.gtimg.cn':
            url = _signed_qq_url(url)
        request = urllib.request.Request(url, headers={'User-Agent': 'KiaraBot-Beta/0.1'})
        digest, size = hashlib.sha256(), 0
        with (opener or _opener()).open(request, timeout=30) as response:
            _safe_url(response.geturl())
            with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as output:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    size += len(block)
                    if size > expected_size or time.monotonic() - started > MAX_DOWNLOAD_SECONDS:
                        _fail('download_integrity', 'Download exceeded size or time limit.')
                    output.write(block)
                    digest.update(block)
                output.flush()
                os.fsync(output.fileno())
        if size != expected_size or digest.hexdigest() != expected_hash:
            _fail('download_integrity', 'Downloaded size or SHA-256 did not match the pinned release.')
        os.replace(temporary, destination)
        return destination
    except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
        # Never include signed URL query or HTTP response body in diagnostics.
        _fail('download_failed', 'Could not download pinned resource (%s). Retry after checking the network.' % type(error).__name__)
    finally:
        temporary.unlink(missing_ok=True)


def extract_zip(archive, target):
    """Reject traversal, duplicate paths, links/devices and zip bombs before writes."""
    target = Path(target)
    if target.exists():
        _fail('archive_unsafe', 'Staging directory already exists.')
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        names, total = set(), 0
        if len(entries) > 10000:
            _fail('archive_unsafe', 'Too many archive entries.')
        for entry in entries:
            name = entry.filename.rstrip('/')
            path = PurePosixPath(name)
            mode = entry.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if (not name or path.is_absolute() or '..' in path.parts or '\\' in name or
                    '\x00' in name or name in names or kind not in (0, stat.S_IFDIR, stat.S_IFREG)):
                _fail('archive_unsafe', 'Archive contains an unsafe entry.')
            names.add(name)
            total += entry.file_size
            if total > MAX_UNPACKED_BYTES:
                _fail('archive_unsafe', 'Unpacked size exceeds the limit.')
        _private_dir(target)
        for entry in entries:
            path = target / entry.filename
            if entry.is_dir():
                path.mkdir(parents=True, mode=0o700, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with source.open(entry) as src, os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)


def _run(command, *, timeout=120):
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        _fail('install_failed', '%s could not finish (%s).' % (Path(command[0]).name, type(error).__name__))
    if result.returncode:
        _fail('install_failed', '%s failed (exit %s).' % (Path(command[0]).name, result.returncode))
    return result


def _app_metadata(app):
    try:
        return json.loads((app / 'Contents/Resources/app/package.json').read_text())
    except (OSError, ValueError):
        return {}


def verify_qq(app, expected):
    metadata = _app_metadata(app)
    if metadata.get('version') != expected['version'] or metadata.get('isMas') or metadata.get('isAppStore'):
        _fail('version_unsupported', 'QQ must be the pinned non-App-Store macOS build %s.' % expected['version'])
    _run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)])
    result = _run(['/usr/bin/codesign', '-d', '-vv', str(app)])
    if ('TeamIdentifier=' + expected['team_identifier']) not in result.stderr.decode('utf-8', 'replace'):
        _fail('signature_invalid', 'QQ signing identity is not the pinned Tencent publisher.')
    return metadata


class NativeQQ:
    def __init__(self, layout, manifest_path=None, host_resource=None):
        self.layout = layout
        self.root = layout.data_dir / 'native-qq'
        self.manifest_path = Path(manifest_path or RESOURCE_MANIFEST)
        self.bundle = self.root / 'QQ.app'
        self.napcat = self.root / 'napcat'
        self.work = self.root / 'work'
        self.qq_data = self.root / 'qq-data'
        self.state_file = self.root / 'components.json'
        self.process_file = self.root / 'process.json'
        self.webui_password_file = self.root / 'webui-password'
        self.onebot_token_file = self.root / 'onebot-token'
        self.ports_file = self.root / 'ports.json'
        self.log_file = self.root / 'process.log'
        self.host_resource = Path(host_resource or HOST_RESOURCE)
        self.host_app = self.root / 'host/QQ.app'
        self.host_executable = self.host_app / 'Contents/MacOS/QQ'
        self.bootstrap = self.root / 'host/bootstrap.mjs'
        self.version_file = self.root / 'host/qq-version.json'

    def manifest(self):
        document = json.loads(self.manifest_path.read_text())
        if document.get('schema_version') != 1:
            _fail('source_invalid', 'Unsupported QQ resource manifest.')
        return document

    def _prepare(self):
        self.layout.ensure()
        for directory in (self.root, self.work, self.work / 'config', self.work / 'cache',
                          self.qq_data, self.root / 'cache'):
            _private_dir(directory)
        for path in (self.webui_password_file, self.onebot_token_file):
            if not path.exists():
                layout_module.write_private_file(path, secrets.token_urlsafe(32) + '\n')
            layout_module.read_private_file(path)

    @contextlib.contextmanager
    def _lock(self):
        self._prepare()
        descriptor = os.open(self.root / 'instance.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                _fail('instance_locked', 'Another QQ component operation is running.')
            yield
        finally:
            os.close(descriptor)

    def _ports(self, create=False):
        ports = _read_json(self.ports_file)
        if ports is None and create:
            ports = {}
            for name, preferred in (('webui', 6099), ('onebot', 3001)):
                with socket.socket() as sock:
                    try:
                        sock.bind(('127.0.0.1', preferred))
                    except OSError:
                        sock.bind(('127.0.0.1', 0))
                    ports[name] = sock.getsockname()[1]
            _write_json(self.ports_file, ports)
        if ports is not None and (set(ports) != {'webui', 'onebot'} or
            any(type(p) is not int or not 1024 <= p <= 65535 for p in ports.values()) or len(set(ports.values())) != 2):
            _fail('state_invalid', 'QQ component port record is invalid.')
        return ports

    def detect(self):
        expected = self.manifest()['qq']
        installed = []
        for app in (Path('/Applications/QQ.app'), Path.home() / 'Applications/QQ.app'):
            if not app.exists():
                continue
            metadata = _app_metadata(app)
            installed.append({'path': str(app), 'version': metadata.get('version', 'unknown'),
                'compatible': metadata.get('version') == expected['version'] and
                    not metadata.get('isMas') and not metadata.get('isAppStore'),
                'app_store': bool(metadata.get('isMas') or metadata.get('isAppStore'))})
        result = self.status(probe=False)
        result['system_qq'] = installed
        return result

    def install(self):
        if platform.system() != 'Darwin' or platform.machine() not in ('arm64', 'aarch64'):
            _fail('platform_unsupported', 'This QQ component package requires macOS Apple Silicon.')
        with self._lock():
            if self.state_file.exists():
                self._verify_installed()
                return self.status()
            if self._owned_process():
                _fail('state_invalid', 'QQ is running while component installation is incomplete.')
            manifest = self.manifest()
            if not self.host_resource.is_file() or self.host_resource.is_symlink():
                _fail('components_missing', 'The release is missing its native QQ host executable.')
            archive = download_resource(manifest['napcat'], self.root / 'cache/NapCat.Shell.zip')
            license_file = download_resource(manifest['napcat']['license'], self.root / 'cache/LICENSE.NapCat')
            staged = self.root / ('staging-' + secrets.token_hex(8))
            extract_zip(archive, staged)
            try:
                if not (staged / 'napcat.mjs').is_file() or not (staged / 'native/napi2native/napi2native.darwin.arm64.node').is_file():
                    _fail('archive_unsafe', 'NapCat package lacks the macOS entry or native module.')
                if self.napcat.exists():
                    # An interrupted install can reuse only the exact pinned payload.
                    self._compare_payload(staged)
                else:
                    staged.rename(self.napcat)
                layout_module.write_private_bytes(self.napcat / 'LICENSE.NapCat', license_file.read_bytes())
                self._install_qq(manifest['qq'])
                self._write_config()
                self._install_host()
                hashes = {}
                for path in sorted(self.napcat.rglob('*')):
                    if path.is_file():
                        hashes[str(path.relative_to(self.root))] = _sha256(path)
                for path in (self.host_executable, self.bootstrap, self.version_file,
                             self.host_app / 'Contents/Info.plist'):
                    hashes[str(path.relative_to(self.root))] = _sha256(path)
                _write_json(self.state_file, {'schema_version': 1, 'source': manifest,
                                             'files': hashes, 'installed_at': int(time.time())})
            finally:
                if staged.exists():
                    shutil.rmtree(staged)
            return self.status()

    def _compare_payload(self, staged):
        if self.napcat.is_symlink():
            _fail('components_changed', 'NapCat payload must not be a symbolic link.')
        expected = {str(p.relative_to(staged)): _sha256(p) for p in staged.rglob('*') if p.is_file()}
        actual = {}
        for path in self.napcat.rglob('*'):
            if path.is_symlink():
                _fail('components_changed', 'Incomplete NapCat payload contains a symbolic link.')
            if path.is_file() and path != self.napcat / 'LICENSE.NapCat':
                actual[str(path.relative_to(self.napcat))] = _sha256(path)
        if actual != expected:
            _fail('components_changed', 'Incomplete NapCat payload differs from the pinned archive; retained for diagnosis.')

    def _install_host(self):
        for directory in (self.root / 'host', self.host_app, self.host_app / 'Contents',
                          self.host_app / 'Contents/MacOS'):
            _private_dir(directory)
        layout_module.write_private_bytes(self.host_executable, self.host_resource.read_bytes(), mode=0o700)
        plist = {'CFBundleExecutable': 'QQ', 'CFBundleIdentifier': 'dev.kiarabot.qqhost',
                 'CFBundleName': 'QQ', 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
                 'LSUIElement': True}
        layout_module.write_private_bytes(self.host_app / 'Contents/Info.plist', plistlib.dumps(plist))
        for name in ('Frameworks', 'Resources'):
            link = self.host_app / 'Contents' / name
            target = self.bundle / 'Contents' / name
            if link.is_symlink() and link.readlink() == target:
                continue
            if link.exists() or link.is_symlink():
                _fail('components_changed', 'Native host resource link is not owned by this installation.')
            link.symlink_to(target, target_is_directory=True)
        layout_module.write_private_file(self.bootstrap,
            "import {pathToFileURL} from 'node:url';\n"
            "process.execPath = process.env.KIARABOT_QQ_EXECUTABLE;\n"
            "await import(pathToFileURL(process.env.NAPCAT_MAIN_PATH).href);\n")
        version = self.manifest()['qq']['version']
        _write_json(self.version_file, {'baseVersion': version, 'curVersion': version,
            'prevVersion': '', 'onErrorVersions': [], 'buildId': version.rsplit('-', 1)[-1]})

    def _install_qq(self, expected):
        if self.bundle.is_symlink():
            _fail('components_changed', 'The private QQ bundle must not be a symbolic link.')
        if self.bundle.exists():
            verify_qq(self.bundle, expected)
            return
        for entry in self.detect()['system_qq']:
            if entry['compatible']:
                source = Path(entry['path'])
                verify_qq(source, expected)
                self._copy_qq(source, expected)
                return
        dmg = download_resource(expected, self.root / 'cache/QQ.dmg')
        mount = self.root / ('mount-' + secrets.token_hex(8))
        mount.mkdir(mode=0o700)
        mounted = False
        try:
            _run(['/usr/bin/hdiutil', 'attach', '-readonly', '-nobrowse', '-mountpoint', str(mount), str(dmg)])
            mounted = True
            source = mount / 'QQ.app'
            verify_qq(source, expected)
            self._copy_qq(source, expected)
        finally:
            if mounted:
                _run(['/usr/bin/hdiutil', 'detach', str(mount)])
            if mount.exists():
                mount.rmdir()

    def _copy_qq(self, source, expected):
        staged = self.root / ('qq-staging-' + secrets.token_hex(8) + '.app')
        try:
            _run(['/usr/bin/ditto', str(source), str(staged)], timeout=180)
            verify_qq(staged, expected)
            staged.rename(self.bundle)
        finally:
            if staged.exists():
                shutil.rmtree(staged)

    def _write_config(self):
        ports = self._ports(create=True)
        password = layout_module.read_private_file(self.webui_password_file).strip()
        token = layout_module.read_private_file(self.onebot_token_file).strip()
        _write_json(self.work / 'config/webui.json', {'host': '127.0.0.1', 'port': ports['webui'],
                    'token': password, 'loginRate': 120, 'autoLoginAccount': '',
                    'accessControlMode': 'whitelist', 'ipWhitelist': ['127.0.0.1', '::1'],
                    'enableXForwardedFor': False})
        _write_json(self.work / 'config/onebot11.json', {'network': {
            'httpServers': [], 'httpSseServers': [], 'httpClients': [], 'websocketClients': [],
            'websocketServers': [{'enable': True, 'name': 'kiarabot', 'host': '127.0.0.1',
                'port': ports['onebot'], 'messagePostFormat': 'array', 'token': token,
                'reportSelfMessage': False, 'enableForcePushEvent': True, 'debug': False,
                'heartInterval': 30000}]}, 'musicSignUrl': '', 'enableLocalFile2Url': False,
                'parseMultMsg': False})
        _write_json(self.work / 'config/napcat.json', {'fileLog': False, 'consoleLog': True,
                    'fileLogLevel': 'error', 'consoleLogLevel': 'info', 'autoTimeSync': False})

    def _verify_installed(self):
        record = _read_json(self.state_file, required=True)
        if not isinstance(record, dict) or record.get('schema_version') != 1 or not isinstance(record.get('files'), dict):
            _fail('state_invalid', 'Component installation record is malformed.')
        if record.get('source') != self.manifest():
            _fail('components_changed', 'Installed components differ from this release manifest.')
        if (self.work / 'config/napcat-update.json').exists():
            _fail('components_changed', 'An external NapCat update was staged; this release requires pinned components.')
        for name, expected in record['files'].items():
            path = self.root / name
            if (Path(name).is_absolute() or '..' in Path(name).parts or path.resolve() != path or
                    not path.is_file() or _sha256(path) != expected):
                _fail('components_changed', 'An installed component changed or is missing: ' + name)
        self._verify_host()
        verify_qq(self.bundle, self.manifest()['qq'])

    def _verify_host(self):
        if self.bundle.is_symlink():
            _fail('components_changed', 'The private QQ bundle must not be a symbolic link.')
        if not self.host_resource.is_file() or _sha256(self.host_executable) != _sha256(self.host_resource):
            _fail('components_changed', 'Native QQ host differs from this KiaraBot release.')
        for name in ('Frameworks', 'Resources'):
            link = self.host_app / 'Contents' / name
            if not link.is_symlink() or link.readlink() != self.bundle / 'Contents' / name:
                _fail('components_changed', 'Native QQ host resource link was changed.')

    def _owned_process(self):
        record = _read_json(self.process_file)
        if not record:
            return None
        pid = record.get('pid')
        if not services.process_alive(pid):
            return None
        executable = services.process_executable(pid)
        started = services.process_start_unix(pid)
        if executable != str(self.host_executable) or started != record.get('pid_start_unix') or os.getpgid(pid) != pid:
            _fail('process_not_owned', 'Recorded QQ process identity changed; no signal was sent.')
        return record

    def start(self, timeout=45):
        with self._lock():
            self._verify_installed()
            if self._owned_process():
                return self.status()
            ports = self._ports()
            for port in ports.values():
                with socket.socket() as sock:
                    try:
                        sock.bind(('127.0.0.1', port))
                    except OSError:
                        _fail('port_busy', 'A configured QQ component port is in use: %s.' % port)
            self._write_config()
            # A previous run's challenge must never be shown as the current QR.
            (self.work / 'cache/qrcode.png').unlink(missing_ok=True)
            environment = {k: v for k, v in os.environ.items() if not k.startswith(('NAPCAT_', 'NODE_', 'ELECTRON_', 'DYLD_'))}
            environment.update({'NAPCAT_MAIN_PATH': str(self.napcat / 'napcat.mjs'),
                'NAPCAT_WORKDIR': str(self.work), 'NAPCAT_QQ_DATA_DIR': str(self.qq_data),
                'NAPCAT_DISABLE_MULTI_PROCESS': '1', 'NAPCAT_DISABLE_PIPE': '1',
                'NAPCAT_DISABLE_TIME_SYNC': '1',
                'NAPCAT_QQ_PACKAGE_INFO_PATH': str(self.bundle / 'Contents/Resources/app/package.json'),
                'NAPCAT_QQ_VERSION_CONFIG_PATH': str(self.version_file),
                'NAPCAT_WRAPPER_PATH': str(self.bundle / 'Contents/Resources/app/wrapper.node'),
                'KIARABOT_QQ_EXECUTABLE': str(self.bundle / 'Contents/MacOS/QQ')})
            fd = os.open(self.log_file, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            try:
                child = subprocess.Popen([str(self.host_executable),
                    str(self.bundle / 'Contents/Frameworks/QQNT.framework/Versions/A/QQNT'), str(self.bootstrap)],
                    stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, env=environment,
                    cwd=self.root, start_new_session=True, umask=0o077)
            finally:
                os.close(fd)
            try:
                _write_json(self.process_file, {'pid': child.pid, 'pid_start_unix': services.process_start_unix(child.pid)})
            except Exception:
                child.terminate()
                child.wait(timeout=5)
                raise
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    _fail('start_failed', 'QQ/NapCat exited (%s). Inspect the private component log: %s' % (child.returncode, self.log_file))
                result = self.status()
                if result['state'] in ('awaiting_login', 'online'):
                    return result
                time.sleep(0.5)
            self._stop_owned()
            _fail('start_timeout', 'NapCat WebUI was not ready within %ss. Inspect %s' % (timeout, self.log_file))

    def _stop_owned(self):
        record = self._owned_process()
        if not record:
            return
        pid = record['pid']
        os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if not services.process_alive(pid):
                self.process_file.unlink(missing_ok=True)
                return
            time.sleep(0.1)
        if self._owned_process():
            os.killpg(pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and services.process_alive(pid):
            time.sleep(0.1)
        if services.process_alive(pid):
            _fail('process_stuck', 'QQ did not stop; process ownership record retained.')
        self.process_file.unlink(missing_ok=True)

    def stop(self):
        with self._lock():
            self._stop_owned()
        return self.status()

    def logout(self):
        """End this private connection and return to a new QR login flow.

        The pinned shell has no account logout HTTP route. Stop our owned process
        and restart with the generated empty autoLoginAccount, retaining local data.
        This does not revoke other QQ device sessions or delete saved accounts.
        """
        self.stop()
        result = self.start()
        if result.get('login', {}).get('online'):
            self.stop()
            _fail('logout_incomplete', 'QQ resumed a session; it was stopped. Start login again to select an account.')
        return result

    def _webui_request(self, path, body=None, credential=None):
        ports = self._ports()
        conn = http.client.HTTPConnection('127.0.0.1', ports['webui'], timeout=2)
        headers = {'Content-Type': 'application/json'}
        if credential:
            headers['Authorization'] = 'Bearer ' + credential
        try:
            conn.request('POST', '/api' + path, body=json.dumps(body or {}), headers=headers)
            reply = conn.getresponse()
            content = reply.read(65536)
            document = json.loads(content)
            if reply.status != 200 or document.get('code') != 0:
                _fail('webui_unavailable', 'Local NapCat WebUI request failed.')
            return document.get('data', {})
        finally:
            conn.close()

    def _login_info(self):
        password = layout_module.read_private_file(self.webui_password_file).strip()
        hashed = hashlib.sha256((password + '.napcat').encode()).hexdigest()
        credential = self._webui_request('/auth/login', {'hash': hashed})['Credential']
        status = self._webui_request('/QQLogin/CheckLoginStatus', credential=credential)
        result = {'online': status.get('isLogin') is True and status.get('isOffline') is not True,
                  'phase': status.get('loginPhase', 'unknown')}
        if result['online']:
            info = self._webui_request('/QQLogin/GetQQLoginInfo', credential=credential)
            if re.fullmatch('[0-9]{5,20}', str(info.get('uin', ''))):
                result['self_id'] = str(info['uin'])
            if isinstance(info.get('nick'), str):
                result['nickname'] = info['nick'][:128]
        return result

    def status(self, probe=True):
        manifest = self.manifest()
        installed = self.state_file.is_file()
        result = {'outcome': 'ok', 'state': 'stopped' if installed else 'not_installed',
            'installed': installed, 'login': {'online': False},
            'source': {'kind': manifest['napcat']['source_kind'], 'version': manifest['napcat']['version']},
            'webui_password_file': str(self.webui_password_file), 'onebot_token_file': str(self.onebot_token_file),
            'log_file': str(self.log_file), 'data_dir': str(self.root)}
        ports = self._ports()
        if ports:
            result.update({'webui_url': 'http://127.0.0.1:%s/webui/' % ports['webui'],
                           'onebot_ws_url': 'ws://127.0.0.1:%s' % ports['onebot']})
        record = self._owned_process()
        if record:
            result.update({'state': 'starting', 'pid': record['pid']})
            if probe:
                try:
                    result['login'] = self._login_info()
                    result['state'] = 'online' if result['login']['online'] else 'awaiting_login'
                except (OSError, http.client.HTTPException, ValueError, KeyError, NativeQQError):
                    result['code'] = 'qq_webui_unavailable'
        return result

    def login_view(self):
        """Explicit local IPC only: secrets/QR must never enter generic diagnostics."""
        result = self.status()
        if result['state'] not in ('awaiting_login', 'online'):
            return result
        result['webui_password'] = layout_module.read_private_file(self.webui_password_file).strip()
        image = self.work / 'cache/qrcode.png'
        if not result['login']['online'] and image.is_file() and not image.is_symlink() and image.stat().st_size <= 1024 * 1024:
            payload = image.read_bytes()
            if payload.startswith(b'\x89PNG\r\n\x1a\n'):
                result['qrcode_data_url'] = 'data:image/png;base64,' + base64.b64encode(payload).decode()
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('detect', 'install', 'start', 'stop', 'status'))
    parser.add_argument('--data-dir', required=True)
    options = parser.parse_args(argv)
    try:
        value = getattr(NativeQQ(layout_module.Layout(data_dir=options.data_dir)), options.command)()
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (NativeQQError, layout_module.LayoutError) as error:
        print(json.dumps({'outcome': 'failed', 'state': 'failed', 'code': error.code, 'detail': error.detail}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
