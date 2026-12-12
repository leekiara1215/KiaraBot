import pytest

from kiarabot_sdk import reply_pacing


@pytest.fixture(autouse=True)
def no_real_reply_delay(monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr(reply_pacing, 'sleep', no_sleep)
    monkeypatch.setattr(reply_pacing, 'uniform', lambda low, high: 0.0)
