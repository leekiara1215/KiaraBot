"""Use real protocol messages with only the Plugin SDK context substituted."""
import asyncio
from types import SimpleNamespace

import pytest
from kiarabot.v1 import common_pb2 as common, events_pb2 as events, plugins_pb2 as plugins
from kiarabot_sdk import PluginError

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
    result.message_received.conversation.id = 'conversation'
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
    for message in (event('hello'), event('/ai  '), events.EventEnvelope()):
        asyncio.run(plugin.on_event(message, context))
    assert context.calls == []
    assert context.storage == {}
    assert context.actions == []
