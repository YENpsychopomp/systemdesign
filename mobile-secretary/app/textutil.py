"""文字處理小工具（有單元測試）：簡轉繁、切塊、解析模型回傳的 JSON。"""
import datetime as dt
import json
import re

_TW_FIXES = {"許可權": "權限"}  # OpenCC s2twp 已知誤轉
_cc: dict[str, object] = {}
WEEKDAYS = "一二三四五六日"


def to_tw(text: str) -> str:
    """簡體 → 台灣繁體（本機 OpenCC，不經過 AI）。沒裝 opencc 就原樣輸出。"""
    if not text:
        return text
    if "cc" not in _cc:
        try:
            from opencc import OpenCC
            _cc["cc"] = OpenCC("s2twp")
        except Exception:  # noqa: BLE001
            _cc["cc"] = None
    cc = _cc["cc"]
    if cc is None:
        return text
    out = cc.convert(text)
    for a, b in _TW_FIXES.items():
        out = out.replace(a, b)
    return out


def chunk_text(text: str, limit: int) -> list[str]:
    """依句號、換行切塊，每塊不超過 limit 字；沒有標點的超長句硬切。"""
    pieces = re.split(r"(?<=[。！？!?；;\n])|(?<=\s)", text)
    chunks, cur = [], ""
    for p in pieces:
        while len(p) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:limit])
            p = p[limit:]
        if len(cur) + len(p) > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += p
    if cur.strip():
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def extract_json(reply: str, kind: str = "object"):
    """從模型回覆中挖出 JSON（容忍 ```json 區塊、前後多餘文字）。失敗回傳 None。"""
    reply = re.sub(r"```(?:json)?", "", reply or "")
    o, c = ("{", "}") if kind == "object" else ("[", "]")
    i, j = reply.find(o), reply.rfind(c)
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(reply[i : j + 1])
    except json.JSONDecodeError:
        # 常見小錯：結尾多一個逗號
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", reply[i : j + 1]))
        except json.JSONDecodeError:
            return None


def valid_date(s) -> str | None:
    if not s or not isinstance(s, str):
        return None
    m = re.match(r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if not m:
        return None
    try:
        return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None


def date_with_weekday(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{iso}（星期{WEEKDAYS[d.weekday()]}）"


def str_list(v, limit: int = 20) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        x = to_tw(str(x).strip().lstrip("-•* ").strip())
        if x and x not in out:
            out.append(x[:300])
    return out[:limit]


def normalize_tasks(v) -> list[dict]:
    out, seen = [], set()
    for t in v if isinstance(v, list) else []:
        if isinstance(t, str):
            t = {"content": t}
        if not isinstance(t, dict):
            continue
        content = to_tw(str(t.get("content") or t.get("task") or "").strip())[:300]
        if not content or content in seen:
            continue
        seen.add(content)
        owner = to_tw(str(t.get("owner") or t.get("assignee") or "").strip())[:40]
        if owner.strip('"「」') in ("", "未指定", "無", "null", "None", "未提及", "空字串", "空", "未知", "不明", "N/A", "待定"):
            owner = ""
        out.append({"content": content, "owner": owner, "due_date": valid_date(t.get("due_date") or t.get("due"))})
    return out[:50]


def parse_corrections(reply: str, source: str) -> list[dict]:
    """解析 AI 挑錯字的回覆，只保留原文真的有出現的修改。"""
    data = extract_json(reply, "array")
    out, seen = [], set()
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            continue
        a = str(d.get("from") or d.get("wrong") or "").strip()
        b = str(d.get("to") or d.get("right") or "").strip()
        if not (2 <= len(a) <= 30) or not b or a == b or a not in source or len(b) > len(a) * 3 + 6:
            continue
        b = to_tw(b)
        if (a, b) in seen or a == b:
            continue
        seen.add((a, b))
        out.append({"from": a, "to": b, "reason": str(d.get("reason") or "")[:40]})
    return out
