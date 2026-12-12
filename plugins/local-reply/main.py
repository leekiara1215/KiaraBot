"""Fixed SDK handler for the local message MVP; no provider or external I/O."""
import json
import uuid
from datetime import datetime, timezone

from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common
from kiarabot_sdk import Plugin, PluginError, reply_pacing

PLUGIN_ID = 'local-reply'
MAX_REPLY_BYTES = 4096
_PREFIX = '收到：'
_KNOWN_STATES = {actions.ACCEPTED, actions.SUCCEEDED, actions.FAILED,
                 actions.EXPIRED, actions.CANCELLED}


class LocalReply(Plugin):
    def __init__(self, now=None):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._prefix = _PREFIX
        self._self_user_id = ''
        self._self_user_ids = frozenset()

    async def on_config(self, config, context):
        prefix = config.values['prefix'] if 'prefix' in config.values else self._prefix
        self_user_id = (config.values['self_user_id'] if 'self_user_id' in config.values
                        else self._self_user_id)
        self_user_ids = self._self_user_ids
        if 'self_user_ids' in config.values:
            raw_ids = config.values['self_user_ids']
            if not isinstance(raw_ids, str) or len(raw_ids) > 2645:
                raise PluginError(common.INVALID_ARGUMENT)
            self_user_ids = frozenset(raw_ids.split(',')) if raw_ids else frozenset()
            if any(not value.isascii() or not value.isdecimal() or not 5 <= len(value) <= 20
                   for value in self_user_ids):
                raise PluginError(common.INVALID_ARGUMENT)
        if (not isinstance(prefix, str) or len(prefix.encode('utf-8')) > 256 or
                not isinstance(self_user_id, str) or len(self_user_id) > 128 or
                any(character.isspace() for character in self_user_id)):
            raise PluginError(common.INVALID_ARGUMENT)
        self._prefix, self._self_user_id = prefix, self_user_id
        self._self_user_ids = self_user_ids

    async def on_event(self, event, context):
        if not event.HasField('message_received'):
            return
        message = event.message_received
        if (not message.message.plain_text.strip() or
                message.message.plain_text.lstrip().startswith('/') or
                message.sender_id == event.source.account_id or
                (self._self_user_id and message.sender_id == self._self_user_id) or
                message.sender_id in self._self_user_ids or
                message.conversation.type not in
                (common.ConversationRef.GROUP, common.ConversationRef.PRIVATE)):
            return
        if not event.event_id or not event.source.adapter_id or not event.source.account_id:
            raise PluginError(common.INVALID_ARGUMENT)
        # The original event time, including nanoseconds, fixes every replay's deadline.
        action = actions.ActionEnvelope()
        action.deadline.CopyFrom(event.occurred_at)
        action.deadline.seconds += 60
        try:
            deadline = action.deadline.ToDatetime(tzinfo=timezone.utc)
        except (ValueError, OverflowError):
            raise PluginError(common.INVALID_ARGUMENT) from None
        remaining = (deadline - self._now()).total_seconds()
        if remaining <= 0:
            return
        identity = json.dumps([PLUGIN_ID, event.source.adapter_id, event.source.account_id,
                               event.event_id], ensure_ascii=True, separators=(',', ':'))
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
        key = PLUGIN_ID + '-' + identifier
        try:
            result = await context.query_action(idempotency_key=key, timeout=min(5.0, remaining))
        except PluginError as error:
            if error.code != common.NOT_FOUND:
                raise
        else:
            if result.status not in _KNOWN_STATES:
                raise PluginError(common.UPSTREAM_UNAVAILABLE)
            return  # Accepted OR terminal: never submit again or invent another key.
        remaining = (deadline - self._now()).total_seconds()
        if remaining <= 0:
            return
        action.action_id = identifier
        action.idempotency_key = key
        action.trace_id = event.trace_id
        action.requested_by = PLUGIN_ID
        action.target_source.CopyFrom(event.source)
        action.target.CopyFrom(event.subject)
        action.target.conversation_id = message.conversation.id
        action.send_message.conversation.CopyFrom(message.conversation)
        budget = MAX_REPLY_BYTES - len(self._prefix.encode('utf-8'))
        text = message.message.plain_text.encode('utf-8')[:budget].decode('utf-8', errors='ignore')
        reply = self._prefix + text
        if await reply_pacing.wait_for_reply(reply, deadline, now=self._now):
            action.send_message.message.plain_text = reply
            remaining = (deadline - self._now()).total_seconds()
            if remaining > 0:
                await context.submit_action(action, timeout=min(5.0, remaining))


def create():
    return LocalReply()
