"""Supply-chain and lifecycle regressions; no internet, QQ login or real messages."""
import hashlib
import io
import json
import plistlib
from pathlib import Path
import stat
import runpy
import shutil
import zipfile

import pytest

import layout
import native_qq as qq


def resource(data=b'test'):
    return {'url': 'https://github.com/XingYunStar/NapCatQQ/releases/download/v4.18.42/NapCat.Shell.zip',
            'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


class Reply(io.BytesIO):
    def geturl(self):
        return 'https://release-assets.githubusercontent.com/github-production-release-asset/a.zip'


class Opener:
    def __init__(self, data):
        self.data = data
        self.called = 0

    def open(self, request, timeout):
        self.called += 1
        return Reply(self.data)


def test_download_validates_and_reuses_verified_cache(tmp_path):
    opener = Opener(b'test')
    target = tmp_path / 'cache/archive'
    assert qq.download_resource(resource(), target, opener=opener).read_bytes() == b'test'
    assert qq.download_resource(resource(), target, opener=opener) == target
    assert opener.called == 1
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize('value', [b'bad!', b'tes', b'tests'])
def test_download_corruption_does_not_publish_partial_file(tmp_path, value):
    target = tmp_path / 'cache/archive'
    with pytest.raises(qq.NativeQQError, match='match|limit') as error:
        qq.download_resource(resource(), target, opener=Opener(value))
    assert error.value.code == 'qq_download_integrity'
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


@pytest.mark.parametrize('url', ['http://github.com/a', 'https://github.com.evil.test/a',
    'https://user:password@github.com/a', 'file:///tmp/a', 'https://127.0.0.1/a'])
def test_download_rejects_unpinned_source(url, tmp_path):
    spec = resource()
    spec['url'] = url
    with pytest.raises(qq.NativeQQError) as error:
        qq.download_resource(spec, tmp_path / 'archive')
    assert error.value.code == 'qq_source_invalid'


def test_download_rejects_symlink_cache(tmp_path):
    target = tmp_path / 'archive'
    target.symlink_to(tmp_path / 'foreign')
    with pytest.raises(qq.NativeQQError):
        qq.download_resource(resource(), target)


def zip_file(tmp_path, names):
    path = tmp_path / 'test.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        for name, kind in names:
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (kind | 0o600) << 16
            archive.writestr(entry, b'data')
    return path


@pytest.mark.parametrize('name,kind', [('../outside',stat.S_IFREG),('/outside',stat.S_IFREG),
    ('a\\b',stat.S_IFREG),('linked',stat.S_IFLNK),('device',stat.S_IFCHR)])
def test_zip_rejects_unsafe_entries_before_extract(tmp_path, name, kind):
    archive = zip_file(tmp_path, [('valid',stat.S_IFREG),(name,kind)])
    with pytest.raises(qq.NativeQQError) as error:
        qq.extract_zip(archive,tmp_path/'out')
    assert error.value.code == 'qq_archive_unsafe'
    assert not (tmp_path/'out').exists()


def test_zip_extracts_private_files(tmp_path):
    archive=zip_file(tmp_path,[('nested/file',stat.S_IFREG)])
    qq.extract_zip(archive,tmp_path/'out')
    assert (tmp_path/'out/nested/file').read_bytes()==b'data'
    assert stat.S_IMODE((tmp_path/'out/nested/file').stat().st_mode)==0o600


def test_zip_rejects_duplicate_paths(tmp_path):
    archive=zip_file(tmp_path,[('file',stat.S_IFREG),('file',stat.S_IFREG)])
    with pytest.raises(qq.NativeQQError):
        qq.extract_zip(archive,tmp_path/'out')


@pytest.fixture
def manager(tmp_path):
    return qq.NativeQQ(layout.Layout(data_dir=tmp_path/'desktop'))


def test_status_is_read_only_when_not_installed(manager):
    status=manager.status()
    assert status['state']=='not_installed'
    assert not manager.root.exists()
    assert 'webui_password' not in status
    assert 'qrcode_data_url' not in status
    assert 'onebot_token' not in status


def test_components_use_private_layout_and_distinct_tokens(manager):
    manager._prepare()
    manager._write_config()
    webui=json.loads((manager.work/'config/webui.json').read_text())
    onebot=json.loads((manager.work/'config/onebot11.json').read_text())
    assert webui['host']=='127.0.0.1'
    server=onebot['network']['websocketServers'][0]
    assert server['host']=='127.0.0.1'
    assert server['token'] != webui['token']
    assert webui['enableXForwardedFor'] is False
    assert stat.S_IMODE(manager.webui_password_file.stat().st_mode)==0o600


def test_invalid_persisted_ports_rejected(manager):
    manager._prepare()
    qq._write_json(manager.ports_file,{'webui':6099,'onebot':6099})
    with pytest.raises(qq.NativeQQError) as error:
        manager.status()
    assert error.value.code=='qq_state_invalid'


def test_stop_refuses_reused_pid(manager,monkeypatch):
    manager._prepare()
    qq._write_json(manager.process_file,{'pid':12345,'pid_start_unix':100})
    monkeypatch.setattr(qq.services,'process_alive',lambda pid:True)
    monkeypatch.setattr(qq.services,'process_executable',lambda pid:'/usr/bin/foreign')
    monkeypatch.setattr(qq.services,'process_start_unix',lambda pid:100)
    monkeypatch.setattr(qq.os,'killpg',lambda *args:pytest.fail('must not signal foreign pid'))
    with pytest.raises(qq.NativeQQError) as error:
        manager.stop()
    assert error.value.code=='qq_process_not_owned'


def test_waiting_for_login_is_success_not_online(manager,monkeypatch):
    manager._prepare()
    manager._write_config()
    monkeypatch.setattr(manager,'_owned_process',lambda:{'pid':123})
    monkeypatch.setattr(manager,'_login_info',lambda:{'online':False,'phase':'waiting_qrcode'})
    result=manager.status()
    assert result['outcome']=='ok'
    assert result['state']=='awaiting_login'
    assert result['login']['online'] is False


def test_logout_restarts_into_qr_without_deleting_account_data(manager, monkeypatch):
    manager._prepare()
    saved = manager.qq_data / 'saved-session'
    saved.write_text('retained')
    calls = []
    monkeypatch.setattr(manager, 'stop', lambda: calls.append('stop'))
    def start():
        calls.append('start')
        return {'state': 'awaiting_login', 'login': {'online': False}}
    monkeypatch.setattr(manager, 'start', start)
    assert manager.logout()['state'] == 'awaiting_login'
    assert calls == ['stop', 'start'] and saved.read_text() == 'retained'


def test_logout_refuses_unexpected_automatic_relogin(manager, monkeypatch):
    stopped = []
    monkeypatch.setattr(manager, 'stop', lambda: stopped.append(True))
    monkeypatch.setattr(manager, 'start', lambda: {'login': {'online': True}})
    with pytest.raises(qq.NativeQQError) as error:
        manager.logout()
    assert error.value.code == 'qq_logout_incomplete'
    assert len(stopped) == 2


def test_status_does_not_leak_webui_error_or_qrcode(manager,monkeypatch):
    manager._prepare()
    manager._write_config()
    monkeypatch.setattr(manager,'_owned_process',lambda:{'pid':123})
    def bad():
        raise ValueError('secret password and qr token')
    monkeypatch.setattr(manager,'_login_info',bad)
    result=manager.status()
    assert result['code']=='qq_webui_unavailable'
    assert 'secret password' not in json.dumps(result)


def test_changes_and_pending_updates_block_start(manager,monkeypatch):
    monkeypatch.setattr(manager,'_verify_host',lambda:None)
    monkeypatch.setattr(qq,'verify_qq',lambda *args:None)
    manager._prepare()
    target=manager.root/'napcat/napcat.mjs'
    target.parent.mkdir()
    target.write_text('pinned')
    qq._write_json(manager.state_file,{'schema_version':1,'source':manager.manifest(),
        'files':{'napcat/napcat.mjs':qq._sha256(target)}})
    manager._verify_installed()
    target.write_text('changed')
    with pytest.raises(qq.NativeQQError) as error:
        manager._verify_installed()
    assert error.value.code=='qq_components_changed'
    target.write_text('pinned')
    (manager.work/'config/napcat-update.json').write_text('{}')
    with pytest.raises(qq.NativeQQError):
        manager._verify_installed()


def test_manifest_pins_real_assets_and_source():
    spec=json.loads(qq.RESOURCE_MANIFEST.read_text())
    assert spec['napcat']['source_kind']=='community_archive'
    assert spec['napcat']['source_commit']=='9335843246e3b7a17944861f3ac8731a259732c2'
    for part in (spec['qq'],spec['napcat'],spec['napcat']['license']):
        assert len(part['sha256'])==64
        assert part['size']>0
        qq._safe_url(part['url'])


def test_interrupted_napcat_install_retries_from_verified_archive(manager,monkeypatch,tmp_path):
    """A QQ network failure after NapCat publishing must remain retryable."""
    manager._prepare()
    archive=tmp_path/'payload.zip'
    with zipfile.ZipFile(archive,'w') as stream:
        stream.writestr('napcat.mjs','entry')
        stream.writestr('native/napi2native/napi2native.darwin.arm64.node','native')
    license_file=tmp_path/'LICENSE.NapCat'
    license_file.write_text('license')
    manager.host_resource=tmp_path/'host'
    manager.host_resource.write_bytes(b'our executable')
    monkeypatch.setattr(qq.platform,'system',lambda:'Darwin')
    monkeypatch.setattr(qq.platform,'machine',lambda:'arm64')
    monkeypatch.setattr(qq,'download_resource',lambda spec,path:
        license_file if path.name=='LICENSE.NapCat' else archive)
    attempts=[]
    def install_qq(spec):
        attempts.append(1)
        if len(attempts)==1:
            raise qq.NativeQQError('qq_download_failed','network interrupted')
    monkeypatch.setattr(manager,'_install_qq',install_qq)
    with pytest.raises(qq.NativeQQError,match='network interrupted'):
        manager.install()
    assert manager.napcat.exists() and not manager.state_file.exists()
    assert manager.install()['state']=='stopped'
    assert len(attempts)==2
    assert manager.host_executable.read_bytes()==b'our executable'
    assert stat.S_IMODE(manager.host_executable.stat().st_mode)==0o700
    assert manager.bootstrap.read_text().find('process.execPath')>=0


def test_interrupted_install_refuses_changed_payload(manager,tmp_path):
    manager._prepare()
    manager.napcat.mkdir()
    (manager.napcat/'entry').write_text('changed')
    staged=tmp_path/'verified'
    staged.mkdir()
    (staged/'entry').write_text('pinned')
    with pytest.raises(qq.NativeQQError) as error:
        manager._compare_payload(staged)
    assert error.value.code=='qq_components_changed'


def test_qq_copy_only_publishes_complete_verified_app(manager,monkeypatch,tmp_path):
    manager._prepare()
    def interrupted(command,**options):
        destination=Path(command[-1])
        destination.mkdir()
        (destination/'partial').write_text('incomplete')
        raise qq.NativeQQError('qq_install_failed','copy interrupted')
    monkeypatch.setattr(qq,'_run',interrupted)
    with pytest.raises(qq.NativeQQError):
        manager._copy_qq(tmp_path/'QQ.app',{})
    assert not manager.bundle.exists()
    assert not list(manager.root.glob('qq-staging-*.app'))


def test_host_only_links_to_private_unmodified_qq(manager,tmp_path):
    manager._prepare()
    manager.host_resource=tmp_path/'host'
    manager.host_resource.write_bytes(b'pinned host')
    manager._install_host()
    manager._verify_host()
    host_info = plistlib.loads((manager.host_app/'Contents/Info.plist').read_bytes())
    assert host_info['LSUIElement'] is True
    assert host_info['CFBundleIdentifier'] == 'dev.kiarabot.qqhost'
    link=manager.host_app/'Contents/Resources'
    assert link.readlink()==manager.bundle/'Contents/Resources'
    assert not manager.bundle.exists()
    link.unlink()
    link.symlink_to('/Applications/QQ.app/Contents/Resources')
    with pytest.raises(qq.NativeQQError) as error:
        manager._verify_host()
    assert error.value.code=='qq_components_changed'


def test_bundle_default_host_path_matches_packaged_native_directory(tmp_path):
    bundle=tmp_path/'KiaraBot Beta.app/Contents/Resources/runtime'
    scripts=bundle/'scripts/desktop'
    scripts.mkdir(parents=True)
    source=Path(qq.__file__)
    shutil.copyfile(source,scripts/'native_qq.py')
    host=bundle/'native/kiarabot-qq-host'
    host.parent.mkdir()
    host.write_bytes(b'packaged host')
    module=runpy.run_path(str(scripts/'native_qq.py'),run_name='native_qq_bundle_test')
    manager=module['NativeQQ'](layout.Layout(data_dir=tmp_path/'data',repo_root=bundle))
    assert manager.host_resource==host
    assert manager.host_resource.is_file()
