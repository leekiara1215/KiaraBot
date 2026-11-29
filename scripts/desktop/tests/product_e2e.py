#!/usr/bin/env python3
"""Opt-in real native stack acceptance; FakeOneBot substitutes only QQ transport.

Run with the packaged or adapter Python: product_e2e.py --data-dir /absolute/isolated/data.
Never use a personal deployment: this provisions a fake QQ account and local plugins.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time

def load_runtime(resource_root=None):
    global chain, layout, product
    directory = Path(resource_root).resolve() / 'scripts' / 'desktop' if resource_root else Path(__file__).resolve().parents[1]
    if not (directory / 'product.py').is_file():
        raise RuntimeError('Selected runtime resource root does not contain product.py')
    sys.path.insert(0, str(directory))
    import importlib
    chain = importlib.import_module('chain')
    layout = importlib.import_module('layout')
    product = importlib.import_module('product')
    if Path(product.__file__).resolve().parent != directory:
        raise RuntimeError('Product module did not load from selected runtime')


def wait_reply(fake, text, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for call in fake.action_calls():
            message = (call.get('params') or {}).get('message')
            encoded = json.dumps(message, ensure_ascii=False)
            if text in encoded:
                return
        time.sleep(.2)
    raise AssertionError('Expected OneBot response was not observed: ' + text)


def run(data_dir, *, maintenance=True):
    p = product.Product(layout.Layout(data_dir=data_dir))
    try:
        _run(p, maintenance=maintenance)
    finally:
        p.stop({})


def _run(p, *, maintenance):
    if not p.status()['installed']:
        p.install({})
    if not p.status()['running']:
        p.start({})
    print('phase=plugins', flush=True)
    item = p.import_plugin({'builtin': 'local-reply'})
    # Deactivate previous generations of the same builtin left by earlier runs.
    for other in p.registry()['plugins']:
        if other['id'] != item['id'] and not other.get('uninstalled') and not other.get('delete_operation'):
            p.set_plugin({'id': other['id']}, False)
    print('phase=config', flush=True)
    good = p.plugin_config({'id': item['id'], 'values': {'prefix': '内测：'}})
    assert good['plugin']['apply_state'] == 'CONFIG_APPLY_APPLIED'
    try:
        p.plugin_config({'id': item['id'], 'values': {'prefix': 'x' * 257}})
    except product.ProductError as error:
        assert error.code == 'plugin_config_rejected'
        assert error.data['rejected']['plugin']['apply_state'] == 'CONFIG_APPLY_REJECTED'
        assert error.data['rejected']['plugin']['error']['code'] == 'INVALID_ARGUMENT'
        assert error.data['rejected']['plugin']['applied_config_version'] == good['plugin']['applied_config_version']
        assert error.data['rollback']['plugin']['apply_state'] == 'CONFIG_APPLY_APPLIED'
    else:
        raise AssertionError('Invalid config was not rejected')
    token = p.layout.secret('test-onebot-token')
    layout.write_private_file(token, 'beta-test-only-token')
    fake = chain.FakeOneBot(token)
    port = fake.start()
    try:
        print('phase=connect', flush=True)
        p.connect_qq({'account_id': chain.FAKE_SELF_ID, 'ws_url': 'ws://127.0.0.1:%d' % port,
                      'token': 'beta-test-only-token'})
        message = '配置回滚验收-' + str(time.time_ns())
        fake.send_event(chain.message_event(int(time.time()), message))
        wait_reply(fake, '内测：' + message)
        if maintenance:
            print('phase=restart', flush=True)
            p.stop({})
            p.stop({})
            p.start({})
            message = '重启验收-' + str(time.time_ns())
            fake.send_event(chain.message_event(int(time.time()) + 1, message))
            wait_reply(fake, '内测：' + message)
            print('phase=backup', flush=True)
            backup = p.backup({})
            restored = p.restore({'path': backup['path']})
            assert restored['restored']
            credentials = p.layout.data_dir / 'secrets' / 'credentials'
            for entry in credentials.iterdir():
                info = entry.stat()
                assert info.st_uid == os.geteuid() and info.st_gid == os.getegid()
            receipt = layout.read_private_json(credentials / ('.delivery.' + item['instance_id'] + '.receipt'))
            p.start({})
            delivered = p.client().get_plugin_bootstrap_delivery(item['instance_id'], receipt['delivery_id'])
            assert delivered['delivery']['state'] == 'BOOTSTRAP_DELIVERY_DELIVERED'
            message = '恢复验收-' + str(time.time_ns())
            fake.send_event(chain.message_event(int(time.time()) + 2, message))
            wait_reply(fake, '内测：' + message)
        print('phase=uninstall-reinstall', flush=True)
        deleted = p.uninstall_plugin({'id': item['id']})
        assert deleted['operation']['state'] == 'OPERATION_SUCCEEDED'
        replacement = p.import_plugin({'builtin': 'local-reply'})
        assert replacement['instance_id'] != item['instance_id']
        message = '重新安装验收-' + str(time.time_ns())
        fake.send_event(chain.message_event(int(time.time()) + 3, message))
        wait_reply(fake, '收到：' + message)
        print(json.dumps({'ok': True, 'checks': ['managed_plugin', 'config_applied', 'config_rejected_rollback',
            'adapter_action_reply', 'uninstall_reinstall'] + (['restart', 'repeated_stop', 'backup_restore', 'restored_bootstrap_query'] if maintenance else [])}))
    finally:
        p.stop({})
        fake.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--skip-maintenance', action='store_true')
    parser.add_argument('--resource-root')
    args = parser.parse_args()
    load_runtime(args.resource_root)
    try:
        run(Path(args.data_dir).resolve(), maintenance=not args.skip_maintenance)
    except product.ProductError as error:
        print(json.dumps({'ok': False, 'code': error.code, 'data': error.data}), flush=True)
        raise
