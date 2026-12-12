"""Optional desktop-local context transport for the bundled AI reply plugin."""
import asyncio
import json
import re

from kiarabot.v1 import common_pb2 as common
from kiarabot_sdk import PluginError


def valid_endpoint(endpoint):
    return isinstance(endpoint, str) and (endpoint == '' or re.fullmatch(
        r'/tmp/kiarabot-context-[0-9]+/[0-9a-f]{24}\.sock', endpoint) is not None)


async def exchange(endpoint, event, operation, *, prompt, persona=None, answer=None, incoming=None):
    conversation = event.message_received.conversation
    payload = {
        'operation': operation, 'account': event.source.account_id,
        'kind': common.ConversationRef.Type.Name(conversation.type),
        'conversation': conversation.id, 'event_id': event.event_id,
        'prompt': prompt[:8192],
    }
    if persona is not None:
        payload.update(persona=persona, answer=answer[:280])
    if incoming is not None:
        payload['incoming'] = incoming

    async def request():
        reader, writer = await asyncio.open_unix_connection(endpoint, limit=65536)
        try:
            writer.write(json.dumps(payload, ensure_ascii=False).encode() + b'\n')
            await writer.drain()
            response = json.loads(await reader.readline())
            if not response['ok']:
                raise PluginError(common.UPSTREAM_UNAVAILABLE)
            return response['data']
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        return await asyncio.wait_for(request(), timeout=5)
    except (OSError, TimeoutError, ValueError, KeyError, TypeError):
        raise PluginError(common.UPSTREAM_UNAVAILABLE) from None
