"""Text pacing used by the bundled reply plugins."""

from asyncio import sleep
from datetime import datetime, timezone
from random import uniform


def typing_delay(text):
    characters = sum(not character.isspace() for character in text)
    return min(6.0, max(1.0, characters * 0.08))


async def wait_for_reply(text, deadline, *, first=True, now=None):
    """Wait before submitting one reply part and report if it can still be submitted."""
    clock = now or (lambda: datetime.now(timezone.utc))
    delay = typing_delay(text)
    if first:
        delay += uniform(0.0, 30.0)
    if (deadline - clock()).total_seconds() <= delay:
        return False
    await sleep(delay)
    return clock() < deadline
