import asyncio
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reply_context as module


@pytest.fixture
def account(tmp_path):
    layout = SimpleNamespace(data_dir=tmp_path)
    account = module.AccountContext(layout, str(uuid.uuid4()))
    account.initialize()
    return account


def request(account, **changes):
    return dict({'operation': 'prepare', 'account': account.directory.name,
                 'kind': 'PRIVATE', 'conversation': '12345', 'prompt': '我叫什么名字？'}, **changes)


def test_import_edit_apply_cache_and_preserve_original(account, tmp_path, monkeypatch):
    file = tmp_path / 'character.json'
    raw = b'{"spec":"chara_card_v2","spec_version":"2.0","data":{"name":"Original","character_book":{"entries":[]}}}'
    file.write_bytes(raw)
    card = account.import_file(str(file))
    assert card['ignored_fields'] == ['character_book']
    assert (account.personas / (card['id'] + '.original')).read_bytes() == raw
    assert account.list()['active_id'] == 'default'
    changed = account.save(dict(persona_id=card['id'], revision=1, fields={'name': 'Edited'}))
    worker = module.ReplyContext(SimpleNamespace(data_dir=tmp_path))
    read = module.lm.read_private_json
    loads = []
    def track(*args, **kwargs):
        loads.append(args[0])
        return read(*args, **kwargs)
    monkeypatch.setattr(module.lm, 'read_private_json', track)
    assert 'KiaraBot' in worker.handle(request(account))['messages'][0]['text']
    worker.handle(request(account))
    assert loads.count(account.active_path) == 1
    with pytest.raises(module.ContextError, match='已有更新'):
        account.select(dict(persona_id=card['id'], revision=1))
    account.select(dict(persona_id=card['id'], revision=changed['revision']))
    assert worker.handle(request(account))['messages'][0]['text'] == '角色名：Edited'
    assert 'Edited' in worker.handle(request(account))['messages'][0]['text']
    assert loads.count(account.active_path) == 2


def test_memory_survives_restart_and_persona_switch_and_is_scoped(account, tmp_path):
    layout = SimpleNamespace(data_dir=tmp_path)
    worker = module.ReplyContext(layout)
    before = worker.handle(request(account))
    note = request(account, operation='commit', event_id='first',
                   persona=before['persona'], prompt='请以后叫我小林。', answer='好的')
    worker.handle(note)
    worker.handle(note)
    after = module.ReplyContext(layout)
    messages = after.handle(request(account))['messages']
    assert len(messages) == 4
    assert '称呼：小林' in messages[-1]['text']
    assert len(after.handle(request(account, prompt='天气如何'))['messages']) == 3
    for change in ({'kind': 'GROUP'}, {'conversation': '54321'}):
        assert len(after.handle(request(account, **change))['messages']) == 1
    other = module.AccountContext(layout, str(uuid.uuid4()))
    other.initialize()
    assert len(after.handle(request(other))['messages']) == 1
    card = account.save(dict(persona_id='default', revision=1, fields={'name': 'New persona'}))
    account.select(dict(persona_id='default', revision=card['revision']))
    messages = after.handle(request(account))['messages']
    assert len(messages) == 2 and messages[0]['text'] == '角色名：New persona'
    assert '称呼：小林' in messages[1]['text']


def test_silent_incoming_message_is_replayed_only_as_user_context(account, tmp_path):
    worker = module.ReplyContext(SimpleNamespace(data_dir=tmp_path))
    prepared = worker.handle(request(account))
    silent = request(account, operation='commit', event_id='silent', persona=prepared['persona'],
                     prompt='我先说到这里。', answer='')
    worker.handle(silent)
    worker.handle(silent)
    messages = worker.handle(request(account))['messages']
    assert messages[1:] == [{'role': 'user', 'text': '我先说到这里。'}]
    assert len(worker.handle(request(account, conversation='54321'))['messages']) == 1


def test_combined_turn_keeps_facts_from_individual_messages(account, tmp_path):
    worker = module.ReplyContext(SimpleNamespace(data_dir=tmp_path))
    incoming = ['请以后叫我小林。', '另外帮我想个周末计划。']
    worker.handle(request(account, operation='commit', event_id='round',
                          persona='default/1', prompt='\n'.join(incoming),
                          incoming=incoming, answer='好的。'))
    messages = worker.handle(request(account))['messages']
    assert messages[1]['text'] == '\n'.join(incoming)
    assert '称呼：小林' in messages[-1]['text']


def test_private_socket_returns_scoped_context(account, tmp_path):
    layout = SimpleNamespace(data_dir=tmp_path)
    async def receive():
        reader, writer = await asyncio.open_unix_connection(module.socket_path(layout))
        writer.write(json.dumps(request(account)).encode() + b'\n')
        await writer.drain()
        response = json.loads(await reader.readline())
        writer.close()
        await writer.wait_closed()
        return response
    with module.serve(layout):
        assert asyncio.run(receive())['data']['persona'] == 'default/1'
    assert not module.socket_path(layout).exists()
