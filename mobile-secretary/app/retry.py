"""RetryExecutor：外部服務呼叫失敗時自動重試，最多 3 次（NFR-07）。

LINE、行事曆用這個類別；ASR／LLM 在 llm_client.with_retry 另外加了「分流」（間隔、伺服器忙碌時整體暫停），
因為學校的模型伺服器比較容易被灌爆。兩者遵守同一個規則：4xx（金鑰錯、參數錯）不重試，網路斷線與 429／5xx 才重試。
"""
import asyncio
from typing import Awaitable, Callable, TypeVar

import httpx

from . import config
from .llm_client import UpstreamError

T = TypeVar("T")


def is_retryable(e: BaseException) -> bool:
    if isinstance(e, UpstreamError):
        return e.retryable
    return isinstance(e, (httpx.TransportError, OSError, asyncio.TimeoutError))


class RetryExecutor:
    def __init__(self, max_attempts: int | None = None, backoff_sec: float = 2.0) -> None:
        self.max_attempts = max_attempts or config.MAX_ATTEMPTS
        self.backoff_sec = backoff_sec

    async def execute(self, action: Callable[[], Awaitable[T]],
                      on_attempt: Callable[[int], None] | None = None) -> T:
        for attempt in range(1, self.max_attempts + 1):
            if on_attempt:
                on_attempt(attempt)
            try:
                return await action()
            except Exception as e:  # noqa: BLE001
                if attempt >= self.max_attempts or not is_retryable(e):
                    raise
                await asyncio.sleep(self.backoff_sec * (2 ** (attempt - 1)))
        raise RuntimeError("unreachable")
