"""呼叫 IAI 平台（OpenAI 相容 API）的轉接器。

對應作業 4 設計類別：
- transcribe()  ≈ IAIAsrAdapter（SpeechRecognizer）
- chat()/chat_stream() ≈ LlmAdapter（Summarizer）
- with_retry()  ≈ RetryExecutor（API 錯誤最多 3 次，NFR-07；網路斷線另外多重試）
"""
import asyncio
import json
import mimetypes
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable, TypeVar

import httpx

from . import config, mock

T = TypeVar("T")


class UpstreamError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status

    @property
    def retryable(self) -> bool:
        # 4xx（金鑰錯、檔案太大、格式不支援）重試也沒用；408/429 例外
        return not (400 <= self.status < 500) or self.status in (408, 429)


def _is_network(e: BaseException) -> bool:
    return isinstance(e, (httpx.TransportError, OSError))


OVERLOAD_STATUS = (429, 500, 502, 503, 504)


def is_overload(e: BaseException) -> bool:
    """模型伺服器忙碌或暫時故障（可以等一下再試）。"""
    return isinstance(e, UpstreamError) and e.status in OVERLOAD_STATUS


def is_transient(e: BaseException) -> bool:
    return _is_network(e) or is_overload(e)


def is_transient_final(e: BaseException) -> bool:
    """重試用完後丟出的錯誤是不是「伺服器忙碌／連不上」這一類（換備用模型可能有救）。"""
    return is_transient(e) or (isinstance(e, UpstreamError) and e.status == 0)


# 伺服器忙碌／成功時的通知（保留給需要的模組使用）
overload_listeners: list[Callable[[], None]] = []
success_listeners: list[Callable[[], None]] = []


def friendly_error(e: BaseException) -> str:
    if _is_network(e):
        return (f"連不到 IAI 平台（{e.__class__.__name__}: {e}）。"
                "可能是網路或 VPN 暫時斷線，確認可以連到學校網站後按「重新處理」，已完成的部分會保留")
    if is_overload(e):
        return f"{e}。學校的模型伺服器可能很忙，已完成的部分都有保存，可以稍後按「重新處理」"
    return str(e) or e.__class__.__name__


class Throttle:
    """分流閥：同一類請求之間至少間隔 interval 秒；伺服器回忙碌（429/5xx）時全部暫停一段時間，
    暫停時間 20 → 40 → 80 → 120 秒逐次拉長，成功後恢復。避免一次把請求灌進學校的雲端。"""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.next_start = 0.0
        self.pause_until = 0.0
        self.cooldown = 0.0
        self._lock: asyncio.Lock | None = None

    async def wait(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:  # 一個一個放行，每次放行後重新計時
            while True:
                delay = max(self.pause_until, self.next_start) - time.monotonic()
                if delay <= 0:
                    break
                await asyncio.sleep(min(delay, 5))
            self.next_start = time.monotonic() + self.interval

    def overload(self) -> None:
        now = time.monotonic()
        if now < self.pause_until:  # 已經在暫停中，同一波錯誤不重複加長
            return
        self.cooldown = min(config.COOLDOWN_MAX, max(config.COOLDOWN_BASE, self.cooldown * 2))
        self.pause_until = now + self.cooldown

    def ok(self) -> None:
        self.cooldown = 0.0

    def paused_for(self) -> int:
        return max(0, int(self.pause_until - time.monotonic()))


THROTTLES = {"asr": Throttle(config.ASR_INTERVAL), "llm": Throttle(config.LLM_INTERVAL)}


async def with_retry(fn: Callable[[], Awaitable[T]], attempts: int | None = None, base_delay: float = 2.0,
                     kind: str = "llm") -> T:
    """API 錯誤重試 MAX_ATTEMPTS 次；網路斷線或伺服器忙碌重試 NETWORK_ATTEMPTS 次。
    每次送出前都要經過分流閥（Throttle）排隊。"""
    attempts = attempts or config.MAX_ATTEMPTS
    throttle = THROTTLES[kind]
    tries = 0
    while True:
        await throttle.wait()
        try:
            result = await fn()
            throttle.ok()
            for cb in success_listeners:
                cb()
            return result
        except Exception as e:  # noqa: BLE001
            if isinstance(e, UpstreamError) and not e.retryable:
                raise
            tries += 1
            if is_overload(e):
                throttle.overload()  # 伺服器忙：所有同類請求一起暫停，下一次 wait() 會等
                for cb in overload_listeners:
                    cb()
            limit = max(attempts, config.NETWORK_ATTEMPTS) if is_transient(e) else attempts
            if tries >= limit:
                if _is_network(e):
                    raise UpstreamError(friendly_error(e)) from e
                raise
            if not is_overload(e):
                await asyncio.sleep(min(30.0, base_delay * (2 ** (tries - 1))))


# 整個程式共用一個連線池：連線會重複使用（keep-alive），不用每個請求都重新查 DNS、重新握手，
# 比較快，也比較不會遇到 getaddrinfo failed 這類瞬斷
_shared: dict[str, httpx.AsyncClient] = {}


def _get_client() -> httpx.AsyncClient:
    c = _shared.get("c")
    if c is None or c.is_closed:
        headers = {"Authorization": f"Bearer {config.API_KEY}"} if config.API_KEY else {}
        c = httpx.AsyncClient(
            base_url=config.BASE_URL,
            headers=headers,
            timeout=httpx.Timeout(config.REQUEST_TIMEOUT, connect=20),
            verify=config.VERIFY_SSL,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=120),
        )
        _shared["c"] = c
    return c


def get_ext_client() -> httpx.AsyncClient:
    """給 LINE、Google 等外部服務用的連線池：不帶 iAI 的金鑰，避免金鑰被送到別的網站。"""
    c = _shared.get("ext")
    if c is None or c.is_closed:
        c = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15), verify=config.VERIFY_SSL)
        _shared["ext"] = c
    return c


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    yield _get_client()


async def aclose() -> None:
    for key in ("c", "ext"):
        c = _shared.pop(key, None)
        if c is not None:
            await c.aclose()


def _check(r: httpx.Response) -> None:
    if r.status_code >= 400:
        if r.status_code == 413:
            raise UpstreamError("API 回應 413：檔案超過伺服器上傳上限", 413)
        text = r.text
        if r.status_code in OVERLOAD_STATUS and ("<html" in text.lower() or "Gateway" in text or "Unavailable" in text):
            reason = {429: "請求太多", 502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout"}.get(r.status_code, "Server Error")
            raise UpstreamError(f"API 回應 {r.status_code}：模型伺服器暫時故障或忙碌（{reason}）", r.status_code)
        body = text[:300].replace("\n", " ")
        raise UpstreamError(f"API 回應 {r.status_code}：{body}", r.status_code)


# ---------- 去除 Qwen3 的 <think> 思考內容 ----------

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def strip_think(text: str) -> str:
    text = _THINK_RE.sub("", text)
    if "</think>" in text:  # 有些模板只輸出結尾標籤
        text = text.split("</think>", 1)[1]
    return text.strip()


class ThinkFilter:
    """串流時即時濾掉 <think>…</think>。"""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.buf = ""
        self.inside = False
        self.started = False

    @staticmethod
    def _partial(buf: str, tag: str) -> int:
        for k in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:k]):
                return k
        return 0

    def feed(self, s: str) -> str:
        self.buf += s
        out = ""
        while True:
            if self.inside:
                i = self.buf.find(self.CLOSE)
                if i < 0:
                    self.buf = self.buf[-len(self.CLOSE):]
                    break
                self.buf = self.buf[i + len(self.CLOSE):]
                self.inside = False
            else:
                i = self.buf.find(self.OPEN)
                if i < 0:
                    k = self._partial(self.buf, self.OPEN)
                    out += self.buf[: len(self.buf) - k]
                    self.buf = self.buf[len(self.buf) - k:]
                    break
                out += self.buf[:i]
                self.buf = self.buf[i + len(self.OPEN):]
                self.inside = True
        if not self.started:
            out = out.lstrip()
            self.started = bool(out)
        return out

    def flush(self) -> str:
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest


# ---------- 語音轉文字 ----------

_asr_prompt_ok = {"ok": True}  # 伺服器若不接受 prompt 參數，就記住不再送


async def transcribe(path: Path, prompt: str = "") -> str:
    """prompt：專有名詞提示（Whisper／Qwen3-ASR 都能用來提高人名、術語的辨識率，伺服器不支援時會自動略過）。"""
    if config.MOCK:
        return await mock.transcribe(path)
    prompt = prompt.strip()[: config.ASR_PROMPT_CHARS] if config.ASR_USE_PROMPT else ""

    async def call() -> str:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = {"model": config.ASR_MODEL, "response_format": "json"}
        if config.ASR_LANGUAGE:
            data["language"] = config.ASR_LANGUAGE
        send_prompt = bool(prompt) and _asr_prompt_ok["ok"]
        if send_prompt:
            data["prompt"] = prompt
        async with _client() as c:
            with path.open("rb") as f:
                r = await c.post("/audio/transcriptions", data=data, files={"file": (path.name, f, mime)})
            if r.status_code == 400 and send_prompt and "audio" not in r.text.lower():
                _asr_prompt_ok["ok"] = False  # 伺服器不接受 prompt，改成不帶
                data.pop("prompt", None)
                with path.open("rb") as f:
                    r = await c.post("/audio/transcriptions", data=data, files={"file": (path.name, f, mime)})
        _check(r)
        try:
            j = r.json()
            text = (j.get("text") if isinstance(j, dict) else str(j)) or ""
        except json.JSONDecodeError:
            text = r.text
        return re.sub(r"^language\s+\w+\s*<asr_text>", "", text.strip())  # 部分 Qwen3-ASR 伺服器會帶語言前綴

    return (await with_retry(call, kind="asr")).strip()


# ---------- 對話 ----------

_thinking = {"send_flag": config.DISABLE_THINKING in ("1", "auto"), "checked": config.DISABLE_THINKING != "auto"}


def _chat_body(model: str, messages: list[dict], stream: bool, temperature: float) -> dict:
    body = {"model": model, "messages": messages, "stream": stream, "temperature": temperature}
    if _thinking["send_flag"]:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    body.update(config.EXTRA_CHAT_BODY)
    return body


async def chat(messages: list[dict], model: str | None = None, temperature: float = 0.2) -> str:
    if config.MOCK:
        return await mock.chat(messages)
    model = model or config.CHAT_MODEL

    async def call() -> str:
        async with _client() as c:
            body = _chat_body(model, messages, False, temperature)
            r = await c.post("/chat/completions", json=body)
            if r.status_code == 400 and "chat_template_kwargs" in body and config.DISABLE_THINKING == "auto":
                _thinking["send_flag"] = False  # 伺服器不認得關閉思考的參數，改回一般請求並記住
                r = await c.post("/chat/completions", json=_chat_body(model, messages, False, temperature))
        _check(r)
        _thinking["checked"] = True
        j = r.json()
        return strip_think(j["choices"][0]["message"].get("content") or "")

    return await with_retry(call)


async def chat_stream(messages: list[dict], model: str | None = None, temperature: float = 0.5) -> AsyncIterator[str]:
    if config.MOCK:
        async for d in mock.chat_stream(messages):
            yield d
        return
    model = model or config.CHAT_MODEL
    filt = ThinkFilter()
    if not _thinking["checked"]:
        await chat([{"role": "user", "content": "hi"}], model=model)  # 先確認伺服器是否支援關閉思考（只會做一次）
    await THROTTLES["llm"].wait()
    async with _client() as c:
        async with c.stream("POST", "/chat/completions", json=_chat_body(model, messages, True, temperature)) as r:
            if r.status_code >= 400:
                await r.aread()
                if r.status_code in OVERLOAD_STATUS:
                    THROTTLES["llm"].overload()
                _check(r)
            async for line in r.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    j = json.loads(payload)
                    delta = (j.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                except (json.JSONDecodeError, IndexError, AttributeError):
                    continue
                if delta:
                    out = filt.feed(delta)
                    if out:
                        yield out
    tail = filt.flush()
    if tail:
        yield tail


async def list_models() -> list[str]:
    if config.MOCK:
        return ["(模擬模式)"]
    async with _client() as c:
        r = await c.get("/models")
    _check(r)
    return [m.get("id", "") for m in r.json().get("data", [])]
