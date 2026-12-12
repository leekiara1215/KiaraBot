"""Text pacing used by the bundled reply plugins."""

from asyncio import sleep
from datetime import datetime, timezone
from random import uniform


async def wait_for_reply(text, deadline, *, first=True, now=None):
    """Wait before submitting one reply part and report if it can still be submitted."""
    clock = now or (lambda: datetime.now(timezone.utc))
    characters = sum(not character.isspace() for character in text)
    delay = min(6.0, max(1.0, characters * 0.08))
    if first:
        delay += uniform(0.0, 30.0)
    if (deadline - clock()).total_seconds() <= delay:
        return False
    await sleep(delay)
    return clock() < deadline
