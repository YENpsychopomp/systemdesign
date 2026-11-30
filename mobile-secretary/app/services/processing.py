"""MeetingProcessingService：背景執行「辨識 → 摘要」並更新會議狀態（UC03 含 UC04、UC05；FR-05、FR-07、FR-08）。

狀態：WAITING 等待中 → RECOGNIZING 辨識中 → SUMMARIZING 摘要中 → COMPLETED 完成 ／ FAILED 失敗
每完成一段就寫進資料庫：失敗或伺服器重啟後按「重新處理」，只會補做還沒完成的部分（NFR-07：不遺失資料）。
"""
import asyncio
import tempfile
import time
from pathlib import Path

from .. import config, db, llm_client, prompts
from ..adapters import get_summarizer
from ..textutil import chunk_text, parse_corrections, to_tw
from .audio import AudioStorageService, current_hint, split_audio, transcribe_range, wav_duration

STATUS_LABEL = {"WAITING": "等待中", "RECOGNIZING": "辨識中", "SUMMARIZING": "摘要中",
                "COMPLETED": "完成", "FAILED": "失敗"}
ACTIVE = ("WAITING", "RECOGNIZING", "SUMMARIZING")

_TASKS: set[asyncio.Task] = set()
_RUNNING: set[str] = set()
REFINES: dict[str, dict] = {}  # 逐字稿錯字建議（選用功能，放記憶體即可）


def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def fmt_ts(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def join_segments(segs: list[dict], key: str, contiguous: bool = False) -> str:
    parts, multi = [], len(segs) > 1
    for s in segs:
        text = s.get(key)
        if text is None:
            if contiguous:
                break
            continue
        parts.append(f"[{fmt_ts(s['start'])}]\n{text}" if multi else text)
    return "\n\n".join(parts)


def _set(mid: str, **fields) -> None:
    db.update("meetings", "id", mid, fields)


def get(mid: str) -> dict | None:
    return db.one("SELECT * FROM meetings WHERE id = ?", mid)


# ---------- 建立與啟動 ----------

def create_meeting(user_id: str, title: str, meeting_date: str, filename: str, audio_path: Path, hint: str) -> dict:
    title = title.strip()
    row = {
        "id": db.new_id(), "user_id": user_id,
        "title": title or Path(filename).stem[:60] or "未命名會議", "title_auto": 0 if title else 1,
        "meeting_date": meeting_date, "filename": filename, "audio_path": str(audio_path), "hint": hint[:500],
        "status": "WAITING", "stage": "等待中", "progress": 0.0, "created_at": db.now(),
    }
    db.insert("meetings", row)
    start(row["id"])
    return row


def start(mid: str) -> None:
    spawn(process(mid))


def recover_interrupted() -> None:
    """伺服器啟動時：把上次處理到一半的會議標記為失敗（資料都還在，可以按重新處理）。"""
    db.run("UPDATE meetings SET status = 'FAILED', stage = '處理中斷', "
           "error = '伺服器重新啟動，處理中斷了。已完成的部分都有保存，請按「重新處理」接著做。' "
           "WHERE status IN ('WAITING', 'RECOGNIZING', 'SUMMARIZING')")


# ---------- 主流程 ----------

async def process(mid: str) -> None:
    if mid in _RUNNING:
        return
    _RUNNING.add(mid)
    try:
        m = get(mid)
        if not m:
            return
        _set(mid, error=None)
        segs = db.loads(m["segments_json"], [])
        if not segs or any(s.get("raw") is None for s in segs):
            await _run_asr(m, segs)
        m = get(mid)
        if not m["summary_json"]:
            await _run_summary(m)
        _set(mid, status="COMPLETED", stage="完成", progress=1.0, finished_at=db.now(), error=None)
        AudioStorageService.delete(m["audio_path"])  # NFR-04：處理完就刪除原始音檔
        _set(mid, audio_path="")
        if config.AUTO_REFINE:
            start_refine(mid)
    except Exception as e:  # noqa: BLE001
        m = get(mid) or {}
        stage = "摘要失敗" if m.get("status") == "SUMMARIZING" else "辨識失敗"
        _set(mid, status="FAILED", stage=stage, error=llm_client.friendly_error(e), finished_at=db.now())
    finally:
        _RUNNING.discard(mid)


async def _run_asr(m: dict, segs: list[dict]) -> None:
    mid = m["id"]
    audio = Path(m["audio_path"]) if m["audio_path"] else None
    if not audio or not audio.exists():
        raise RuntimeError("原始音檔已不存在，無法繼續辨識，請重新上傳")
    _set(mid, status="RECOGNIZING", stage="辨識中（轉換音檔格式）", progress=0.02)
    current_hint.set(m["hint"])
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        parts = await asyncio.to_thread(split_audio, audio, tmpdir)
        if len(segs) != len(parts):
            segs = [{"start": t, "raw": None, "text": None} for t, _ in parts]

        def save() -> None:
            done = sum(s["raw"] is not None for s in segs)
            _set(mid, segments_json=db.dumps(segs), stage=f"辨識中（{done}/{len(segs)} 段）",
                 progress=0.05 + 0.65 * done / len(segs))

        save()

        async def one(i: int, f: Path) -> None:
            if segs[i]["raw"] is not None:
                return
            if f.suffix == ".wav":
                raw = await transcribe_range(f, 0.0, wav_duration(f), tmpdir)
            else:
                raw = await llm_client.transcribe(f, prompt=m["hint"])
            segs[i]["raw"], segs[i]["text"] = raw, to_tw(raw)
            save()

        results = await asyncio.gather(*(one(i, f) for i, (_, f) in enumerate(parts)), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            raise errors[0]
    _set(mid, transcript=join_segments(segs, "text"))


async def _run_summary(m: dict) -> None:
    mid = m["id"]
    _set(mid, status="SUMMARIZING", stage="摘要中", progress=0.72)

    def on_progress(i: int, n: int) -> None:
        label = "摘要中" if n == 1 else (f"摘要中（整理第 {i + 1}/{n - 1} 段）" if i < n - 1 else "摘要中（彙整全場）")
        _set(mid, stage=label, progress=0.72 + 0.26 * i / n)

    if not m["transcript"].strip():
        result_dict, tasks = {"title": "", "overview": "（音檔裡沒有辨識到內容）", "key_points": [],
                              "decisions": [], "open_issues": []}, []
    else:
        result = await get_summarizer().summarize(m["transcript"], m["meeting_date"], m["hint"], on_progress=on_progress)
        result_dict, tasks = result.summary_dict(), result.tasks
    summary = {**result_dict, "generated_at": db.now(), "prompt_version": prompts.PROMPT_VERSION, "edited": False}
    fields = {"summary_json": db.dumps(summary)}
    if m["title_auto"] and result_dict.get("title"):
        fields["title"] = result_dict["title"]
    _set(mid, **fields)
    now = db.now()
    for t in tasks:
        db.insert("tasks", {"id": db.new_id(), "user_id": m["user_id"], "meeting_id": mid,
                            "content": t["content"], "owner": t["owner"], "due_date": t["due_date"],
                            "status": "todo", "source": "ai", "created_at": now, "updated_at": now})


# ---------- 逐字稿錯字建議（選用）----------

def start_refine(mid: str, only_failed: bool = False) -> bool:
    m = get(mid)
    st = REFINES.get(mid)
    if not m or m["status"] != "COMPLETED" or (st and st["status"] == "running"):
        return False
    if only_failed and st:
        for ch in st["chunks"]:
            ch["error"] = None
    else:
        st = {"status": "running", "chunks": [{"text": c, "corrections": None, "error": None}
                                              for c in chunk_text(m["transcript"], config.REFINE_CHUNK_CHARS)]}
        REFINES[mid] = st
    st["status"] = "running"
    spawn(_refine(mid, st, m["hint"]))
    return True


async def _refine(mid: str, st: dict, hint: str) -> None:
    for ch in st["chunks"]:
        if ch["corrections"] is not None:
            continue
        try:
            reply = await llm_client.chat(
                [{"role": "system", "content": prompts.REFINE_SYSTEM},
                 {"role": "user", "content": prompts.refine_user(ch["text"], hint)}],
                model=config.CORRECT_MODEL, temperature=0,
            )
            ch["corrections"] = parse_corrections(reply, ch["text"])
        except Exception as e:  # noqa: BLE001
            ch["error"] = llm_client.friendly_error(e)
    st["status"] = "done"


def refine_state(mid: str, transcript: str) -> dict:
    st = REFINES.get(mid)
    if not st:
        return {"status": "idle", "done": 0, "total": 0, "failed": 0, "corrections": [], "note": ""}
    merged: dict[tuple, dict] = {}
    for ch in st["chunks"]:
        for c in ch["corrections"] or []:
            if (c["from"], c["to"]) not in merged:
                merged[(c["from"], c["to"])] = {**c, "count": transcript.count(c["from"])}
    items = sorted((c for c in merged.values() if c["count"]), key=lambda c: transcript.find(c["from"]))
    t = llm_client.THROTTLES["llm"].paused_for() if st["status"] == "running" else 0
    return {
        "status": st["status"],
        "done": sum(c["corrections"] is not None or c["error"] is not None for c in st["chunks"]),
        "total": len(st["chunks"]),
        "failed": sum(c["error"] is not None for c in st["chunks"]),
        "corrections": items,
        "note": f"｜伺服器忙碌，暫停 {t} 秒後再繼續" if t else "",
    }


# ---------- 給前端的資料 ----------

def public(m: dict, detail: bool = False) -> dict:
    segs = db.loads(m["segments_json"], [])
    out = {
        "id": m["id"], "title": m["title"], "meeting_date": m["meeting_date"], "filename": m["filename"],
        "status": m["status"], "status_label": STATUS_LABEL.get(m["status"], m["status"]),
        "stage": m["stage"], "progress": round(m["progress"], 3), "error": m["error"],
        "created_at": m["created_at"],
        "elapsed": round((m["finished_at"] or time.time()) - m["created_at"], 1),
        "task_count": db.one("SELECT COUNT(*) AS n FROM tasks WHERE meeting_id = ?", m["id"])["n"],
    }
    if m["status"] in ACTIVE:
        kind = "asr" if m["status"] == "RECOGNIZING" else "llm"
        t = llm_client.THROTTLES[kind].paused_for()
        if t:
            out["stage"] += f"｜伺服器忙碌，暫停 {t} 秒後再繼續"
    if detail:
        out.update({
            "hint": m["hint"],
            "transcript": m["transcript"] or join_segments(segs, "text", contiguous=True),
            "raw": join_segments(segs, "raw"),
            "summary": db.loads(m["summary_json"]),
            "can_retry": m["status"] == "FAILED",
            "refine": refine_state(m["id"], m["transcript"]),
        })
    return out
