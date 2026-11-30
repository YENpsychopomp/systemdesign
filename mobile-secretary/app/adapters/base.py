"""介面（NFR-08）：服務只依賴這些介面，要換 ASR、LLM、LINE 或行事曆供應商時，只需要新增一個 Adapter。

對應作業 4 設計類別：
  SpeechRecognizer <|.. IAIAsrAdapter
  Summarizer       <|.. LlmAdapter
  LineGateway      <|.. LineAdapter
  CalendarGateway  <|.. GoogleCalendarAdapter（CalendarAdapter）、IcsCalendarAdapter
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class SummaryResult:
    title: str = ""
    overview: str = ""
    key_points: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    open_issues: list[str] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)  # {content, owner, due_date(YYYY-MM-DD 或 None)}

    def summary_dict(self) -> dict:
        return {"title": self.title, "overview": self.overview, "key_points": self.key_points,
                "decisions": self.decisions, "open_issues": self.open_issues}


@dataclass
class CalendarResult:
    succeeded: list[str] = field(default_factory=list)      # task id
    failed: list[str] = field(default_factory=list)
    missing_due_date: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    note: str = ""


class SpeechRecognizer(ABC):
    @abstractmethod
    async def transcribe(self, audio: Path, prompt: str = "") -> str:
        """把一段音檔轉成文字。"""


class Summarizer(ABC):
    @abstractmethod
    async def summarize(self, transcript: str, meeting_date: str, hint: str = "") -> SummaryResult:
        """從逐字稿產生摘要並擷取待辦任務。"""


class LineGateway(ABC):
    @abstractmethod
    async def send_text(self, target: str, text: str) -> None:
        """把文字送到 LINE（target = user／group ID）。"""


class CalendarGateway(ABC):
    name: str = ""

    @abstractmethod
    async def create_event(self, binding: dict, task: dict) -> str:
        """把一個任務寫成行事曆事件（以期限為事件日期），回傳事件 ID。"""
