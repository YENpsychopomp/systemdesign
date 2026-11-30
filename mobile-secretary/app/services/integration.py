"""IntegrationService：摘要送 LINE、任務寫入行事曆，並記錄 DeliveryRecord（UC08、UC09；FR-13～FR-15）。

每次傳送都會建立一筆 DeliveryRecord（PENDING → SENDING → SUCCESS／FAILED），
外部服務失敗時由 RetryExecutor 自動重試最多 3 次；還是失敗就標記 FAILED，前端會通知使用者並提供「重新傳送」。
"""
from fastapi import HTTPException

from .. import db
from ..adapters import get_calendar_gateway, get_line_gateway
from ..adapters.base import CalendarResult
from ..llm_client import UpstreamError
from ..retry import is_retryable
from ..retry import RetryExecutor


def ext_error(e: BaseException) -> str:
    """外部服務（LINE、行事曆）的錯誤訊息。"""
    msg = str(e) or e.__class__.__name__
    if not isinstance(e, UpstreamError) and is_retryable(e):
        msg = f"連不到外部服務（{e.__class__.__name__}: {e}），請確認網路"
    if is_retryable(e):
        msg += "。已自動重試 3 次，可以稍後按「重新傳送」"
    return msg
from .processing import spawn

BULLET = "・"


def get_binding(user_id: str, channel: str) -> dict | None:
    return db.one("SELECT * FROM bindings WHERE user_id = ? AND channel = ?", user_id, channel)


def format_summary_for_line(meeting: dict, summary: dict, tasks: list[dict]) -> str:
    lines = [f"📋 {meeting['title']}（{meeting['meeting_date']}）", ""]
    if summary.get("overview"):
        lines += ["【摘要】", summary["overview"], ""]
    for key, label in (("key_points", "討論重點"), ("decisions", "決議事項"), ("open_issues", "待確認")):
        items = summary.get(key) or []
        if items:
            lines += [f"【{label}】", *[f"{BULLET}{x}" for x in items], ""]
    if tasks:
        lines.append("【待辦任務】")
        for t in tasks:
            extra = "、".join(x for x in [t.get("owner") or "", f"{t['due_date']} 前" if t.get("due_date") else ""] if x)
            lines.append(f"{BULLET}{t['content']}" + (f"（{extra}）" if extra else ""))
        lines.append("")
    lines.append("— 由「移動秘書」自動整理")
    return "\n".join(lines).strip()


def _new_record(user_id: str, meeting_id: str | None, kind: str, payload: dict) -> dict:
    now = db.now()
    rec = {"id": db.new_id(), "user_id": user_id, "meeting_id": meeting_id, "kind": kind, "status": "PENDING",
           "attempts": 0, "payload_json": db.dumps(payload), "created_at": now, "updated_at": now}
    db.insert("deliveries", rec)
    return rec


def _set(rid: str, **fields) -> None:
    fields["updated_at"] = db.now()
    db.update("deliveries", "id", rid, fields)


# ---------- UC08 傳送摘要至 LINE ----------

def send_summary_to_line(user: dict, meeting: dict) -> dict:
    binding = get_binding(user["id"], "line")
    if not binding:
        raise HTTPException(409, "還沒綁定 LINE，請先到「設定」綁定（UC02）")
    summary = db.loads(meeting["summary_json"])
    if not summary:
        raise HTTPException(409, "這場會議還沒有摘要")
    tasks = db.all_("SELECT * FROM tasks WHERE meeting_id = ? ORDER BY due_date IS NULL, due_date, created_at", meeting["id"])
    text = format_summary_for_line(meeting, summary, tasks)
    rec = _new_record(user["id"], meeting["id"], "line", {"target": binding["target"], "label": binding["label"], "text": text})
    spawn(_run_line(rec["id"]))
    return rec


async def _run_line(rid: str) -> None:
    rec = db.one("SELECT * FROM deliveries WHERE id = ?", rid)
    p = db.loads(rec["payload_json"], {})
    _set(rid, status="SENDING", error=None)
    try:
        await RetryExecutor().execute(lambda: get_line_gateway().send_text(p["target"], p["text"]),
                                      on_attempt=lambda n: _set(rid, attempts=rec["attempts"] + n))
        _set(rid, status="SUCCESS", detail=f"已送到 LINE：{p.get('label') or p['target']}", seen=1)
    except Exception as e:  # noqa: BLE001
        _set(rid, status="FAILED", error=ext_error(e), seen=0)


# ---------- UC09 任務寫入行事曆 ----------

def add_tasks_to_calendar(user: dict, task_ids: list[str], meeting_id: str | None = None) -> dict:
    binding = get_binding(user["id"], "calendar")
    if not binding:
        raise HTTPException(409, "還沒綁定行事曆，請先到「設定」綁定（UC02）")
    if not task_ids:
        raise HTTPException(400, "沒有選擇任務")
    marks = ",".join("?" for _ in task_ids)
    owned = [r["id"] for r in db.all_(f"SELECT id FROM tasks WHERE user_id = ? AND id IN ({marks})", user["id"], *task_ids)]
    if not owned:
        raise HTTPException(404, "找不到這些任務")
    rec = _new_record(user["id"], meeting_id, "calendar", {"task_ids": owned, "provider": binding["provider"]})
    spawn(_run_calendar(rec["id"]))
    return rec


async def _run_calendar(rid: str) -> None:
    rec = db.one("SELECT * FROM deliveries WHERE id = ?", rid)
    p = db.loads(rec["payload_json"], {})
    _set(rid, status="SENDING", error=None)
    binding = get_binding(rec["user_id"], "calendar")
    result = CalendarResult()
    try:
        if not binding:
            raise RuntimeError("行事曆綁定已解除，請重新綁定")
        gateway = get_calendar_gateway(binding["provider"])
        executor = RetryExecutor()
        attempts = 0
        for tid in p["task_ids"]:
            t = db.one("SELECT t.*, m.title AS meeting_title FROM tasks t LEFT JOIN meetings m ON m.id = t.meeting_id "
                       "WHERE t.id = ?", tid)
            if not t:
                continue
            if not t["due_date"]:
                result.missing_due_date.append(tid)
                continue

            def count(n: int) -> None:
                nonlocal attempts
                attempts += 1
                _set(rid, attempts=rec["attempts"] + attempts)

            try:
                event_id = await executor.execute(lambda: gateway.create_event(binding, t), on_attempt=count)
                db.update("tasks", "id", tid, {"calendar_event_id": event_id, "calendar_synced_at": db.now()})
                result.succeeded.append(tid)
            except Exception as e:  # noqa: BLE001
                result.failed.append(tid)
                result.errors[tid] = ext_error(e)
    except Exception as e:  # noqa: BLE001
        _set(rid, status="FAILED", error=ext_error(e), seen=0)
        return

    where = "Google 日曆" if binding["provider"] == "google" else "你的 .ics 行事曆"
    parts = [f"{len(result.succeeded)} 項已寫入{where}"]
    if result.missing_due_date:
        parts.append(f"{len(result.missing_due_date)} 項沒有期限、未寫入")
    if result.failed:
        parts.append(f"{len(result.failed)} 項失敗")
    # 重送時只需要重做失敗的任務
    payload = {**p, "result": {"succeeded": result.succeeded, "failed": result.failed,
                               "missing_due_date": result.missing_due_date}}
    if result.failed:
        _set(rid, status="FAILED", detail="；".join(parts), error=next(iter(result.errors.values())),
             payload_json=db.dumps(payload), seen=0)
    else:
        _set(rid, status="SUCCESS", detail="；".join(parts), payload_json=db.dumps(payload), seen=1)


# ---------- FR-15 失敗通知與重送 ----------

def resend(user: dict, rid: str) -> dict:
    rec = db.one("SELECT * FROM deliveries WHERE id = ? AND user_id = ?", rid, user["id"])
    if not rec:
        raise HTTPException(404, "找不到這筆傳送紀錄")
    if rec["status"] in ("PENDING", "SENDING"):
        raise HTTPException(409, "這筆正在傳送中")
    p = db.loads(rec["payload_json"], {})
    if rec["kind"] == "line":
        binding = get_binding(user["id"], "line")
        if binding:  # 使用者可能剛改綁到別的群組
            p.update(target=binding["target"], label=binding["label"])
            db.update("deliveries", "id", rid, {"payload_json": db.dumps(p)})
        spawn(_run_line(rid))
    else:
        failed = (p.get("result") or {}).get("failed")
        if failed:
            p["task_ids"] = failed
            db.update("deliveries", "id", rid, {"payload_json": db.dumps(p)})
        spawn(_run_calendar(rid))
    _set(rid, status="PENDING", error=None)
    return db.one("SELECT * FROM deliveries WHERE id = ?", rid)


def public(rec: dict) -> dict:
    defaults = {"error": None, "detail": "", "seen": 0, "attempts": 0}
    return {k: rec.get(k, defaults.get(k)) for k in ("id", "meeting_id", "kind", "status", "attempts", "error",
                                                    "detail", "created_at", "updated_at", "seen")}
