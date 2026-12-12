"""Reminder example using only frozen v1 capabilities.

``/remind`` commands create one-shot Host tasks (``host.tasks.v1``); the Core
scheduler later delivers a ``timer_triggered`` event back to the owning plugin,
which replies with the due text. Task ownership, time-zone resolution and
idempotency are Core rules; this plugin only keeps its own ``task_id`` mapping
deterministic and reuses the same Action idempotency key for a replayed timer.
"""
import hashlib
from datetime import timedelta, timezone

from google.protobuf.message import DecodeError
from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common
from kiarabot_sdk import Plugin, PluginError, reply_pacing

PLUGIN_ID = 'reminder'
DEFAULT_SECONDS = 60
DEFAULT_MAX_SECONDS = 86400
USAGE = ('usage: /remind <seconds> <text> | /remind status <task_id> | '
         '/remind cancel <task_id>')
PAYLOAD_PREFIX = b'kiarabot-reminder-v1\0'


def _key(event_id, suffix):
    return 'rem-' + hashlib.sha256(event_id.encode()).hexdigest() + '-' + suffix


class Reminder(Plugin):
    """Creates Host tasks on message events and answers timer events."""

    def __init__(self):
        self.settings = {'default_seconds': DEFAULT_SECONDS, 'max_seconds': DEFAULT_MAX_SECONDS}

    async def on_config(self, config, context):
        for name in ('default_seconds', 'max_seconds'):
            if name in config.values:
                try:
                    self.settings[name] = int(config.values[name])
                except (TypeError, ValueError):
                    raise PluginError(common.INVALID_ARGUMENT) from None

    async def on_event(self, event, context):
        if event.HasField('timer_triggered'):
            await self._on_timer(event, context)
            return
        if not event.HasField('message_received'):
            return
        text = event.message_received.message.plain_text.strip()
        if not text.startswith('/remind'):
            return
        reply = await self._handle(event, context, text.split()[1:])
        if reply:
            await self._reply(event, context, reply)

    async def _handle(self, event, context, parts):
        conversation = event.message_received.conversation
        if not parts:
            return USAGE
        if parts[0] == 'status' and len(parts) == 2:
            try:
                task = await context.task_get(parts[1])
            except PluginError as error:
                if error.code == common.NOT_FOUND:
                    return f'task {parts[1]} not found.'
                raise
            return f'task {task.task_id} state={common.ScheduledTaskState.Name(task.state)}'
        if parts[0] == 'cancel' and len(parts) == 2:
            try:
                task = await context.task_cancel(parts[1], _key(event.event_id, 'cancel'))
            except PluginError as error:
                if error.code == common.NOT_FOUND:
                    return f'task {parts[1]} not found.'
                raise
            return f'task {task.task_id} state={common.ScheduledTaskState.Name(task.state)}'
        return await self._schedule(event, context, conversation.id, parts)

    async def _schedule(self, event, context, conversation_id, parts):
        if len(parts) < 2:
            return USAGE
        try:
            seconds = int(parts[0])
        except ValueError:
            return USAGE
        text = ' '.join(parts[1:]).strip()
        if not text:
            return USAGE
        limit = int(self.settings['max_seconds'])
        if not 1 <= seconds <= limit:
            return f'seconds must be between 1 and {limit}.'
        task_id = _key(event.event_id, 'task')
        # Retry the same task intent after a lost response without changing its
        # deadline/fingerprint. The Scheduler remains authoritative for overdue
        # requests; replay never silently moves the reminder into the future.
        run_at = event.occurred_at.ToDatetime(tzinfo=timezone.utc) + timedelta(seconds=seconds)
        reply = actions.ActionEnvelope(target_source=event.source, target=event.subject)
        reply.send_message.conversation.CopyFrom(event.message_received.conversation)
        reply.send_message.message.plain_text = text
        payload = PAYLOAD_PREFIX + reply.SerializeToString(deterministic=True)
        await context.task_create(task_id, conversation_id, payload,
                                  _key(event.event_id, 'create'), run_at=run_at)
        return f'scheduled task {task_id} at {run_at.isoformat()}'

    async def _on_timer(self, event, context):
        trigger = event.timer_triggered
        config = context.config
        instance_id = config.fence.instance_id if config is not None else ''
        if instance_id and trigger.owner_plugin_id != instance_id:
            return
        if not trigger.payload:
            return
        if not trigger.payload.startswith(PAYLOAD_PREFIX):
            raise PluginError(common.INVALID_ARGUMENT)
        try:
            action = actions.ActionEnvelope.FromString(trigger.payload[len(PAYLOAD_PREFIX):])
        except DecodeError:
            raise PluginError(common.INVALID_ARGUMENT) from None
        if (not action.HasField('send_message') or not action.target_source.adapter_id
                or not action.target_source.account_id or not action.target.conversation_id
                or action.send_message.conversation.id != action.target.conversation_id
                or not action.send_message.message.plain_text):
            raise PluginError(common.INVALID_ARGUMENT)
        # The authenticated Core routes this timer to its owning instance. Timer
        # envelopes have no message target; restore only our versioned SDK data.
        action.action_id = 'rem-fire-' + trigger.task_id
        action.idempotency_key = 'rem-fire-' + trigger.task_id
        action.trace_id = event.trace_id
        action.requested_by = PLUGIN_ID
        # Duplicate timers are idempotent at Core; other failures stay visible to
        # the event ACK so the event is retried instead of silently dropped.
        await self._submit_reply(event, context, action)

    async def _reply(self, event, context, text):
        reply = event.message_received
        action = actions.ActionEnvelope(
            action_id=_key(event.event_id, 'reply'),
            idempotency_key=_key(event.event_id, 'reply'),
            trace_id=event.trace_id,
            requested_by=PLUGIN_ID,
            target_source=event.source,
            target=event.subject)
        action.send_message.conversation.CopyFrom(reply.conversation)
        action.send_message.message.plain_text = text
        await self._submit_reply(event, context, action)

    @staticmethod
    async def _submit_reply(event, context, action):
        deadline = event.occurred_at.ToDatetime(tzinfo=timezone.utc) + timedelta(minutes=5)
        action.deadline.FromDatetime(deadline)
        if await reply_pacing.wait_for_reply(action.send_message.message.plain_text, deadline):
            await context.submit_action(action)


def create_plugin():
    return Reminder()
