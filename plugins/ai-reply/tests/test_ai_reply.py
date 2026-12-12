"""Use real protocol messages with only the Plugin SDK context substituted."""
import asyncio
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common, events_pb2 as events, plugins_pb2 as plugins
from kiarabot_sdk import PluginError, reply_pacing

from ai_reply import NO_REPLY, create_plugin, reply_parts
from reply_rounds import scope_key


class Context:
    def __init__(self, error=None):
        self.storage = {}
        self.calls = []
        self.call_ids = []
        self.actions = []
        self.error = error
        self.tasks = {}
        self.now = time.time()
        self.config = None

    async def storage_get(self, key):
        if key not in self.storage:
            raise PluginError(common.NOT_FOUND)
        return self.storage[key]

    async def storage_set(self, key, value, idempotency_key, **kwargs):
        self.storage[key] = value

    async def model_chat(self, model, messages, timeout, **kwargs):
        self.call_ids.append(kwargs['logical_call_id'])
        self.calls.append((model, messages, timeout))
        if self.error:
            raise self.error
        return SimpleNamespace(text='local answer')

    async def submit_action(self, action):
        self.actions.append(action)
        return SimpleNamespace(status=actions.SUCCEEDED)

    async def query_action(self, *, idempotency_key):
        if any(action.idempotency_key == idempotency_key for action in self.actions):
            return SimpleNamespace(status=actions.SUCCEEDED)
        raise PluginError(common.NOT_FOUND)

    async def task_create(self, task_id, target, payload, key, *, run_at):
        existing = self.tasks.setdefault(task_id, (target, payload, key, run_at))
        assert existing == (target, payload, key, run_at)

    def state(self, message):
        return json.loads(self.storage[scope_key(message)])

    async def tick(self, plugin, message, wait=True):
        wake = self.state(message)['wake']
        self.now = max(self.now, wake['at'])
        trigger = events.EventEnvelope()
        trigger.timer_triggered.task_id = wake['id']
        trigger.timer_triggered.payload = scope_key(message).encode()
        await plugin.on_event(trigger, self)
        if wait:
            await asyncio.gather(*plugin.rounds.workers.values())

    async def drain(self, plugin, message):
        for _ in range(100):
            if not self.state(message)['rounds']:
                return
            await self.tick(plugin, message)
        raise AssertionError('Reply round did not finish')


def run_round(plugin, context, message, *, duplicate=False):
    plugin.rounds.clock = lambda: context.now

    async def run():
        await plugin.on_event(message, context)
        await context.drain(plugin, message)
        if duplicate:
            await plugin.on_event(message, context)
            assert not context.state(message)['rounds']

    asyncio.run(run())


def event(text='/ai question', identifier='same-event'):
    result = events.EventEnvelope(event_id=identifier, trace_id='test-trace')
    result.occurred_at.GetCurrentTime()
    result.source.adapter_id = 'adapter'
    result.source.account_id = 'account'
    result.subject.conversation_id = 'conversation'
    result.message_received.sender_id = 'sender'
    result.message_received.conversation.id = 'conversation'
    result.message_received.conversation.type = common.ConversationRef.PRIVATE
    result.message_received.message.plain_text = text
    return result


def configure(plugin, model):
    config = plugins.PluginConfig()
    config.values['model'] = model
    asyncio.run(plugin.on_config(config, None))


def test_configured_model_alias_and_duplicate_event_reuse_saved_answer():
    plugin, context = create_plugin(), Context()
    configure(plugin, 'my-model')
    message = event()
    run_round(plugin, context, message, duplicate=True)
    assert len(context.calls) == 1
    assert uuid.UUID(context.call_ids[0]).version == 4
    model, messages, timeout = context.calls[0]
    assert (model, timeout) == ('my-model', 30)
    assert messages[0]['role'] == 'system' and NO_REPLY not in messages[0]['text']
    assert messages[-1] == {'role': 'user', 'text': 'question'}
    assert len(context.actions) == 1
    assert context.actions[0].send_message.message.plain_text == 'local answer'


def test_unknown_provider_outcome_does_not_repeat_model_call():
    plugin, context = create_plugin(), Context(PluginError(common.TIMEOUT))
    message = event()
    run_round(plugin, context, message, duplicate=True)
    assert len(context.calls) == 1
    assert context.actions == []
    assert not context.state(message)['rounds']


@pytest.mark.parametrize(('text', 'expected_parts', 'first_delay'), [
    ('你好' * 500 + '再见', ('你好' * 500, '再见'), 36.0),
    ('我在。\n\n你想先聊什么？', ('我在。', '你想先聊什么？'), 31.0),
])
def test_reply_sends_separate_actions_with_one_random_delay(monkeypatch, text, expected_parts,
                                                            first_delay):
    plugin, context = create_plugin(), Context()
    message = event()
    order = []
    random_draws = []

    async def model_chat(*args, **kwargs):
        return SimpleNamespace(text=text)

    async def submit(action):
        order.append((context.now, action.send_message.message.plain_text))
        context.actions.append(action)
        return SimpleNamespace(status=actions.SUCCEEDED)

    async def query_action(*, idempotency_key):
        if any(action.idempotency_key == idempotency_key for action in context.actions):
            return SimpleNamespace(status=actions.SUCCEEDED)
        raise PluginError(common.NOT_FOUND)

    def uniform(low, high):
        random_draws.append((low, high))
        return 30.0

    monkeypatch.setattr(context, 'model_chat', model_chat)
    monkeypatch.setattr(context, 'submit_action', submit)
    monkeypatch.setattr(context, 'query_action', query_action, raising=False)
    monkeypatch.setattr(reply_pacing, 'uniform', uniform)
    start = context.now
    run_round(plugin, context, message, duplicate=True)
    assert random_draws == [(0.0, 30.0)]
    assert [text for _, text in order] == list(expected_parts)
    assert order[0][0] >= start + 2.5 + first_delay
    assert order[1][0] >= order[0][0] + 1.0
    assert len({action.idempotency_key for action in context.actions}) == 2


def test_rejected_model_configuration_preserves_previous_alias():
    plugin = create_plugin()
    configure(plugin, 'working-model')
    for value in ('', 'x' * 129):
        with pytest.raises(PluginError) as failure:
            configure(plugin, value)
        assert failure.value.code == common.INVALID_ARGUMENT
    assert plugin.model == 'working-model'


def test_default_model_and_unrelated_events():
    plugin, context = create_plugin(), Context()
    assert plugin.model == 'default'
    assert plugin.auto_reply is False
    for message in (event('hello'), event('/ai  '), events.EventEnvelope()):
        asyncio.run(plugin.on_event(message, context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []


def settings(plugin, **values):
    config = plugins.PluginConfig()
    config.values.update(values)
    asyncio.run(plugin.on_config(config, None))


def test_paragraphs_keep_single_line_breaks_and_code_fence_together():
    code = '```python\na = 1\n\nb = 2\n```'
    assert reply_parts('试试这样\n第一步\n\n' + code + '\n\n最后运行。\n\n看看结果。') == (
        '试试这样\n第一步', code, '最后运行。\n\n看看结果。')


def test_message_numbers_and_opening_do_not_take_up_bubbles():
    answer = ('好，那我分三条发：\n\n'
              '第一条，短句为主。\n\n第二条，重点分开，不堆一起。\n'
              '第三条，你觉得啰嗦我立刻收。')
    assert reply_parts(answer) == (
        '短句为主。', '重点分开，不堆一起。', '你觉得啰嗦我立刻收。')


def test_announced_numeric_bubbles_and_regular_numbered_list():
    plain_list = '1. 打开设置\n2. 检查端口\n3. 重启'
    assert reply_parts(plain_list) == (plain_list,)
    assert reply_parts('我分成 3 条来回复：\n' + plain_list) == ('打开设置', '检查端口', '重启')
    assert reply_parts('那我分两条发：第一条，打开设置。\n第二条，检查端口。') == ('打开设置。', '检查端口。')
    assert reply_parts('第二条：当事人可以申请复核。') == ('第二条：当事人可以申请复核。',)
    assert reply_parts('第一条：合同一年。\n第二条：到期可续签。') == (
        '第一条：合同一年。', '第二条：到期可续签。')


def test_numbered_lines_in_a_code_fence_remain_literal():
    code = '```text\n第一条，保留这个示例。\n\n第二条，保留这里的空行。\n```'
    assert reply_parts(code) == (code,)


@pytest.mark.parametrize('text', ['是的', '好的。', '嗯嗯～', '哈哈哈', '👍', '…'])
def test_trivial_acknowledgements_skip_model_and_sending(text):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    asyncio.run(plugin.on_event(event(text), context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []


def test_model_can_decline_reply_and_remember_incoming_text(monkeypatch):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True, desktop_context='/tmp/kiarabot-context-1/123456789012345678901234.sock')
    message = event('这个话题就先到这。')
    exchanges = []

    async def exchange(endpoint, event, operation, **payload):
        exchanges.append((operation, payload))
        return {'persona': 'default/1', 'messages': [{'role': 'system', 'text': '人设'}]}

    async def model_chat(model, messages, timeout, **kwargs):
        context.calls.append(messages)
        assert messages[0]['text'].startswith('人设')
        assert NO_REPLY in messages[0]['text']
        return SimpleNamespace(text=f' {NO_REPLY}\n')

    monkeypatch.setattr('ai_reply.desktop_context.exchange', exchange)
    monkeypatch.setattr(context, 'model_chat', model_chat)
    run_round(plugin, context, message, duplicate=True)
    assert len(context.calls) == 1
    assert context.actions == []
    assert [payload['answer'] for operation, payload in exchanges if operation == 'commit'] == ['']


@pytest.mark.parametrize('conversation_type', [common.ConversationRef.PRIVATE,
                                              common.ConversationRef.GROUP])
def test_auto_reply_plain_text_and_replay_reuses_saved_answer(conversation_type):
    plugin, context = create_plugin(), Context()
    settings(plugin, model='configured-model', auto_reply=True, self_user_id='bot-user')
    message = event('  ordinary question  ')
    message.message_received.conversation.type = conversation_type
    run_round(plugin, context, message, duplicate=True)
    assert len(context.calls) == 1
    model, messages, timeout = context.calls[0]
    assert (model, timeout) == ('configured-model', 30)
    assert NO_REPLY in messages[0]['text']
    assert ('这是群聊' in messages[0]['text']) == (conversation_type == common.ConversationRef.GROUP)
    assert messages[-1] == {'role': 'user', 'text': 'ordinary question'}
    assert len(context.actions) == 1
    assert context.actions[0].send_message.conversation == message.message_received.conversation


@pytest.mark.parametrize('text', ['', '  ', '/ai', '/ai  ', '/remind 5 hello',
                                  '  /remind status task  ', '/other command', '/aish question'])
def test_auto_reply_leaves_empty_text_and_other_commands_untouched(text):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    asyncio.run(plugin.on_event(event(text), context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []


@pytest.mark.parametrize('auto_reply', [False, True])
def test_explicit_ai_command_works_in_both_modes(auto_reply):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=auto_reply)
    run_round(plugin, context, event('/ai 是的'))
    assert len(context.calls) == 1
    assert NO_REPLY not in context.calls[0][1][0]['text']
    assert context.calls[0][1][-1] == {'role': 'user', 'text': '是的'}
    assert len(context.actions) == 1


@pytest.mark.parametrize('sender', ['bot-user', 'account'])
def test_self_messages_are_ignored_before_storage_or_model(sender):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True, self_user_id='bot-user')
    for text in ['ordinary question', '/ai explicit question']:
        message = event(text)
        message.message_received.sender_id = sender
        asyncio.run(plugin.on_event(message, context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []


def test_auto_reply_ignores_non_message_and_unsupported_conversations():
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    timer = events.EventEnvelope()
    timer.timer_triggered.task_id = 'task'
    message_sent = events.EventEnvelope()
    message_sent.message_sent.message.plain_text = 'outbound'
    for message in [timer, message_sent, event()]:
        if message.HasField('message_received'):
            message.message_received.conversation.type = common.ConversationRef.CHANNEL
        asyncio.run(plugin.on_event(message, context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []


@pytest.mark.parametrize('bad', [None, 'true', 'false', 1, 0, [], {}])
def test_auto_reply_config_requires_boolean_and_is_atomic(bad):
    plugin = create_plugin()
    settings(plugin, model='working-model', auto_reply=True, self_user_id='bot-user')
    with pytest.raises(PluginError) as error:
        settings(plugin, model='other-model', auto_reply=bad, self_user_id='other-user')
    assert error.value.code == common.INVALID_ARGUMENT
    assert (plugin.model, plugin.auto_reply, plugin.self_user_id) == ('working-model', True, 'bot-user')


@pytest.mark.parametrize('values', [{'model': 42}, {'self_user_id': 42},
                                   {'self_user_id': 'x' * 129}, {'self_user_id': 'bad user'}])
def test_invalid_model_or_self_id_preserves_whole_configuration(values):
    plugin = create_plugin()
    settings(plugin, model='working-model', auto_reply=True, self_user_id='bot-user')
    with pytest.raises(PluginError) as error:
        settings(plugin, **values)
    assert error.value.code == common.INVALID_ARGUMENT
    assert (plugin.model, plugin.auto_reply, plugin.self_user_id) == ('working-model', True, 'bot-user')


def test_disabling_auto_reply_restores_command_only_behavior():
    plugin, context = create_plugin(), Context()
    settings(plugin, model='working-model', auto_reply=True, self_user_id='bot-user')
    settings(plugin, auto_reply=False)
    asyncio.run(plugin.on_event(event('ordinary question'), context))
    assert context.calls == []
    run_round(plugin, context, event('/ai question'))
    assert len(context.calls) == 1
    assert context.calls[0][0] == 'working-model'
    assert context.calls[0][1][-1] == {'role': 'user', 'text': 'question'}


def test_auto_reply_uncertain_provider_outcome_never_retries():
    plugin, context = create_plugin(), Context(PluginError(common.TIMEOUT))
    settings(plugin, auto_reply=True)
    message = event('ordinary question')
    run_round(plugin, context, message, duplicate=True)
    assert len(context.calls) == 1
    assert context.actions == []
    assert not context.state(message)['rounds']


def test_new_message_replaces_waiting_draft_and_reuses_first_delay(monkeypatch):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    plugin.rounds.clock = lambda: context.now
    first = event('周六想去杭州。', 'first')
    later = event('只有半天。另外帮我写一句生日祝福。', 'later')
    random_draws = []

    def uniform(low, high):
        random_draws.append((low, high))
        return 20.0

    async def model_chat(model, messages, timeout, **kwargs):
        prompt = messages[-1]['text']
        context.calls.append(prompt)
        return SimpleNamespace(text=('半天可以逛西湖。\n\n祝你生日快乐。'
                                     if '\n' in prompt else '周六可以走全天路线。'))

    monkeypatch.setattr(reply_pacing, 'uniform', uniform)
    monkeypatch.setattr(context, 'model_chat', model_chat)

    async def run():
        await plugin.on_event(first, context)
        await context.tick(plugin, first)
        first_ready = context.state(first)['rounds'][0]['first_ready']
        assert not context.actions
        await plugin.on_event(later, context)
        await context.tick(plugin, first)
        assert context.state(first)['rounds'][0]['first_ready'] == first_ready
        assert not context.actions
        await context.drain(plugin, first)

    asyncio.run(run())
    assert random_draws == [(0.0, 30.0)]
    assert context.calls == ['周六想去杭州。', '周六想去杭州。\n只有半天。另外帮我写一句生日祝福。']
    assert [action.send_message.message.plain_text for action in context.actions] == [
        '半天可以逛西湖。', '祝你生日快乐。']


def test_model_result_is_discarded_when_a_new_message_arrives_during_generation(monkeypatch):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    plugin.rounds.clock = lambda: context.now
    first = event('我想订周六的票。', 'first')
    started, release = asyncio.Event(), asyncio.Event()

    async def model_chat(model, messages, timeout, **kwargs):
        prompt = messages[-1]['text']
        context.calls.append(prompt)
        if len(context.calls) == 1:
            started.set()
            await release.wait()
            return SimpleNamespace(text='可以买周六的。')
        return SimpleNamespace(text='好的，按周日来安排。')

    monkeypatch.setattr(context, 'model_chat', model_chat)

    async def run():
        await plugin.on_event(first, context)
        await context.tick(plugin, first, wait=False)
        await started.wait()
        await plugin.on_event(event('改成周日。', 'correction'), context)
        release.set()
        await asyncio.gather(*plugin.rounds.workers.values())
        assert context.state(first)['rounds'][0]['draft'] is None
        await context.drain(plugin, first)

    asyncio.run(run())
    assert context.calls == ['我想订周六的票。', '我想订周六的票。\n改成周日。']
    assert [action.send_message.message.plain_text for action in context.actions] == [
        '好的，按周日来安排。']


def test_continuous_private_messages_get_an_occasional_ack_then_one_final_reply(monkeypatch):
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    plugin.rounds.clock = lambda: context.now
    first = event('今天挺难受的。', 'first')
    sent = []
    send = context.submit_action

    async def submit(action):
        sent.append((context.now, action.send_message.message.plain_text))
        return await send(action)

    monkeypatch.setattr(context, 'submit_action', submit)

    async def run():
        await plugin.on_event(first, context)
        for index in range(1, 37):
            context.now += 2
            await plugin.on_event(event(f'还有一件事，细节 {index}。', f'part-{index}'), context)
            await plugin.rounds.advance(context, scope_key(first))
        assert context.calls == []
        assert 1 <= len(sent) <= 2
        if len(sent) == 2:
            assert sent[1][0] - sent[0][0] >= 22
        await context.drain(plugin, first)

    asyncio.run(run())
    assert len(context.calls) == 1
    assert '你在本轮已经接话' in context.calls[0][1][0]['text']
    assert '今天挺难受的' in context.calls[0][1][-1]['text']
    assert '细节 36' in context.calls[0][1][-1]['text']
    assert sent[-1][1] == 'local answer'


def test_group_speakers_do_not_share_a_round():
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    plugin.rounds.clock = lambda: context.now
    first = event('想问周六去哪里。', 'first')
    second = event('想问周日去哪里。', 'second')
    first.message_received.conversation.type = common.ConversationRef.GROUP
    second.message_received.conversation.type = common.ConversationRef.GROUP
    second.message_received.sender_id = 'another-sender'

    async def run():
        await plugin.on_event(first, context)
        await plugin.on_event(second, context)
        await context.drain(plugin, first)
        await context.drain(plugin, second)

    asyncio.run(run())
    assert [call[1][-1]['text'] for call in context.calls] == [
        '想问周六去哪里。', '想问周日去哪里。']


def test_acknowledgement_enriches_active_round_without_extending_quiet_window():
    plugin, context = create_plugin(), Context()
    settings(plugin, auto_reply=True)
    plugin.rounds.clock = lambda: context.now
    first = event('行程先按半天算。', 'first')

    async def run():
        await plugin.on_event(first, context)
        started = context.now
        context.now += 2
        await plugin.on_event(event('是的。', 'later'), context)
        assert context.state(first)['rounds'][0]['last'] == started
        await context.drain(plugin, first)

    asyncio.run(run())
    assert context.calls[0][1][-1]['text'] == '行程先按半天算。\n是的。'


def test_new_worker_recovers_pending_action_without_resubmitting():
    first = create_plugin()
    resumed = create_plugin()
    context = Context()
    first.rounds.clock = resumed.rounds.clock = lambda: context.now
    message = event()

    async def run():
        await first.on_event(message, context)
        await context.tick(first, message)
        key = scope_key(message)
        state = context.state(message)
        round_ = state['rounds'][0]
        identifier = round_['id'] + '-formal-1-0'
        round_['pending'] = {'id': identifier, 'kind': 'formal', 'text': 'local answer',
                             'deadline': context.now + 60}
        round_['frozen'] = True
        await first.rounds.save(context, key, state)
        await first.submit_part(context, message, identifier, identifier + '-reply',
                                datetime.now(timezone.utc) + timedelta(minutes=1), 'local answer')
        await context.drain(resumed, message)

    asyncio.run(run())
    assert len(context.actions) == 1
    assert len(context.calls) == 1
