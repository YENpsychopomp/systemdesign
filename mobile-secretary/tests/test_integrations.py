import base64
import hashlib
import hmac

from app.adapters.calendar import build_ics
from app.adapters.line import split_text, verify_signature
from app.services.integration import format_summary_for_line


def test_line_split_text_keeps_messages_under_limit():
    parts = split_text("一行字\n" * 3000, limit=4900)
    assert len(parts) > 1 and all(len(p) <= 4900 for p in parts)


def test_line_signature():
    body = b'{"events":[]}'
    sig = base64.b64encode(hmac.new(b"secret", body, hashlib.sha256).digest()).decode()
    assert verify_signature(body, sig, "secret")
    assert not verify_signature(body, "wrong", "secret")
    assert not verify_signature(body, sig, "")


def test_summary_text_for_line():
    text = format_summary_for_line(
        {"title": "週會", "meeting_date": "2026-11-30"},
        {"overview": "總結", "key_points": ["重點"], "decisions": [], "open_issues": []},
        [{"content": "寫測試", "owner": "仕祁", "due_date": "2026-12-08"}, {"content": "改 ERD", "owner": "", "due_date": None}],
    )
    assert "📋 週會（2026-11-30）" in text and "・寫測試（仕祁、2026-12-08 前）" in text and "・改 ERD\n" in text
    assert "決議事項" not in text  # 空的段落不顯示


def test_ics_all_day_events_and_escaping():
    ics = build_ics([
        {"id": "t1", "content": "完成報告, 含附錄; 校對", "owner": "逸誠", "due_date": "2026-12-31", "meeting_title": "週會"},
        {"id": "t2", "content": "沒有期限", "owner": "", "due_date": None},
    ])
    assert "DTSTART;VALUE=DATE:20261231" in ics and "DTEND;VALUE=DATE:20270101" in ics
    assert r"完成報告\, 含附錄\; 校對" in ics.replace("\r\n ", "")
    assert "沒有期限" not in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))
