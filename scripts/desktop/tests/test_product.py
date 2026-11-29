import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import layout
import product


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
