import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import zipfile
import copy
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import layout
import product


def test_model_status_reads_legacy_model_and_projects_only_public_fields(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'model_id': 'legacy-model', 'plugins': []})

    def read(method, path):
        parsed = urlsplit(path)
        query = parse_qs(parsed.query)
        assert method == 'GET' and parsed.path == '/api/v1/models/legacy-model/configuration'
        assert query['include_balance'] == ['true']
        assert json.loads(query['scope'][0]) == {
            'resources': [{'kind': 'RESOURCE_MODEL', 'id': 'legacy-model'}]}
        return {
            'config': {'alias': 'deepseek', 'endpoint': 'https://api.deepseek.com/chat/completions',
                       'provider_model': 'deepseek-test', 'version': '2', 'secret': 'must-not-leak'},
            'secret_configured': True,
            'account_balance': [{'currency': 'CNY', 'amount': '0.00', 'secret': 'must-not-leak'}],
        }

    monkeypatch.setattr(instance, 'client', lambda: SimpleNamespace(request_authenticated=read))
    assert instance.dispatch('model-status', {'include_balance': True}) == {
        'configuration': {'alias': 'deepseek', 'endpoint': 'https://api.deepseek.com/chat/completions',
                          'model': 'deepseek-test', 'version': '2', 'secret_configured': True},
        'account_balance': [{'currency': 'CNY', 'amount': '0.00'}],
    }


def test_model_status_distinguishes_absent_configuration_from_control_failure(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    empty = {'configuration': None, 'account_balance': []}
    assert instance.model_status({}) == empty
    instance.save({'model_id': 'assigned-but-not-saved', 'plugins': []})

    def failed(code):
        def read(method, path):
            assert 'include_balance' not in path
            raise product.messaging.ControlError(code, 'fixture')
        return SimpleNamespace(request_authenticated=read)

    monkeypatch.setattr(instance, 'client', lambda: failed('NOT_FOUND'))
    assert instance.model_status({}) == empty
    monkeypatch.setattr(instance, 'client', lambda: failed('UPSTREAM_UNAVAILABLE'))
    with pytest.raises(product.messaging.ControlError) as failure:
        instance.model_status({})
    assert failure.value.code == 'UPSTREAM_UNAVAILABLE'


def test_model_catalog_reuses_saved_key_only_for_matching_endpoint(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'model_id': 'saved-model', 'plugins': []})
    seen = []

    def read(model_id, *, include_models=False):
        assert model_id == 'saved-model'
        seen.append(include_models)
        return {'config': {'endpoint': 'https://api.deepseek.com/chat/completions'},
                'secret_configured': True,
                'provider_catalog': {'model_ids': ['available-id']} if include_models else None}

    monkeypatch.setattr(instance, 'read_model_configuration', read)
    with pytest.raises(product.ProductError) as mismatch:
        instance.model_catalog({'base_url': 'https://api.openai.com/v1'})
    assert mismatch.value.code == 'model_catalog_key_required'
    assert seen == [False]
    assert instance.dispatch('model-catalog', {'base_url': 'https://api.deepseek.com/'}) == {
        'model_ids': ['available-id']}
    assert seen == [False, False, True]


def test_model_switch_preserves_configuration_and_requires_current_version(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'model_id': 'saved-model', 'plugins': []})
    config = {'model_id': 'saved-model', 'alias': 'custom', 'provider_kind': 'openai_chat_completions',
              'endpoint': 'https://example.com/v1/chat/completions', 'provider_model': 'old',
              'timeout_ms': 23000, 'max_concurrency': 7, 'version': '9'}
    monkeypatch.setattr(instance, 'read_model_configuration',
                        lambda _: {'config': config, 'secret_configured': True})
    calls = []

    def update(method, path, *, body, idempotency_key):
        calls.append((method, path, body))
        assert idempotency_key

    monkeypatch.setattr(instance, 'client', lambda: SimpleNamespace(request_authenticated=update))
    with pytest.raises(product.ProductError) as conflict:
        instance.model_switch({'model': 'new', 'expected_version': '8'})
    assert conflict.value.code == 'CONFLICT'
    assert instance.model_switch({'model': 'old', 'expected_version': '9'}) == {'model': 'old'}
    assert calls == []
    assert instance.dispatch('model-switch', {'model': 'new', 'expected_version': '9'}) == {'model': 'new'}
    assert calls == [('PUT', '/api/v1/models/saved-model',
                      {'config': {**config, 'provider_model': 'new'}, 'expected_version': '9'})]


def test_model_catalog_with_draft_key_reads_the_same_origin_without_redirect(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    seen = []

    class Provider(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers['Authorization']))
            if self.path == '/redirect/models':
                self.send_response(302)
                self.send_header('Location', '/v1/models')
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"b"},{"id":"a"},{"id":"a"},{"id":42}]}')

        def log_message(self, *_):
            pass

    instance = installed_product(tmp_path, monkeypatch)
    with HTTPServer(('127.0.0.1', 0), Provider) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            assert instance.model_catalog({'base_url': base + '/v1/chat/completions',
                                           'api_key': 'in-memory-key'}) == {'model_ids': ['a', 'b']}
            with pytest.raises(product.ProductError) as redirected:
                instance.model_catalog({'base_url': base + '/redirect', 'api_key': 'in-memory-key'})
            assert redirected.value.code == 'model_catalog_unavailable'
            with pytest.raises(product.ProductError) as invalid:
                instance.model_catalog({'base_url': base + '/v1?elsewhere', 'api_key': 'in-memory-key'})
            assert invalid.value.code == 'input_invalid'
        finally:
            server.shutdown()
            worker.join()
    assert seen == [('/v1/models', 'Bearer in-memory-key'), ('/redirect/models', 'Bearer in-memory-key')]
    assert not instance.registry().get('model_id')


@pytest.mark.parametrize('already_confirmed', [False, True])
def test_stopped_instance_reasserts_stop_only_when_receipt_is_missing(tmp_path, monkeypatch,
                                                             already_confirmed):
    instance = installed_product(tmp_path, monkeypatch)
    installed = {'id': 'fixed', 'instance_id': 'instance'}
    calls = []
    state = {'desired': 'DESIRED_STOPPED', 'version': '8', 'fence': {'execution_generation': '4'}}
    def resource_state(_):
        return dict(state, process_outcome='EXECUTION_KNOWN_SUCCEEDED' if already_confirmed or calls
                    else 'EXECUTION_UNKNOWN')
    monkeypatch.setattr(instance, 'instance', lambda _: {'state': state})
    monkeypatch.setattr(instance, 'resource_state', resource_state)
    monkeypatch.setattr(instance, 'client', lambda: SimpleNamespace(
        set_plugin_state=lambda *args, **kwargs: calls.append((args, kwargs))))
    assert instance.transition(installed, False)['state']['process_outcome'] == 'EXECUTION_KNOWN_SUCCEEDED'
    assert calls == ([] if already_confirmed else [
        (('fixed', 'instance', 'DESIRED_STOPPED'), {'expected_version': '8'})])


@pytest.mark.parametrize('ai', [False, True])
def test_reply_mode_stops_previous_before_enabling_default(tmp_path, monkeypatch, ai):
    instance = installed_product(tmp_path, monkeypatch)
    selected, opposite = ('ai-reply', 'local-reply') if ai else ('local-reply', 'ai-reply')
    document = {'plugins': [{'id': opposite, 'plugin_type_id': opposite, 'desired': 'DESIRED_RUNNING'}],
                'qq': {'account_id': '12345'}}
    if ai: document.update(model_id='model-id', model_alias='default')
    instance.save(document)
    calls = []
    def set_plugin(payload, enabled):
        calls.append(('state', payload['id'], enabled))
        saved, item = instance.plugin_item(payload['id'])
        item['desired'] = 'DESIRED_RUNNING' if enabled else 'DESIRED_STOPPED'
        instance.save(saved)
    def import_plugin(payload):
        calls.append(('import', payload['builtin']))
        assert instance.plugin_item(opposite)[1]['desired'] == 'DESIRED_STOPPED'
        saved = instance.registry()
        item = {'id': selected, 'instance_id': selected, 'plugin_type_id': selected,
                'desired': 'DESIRED_RUNNING', 'last_applied_values': {'prefix': '保留：'} if not ai else {}}
        saved['plugins'].append(item); instance.save(saved)
        return item
    configured = []
    monkeypatch.setattr(instance, 'set_plugin', set_plugin)
    monkeypatch.setattr(instance, 'import_plugin', import_plugin)
    monkeypatch.setattr(instance, 'plugin_config', configured.append)
    monkeypatch.setattr(instance, 'ensure_plugin_identity', lambda _: 'principal')
    monkeypatch.setattr(instance, 'grant_principal', lambda *_: None)
    monkeypatch.setattr(instance, 'instance', lambda _: {'state': {'registered': True}})
    monkeypatch.setattr(instance, 'reply_plugin_ready', lambda _: True)
    monkeypatch.setattr(instance, 'reply_mode_status', lambda: {'ready': True})
    monkeypatch.setattr(product.delegations, 'start', lambda _: None)
    assert instance.ensure_reply_mode()['ready']
    assert calls[:2] == [('state', opposite, False), ('import', selected)]
    assert configured[0]['values']['self_user_ids'] == '12345'
    if ai: assert configured[0]['values'] == {'self_user_id': '', 'self_user_ids': '12345', 'model': 'model-id', 'auto_reply': True,
                                                     'desktop_context': str(product.reply_context.socket_path(instance.layout))}
    else: assert configured[0]['values']['prefix'] == '保留：'
    assert instance.registry()['reply_mode']['mode'] == ('ai' if ai else 'local')


def test_failed_ai_switch_restores_local_handler(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    previous = {'id': 'local', 'plugin_type_id': 'local-reply', 'desired': 'DESIRED_RUNNING'}
    instance.save({'model_id': 'model-id', 'model_alias': 'default', 'plugins': [previous],
                   'reply_mode': {'mode': 'local', 'installation_id': 'local'}})
    calls = []
    monkeypatch.setattr(instance, 'set_plugin', lambda payload, enabled: calls.append((payload['id'], enabled)))
    replacement = {'id': 'ai', 'plugin_type_id': 'ai-reply', 'desired': 'DESIRED_RUNNING'}
    def import_plugin(_):
        saved = instance.registry(); saved['plugins'].append(replacement); instance.save(saved)
        return replacement
    monkeypatch.setattr(instance, 'import_plugin', import_plugin)
    monkeypatch.setattr(instance, 'plugin_item', lambda _: ({}, copy.deepcopy(replacement)))
    monkeypatch.setattr(instance, 'ensure_plugin_identity', lambda _: 'principal')
    monkeypatch.setattr(instance, 'grant_principal', lambda *_: None)
    def reject(_): raise product.ProductError('plugin_config_rejected', 'fixture')
    monkeypatch.setattr(instance, 'plugin_config', reject)
    with pytest.raises(product.ProductError, match='fixture'):
        instance.ensure_reply_mode()
    assert calls[-3:] == [('local', False), ('ai', False), ('local', True)]
    assert instance.registry()['reply_mode']['mode'] == 'local'


def test_partial_import_must_stop_new_handler_before_restoring_previous(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'model_id': 'model-id', 'model_alias': 'default', 'plugins': [
        {'id': 'local', 'plugin_type_id': 'local-reply', 'desired': 'DESIRED_RUNNING'}]})
    calls = []
    def set_plugin(payload, enabled):
        calls.append((payload['id'], enabled))
        saved, item = instance.plugin_item(payload['id'])
        item['desired'] = 'DESIRED_RUNNING' if enabled else 'DESIRED_STOPPED'; instance.save(saved)
    def partial_import(_):
        saved = instance.registry(); saved['plugins'].append(
            {'id': 'partial-ai', 'plugin_type_id': 'ai-reply', 'desired': 'DESIRED_RUNNING'})
        instance.save(saved)
        raise product.ProductError('plugin_config_pending', 'partial import')
    monkeypatch.setattr(instance, 'set_plugin', set_plugin)
    monkeypatch.setattr(instance, 'import_plugin', partial_import)
    with pytest.raises(product.ProductError, match='partial import'):
        instance.ensure_reply_mode()
    assert calls[-2:] == [('partial-ai', False), ('local', True)]
    assert instance.plugin_item('partial-ai')[1]['desired'] == 'DESIRED_STOPPED'


def test_uncertain_new_handler_stop_never_enables_previous(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'model_id': 'model-id', 'model_alias': 'default', 'plugins': [
        {'id': 'local', 'plugin_type_id': 'local-reply', 'desired': 'DESIRED_RUNNING'}]})
    calls = []
    def set_plugin(payload, enabled):
        calls.append((payload['id'], enabled))
        if payload['id'] == 'partial-ai': raise RuntimeError('unknown stop')
    def partial_import(_):
        saved = instance.registry(); saved['plugins'].append(
            {'id': 'partial-ai', 'plugin_type_id': 'ai-reply', 'desired': 'DESIRED_RUNNING'})
        instance.save(saved)
        raise product.ProductError('plugin_config_pending', 'partial import')
    monkeypatch.setattr(instance, 'set_plugin', set_plugin)
    monkeypatch.setattr(instance, 'import_plugin', partial_import)
    with pytest.raises(product.ProductError) as error:
        instance.ensure_reply_mode()
    assert error.value.code == 'reply_mode_recovery_pending'
    assert not any(enabled for _, enabled in calls)


def test_account_provisioning_migrates_only_matching_legacy_account(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    instance.layout.ensure()
    legacy = product.provision.TrialState(instance.layout.data_dir)
    legacy.set('platform_account_id', '12345')
    legacy.set('account_id', 'first-account')
    legacy.set('adapter_instance_id', 'first-adapter')
    monkeypatch.setattr(product.provision, 'Provisioner', lambda data, state_name:
        SimpleNamespace(state=product.provision.TrialState(data, state_name=state_name)))
    first = instance.account_provisioner('12345').state
    second = instance.account_provisioner('67890').state
    assert first.get('account_id') == 'first-account'
    assert second.get('account_id') is None and second.get('adapter_instance_id') is None
    assert first.path != second.path != legacy.path
    second.set('account_id', 'second-account')
    assert instance.account_provisioner('12345').state.get('account_id') == 'first-account'


def test_saved_binding_is_not_reported_connected_without_ready_owned_adapter(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    instance.layout.ensure()
    instance.save({'plugins': [], 'qq': {'account_id': '12345', 'adapter_instance_id': 'owned-adapter'}})
    monkeypatch.setattr(instance, 'adapter_process', lambda _: SimpleNamespace(
        running=lambda: True, status=lambda: {'readiness': {'ready': False}}))
    assert not instance.qq_connection()['connected']
    monkeypatch.setattr(instance, 'adapter_process', lambda _: SimpleNamespace(
        running=lambda: False, status=lambda: pytest.fail('must not probe a reused PID')))
    assert instance.qq_connection()['code'] == 'adapter_stopped'


def test_logout_persists_disabled_intent_before_adapter_failure(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save({'plugins': [], 'qq': {'account_id': '12345', 'enabled': True, 'managed_native': True,
                  'adapter_instance_id': 'native-adapter'}, 'qq_accounts': {
                      '12345': {'account_id': '12345', 'enabled': True, 'managed_native': True,
                                'adapter_instance_id': 'native-adapter'},
                      '67890': {'account_id': '67890', 'enabled': True}}, 'native_qq_account': '12345'})
    def fail():
        raise RuntimeError('adapter ownership changed')
    monkeypatch.setattr(instance, 'adapter_process', lambda _: SimpleNamespace(stop=fail))
    with pytest.raises(RuntimeError):
        instance.logout_qq({})
    assert instance.registry()['qq']['enabled'] is False
    assert instance.registry()['qq_accounts']['67890']['enabled'] is True


def test_message_history_routes_explicit_qq_to_its_core_resource(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    first = {'account_id': '12345', 'resource_id': 'account-a'}
    second = {'account_id': '67890', 'resource_id': 'account-b'}
    instance.save({'plugins': [], 'qq': first, 'qq_accounts': {'12345': first, '67890': second}})
    requests = []
    def request(method, path):
        requests.append((method, path))
        return {'items': [], 'next_cursor': '', 'retention_days': 7}
    monkeypatch.setattr(instance, 'client', lambda: SimpleNamespace(request_authenticated=request))
    result = instance.message_list({'account_id': '67890', 'conversation_id': 'a&b', 'cursor': 'x/y+'})
    assert result['account_id'] == '67890' and result['connected'] is False
    assert requests == [('GET', '/api/v1/accounts/account-b/messages?direction=all&limit=50&conversation_id=a%26b&cursor=x%2Fy%2B')]
    assert instance.message_list({})['account_id'] == '12345'
    assert '/account-a/' in requests[-1][1]
    with pytest.raises(product.ProductError) as error:
        instance.message_list({'account_id': '99887'})
    assert error.value.code == 'qq_account_not_found' and len(requests) == 2
    with pytest.raises(product.ProductError):
        instance.message_list({'limit': True})


def test_legacy_qq_and_new_account_keep_separate_credentials(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    old = {'account_id': '12345', 'ws_url': 'ws://127.0.0.1:3001',
           'adapter_instance_id': 'legacy-instance', 'resource_id': 'legacy-account', 'enabled': True}
    instance.save({'plugins': [], 'qq': old})
    layout.write_private_file(instance.layout.secret('onebot-token'), 'legacy-token')
    payload = {'account_id': '67890', 'ws_url': 'ws://127.0.0.1:3002',
               'token': 'independent-token'}
    result = instance.save_qq_adapter(payload)
    rows = instance.registry()['qq_accounts']
    assert rows['12345'] == old and not rows['67890']['enabled']
    assert layout.read_private_file(instance.qq_token_file(rows['12345'])) == 'legacy-token'
    assert layout.read_private_file(instance.qq_token_file(rows['67890'])) == 'independent-token'
    assert 'token' not in result['qq'] and 'has_account_token' not in result['qq']
    instance.save_qq_adapter(dict(payload, ws_url='ws://127.0.0.1:3003', token=''))
    assert layout.read_private_file(instance.qq_token_file(rows['67890'])) == 'independent-token'


def test_native_login_rejects_stale_account_and_does_not_replace_external_config(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    instance.save_qq_adapter({'account_id': '12345', 'ws_url': 'ws://127.0.0.1:3001', 'token': 'external'})
    monkeypatch.setattr(instance, 'qq', lambda *_: {
        'login': {'online': True, 'self_id': '12345'}, 'onebot_ws_url': 'ws://127.0.0.1:3002'})
    for number, code in [('67890', 'qq_login_mismatch'), ('12345', 'qq_adapter_already_configured')]:
        with pytest.raises(product.ProductError) as error:
            instance.connect_qq({'account_id': number, 'native': True, 'automatic': True})
        assert error.value.code == code
    assert instance.registry()['qq_accounts']['12345']['ws_url'].endswith(':3001')


def test_plugin_archive_rejects_traversal_and_symlink(tmp_path):
    for name, mode in (('../escape', 0), ('link', stat.S_IFLNK | 0o777)):
        source = tmp_path / 'plugin.zip'
        with zipfile.ZipFile(source, 'w') as archive:
            entry = zipfile.ZipInfo(name)
            entry.external_attr = mode << 16
            archive.writestr(entry, 'data')
        destination = tmp_path / 'destination'
        destination.mkdir(exist_ok=True)
        with pytest.raises(product.ProductError):
            product.copy_package(source, destination)
    assert not (tmp_path / 'escape').exists()


def installed_product(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    instance.layout.ensure()
    layout.write_private_json(instance.layout.installation_file, {'install_id': 'test-install'})
    saved = product.state.InstallState.fresh('test-install', '0.1.0')
    for identifier in product.state.STEP_IDS:
        saved.begin_step(identifier); saved.finish_step(identifier, True)
    saved.save(instance.layout.state_file)
    for name in ('config/endpoints.json', 'postgres/cluster/PG_VERSION', 'secrets/admin-password',
                 'secrets/pg-admin-password', 'secrets/tls/ca.pem', 'secrets/tls/ca.key',
                 'secrets/tls/control.pem', 'secrets/tls/control.key'):
        target = instance.layout.data_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        layout.write_private_file(target, 'fixture')
    monkeypatch.setattr(instance, 'require_installed', lambda: None)
    monkeypatch.setattr(instance, 'stop', lambda _: {'stopped': True})
    return instance


def test_backup_restores_data_and_keeps_qq_components(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    root = instance.layout.data_dir
    layout.write_private_file(root / 'secrets' / 'example', 'old')
    qq = root / 'native-qq'
    (qq / 'QQ.app').mkdir(parents=True)
    (qq / 'QQ.app' / 'link').symlink_to('/does/not/exist')
    (qq / 'qq-data').mkdir()
    layout.write_private_file(qq / 'qq-data' / 'session', 'private')
    backup = instance.backup({})
    assert stat.S_IMODE(os.stat(backup['path']).st_mode) == 0o600
    with tarfile.open(backup['path']) as archive:
        assert all('QQ.app' not in item.name for item in archive.getmembers())
    layout.write_private_file(root / 'secrets' / 'example', 'new')
    result = instance.restore({'path': backup['path']})
    assert result['restored']
    assert stat.S_IMODE((root / 'secrets').stat().st_mode) == 0o700
    assert (root / 'secrets' / 'example').read_text() == 'old'
    assert (qq / 'QQ.app' / 'link').is_symlink()
    assert (qq / 'qq-data' / 'session').read_text() == 'private'


def test_restore_rejects_duplicate_before_stop(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    source = tmp_path / 'bad.tar.gz'
    with tarfile.open(source, 'w:gz') as archive:
        for _ in range(2):
            member = tarfile.TarInfo('backup.json'); member.size = 2
            archive.addfile(member, io.BytesIO(b'{}'))
    monkeypatch.setattr(instance, 'stop', lambda _: pytest.fail('unvalidated archive stopped stack'))
    with pytest.raises(product.ProductError, match='duplicate'):
        instance.restore({'path': str(source)})


def test_restore_rolls_back_replaced_tree_on_failure(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    root = instance.layout.data_dir
    layout.write_private_file(root / 'secrets' / 'example', 'backed-up')
    backup = instance.backup({})
    layout.write_private_file(root / 'secrets' / 'example', 'live')
    original = Path.rename
    fired = False
    def failing_rename(self, target):
        nonlocal fired
        if not fired and '.restore-' in str(self) and self.name == 'secrets' and '/data/' in str(self):
            fired = True
            raise OSError('injected restore I/O failure')
        return original(self, target)
    monkeypatch.setattr(Path, 'rename', failing_rename)
    with pytest.raises(OSError):
        instance.restore({'path': backup['path']})
    assert fired
    assert (root / 'secrets' / 'example').read_text() == 'live'
    assert layout.read_private_json(instance.layout.installation_file)['install_id'] == 'test-install'


def test_scheduler_cleanup_scope_is_exact_and_restored_on_failure(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    path = instance.layout.config_file('scheduler')
    original = {'service': 'scheduler', 'schema_version': 1}
    layout.write_private_json(path, original)
    monkeypatch.setattr(product.config, 'certificate_sha256', lambda *args: 'a' * 64)
    calls = []
    class Stack:
        def __init__(self, _): pass
        def _stop_service(self, name): calls.append(('stop', name))
        def _start_one(self, name): calls.append(('start', name))
    monkeypatch.setattr(product.supervisor, 'Supervisor', Stack)
    with pytest.raises(RuntimeError):
        with instance.scheduler_cleanup_scope({'id': 'installation', 'instance_id': 'instance'}):
            current = layout.read_private_json(path)
            assert current['runtime_peers'] == [{'certificate_sha256': 'a' * 64,
                'instance_id': 'instance', 'installation_id': 'installation',
                'permissions': ['task.read', 'task.schedule']}]
            raise RuntimeError('injected lifecycle failure')
    assert layout.read_private_json(path) == original
    assert calls == [('stop', 'scheduler'), ('start', 'scheduler'),
                     ('stop', 'scheduler'), ('start', 'scheduler')]


def test_running_refresher_refreshes_proof_before_return(tmp_path, monkeypatch):
    instance = installed_product(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(product.delegations, 'owned', lambda *_: True)
    monkeypatch.setattr(product.delegations, 'refresh', lambda _: calls.append('refreshed'))
    monkeypatch.setattr(product.delegations, 'status', lambda _: {'running': True, 'ready': True})
    assert product.delegations.start(instance.layout)['ready']
    assert calls == ['refreshed']
    assert layout.read_private_json(instance.layout.run_dir / 'delegations-health.json')['last_success'] > 0


def test_initial_config_uses_only_meaningful_builtin_defaults(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    class MissingConfig:
        def request_authenticated(self, *args, **kwargs):
            raise product.messaging.ControlError('NOT_FOUND', 'missing')
    monkeypatch.setattr(instance, 'client', lambda: MissingConfig())
    monkeypatch.setattr(instance, 'registry', lambda: {'model_id': 'model-resource-id'})
    submitted = []
    monkeypatch.setattr(instance, 'plugin_config', submitted.append)
    for plugin_type in ('local-reply', 'reminder', 'ai-reply', 'third-party'):
        instance.ensure_plugin_configuration({'id': plugin_type, 'instance_id': 'instance',
            'plugin_type_id': plugin_type, 'desired': 'DESIRED_RUNNING'})
    assert submitted == [
        {'id': 'local-reply', 'values': {'prefix': '收到：'}},
        {'id': 'reminder', 'values': {'max_seconds': '86400'}},
        {'id': 'ai-reply', 'values': {'model': 'model-resource-id'}},
    ]


def test_empty_plugin_config_is_rejected_before_rpc(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    monkeypatch.setattr(instance, 'plugin_item', lambda identifier: ({}, {}))
    with pytest.raises(product.ProductError) as error:
        instance.plugin_config({'id': 'instance', 'values': {}})
    assert error.value.code == 'input_invalid'


def test_plugin_diagnostics_filters_content_and_refuses_links(tmp_path, monkeypatch):
    instance = product.Product(layout.Layout(data_dir=tmp_path / 'owned'))
    identifier = '00000000-0000-4000-8000-000000000001'
    monkeypatch.setattr(instance, 'registry', lambda: {'plugins': [{'instance_id': identifier}]})
    directory = instance.layout.data_dir / 'logs' / 'plugin-events'
    layout.ensure_private_directory(directory)
    path = directory / (identifier + '.jsonl')
    record = {'operation': 'plugin_event_hook', 'error_code': 'PERMISSION_DENIED',
              'trace_id': 'secret-token-value', 'event_id': 'private-message', 'message': 'secret'}
    layout.write_private_file(path, json.dumps(record) + '\n')
    assert instance.plugin_failure_summaries() == [{'instance_id': identifier,
        'operation': 'plugin_event_hook', 'error_code': 'PERMISSION_DENIED'}]
    path.unlink()
    other = tmp_path / 'secret'
    layout.write_private_file(other, json.dumps(record))
    path.symlink_to(other)
    assert instance.plugin_failure_summaries() == []


@pytest.mark.parametrize('state', ['BOOTSTRAP_DELIVERY_PENDING', 'BOOTSTRAP_DELIVERY_UNKNOWN',
                                   'BOOTSTRAP_DELIVERY_REVOKED', None])
def test_plugin_import_requires_confirmed_bootstrap_delivery(state):
    response = {'instance': {'instance_id': 'instance', 'installation_id': 'installation'},
                'delivery': {'delivery_id': 'delivery', 'secret': 'never-export'}}
    if state:
        response['delivery']['state'] = state
    with pytest.raises(product.ProductError) as failure:
        product.require_bootstrap_delivery(response)
    assert failure.value.code == 'plugin_bootstrap_pending'
    assert failure.value.data['instance_id'] == 'instance'
    assert failure.value.data['delivery_id'] == 'delivery'
    assert 'secret' not in failure.value.data
    response['delivery']['state'] = 'BOOTSTRAP_DELIVERY_DELIVERED'
    assert product.require_bootstrap_delivery(response) is None


def test_e2e_cleanup_covers_early_install_failure(tmp_path):
    import importlib.util
    import types
    path = Path(__file__).with_name('product_e2e.py')
    spec = importlib.util.spec_from_file_location('product_e2e_cleanup', path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    stopped = []
    class FailedInstall:
        def status(self):
            return {'installed': False}
        def install(self, payload):
            raise RuntimeError('install failed')
        def stop(self, payload):
            stopped.append(True)
    driver.product = types.SimpleNamespace(Product=lambda selected: FailedInstall())
    driver.layout = layout
    with pytest.raises(RuntimeError, match='install failed'):
        driver.run(tmp_path)
    assert stopped == [True]


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS inherits parent directory group')
def test_restore_normalizes_fresh_credentials_from_foreign_group_parent(monkeypatch):
    import tempfile
    with tempfile.TemporaryDirectory(prefix='kiarabot-restore-gid-', dir='/private/tmp') as temporary:
        root = Path(temporary)
        if root.stat().st_gid == os.getegid():
            pytest.skip('temporary directory does not supply a foreign group')
        instance = installed_product(root, monkeypatch)
        credentials = instance.layout.data_dir / 'secrets' / 'credentials'
        layout.ensure_private_directory(credentials)
        for name in ('.delivery.instance.lock', '.delivery.instance.receipt', 'instance.bootstrap'):
            layout.write_private_file(credentials / name, 'fixture')
        assert (credentials / 'instance.bootstrap').stat().st_gid != os.getegid()
        backup = instance.backup({})
        assert instance.restore({'path': backup['path']})['restored']
        for entry in (credentials, *credentials.iterdir()):
            info = entry.stat()
            assert info.st_uid == os.geteuid()
            assert info.st_gid == os.getegid()
            assert stat.S_IMODE(info.st_mode) == (0o700 if entry.is_dir() else 0o600)
