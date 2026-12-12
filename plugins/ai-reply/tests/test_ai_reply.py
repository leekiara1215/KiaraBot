"""Use real protocol messages with only the Plugin SDK context substituted."""
import asyncio
from types import SimpleNamespace

import pytest
from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common, events_pb2 as events, plugins_pb2 as plugins
from kiarabot_sdk import PluginError, reply_pacing

from ai_reply import create_plugin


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
    assert context.calls == [('my-model', [{'role': 'user', 'text': 'question'}], 30)]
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


def test_long_reply_waits_between_parts_and_only_draws_random_delay_for_first(monkeypatch):
    plugin, context = create_plugin(), Context()
    message = event()
    text = '你好' * 500 + '再见'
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
    assert order == [36.0, text[:1000], 1.0, '再见']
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


@pytest.mark.parametrize('conversation_type', [common.ConversationRef.PRIVATE,
                                              common.ConversationRef.GROUP])
def test_auto_reply_plain_text_and_replay_reuses_saved_answer(conversation_type):
    plugin, context = create_plugin(), Context()
    settings(plugin, model='configured-model', auto_reply=True, self_user_id='bot-user')
    message = event('  ordinary question  ')
    message.message_received.conversation.type = conversation_type
    asyncio.run(plugin.on_event(message, context))
    asyncio.run(plugin.on_event(message, context))
    assert context.calls == [('configured-model', [{'role': 'user', 'text': 'ordinary question'}], 30)]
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
    asyncio.run(plugin.on_event(event('/ai explicit question'), context))
    assert context.calls == [('default', [{'role': 'user', 'text': 'explicit question'}], 30)]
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
    assert context.calls == [('working-model', [{'role': 'user', 'text': 'question'}], 30)]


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
