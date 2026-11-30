import asyncio

import pytest

from app.llm_client import UpstreamError
from app.retry import RetryExecutor


def run(coro):
    return asyncio.run(coro)


def test_retries_until_success():
    calls = []

    async def action():
        calls.append(1)
        if len(calls) < 3:
            raise UpstreamError("暫時失敗", 503)
        return "ok"

    attempts = []
    assert run(RetryExecutor(backoff_sec=0).execute(action, on_attempt=attempts.append)) == "ok"
    assert attempts == [1, 2, 3]


def test_gives_up_after_three_attempts():
    calls = []

    async def action():
        calls.append(1)
        raise UpstreamError("一直失敗", 500)

    with pytest.raises(UpstreamError):
        run(RetryExecutor(backoff_sec=0).execute(action))
    assert len(calls) == 3  # NFR-07：最多 3 次


def test_does_not_retry_client_errors():
    calls = []

    async def action():
        calls.append(1)
        raise UpstreamError("ID 錯誤", 400)

    with pytest.raises(UpstreamError):
        run(RetryExecutor(backoff_sec=0).execute(action))
    assert len(calls) == 1
