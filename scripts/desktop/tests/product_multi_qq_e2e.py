"""Isolated real-stack acceptance for two independent OneBot endpoints."""
import argparse
import json
from pathlib import Path
import time

import product_e2e as harness


def run(p, chain, layout, wait_reply):
    if p.layout.data_dir.exists():
        raise RuntimeError('Use a new isolated test directory')
    fakes = {}
    accounts = ('10001', '10002')
    try:
        p.install({})
        p.start({})
        for index, account in enumerate(accounts):
            secret = 'isolated-onebot-' + str(index)
            token_file = p.layout.secret('fixture-token-' + account)
            layout.write_private_file(token_file, secret)
            fake = chain.FakeOneBot(token_file, self_id=account)
            fakes[account] = fake
            port = fake.start()
            p.save_qq_adapter({'account_id': account, 'ws_url': f'ws://127.0.0.1:{port}',
                               'token': secret})
            assert not p.qq_connection(p.registry()['qq_accounts'][account])['connected']
            p.start_qq_adapter({'account_id': account})
            print('phase=adapter-ready-' + str(index + 1), flush=True)

        def send(index, text, sender='10003', message_id=9300):
            account = accounts[index]
            event = chain.message_event(message_id + index, text, self_id=account, user_id=sender)
            if index == 0:
                event.update(message_type='private', sub_type='friend')
                event.pop('group_id')
            assert fakes[account].send_event(event) > 0

        def wait_history(account, predicate):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                result = p.message_list({'account_id': account})
                if predicate(result):
                    return result
                time.sleep(.25)
            raise AssertionError('Scoped message history did not match')

        texts = ('private-account-a', 'group-account-b')
        for index, message in enumerate(texts):
            send(index, message)
        for index, account in enumerate(accounts):
            message = texts[index]
            wait_reply(fakes[account], '收到：' + message)
            result = wait_history(account, lambda page: page['connected'] and
                                  any(row['status'] == 'succeeded' for row in page['items']))
            assert {row['text'] for row in result['items']} == {message, '收到：' + message}
            assert {row['conversation']['type'] for row in result['items']} == {
                'PRIVATE' if index == 0 else 'GROUP'}
            assert len(fakes[account].action_calls()) == 1

        send(0, 'another-configured-bot', sender=accounts[1], message_id=9400)
        wait_history(accounts[0], lambda page: any(
            row['text'] == 'another-configured-bot' for row in page['items']))
        time.sleep(1)
        assert len(fakes[accounts[0]].action_calls()) == 1
        p.stop_qq_adapter({'account_id': accounts[1]})
        assert p.message_list({'account_id': accounts[0]})['connected']
        disconnected = p.message_list({'account_id': accounts[1]})
        assert not disconnected['connected'] and len(disconnected['items']) == 2
        print(json.dumps({'ok': True, 'checks': ['parallel_adapters', 'isolated_history',
              'private_and_group_sources', 'cross_bot_reply_suppressed', 'independent_disconnect',
              'offline_history']}), flush=True)
    finally:
        try:
            p.stop({})
        finally:
            for fake in fakes.values():
                fake.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--resource-root', type=Path)
    args = parser.parse_args()
    harness.load_runtime(args.resource_root)
    product, layout, chain = harness.product, harness.layout, harness.chain
    run(product.Product(layout.Layout(data_dir=args.data_dir.resolve())),
        chain, layout, harness.wait_reply)
