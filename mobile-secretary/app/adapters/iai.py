"""iAI 平台的 Adapter：IAIAsrAdapter（SpeechRecognizer）、LlmAdapter（Summarizer）。"""
from pathlib import Path

from .. import config, llm_client, prompts
from ..textutil import (chunk_text, date_with_weekday, extract_json, normalize_tasks, str_list, to_tw)
from .base import SpeechRecognizer, Summarizer, SummaryResult


class IAIAsrAdapter(SpeechRecognizer):
    def __init__(self, model: str | None = None) -> None:
        self.model = model or config.ASR_MODEL

    async def transcribe(self, audio: Path, prompt: str = "") -> str:
        return await llm_client.transcribe(audio, prompt=prompt)


class SummaryFormatError(Exception):
    pass


class LlmAdapter(Summarizer):
    """用 LLM 產生摘要。逐字稿太長時先分段整理筆記，再合併（map → reduce）。"""

    def __init__(self, model: str | None = None) -> None:
        self.model = model or config.SUMMARY_MODEL
        self.prompt_version = prompts.PROMPT_VERSION

    async def _ask_json(self, system: str, user: str) -> dict:
        last = ""
        for attempt in range(2):  # 模型偶爾不照格式，給它第二次機會
            extra = "" if attempt == 0 else "\n\n（上一次的回覆不是合法 JSON，這次請只輸出 JSON 物件。）"
            reply = await llm_client.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user + extra}],
                model=self.model, temperature=0.2,
            )
            data = extract_json(reply, "object")
            if isinstance(data, dict):
                return data
            last = reply[:120]
        raise SummaryFormatError(f"模型回傳的摘要格式不正確：{last}")

    async def summarize(self, transcript: str, meeting_date: str, hint: str = "",
                        on_progress=None) -> SummaryResult:
        md = date_with_weekday(meeting_date)
        text = transcript.strip()
        if len(text) <= config.SUMMARY_DIRECT_CHARS:
            if on_progress:
                on_progress(0, 1)
            data = await self._ask_json(prompts.SUMMARY_SYSTEM.format(meeting_date=md),
                                        prompts.summary_user(text, md, hint))
        else:
            chunks = chunk_text(text, config.SUMMARY_CHUNK_CHARS)
            notes = []
            for i, ch in enumerate(chunks):
                if on_progress:
                    on_progress(i, len(chunks) + 1)
                notes.append(await self._ask_json(
                    prompts.NOTES_SYSTEM.format(meeting_date=md),
                    prompts.summary_user(ch, md, hint, part=f"（第 {i + 1}/{len(chunks)} 段）"),
                ))
            if on_progress:
                on_progress(len(chunks), len(chunks) + 1)
            data = await self._ask_json(
                prompts.MERGE_SYSTEM.format(meeting_date=md),
                f"【會議日期】{md}\n\n【各段筆記】\n" + llm_json_dump(notes),
            )
        return SummaryResult(
            title=to_tw(str(data.get("title") or "").strip())[:40],
            overview=to_tw(str(data.get("overview") or "").strip())[:1000],
            key_points=str_list(data.get("key_points")),
            decisions=str_list(data.get("decisions")),
            open_issues=str_list(data.get("open_issues")),
            tasks=_drop_fake_due(normalize_tasks(data.get("tasks")), meeting_date, text),
        )


def _drop_fake_due(tasks: list[dict], meeting_date: str, transcript: str) -> list[dict]:
    """模型常把「沒提到期限」填成會議當天；逐字稿沒說「今天」就當作沒有期限。"""
    if any(w in transcript for w in ("今天", "今日", "當天", "会后", "會後馬上")):
        return tasks
    return [{**t, "due_date": None if t["due_date"] == meeting_date else t["due_date"]} for t in tasks]


def llm_json_dump(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=1)
