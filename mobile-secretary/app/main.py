"""移動秘書 – 後端 API（FastAPI）。這裡是「控制器」層：檢查登入與資料擁有者，再交給服務處理。

啟動：uvicorn app.main:app --port 8080
API 文件：啟動後開 http://localhost:8080/docs
"""
import datetime as dt
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import adapters, config, db, llm_client, prompts
from .adapters.calendar import build_ics, google_auth_url, google_exchange_code
from .adapters.line import LineAdapter, verify_signature
from .services import auth, integration, processing
from .services.audio import ALLOWED_EXT, AudioStorageService, ffmpeg_exe
from .textutil import valid_date

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
CurrentUser = Depends(auth.current_user)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.conn()
    processing.recover_interrupted()
    db.run("UPDATE deliveries SET status = 'FAILED', error = '伺服器重新啟動，傳送中斷，請按重新傳送' "
           "WHERE status IN ('PENDING', 'SENDING')")
    yield
    await llm_client.aclose()
    db.close()


app = FastAPI(title="移動秘書 API", version="3.0.0", lifespan=lifespan)


def _today() -> str:
    return dt.date.today().isoformat()


# ======================= 系統設定 =======================

@app.get("/api/config")
async def get_config():
    return {
        "mock": config.MOCK,
        "chat_model": config.CHAT_MODEL,
        "asr_model": config.ASR_MODEL,
        "has_key": bool(config.API_KEY),
        "ffmpeg": bool(ffmpeg_exe()),
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "allowed_ext": sorted(ALLOWED_EXT),
        "quick_actions": prompts.QUICK_ACTIONS,
        "line_configured": adapters.line_configured(),
        "line_webhook": bool(config.LINE_CHANNEL_SECRET),
        "google_configured": adapters.google_configured(),
        "app_base_url": config.APP_BASE_URL,
        "today": _today(),
    }


@app.get("/api/models")
async def models():
    try:
        return {"models": await llm_client.list_models()}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"無法連線到模型平台：{e}")


@app.get("/api/diag/llm")
async def diag_llm(model: str = "", thinking_flag: int = 0, user=CurrentUser):
    """診斷用：直接送一個極短的請求給 iAI 語言模型（不重試），回報狀態碼與耗時。"""
    body = {"model": model or config.CHAT_MODEL, "messages": [{"role": "user", "content": "請只回覆 OK"}],
            "max_tokens": 16, "stream": False}
    if thinking_flag:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    t0 = time.time()
    try:
        r = await llm_client._get_client().post("/chat/completions", json=body, timeout=90)
        return {"model": body["model"], "status": r.status_code, "seconds": round(time.time() - t0, 1),
                "body": r.text[:400]}
    except Exception as e:  # noqa: BLE001
        return {"model": body["model"], "status": 0, "seconds": round(time.time() - t0, 1), "body": repr(e)[:400]}


# ======================= AccountController（UC01、UC02）=======================

class RegisterForm(BaseModel):
    email: str
    password: str
    name: str = ""


class LoginForm(BaseModel):
    email: str
    password: str


def _set_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=config.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=config.COOKIE_SECURE)


@app.post("/api/auth/register")
async def register(form: RegisterForm, response: Response):
    user = auth.register(form.email, form.password, form.name)
    _set_cookie(response, auth.issue_token(user["id"]))
    return auth.public_user(user)


@app.post("/api/auth/login")
async def login(form: LoginForm, response: Response):
    user, token = auth.login(form.email, form.password)
    _set_cookie(response, token)
    return auth.public_user(user)


@app.post("/api/auth/logout")
async def logout(response: Response, ms_session: str | None = Cookie(default=None)):
    auth.logout(ms_session)
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}


@app.get("/api/me")
async def me(user=CurrentUser):
    unread = db.one("SELECT COUNT(*) AS n FROM deliveries WHERE user_id = ? AND status = 'FAILED' AND seen = 0", user["id"])["n"]
    return {**auth.public_user(user), "failed_deliveries": unread}


def _binding_public(b: dict | None) -> dict | None:
    if not b:
        return None
    return {"provider": b["provider"], "target": b["target"], "label": b["label"], "bound_at": b["bound_at"]}


@app.get("/api/bindings")
async def list_bindings(user=CurrentUser):
    return {
        "line": _binding_public(integration.get_binding(user["id"], "line")),
        "calendar": _binding_public(integration.get_binding(user["id"], "calendar")),
        "ics_url": f"{config.APP_BASE_URL}/api/calendar/{user['calendar_token']}.ics",
    }


class LineBindForm(BaseModel):
    target: str = Field(min_length=1, max_length=80)
    label: str = ""


def _upsert_binding(user_id: str, channel: str, **fields) -> None:
    db.run("DELETE FROM bindings WHERE user_id = ? AND channel = ?", user_id, channel)
    db.insert("bindings", {"user_id": user_id, "channel": channel, "bound_at": db.now(), **fields})


@app.put("/api/bindings/line")
async def bind_line(form: LineBindForm, user=CurrentUser):
    target = form.target.strip()
    if target != "broadcast" and not (target[:1] in ("U", "C", "R") and len(target) >= 20):
        raise HTTPException(400, "LINE ID 格式不正確：使用者 ID 以 U 開頭、群組 ID 以 C 開頭（共 33 碼），或填 broadcast")
    _upsert_binding(user["id"], "line", provider="line", target=target, label=form.label.strip()[:40])
    return {"ok": True}


@app.post("/api/bindings/line/test")
async def test_line(user=CurrentUser):
    b = integration.get_binding(user["id"], "line")
    if not b:
        raise HTTPException(409, "還沒綁定 LINE")
    try:
        await adapters.get_line_gateway().send_text(b["target"], "✅ 移動秘書已成功連線，之後的會議摘要會送到這裡。")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, integration.ext_error(e))
    return {"ok": True}


@app.get("/api/line/sources")
async def line_sources(user=CurrentUser):
    """最近傳訊息給機器人的使用者／群組（webhook 收到的），方便綁定時直接選。"""
    return db.all_("SELECT * FROM line_sources WHERE seen_at > ? ORDER BY seen_at DESC LIMIT 20", db.now() - 86400)


@app.post("/api/line/webhook")
async def line_webhook(request: Request):
    """LINE 平台呼叫的 webhook：記下群組／使用者 ID，並回覆 ID 給對方，方便綁定。需要公開網址（例如 ngrok）。"""
    body = await request.body()
    if not verify_signature(body, request.headers.get("x-line-signature", "")):
        raise HTTPException(401, "簽章驗證失敗")
    data = json.loads(body or b"{}")
    for ev in data.get("events", []):
        src = ev.get("source", {})
        sid = src.get("groupId") or src.get("roomId") or src.get("userId")
        if not sid:
            continue
        stype = "group" if src.get("groupId") else "room" if src.get("roomId") else "user"
        text = (ev.get("message") or {}).get("text", "")[:60]
        db.run("INSERT OR REPLACE INTO line_sources (source_id, source_type, last_text, seen_at) VALUES (?, ?, ?, ?)",
               sid, stype, text, db.now())
        if ev.get("replyToken") and (ev.get("type") == "join" or "id" in text.lower() or "綁定" in text):
            kind = {"group": "群組", "room": "聊天室", "user": "你的使用者"}[stype]
            try:
                await LineAdapter().reply(ev["replyToken"], f"這個{kind} ID 是：\n{sid}\n\n請到移動秘書「設定 → 綁定 LINE」貼上。")
            except Exception:  # noqa: BLE001
                pass
    return {"ok": True}


_oauth_states: dict[str, tuple[str, float]] = {}


@app.get("/api/google/connect")
async def google_connect(user=CurrentUser):
    if not adapters.google_configured():
        raise HTTPException(400, "系統沒有設定 GOOGLE_CLIENT_ID／GOOGLE_CLIENT_SECRET")
    state = secrets.token_urlsafe(16)
    _oauth_states[state] = (user["id"], time.time() + 600)
    return RedirectResponse(google_auth_url(state))


@app.get("/api/google/callback")
async def google_callback(state: str = "", code: str = "", error: str = ""):
    uid, exp = _oauth_states.pop(state, (None, 0))
    if error or not uid or exp < time.time():
        return RedirectResponse("/#/settings?google=failed")
    try:
        tok = await google_exchange_code(code)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/#/settings?google=failed")
    _upsert_binding(uid, "calendar", provider="google", target="primary", label="Google 日曆",
                    refresh_token=tok.get("refresh_token", ""), access_token=tok.get("access_token", ""),
                    expires_at=time.time() + int(tok.get("expires_in", 3600)))
    return RedirectResponse("/#/settings?google=ok")


@app.put("/api/bindings/calendar/ics")
async def bind_ics(user=CurrentUser):
    _upsert_binding(user["id"], "calendar", provider="ics", target="", label=".ics 行事曆")
    return {"ok": True}


@app.delete("/api/bindings/{channel}")
async def unbind(channel: str, user=CurrentUser):
    if channel not in ("line", "calendar"):
        raise HTTPException(404, "沒有這種綁定")
    db.run("DELETE FROM bindings WHERE user_id = ? AND channel = ?", user["id"], channel)
    return {"ok": True}


@app.get("/api/calendar/{token}.ics")
async def ics_feed(token: str):
    """使用者專屬的行事曆訂閱網址（網址本身就是密碼，不需要登入）。"""
    u = db.one("SELECT * FROM users WHERE calendar_token = ?", token)
    if not u:
        raise HTTPException(404, "找不到這個行事曆")
    tasks = db.all_("SELECT t.*, m.title AS meeting_title FROM tasks t LEFT JOIN meetings m ON m.id = t.meeting_id "
                    "WHERE t.user_id = ? AND t.calendar_synced_at IS NOT NULL AND t.due_date IS NOT NULL", u["id"])
    return PlainTextResponse(build_ics(tasks, f"移動秘書｜{u['name']}"), media_type="text/calendar; charset=utf-8")


# ======================= MeetingController（UC03、UC04、UC10）=======================

def _own_meeting(mid: str, user: dict) -> dict:
    m = processing.get(mid)
    if not m or m["user_id"] != user["id"]:  # NFR-04：只有上傳者本人能存取
        raise HTTPException(404, "找不到這場會議")
    return m


@app.post("/api/meetings", status_code=202)
async def create_meeting(file: UploadFile = File(...), title: str = Form(""), meeting_date: str = Form(""),
                         hint: str = Form(""), user=CurrentUser):
    try:
        path = await AudioStorageService.save(file)
    except ValueError as e:
        raise HTTPException(400, str(e))
    m = processing.create_meeting(user["id"], title[:60], valid_date(meeting_date) or _today(),
                                  file.filename or path.name, path, hint)
    return {"id": m["id"]}


@app.get("/api/meetings")
async def search_meetings(q: str = "", date_from: str = "", date_to: str = "", user=CurrentUser):
    sql, args = "SELECT * FROM meetings WHERE user_id = ?", [user["id"]]
    if q.strip():
        sql += " AND (title LIKE ? OR transcript LIKE ? OR filename LIKE ?)"
        args += [f"%{q.strip()}%"] * 3
    if valid_date(date_from):
        sql += " AND meeting_date >= ?"
        args.append(valid_date(date_from))
    if valid_date(date_to):
        sql += " AND meeting_date <= ?"
        args.append(valid_date(date_to))
    rows = db.all_(sql + " ORDER BY meeting_date DESC, created_at DESC LIMIT 200", *args)
    return [processing.public(m) for m in rows]


@app.get("/api/meetings/{mid}")
async def get_meeting(mid: str, user=CurrentUser):
    m = _own_meeting(mid, user)
    out = processing.public(m, detail=True)
    out["deliveries"] = [integration.public(d) for d in
                         db.all_("SELECT * FROM deliveries WHERE meeting_id = ? ORDER BY created_at DESC LIMIT 20", mid)]
    return out


class MeetingPatch(BaseModel):
    title: str | None = None
    meeting_date: str | None = None
    transcript: str | None = None


@app.patch("/api/meetings/{mid}")
async def patch_meeting(mid: str, form: MeetingPatch, user=CurrentUser):
    m = _own_meeting(mid, user)
    fields = {}
    if form.title is not None and form.title.strip():
        fields.update(title=form.title.strip()[:60], title_auto=0)
    if form.meeting_date is not None and valid_date(form.meeting_date):
        fields["meeting_date"] = valid_date(form.meeting_date)
    if form.transcript is not None:
        if m["status"] in processing.ACTIVE:
            raise HTTPException(409, "還在處理中，完成後才能修改逐字稿")
        fields["transcript"] = form.transcript
    db.update("meetings", "id", mid, fields)
    return processing.public(processing.get(mid))


@app.delete("/api/meetings/{mid}")
async def delete_meeting(mid: str, user=CurrentUser):
    m = _own_meeting(mid, user)
    if m["status"] in processing.ACTIVE:
        raise HTTPException(409, "還在處理中，請等處理完或失敗後再刪除")
    AudioStorageService.delete(m["audio_path"])  # NFR-04：同步刪除檔案與資料
    db.run("DELETE FROM meetings WHERE id = ?", mid)  # 逐字稿、摘要、任務、傳送紀錄一併刪除（ON DELETE CASCADE）
    processing.REFINES.pop(mid, None)
    return {"ok": True}


@app.post("/api/meetings/{mid}/reprocess", status_code=202)
async def reprocess(mid: str, user=CurrentUser):
    m = _own_meeting(mid, user)
    if m["status"] != "FAILED":
        raise HTTPException(409, "只有失敗的會議可以重新處理")
    processing.start(mid)
    return {"id": mid}


class RefineRequest(BaseModel):
    only_failed: bool = False


@app.post("/api/meetings/{mid}/refine", status_code=202)
async def refine(mid: str, req: RefineRequest | None = None, user=CurrentUser):
    _own_meeting(mid, user)
    if not processing.start_refine(mid, only_failed=bool(req and req.only_failed)):
        raise HTTPException(409, "會議還沒處理完，或 AI 正在檢查中")
    return {"id": mid}


# ======================= SummaryController（UC06、UC08）=======================

class SummaryForm(BaseModel):
    overview: str = ""
    key_points: list[str] = []
    decisions: list[str] = []
    open_issues: list[str] = []


@app.put("/api/meetings/{mid}/summary")
async def update_summary(mid: str, form: SummaryForm, user=CurrentUser):
    m = _own_meeting(mid, user)
    s = db.loads(m["summary_json"], {}) or {}
    clean = lambda xs: [x.strip() for x in xs if x.strip()][:30]  # noqa: E731
    s.update(overview=form.overview.strip(), key_points=clean(form.key_points), decisions=clean(form.decisions),
             open_issues=clean(form.open_issues), edited=True, edited_at=db.now())
    db.update("meetings", "id", mid, {"summary_json": db.dumps(s)})
    return s


@app.post("/api/meetings/{mid}/send-line", status_code=202)
async def send_line(mid: str, user=CurrentUser):
    m = _own_meeting(mid, user)
    return integration.public(integration.send_summary_to_line(user, m))


# ======================= TaskController（UC07、UC09）=======================

class TaskForm(BaseModel):
    content: str | None = None
    owner: str | None = None
    due_date: str | None = None
    status: str | None = None
    meeting_id: str | None = None


def _own_task(tid: str, user: dict) -> dict:
    t = db.one("SELECT * FROM tasks WHERE id = ? AND user_id = ?", tid, user["id"])
    if not t:
        raise HTTPException(404, "找不到這個任務")
    return t


def _task_public(t: dict) -> dict:
    return {k: t.get(k) for k in ("id", "meeting_id", "meeting_title", "content", "owner", "due_date", "status",
                                  "source", "calendar_synced_at", "created_at", "updated_at")}


@app.get("/api/tasks")
async def list_tasks(status: str = "", meeting_id: str = "", owner: str = "", q: str = "", due: str = "",
                     sort: str = "due", user=CurrentUser):
    sql = ("SELECT t.*, m.title AS meeting_title FROM tasks t LEFT JOIN meetings m ON m.id = t.meeting_id "
           "WHERE t.user_id = ?")
    args: list = [user["id"]]
    if status in ("todo", "doing", "done"):
        sql += " AND t.status = ?"
        args.append(status)
    elif status == "open":
        sql += " AND t.status != 'done'"
    if meeting_id:
        sql += " AND t.meeting_id = ?"
        args.append(meeting_id)
    if owner.strip():
        sql += " AND t.owner LIKE ?"
        args.append(f"%{owner.strip()}%")
    if q.strip():
        sql += " AND t.content LIKE ?"
        args.append(f"%{q.strip()}%")
    today = _today()
    if due == "overdue":
        sql += " AND t.due_date < ? AND t.status != 'done'"
        args.append(today)
    elif due == "week":
        sql += " AND t.due_date BETWEEN ? AND ?"
        args += [today, (dt.date.today() + dt.timedelta(days=7)).isoformat()]
    elif due == "none":
        sql += " AND t.due_date IS NULL"
    order = {"due": "t.due_date IS NULL, t.due_date, t.created_at", "created": "t.created_at DESC",
             "status": "CASE t.status WHEN 'doing' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, t.due_date IS NULL, t.due_date"}
    return [_task_public(t) for t in db.all_(sql + " ORDER BY " + order.get(sort, order["due"]), *args)]


@app.post("/api/tasks")
async def create_task(form: TaskForm, user=CurrentUser):
    if not (form.content or "").strip():
        raise HTTPException(400, "任務內容不能是空的")
    if form.meeting_id:
        _own_meeting(form.meeting_id, user)
    now = db.now()
    t = {"id": db.new_id(), "user_id": user["id"], "meeting_id": form.meeting_id or None,
         "content": form.content.strip()[:300], "owner": (form.owner or "").strip()[:40],
         "due_date": valid_date(form.due_date), "status": form.status if form.status in ("todo", "doing", "done") else "todo",
         "source": "manual", "created_at": now, "updated_at": now}
    db.insert("tasks", t)
    return _task_public(t)


@app.patch("/api/tasks/{tid}")
async def update_task(tid: str, form: TaskForm, user=CurrentUser):
    _own_task(tid, user)
    fields = {}
    if form.content is not None:
        if not form.content.strip():
            raise HTTPException(400, "任務內容不能是空的")
        fields["content"] = form.content.strip()[:300]
    if form.owner is not None:
        fields["owner"] = form.owner.strip()[:40]
    if form.due_date is not None:
        fields["due_date"] = valid_date(form.due_date)
    if form.status is not None:
        if form.status not in ("todo", "doing", "done"):
            raise HTTPException(400, "狀態只能是 todo、doing、done")
        fields["status"] = form.status
    fields["updated_at"] = db.now()
    db.update("tasks", "id", tid, fields)
    return _task_public(_own_task(tid, user))


@app.delete("/api/tasks/{tid}")
async def delete_task(tid: str, user=CurrentUser):
    _own_task(tid, user)
    db.run("DELETE FROM tasks WHERE id = ?", tid)
    return {"ok": True}


class CalendarForm(BaseModel):
    task_ids: list[str]
    meeting_id: str | None = None


@app.post("/api/tasks/calendar", status_code=202)
async def add_to_calendar(form: CalendarForm, user=CurrentUser):
    return integration.public(integration.add_tasks_to_calendar(user, form.task_ids, form.meeting_id))


@app.get("/api/tasks/export.ics")
async def export_ics(meeting_id: str = "", user=CurrentUser):
    sql, args = ("SELECT t.*, m.title AS meeting_title FROM tasks t LEFT JOIN meetings m ON m.id = t.meeting_id "
                 "WHERE t.user_id = ? AND t.due_date IS NOT NULL"), [user["id"]]
    if meeting_id:
        sql += " AND t.meeting_id = ?"
        args.append(meeting_id)
    return Response(build_ics(db.all_(sql, *args)), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="mobile-secretary-tasks.ics"'})


# ======================= 傳送紀錄（FR-15）=======================

@app.get("/api/deliveries")
async def list_deliveries(status: str = "", user=CurrentUser):
    sql, args = ("SELECT d.*, m.title AS meeting_title FROM deliveries d LEFT JOIN meetings m ON m.id = d.meeting_id "
                 "WHERE d.user_id = ?"), [user["id"]]
    if status:
        sql += " AND d.status = ?"
        args.append(status)
    rows = db.all_(sql + " ORDER BY d.created_at DESC LIMIT 50", *args)
    return [{**integration.public(r), "meeting_title": r["meeting_title"]} for r in rows]


@app.post("/api/deliveries/{rid}/resend", status_code=202)
async def resend(rid: str, user=CurrentUser):
    return integration.public(integration.resend(user, rid))


@app.post("/api/deliveries/seen")
async def mark_seen(user=CurrentUser):
    db.run("UPDATE deliveries SET seen = 1 WHERE user_id = ? AND status = 'FAILED'", user["id"])
    return {"ok": True}


# ======================= AI 助理（聊天）=======================

class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str


class ChatRequest(BaseModel):
    meeting_id: str
    messages: list[ChatMessage]


@app.post("/api/chat")
async def chat(req: ChatRequest, user=CurrentUser):
    m = _own_meeting(req.meeting_id, user)
    if not req.messages or req.messages[-1].role != "user":
        raise HTTPException(400, "最後一則訊息必須是使用者訊息")
    s = db.loads(m["summary_json"], {}) or {}
    tasks = db.all_("SELECT * FROM tasks WHERE meeting_id = ?", m["id"])
    summary_text = integration.format_summary_for_line(m, s, tasks) if s else "（尚無摘要）"
    history = [x.model_dump() for x in req.messages[-20:]]
    messages = [{"role": "system", "content": prompts.CHAT_SYSTEM.format(
        summary=summary_text, transcript=m["transcript"].strip() or "（尚無逐字稿）")}] + history

    async def gen():
        try:
            async for delta in llm_client.chat_stream(messages):
                yield f"data: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"
            yield 'data: {"done": true}\n\n'
        except Exception as e:  # noqa: BLE001
            yield f"data: {json.dumps({'error': llm_client.friendly_error(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ======================= 前端 =======================

@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
