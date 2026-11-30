"""行事曆 Adapter（CalendarGateway）：任務以「期限」當作全天事件寫入行事曆（UC09、FR-14）。

- GoogleCalendarAdapter：綁定 Google 帳號（OAuth）後，直接寫進 Google 日曆。需要在 .env 設定 GOOGLE_CLIENT_ID / SECRET。
- IcsCalendarAdapter：不需要任何金鑰。任務會放進使用者專屬的 .ics 行事曆，可以下載匯入，
  或把訂閱網址加到 Google／Apple／Outlook 行事曆（系統部署到公開網址後，新任務會自動出現）。
"""
import datetime as dt
import time
import urllib.parse

from .. import config, db
from ..llm_client import UpstreamError, get_ext_client as _get_client
from .base import CalendarGateway

SCOPE = "https://www.googleapis.com/auth/calendar.events"


def _next_day(iso: str) -> str:
    return (dt.date.fromisoformat(iso) + dt.timedelta(days=1)).isoformat()


def event_text(task: dict) -> tuple[str, str]:
    title = task["content"] + (f"（{task['owner']}）" if task.get("owner") else "")
    desc = "\n".join(x for x in [
        f"負責人：{task['owner']}" if task.get("owner") else "",
        f"來源會議：{task['meeting_title']}" if task.get("meeting_title") else "",
        "由「移動秘書」從會議錄音自動擷取",
    ] if x)
    return title, desc


# ---------- Google ----------

def google_auth_url(state: str) -> str:
    q = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": f"{config.APP_BASE_URL}/api/google/callback",
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{config.GOOGLE_AUTH_URL}?{urllib.parse.urlencode(q)}"


async def google_exchange_code(code: str) -> dict:
    r = await _get_client().post(config.GOOGLE_TOKEN_URL, data={
        "code": code, "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": f"{config.APP_BASE_URL}/api/google/callback", "grant_type": "authorization_code",
    })
    if r.status_code >= 400:
        raise UpstreamError(f"Google 授權失敗：{r.text[:200]}", r.status_code)
    return r.json()


class GoogleCalendarAdapter(CalendarGateway):
    name = "google"

    async def _access_token(self, binding: dict) -> str:
        if binding.get("access_token") and binding.get("expires_at", 0) > time.time() + 60:
            return binding["access_token"]
        r = await _get_client().post(config.GOOGLE_TOKEN_URL, data={
            "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
            "refresh_token": binding["refresh_token"], "grant_type": "refresh_token",
        })
        if r.status_code >= 400:
            raise UpstreamError(f"Google 授權已失效，請到設定重新綁定行事曆（{r.status_code}）", 401)
        j = r.json()
        binding["access_token"] = j["access_token"]
        binding["expires_at"] = time.time() + int(j.get("expires_in", 3600))
        db.run("UPDATE bindings SET access_token = ?, expires_at = ? WHERE user_id = ? AND channel = 'calendar'",
               binding["access_token"], binding["expires_at"], binding["user_id"])
        return binding["access_token"]

    async def create_event(self, binding: dict, task: dict) -> str:
        token = await self._access_token(binding)
        title, desc = event_text(task)
        body = {"summary": title, "description": desc,
                "start": {"date": task["due_date"]}, "end": {"date": _next_day(task["due_date"])}}
        cal = urllib.parse.quote(binding.get("target") or "primary", safe="")
        base = f"{config.GOOGLE_API_BASE}/calendar/v3/calendars/{cal}/events"
        headers = {"Authorization": f"Bearer {token}"}
        if task.get("calendar_event_id") and not task["calendar_event_id"].startswith("ics-"):
            r = await _get_client().put(f"{base}/{task['calendar_event_id']}", json=body, headers=headers)
            if r.status_code not in (404, 410):  # 事件被刪掉了就重新建立
                if r.status_code >= 400:
                    raise UpstreamError(f"Google 日曆回應 {r.status_code}：{r.text[:150]}", r.status_code)
                return task["calendar_event_id"]
        r = await _get_client().post(base, json=body, headers=headers)
        if r.status_code >= 400:
            raise UpstreamError(f"Google 日曆回應 {r.status_code}：{r.text[:150]}", r.status_code)
        return r.json()["id"]


# ---------- ICS ----------

class IcsCalendarAdapter(CalendarGateway):
    """「寫入」= 把任務標記到使用者的 .ics 行事曆（不需要外部服務，不會失敗）。"""
    name = "ics"

    async def create_event(self, binding: dict, task: dict) -> str:
        return f"ics-{task['id']}"


def _ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545：每行最多 75 bytes，超過要折行。"""
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > 73:
            out.append(cur.decode())
            cur = b" "
        cur += b
    out.append(cur.decode())
    return "\r\n".join(out)


def build_ics(tasks: list[dict], cal_name: str = "移動秘書 任務") -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Mobile Secretary//ZH-TW", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_ics_escape(cal_name)}", f"X-WR-TIMEZONE:{config.TIMEZONE}"]
    for t in tasks:
        if not t.get("due_date"):
            continue
        title, desc = event_text(t)
        if t.get("status") == "done":
            title = "✓ " + title
        lines += [
            "BEGIN:VEVENT",
            f"UID:{t['id']}@mobile-secretary",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{t['due_date'].replace('-', '')}",
            f"DTEND;VALUE=DATE:{_next_day(t['due_date']).replace('-', '')}",
            f"SUMMARY:{_ics_escape(title)}",
            f"DESCRIPTION:{_ics_escape(desc)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
