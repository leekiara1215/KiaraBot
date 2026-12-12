"""Durable AI reply rounds driven by Scheduler wakeups."""

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from weakref import WeakValueDictionary

from kiarabot.v1 import actions_pb2 as actions, common_pb2 as common, events_pb2 as events
from kiarabot_sdk import PluginError, reply_pacing

LOGGER = logging.getLogger(__name__)
QUIET_SECONDS = 2.5
MAX_ROUND_SECONDS = 210
MAX_MESSAGES = 48
MAX_INCOMING_BYTES = 10000
FIRST_ACK_SECONDS = 16
ACK_INTERVAL_SECONDS = 22
WAKE_SECONDS = 2.5
EMOTION = re.compile(r'难受|委屈|失望|心烦|焦虑|烦死|崩溃|受不了|很累|哭了')
SCOPE_KEY = re.compile(r'ai-round-[a-f0-9]{32}')


def timestamp(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def scope_key(event):
    message = event.message_received
    conversation = message.conversation
    sender = ((message.sender_id or event.event_id)
              if conversation.type == common.ConversationRef.GROUP else '')
    return 'ai-round-' + fingerprint(json.dumps([
        event.source.adapter_id, event.source.account_id, conversation.type, conversation.id, sender,
    ], ensure_ascii=False))


def remember_route(event):
    route = events.EventEnvelope(event_id=event.event_id, trace_id=event.trace_id,
                                 source=event.source, subject=event.subject)
    route.message_received.conversation.CopyFrom(event.message_received.conversation)
    return base64.b64encode(route.SerializeToString()).decode()


def read_route(round_):
    return events.EventEnvelope.FromString(base64.b64decode(round_['route']))


def followup_text(round_):
    if not round_['acks'] and any(EMOTION.search(text) for text in round_['messages']):
        return '听起来这件事让你挺不好受的，我在听。'
    return '我在听，你慢慢说。' if not round_['acks'] else '嗯，我还在，你可以接着说。'


class ReplyRounds:
    def __init__(self, draft, send, commit, enabled, *, clock=time.time):
        self.draft = draft
        self.send = send
        self.commit = commit
        self.enabled = enabled
        self.clock = clock
        self.locks = WeakValueDictionary()
        self.workers = {}

    def lock(self, key):
        lock = self.locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self.locks[key] = lock
        return lock

    @staticmethod
    async def load(context, key):
        try:
            return json.loads(await context.storage_get(key))
        except PluginError as error:
            if error.code != common.NOT_FOUND:
                raise
            return {'sequence': 0, 'seen': [], 'rounds': [], 'wake': None}

    async def save(self, context, key, state):
        state['sequence'] += 1
        value = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
        await context.storage_set(key, value.encode(), 'ai-state-' + fingerprint(key + value),
                                  expires_at=timestamp(state['expires']))

    def set_wake(self, state, now, at=None):
        active = state['rounds'][0]
        identity = fingerprint(active['id'] + '-' + str(state['sequence']))
        state['wake'] = {'id': 'ai-wake-' + identity,
                         'at': max(now + 0.75, at) if at is not None else now + WAKE_SECONDS}

    @staticmethod
    def delivery_due(round_, text, now):
        base = reply_pacing.typing_delay(text)
        if round_['last_sent'] is not None:
            return round_['last_sent'] + base
        origin = round_['first_ready'] if round_['first_ready'] is not None else now
        return origin + base + round_['random']

    def next_wake(self, round_, now):
        expiry = round_['last'] + MAX_ROUND_SECONDS
        if round_['retry_at'] > now and not round_['pending']:
            return min(expiry, round_['retry_at'])
        draft = round_['draft']
        index = len(round_['sent'])
        if (not round_['pending'] and draft and draft['revision'] == round_['revision'] and
                index < len(draft['parts'])):
            return min(expiry, max(now + WAKE_SECONDS, self.delivery_due(round_, draft['parts'][index], now)))
        return min(expiry, now + WAKE_SECONDS)

    async def schedule(self, context, key, state):
        for attempt in range(2):
            wake = state['wake']
            route = read_route(state['rounds'][0])
            try:
                await context.task_create(
                    wake['id'], route.message_received.conversation.id, key.encode(),
                    wake['id'], run_at=timestamp(wake['at']))
                return
            except PluginError as error:
                if (attempt or error.code != common.INVALID_ARGUMENT or
                        wake['at'] > self.clock()):
                    raise
                # A write without a receipt may have lost its original time window.
                self.set_wake(state, self.clock())
                await self.save(context, key, state)

    async def receive(self, event, context, prompt, explicit, *, acknowledgement=False):
        key = scope_key(event)
        async with self.lock(key):
            now = self.clock()
            if event.occurred_at.ToDatetime(tzinfo=timezone.utc).timestamp() + 300 <= now:
                return
            state = await self.load(context, key)
            rounds = state['rounds']
            round_ = rounds[-1] if rounds else None
            if acknowledgement and (not round_ or round_['frozen']):
                return
            seen = fingerprint(event.event_id)
            if seen not in state['seen']:
                state['expires'] = now + 900
                state['seen'] = [*state['seen'][-95:], seen]
                text = prompt.encode()[:MAX_INCOMING_BYTES].decode(errors='ignore')
                if not round_ or round_['frozen']:
                    round_ = {
                        'id': 'ai-' + fingerprint(key + event.event_id),
                        'route': remember_route(event), 'start': now, 'last': now,
                        'random': reply_pacing.uniform(0.0, 30.0), 'first_ready': None,
                        'revision': 0, 'messages': [], 'explicit': False,
                        'draft': None, 'drafting': None, 'acks': [], 'sent': [],
                        'last_sent': None, 'pending': None, 'retry_at': 0,
                        'frozen': False,
                    }
                    rounds.append(round_)
                # Keep the latest text bounded so one busy conversation cannot exhaust instance storage.
                round_['messages'].append(text)
                round_['messages'] = round_['messages'][-MAX_MESSAGES:]
                while sum(len(item.encode()) for item in round_['messages']) > MAX_INCOMING_BYTES:
                    round_['messages'].pop(0)
                if not acknowledgement:
                    round_['last'] = now
                round_['revision'] += 1
                round_['explicit'] |= explicit
                if (state['wake'] is None or
                        (round_ is rounds[0] and not round_['frozen'] and
                         state['wake']['at'] > now + WAKE_SECONDS + 1)):
                    self.set_wake(state, now)
                await self.save(context, key, state)
            if state['wake'] is not None:
                await self.schedule(context, key, state)

    async def timer(self, event, context):
        trigger = event.timer_triggered
        config = context.config
        if config is not None and config.fence.instance_id != trigger.owner_plugin_id:
            return
        try:
            key = trigger.payload.decode('ascii')
        except UnicodeDecodeError:
            return
        if not SCOPE_KEY.fullmatch(key):
            return
        async with self.lock(key):
            state = await self.load(context, key)
            if not state['wake']:
                return
            if trigger.task_id == state['wake']['id']:
                now = self.clock()
                self.set_wake(state, now, self.next_wake(state['rounds'][0], now))
                await self.save(context, key, state)
            # Persist and schedule a successor before ACK, even on delivery replay.
            await self.schedule(context, key, state)
        if key not in self.workers:
            self.workers[key] = asyncio.create_task(self.work(context, key))

    async def work(self, context, key):
        try:
            await self.advance(context, key)
        except PluginError as error:
            LOGGER.warning('operation=reply_round error_code=%s', common.ErrorCode.Name(error.code))
        except Exception:
            LOGGER.error('operation=reply_round error_code=INTERNAL')
        finally:
            self.workers.pop(key, None)

    async def stop(self):
        active = tuple(self.workers.values())
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)

    async def advance(self, context, key):
        async with self.lock(key):
            state = await self.load(context, key)
            if not state['rounds']:
                return
            round_ = state['rounds'][0]
            now = self.clock()
            route = read_route(round_)
            if now >= round_['last'] + MAX_ROUND_SECONDS:
                await self.finish(context, key, state, round_, route)
                return
            if not round_['explicit'] and not self.enabled() and not round_['frozen']:
                await self.finish(context, key, state, round_, route)
                return
            if round_['pending']:
                await self.advance_delivery(context, key, state, round_, route, now)
                return
            if round_['retry_at'] > now:
                return
            draft = round_['draft']
            quiet = round_['frozen'] or now - round_['last'] >= QUIET_SECONDS
            if not quiet:
                if (route.message_received.conversation.type == common.ConversationRef.PRIVATE
                        and round_['revision'] >= 3 and len(round_['acks']) < 2
                        and now - round_['start'] >= FIRST_ACK_SECONDS
                        and (round_['last_sent'] is None or
                             now - round_['last_sent'] >= ACK_INTERVAL_SECONDS)):
                    await self.reserve(context, key, state, round_, route, followup_text(round_), 'ack', now)
                return
            revision = round_['revision']
            if draft and draft['revision'] == revision:
                if len(round_['sent']) == len(draft['parts']):
                    await self.finish(context, key, state, round_, route)
                else:
                    await self.reserve(context, key, state, round_, route,
                                       draft['parts'][len(round_['sent'])], 'formal', now)
                return
            if round_['drafting'] == revision:
                # A previous process may already have called the model for this exact revision.
                if now - round_['draft_started'] >= 40:
                    await self.finish(context, key, state, round_, route)
                return
            round_['drafting'] = revision
            round_['draft_started'] = now
            await self.save(context, key, state)

        plan = None
        retry_at = None
        try:
            plan = await self.draft(context, route, round_)
        except PluginError as error:
            if error.code == common.RATE_LIMITED and error.retryable:
                retry_at = self.clock() + 10
            LOGGER.warning('operation=reply_draft error_code=%s', common.ErrorCode.Name(error.code))
        async with self.lock(key):
            state = await self.load(context, key)
            if not state['rounds']:
                return
            current = state['rounds'][0]
            if current['id'] != round_['id'] or current['revision'] != revision:
                return
            if retry_at is not None:
                current['drafting'] = None
                current['retry_at'] = retry_at
            else:
                current['draft'] = {'revision': revision, **(plan or {'persona': None, 'parts': []})}
                if current['draft']['parts'] and current['first_ready'] is None:
                    current['first_ready'] = self.clock()
            await self.save(context, key, state)

    async def reserve(self, context, key, state, round_, route, text, kind, now):
        if round_['last_sent'] is None and round_['first_ready'] is None:
            round_['first_ready'] = now
            await self.save(context, key, state)
        if now < self.delivery_due(round_, text, now):
            return
        index = len(round_['acks'] if kind == 'ack' else round_['sent'])
        identifier = f"{round_['id']}-{kind}-{round_['revision']}-{index}"
        round_['pending'] = {'id': identifier, 'text': text, 'kind': kind,
                             'deadline': round_['last'] + MAX_ROUND_SECONDS}
        if kind == 'formal':
            round_['frozen'] = True
        await self.save(context, key, state)
        await self.advance_delivery(context, key, state, round_, route, now)

    async def advance_delivery(self, context, key, state, round_, route, now):
        pending = round_['pending']
        action_key = pending['id'] + '-reply'
        try:
            result = await context.query_action(idempotency_key=action_key)
        except PluginError as error:
            if error.code != common.NOT_FOUND:
                raise
            try:
                result = await self.send(context, route, pending['id'], action_key,
                                         timestamp(pending['deadline']), pending['text'])
            except PluginError as rejected:
                if rejected.code != common.RATE_LIMITED or not rejected.retryable:
                    raise
                # The quota rejection did not accept the action. Keep the round editable.
                round_['pending'] = None
                round_['frozen'] = bool(round_['sent'])
                round_['retry_at'] = now + 10
                await self.save(context, key, state)
                return
        if result.status == actions.ACCEPTED:
            return
        round_['pending'] = None
        if result.status == actions.SUCCEEDED:
            output = round_['acks'] if pending['kind'] == 'ack' else round_['sent']
            output.append(pending['text'])
            round_['last_sent'] = now
        elif pending['kind'] == 'formal':
            await self.finish(context, key, state, round_, route)
            return
        else:
            round_['retry_at'] = now + ACK_INTERVAL_SECONDS
        await self.save(context, key, state)

    async def finish(self, context, key, state, round_, route):
        await self.commit(context, route, round_)
        state['rounds'].pop(0)
        if not state['rounds']:
            state['wake'] = None
        await self.save(context, key, state)
