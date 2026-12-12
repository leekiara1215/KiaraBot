"""SDK-only example. An uncertain model call needs manual recovery, never replay."""
import re
import uuid

from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common
from kiarabot_sdk import Plugin, PluginError
from kiarabot_sdk import desktop_context

from reply_rounds import ReplyRounds, fingerprint

REPLY_PART_LENGTH = 1000
MAX_REPLY_PARTS = 3
NO_REPLY = '[[KIARABOT_NO_REPLY]]'
ACKNOWLEDGEMENTS = frozenset({
    '嗯', '嗯嗯', '哦', '噢', '哦哦', '好', '好的', '好哒', '是的', '对', '对的',
    '收到', '知道了', '明白了', '了解', '哈哈', '哈哈哈', '呵呵', 'ok', 'okay', 'lol',
})
CODE_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
REPLY_FORMAT = ('用简短自然的聊天语气回答。通常一条就够了；有多个独立要点时，'
                '用空行分隔成最多三条可独立发送的消息。直接输出消息正文。'
                '把连续来信作为一轮理解。同一件事的补充合起来答，有不同的请求时分别回答。'
                '留意对方最后补充或更正的信息。')
AUTO_REPLY_RULE = ('只在回应能推动对话时回复，例如对方在提问、提出请求、表达需要回应的感受，'
                   '或明确希望你接话。简短附和、表情及已经结束的话题可以保持安静。'
                   f'如果不需要回复，只输出 {NO_REPLY}。')


def long_reply_parts(answer):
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


def reply_parts(answer):
    answer = answer.strip()
    parts = []
    lines = []
    fence = ''
    saw_code_fence = False
    for line in answer.splitlines(keepends=True):
        marker = CODE_FENCE.match(line.rstrip('\r\n'))
        if marker:
            token, suffix = marker.groups()
            if not fence:
                fence = token
                saw_code_fence = True
            elif token.startswith(fence) and not suffix.strip():
                fence = ''
        if not fence and not line.strip() and len(parts) < MAX_REPLY_PARTS - 1:
            if lines:
                parts.append(''.join(lines).strip())
                lines = []
        else:
            lines.append(line)
    if parts or saw_code_fence:
        return (*parts, ''.join(lines).strip())
    return tuple(long_reply_parts(answer))


class AiReply(Plugin):
    def __init__(self):
        self.model = 'default'
        self.auto_reply = False
        self.self_user_id = ''
        self.self_user_ids = frozenset()
        self.context_endpoint = ''
        self.rounds = ReplyRounds(self.draft, self.submit_part, self.commit, lambda: self.auto_reply)

    async def on_stop(self, reason):
        await self.rounds.stop()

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
        if event.HasField('timer_triggered'):
            await self.rounds.timer(event, context)
            return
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
        explicit = command[0] == '/ai'
        acknowledgement = False
        if explicit:
            if len(command) != 2:
                return
            prompt = command[1]
        elif not self.auto_reply or text.startswith('/'):
            # Leave other plugins' slash commands alone, including reminder management.
            return
        else:
            if not any(char.isalnum() for char in text):
                return
            acknowledgement = text.strip('。.!！,，…~～ \t\n').casefold() in ACKNOWLEDGEMENTS
            prompt = text
        await self.rounds.receive(event, context, prompt, explicit, acknowledgement=acknowledgement)

    async def draft(self, context, event, round_):
        prompt = '\n'.join(round_['messages'])
        endpoint = self.context_endpoint
        prepared = (await desktop_context.exchange(endpoint, event, 'prepare', prompt=prompt)
                    if endpoint else None)
        instructions = REPLY_FORMAT
        if not round_['explicit']:
            instructions += '\n' + AUTO_REPLY_RULE
            if event.message_received.conversation.type == common.ConversationRef.GROUP:
                instructions += '\n这是群聊，请让其他成员之间的对话自然进行。'
        if round_['acks']:
            instructions += '\n你在本轮已经接话：' + ' '.join(round_['acks'])
            instructions += '直接回应后来收齐的内容，避免重复接话。'
        messages = prepared['messages'] if prepared else []
        system = {'role': 'system', 'text': messages[0]['text'] + '\n\n' + instructions
                  if messages else instructions}
        messages = [system, *messages[1:], {'role': 'user', 'text': prompt}]
        call_id = str(uuid.UUID(hex=fingerprint(f"{round_['id']}-{round_['revision']}"), version=4))
        response = await context.model_chat(self.model, messages, timeout=30, logical_call_id=call_id)
        answer = response.text.strip()
        parts = () if not round_['explicit'] and answer == NO_REPLY else reply_parts(answer)
        return {'persona': prepared['persona'] if prepared else None,
                'parts': [part.encode()[:6000].decode(errors='ignore') for part in parts]}

    async def commit(self, context, event, round_):
        plan = round_['draft']
        if self.context_endpoint and plan and plan['persona']:
            await desktop_context.exchange(self.context_endpoint, event, 'commit',
                                           prompt='\n'.join(round_['messages']),
                                           persona=plan['persona'],
                                           answer='\n\n'.join(round_['acks'] + round_['sent']),
                                           incoming=round_['messages'])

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
