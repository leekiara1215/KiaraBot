"""SDK-only example. An uncertain model call needs manual recovery, never replay."""
import hashlib
import json
from asyncio import sleep
from datetime import datetime, timedelta, timezone

from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common
from kiarabot_sdk import Plugin, PluginError
from kiarabot_sdk import desktop_context, reply_pacing

REPLY_PART_LENGTH = 1000
MAX_REPLY_PARTS = 3


def reply_parts(answer):
    for remaining_parts in range(MAX_REPLY_PARTS, 1, -1):
        length = max(REPLY_PART_LENGTH, (len(answer) + remaining_parts - 1) // remaining_parts)
        if len(answer) <= length:
            break
        start = length // 2
        boundary = answer.rfind('\n', start, length)
        if boundary < 0:
            boundary = answer.rfind(' ', start, length)
        if boundary >= 0:
            length = boundary + 1
        yield answer[:length]
        answer = answer[length:]
    if answer:
        yield answer


async def existing_part(context, key):
    try:
        return await context.query_action(idempotency_key=key)
    except PluginError as error:
        if error.code != common.NOT_FOUND:
            raise
        return None


async def confirm_part(context, result, key, deadline):
    until = min(deadline, datetime.now(timezone.utc) + timedelta(seconds=15))
    while result.status == actions.ACCEPTED:
        if datetime.now(timezone.utc) >= until:
            raise PluginError(common.TIMEOUT, True)
        await sleep(1)
        result = await context.query_action(idempotency_key=key)
    return result.status == actions.SUCCEEDED


class AiReply(Plugin):
    def __init__(self):
        self.model = 'default'
        self.auto_reply = False
        self.self_user_id = ''
        self.self_user_ids = frozenset()
        self.context_endpoint = ''

    async def on_config(self, config, context):
        endpoint = (config.values['desktop_context'] if 'desktop_context' in config.values
                    else self.context_endpoint)
        if not desktop_context.valid_endpoint(endpoint):
            raise PluginError(common.INVALID_ARGUMENT)
        model = config.values['model'] if 'model' in config.values else self.model
        auto_reply = (config.values['auto_reply'] if 'auto_reply' in config.values
                      else self.auto_reply)
        self_user_id = (config.values['self_user_id'] if 'self_user_id' in config.values
                        else self.self_user_id)
        self_user_ids = self.self_user_ids
        if 'self_user_ids' in config.values:
            raw_ids = config.values['self_user_ids']
            if not isinstance(raw_ids, str) or len(raw_ids) > 2645:
                raise PluginError(common.INVALID_ARGUMENT)
            self_user_ids = frozenset(raw_ids.split(',')) if raw_ids else frozenset()
            if any(not value.isascii() or not value.isdecimal() or not 5 <= len(value) <= 20
                   for value in self_user_ids):
                raise PluginError(common.INVALID_ARGUMENT)
        if (not isinstance(model, str) or not model or len(model) > 128 or
                not isinstance(auto_reply, bool) or not isinstance(self_user_id, str) or
                len(self_user_id) > 128 or any(character.isspace() for character in self_user_id)):
            raise PluginError(common.INVALID_ARGUMENT)
        # Apply a validated snapshot together: a rejected mode never changes the model or self id.
        self.model, self.auto_reply, self.self_user_id = model, auto_reply, self_user_id
        self.self_user_ids = self_user_ids
        self.context_endpoint = endpoint

    async def on_event(self, event, context):
        if not event.HasField('message_received'):
            return
        message = event.message_received
        if message.sender_id and (message.sender_id in self.self_user_ids or
                                  message.sender_id in (self.self_user_id, event.source.account_id)):
            return
        if message.conversation.type not in (common.ConversationRef.PRIVATE,
                                              common.ConversationRef.GROUP):
            return
        text = message.message.plain_text.strip()
        if not text:
            return
        command = text.split(maxsplit=1)
        if command[0] == '/ai':
            if len(command) != 2:
                return
            prompt = command[1]
        elif not self.auto_reply or text.startswith('/'):
            # Leave other plugins' slash commands alone, including reminder management.
            return
        else:
            prompt = text
        key = 'ai-' + hashlib.sha256(event.event_id.encode()).hexdigest()
        endpoint = self.context_endpoint
        try:
            saved = await context.storage_get(key)
        except PluginError as error:
            if error.code != common.NOT_FOUND:
                raise
            prepared = (await desktop_context.exchange(endpoint, event, 'prepare', prompt=prompt)
                        if endpoint else None)
            messages = prepared['messages'] if prepared else []
            messages.append({'role': 'user', 'text': prompt})
            await context.storage_set(key, b'', key + '-start')
            response = await context.model_chat(self.model, messages, timeout=30)
            if not response.text:
                return
            saved = response.text.encode()
            if prepared:
                saved = b'\0ctx:' + json.dumps([prepared['persona'], response.text],
                                               ensure_ascii=False).encode()
            await context.storage_set(key, saved, key + '-answer')
        if not saved:
            return  # Prior request is ambiguous; do not bill the model twice.
        persona, answer = (json.loads(saved[5:]) if saved.startswith(b'\0ctx:') else (None, saved.decode()))
        deadline = event.occurred_at.ToDatetime(tzinfo=timezone.utc) + timedelta(minutes=5)
        parts = tuple(reply_parts(answer))
        for index, part in enumerate(parts):
            identifier = key if index == 0 else f'{key}-{index + 1}'
            action_key = identifier + '-reply'
            result = await existing_part(context, action_key) if len(parts) > 1 else None
            if result is None:
                if not await reply_pacing.wait_for_reply(part, deadline, first=index == 0):
                    return
                result = await self.submit_part(context, event, identifier, action_key, deadline, part)
            if index + 1 < len(parts) and not await confirm_part(context, result, action_key, deadline):
                return
        if endpoint and persona:
            await desktop_context.exchange(endpoint, event, 'commit', prompt=prompt,
                                           persona=persona, answer=answer)

    @staticmethod
    async def submit_part(context, event, identifier, action_key, deadline, part):
        action = actions.ActionEnvelope(
            action_id=identifier, idempotency_key=action_key,
            trace_id=event.trace_id, requested_by='ai-reply', target_source=event.source,
            target=event.subject)
        action.deadline.FromDatetime(deadline)
        action.send_message.conversation.CopyFrom(event.message_received.conversation)
        action.send_message.message.plain_text = part
        return await context.submit_action(action)


def create_plugin():
    return AiReply()
