import asyncio
import json

from app import config, llm_client
from app.adapters.iai import LlmAdapter

REPLY = {"title": "週会", "overview": "总结", "key_points": ["重点"], "decisions": ["决定"], "open_issues": [],
         "tasks": [{"content": "写测试", "owner": "仕祁", "due_date": "2026-12-08"}]}


def test_direct_summary(monkeypatch):
    async def fake_chat(messages, model=None, temperature=0.2):
        assert "2026-11-30（星期一）" in messages[0]["content"]
        return "以下是結果：" + json.dumps(REPLY, ensure_ascii=False)
    monkeypatch.setattr(llm_client, "chat", fake_chat)
    r = asyncio.run(LlmAdapter().summarize("短短的逐字稿", "2026-11-30"))
    assert r.title == "週會" and r.decisions == ["決定"]
    assert r.tasks == [{"content": "寫測試", "owner": "仕祁", "due_date": "2026-12-08"}]


def test_long_transcript_uses_map_reduce(monkeypatch):
    calls = []

    async def fake_chat(messages, model=None, temperature=0.2):
        calls.append(messages[0]["content"][:20])
        return json.dumps(REPLY, ensure_ascii=False)
    monkeypatch.setattr(llm_client, "chat", fake_chat)
    monkeypatch.setattr(config, "SUMMARY_DIRECT_CHARS", 100)
    monkeypatch.setattr(config, "SUMMARY_CHUNK_CHARS", 60)
    asyncio.run(LlmAdapter().summarize("一句話。" * 60, "2026-11-30"))
    assert len(calls) == 5  # 240 字 → 4 段筆記 + 1 次彙整


def test_retries_when_model_returns_non_json(monkeypatch):
    replies = iter(["抱歉我無法", json.dumps(REPLY, ensure_ascii=False)])

    async def fake_chat(messages, model=None, temperature=0.2):
        return next(replies)
    monkeypatch.setattr(llm_client, "chat", fake_chat)
    assert asyncio.run(LlmAdapter().summarize("逐字稿", "2026-11-30")).title == "週會"


def test_due_date_equal_to_meeting_day_is_dropped(monkeypatch):
    reply = {**REPLY, "tasks": [{"content": "寫測試", "owner": "", "due_date": "2026-11-30"},
                                {"content": "交報告", "owner": "", "due_date": "2026-12-16"}]}

    async def fake_chat(messages, model=None, temperature=0.2):
        return json.dumps(reply, ensure_ascii=False)
    monkeypatch.setattr(llm_client, "chat", fake_chat)
    r = asyncio.run(LlmAdapter().summarize("下次再說", "2026-11-30"))
    assert [t["due_date"] for t in r.tasks] == [None, "2026-12-16"]
