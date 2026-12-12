"""Use real protocol messages with only the Plugin SDK context substituted."""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common, events_pb2 as events, plugins_pb2 as plugins
from kiarabot_sdk import PluginError, reply_pacing

from ai_reply import NO_REPLY, create_plugin, reply_parts


class Context:
    def __init__(self, error=None):
        self.storage = {}
        self.calls = []
        self.actions = []
        self.error = error

    async def storage_get(self, key):
        if key not in self.storage:
            raise PluginError(common.NOT_FOUND)
        return self.storage[key]

    async def storage_set(self, key, value, idempotency_key):
        self.storage[key] = value

    async def model_chat(self, model, messages, timeout):
        self.calls.append((model, messages, timeout))
        if self.error:
            raise self.error
        return SimpleNamespace(text='local answer')

    async def submit_action(self, action):
        self.actions.append(action)


def event(text='/ai question'):
    result = events.EventEnvelope(event_id='same-event', trace_id='test-trace')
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
    asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert len(context.calls) == 1
    model, messages, timeout = context.calls[0]
    assert (model, timeout) == ('my-model', 30)
    assert messages[0]['role'] == 'system' and NO_REPLY not in messages[0]['text']
    assert messages[-1] == {'role': 'user', 'text': 'question'}
    assert len(context.actions) == 2
    assert context.actions[0].send_message.message.plain_text == 'local answer'
    assert context.actions[0].idempotency_key == context.actions[1].idempotency_key


def test_unknown_provider_outcome_does_not_repeat_model_call():
    plugin, context = create_plugin(), Context(PluginError(common.TIMEOUT))
    message = event()
    with pytest.raises(PluginError):
        asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert len(context.calls) == 1
    assert context.actions == []
    assert list(context.storage.values()) == [b'']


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

    async def sleep(delay):
        order.append(delay)

    async def submit(action):
        order.append(action.send_message.message.plain_text)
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
    monkeypatch.setattr(reply_pacing, 'sleep', sleep)
    monkeypatch.setattr(reply_pacing, 'uniform', uniform)
    asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert random_draws == [(0.0, 30.0)]
    assert order == [first_delay, expected_parts[0], 1.0, expected_parts[1]]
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


def test_old_reply_is_replayed_with_its_original_boundaries():
    plugin, context = create_plugin(), Context()
    message = event()
    key = 'ai-' + hashlib.sha256(message.event_id.encode()).hexdigest()
    context.storage[key] = '之前第一段。\n\n之前第二段。'.encode()
    asyncio.run(plugin.on_event(message, context))
    assert context.calls == []
    assert [item.send_message.message.plain_text for item in context.actions] == [
        '之前第一段。\n\n之前第二段。']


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

    async def model_chat(model, messages, timeout):
        context.calls.append(messages)
        assert messages[0]['text'].startswith('人设')
        assert NO_REPLY in messages[0]['text']
        return SimpleNamespace(text=f' {NO_REPLY}\n')

    monkeypatch.setattr('ai_reply.desktop_context.exchange', exchange)
    monkeypatch.setattr(context, 'model_chat', model_chat)
    asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert len(context.calls) == 1
    assert context.actions == []
    assert [payload['answer'] for operation, payload in exchanges if operation == 'commit'] == ['', '']


@pytest.mark.parametrize('conversation_type', [common.ConversationRef.PRIVATE,
                                              common.ConversationRef.GROUP])
def test_auto_reply_plain_text_and_replay_reuses_saved_answer(conversation_type):
    plugin, context = create_plugin(), Context()
    settings(plugin, model='configured-model', auto_reply=True, self_user_id='bot-user')
    message = event('  ordinary question  ')
    message.message_received.conversation.type = conversation_type
    asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert len(context.calls) == 1
    model, messages, timeout = context.calls[0]
    assert (model, timeout) == ('configured-model', 30)
    assert NO_REPLY in messages[0]['text']
    assert ('这是群聊' in messages[0]['text']) == (conversation_type == common.ConversationRef.GROUP)
    assert messages[-1] == {'role': 'user', 'text': 'ordinary question'}
    assert len(context.actions) == 2
    assert context.actions[0].idempotency_key == context.actions[1].idempotency_key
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
    asyncio.run(plugin.on_event(event('/ai 是的'), context))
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
    asyncio.run(plugin.on_event(event('/ai question'), context))
    assert len(context.calls) == 1
    assert context.calls[0][0] == 'working-model'
    assert context.calls[0][1][-1] == {'role': 'user', 'text': 'question'}


def test_auto_reply_uncertain_provider_outcome_never_retries():
    plugin, context = create_plugin(), Context(PluginError(common.TIMEOUT))
    settings(plugin, auto_reply=True)
    message = event('ordinary question')
    with pytest.raises(PluginError):
        asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert len(context.calls) == 1
    assert context.actions == []
    assert list(context.storage.values()) == [b'']
