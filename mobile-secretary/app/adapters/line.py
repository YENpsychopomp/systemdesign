"""LineAdapter（LineGateway）：用 LINE Messaging API 把摘要推播到使用者或群組（UC08、FR-13）。

為什麼不是「LINE 記事本」：LINE Notify 已在 2025/3/31 停止服務，官方的替代方案是 Messaging API；
Messaging API 能以官方帳號推播訊息給好友或機器人所在的群組，但沒有建立群組記事本的 API。
所以做法是：把機器人加進小組群組 → 摘要推播到群組（需要的話可在 LINE 裡把訊息存到記事本）。
"""
import base64
import hashlib
import hmac

from .. import config
from ..llm_client import UpstreamError, get_ext_client as _get_client
from .base import LineGateway

MAX_CHARS = 4900  # 單則文字訊息上限 5000 字
MAX_MESSAGES = 5  # 一次推播最多 5 則


def split_text(text: str, limit: int = MAX_CHARS) -> list[str]:
    parts, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            parts.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        parts.append(cur)
    return [p.rstrip() for p in parts]


def verify_signature(body: bytes, signature: str, secret: str | None = None) -> bool:
    secret = secret if secret is not None else config.LINE_CHANNEL_SECRET
    if not secret or not signature:
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


class LineAdapter(LineGateway):
    def __init__(self, channel_token: str | None = None, api_base: str | None = None) -> None:
        self.channel_token = channel_token if channel_token is not None else config.LINE_CHANNEL_TOKEN
        self.api_base = (api_base or config.LINE_API_BASE).rstrip("/")

    async def _post(self, path: str, body: dict) -> None:
        if not self.channel_token:
            raise UpstreamError("系統尚未設定 LINE_CHANNEL_TOKEN（請在 .env 填入 LINE 官方帳號的 Channel access token）", 400)
        r = await _get_client().post(
            f"{self.api_base}{path}", json=body,
            headers={"Authorization": f"Bearer {self.channel_token}"},
        )
        if r.status_code >= 400:
            msg = r.text[:200]
            try:
                msg = r.json().get("message", msg)
            except ValueError:
                pass
            hint = {401: "（Channel access token 錯誤）", 400: "（ID 不正確，或機器人不在這個群組裡）",
                    403: "（沒有權限）", 429: "（超過 LINE 傳送額度或頻率限制）"}.get(r.status_code, "")
            raise UpstreamError(f"LINE 回應 {r.status_code}：{msg}{hint}", r.status_code)

    async def send_text(self, target: str, text: str) -> None:
        messages = [{"type": "text", "text": t} for t in split_text(text)][:MAX_MESSAGES]
        if target == "broadcast":
            await self._post("/v2/bot/message/broadcast", {"messages": messages})
        else:
            await self._post("/v2/bot/message/push", {"to": target, "messages": messages})

    async def reply(self, reply_token: str, text: str) -> None:
        await self._post("/v2/bot/message/reply", {"replyToken": reply_token, "messages": [{"type": "text", "text": text[:MAX_CHARS]}]})


class MockLineAdapter(LineGateway):
    """模擬模式：不真的送出，記在 SENT 方便展示與測試。"""
    SENT: list[dict] = []

    async def send_text(self, target: str, text: str) -> None:
        self.SENT.append({"to": target, "text": text})
