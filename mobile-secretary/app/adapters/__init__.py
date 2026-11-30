"""依設定挑選要用的 Adapter。服務層只透過這裡拿到「介面」，不直接依賴實作（NFR-08）。"""
from .. import config
from .base import CalendarGateway, LineGateway, SpeechRecognizer, Summarizer
from .calendar import GoogleCalendarAdapter, IcsCalendarAdapter
from .iai import IAIAsrAdapter, LlmAdapter
from .line import LineAdapter, MockLineAdapter


def get_speech_recognizer() -> SpeechRecognizer:
    return IAIAsrAdapter()  # 模擬模式由 llm_client 處理


def get_summarizer() -> Summarizer:
    return LlmAdapter()


def get_line_gateway() -> LineGateway:
    if config.MOCK and not config.LINE_CHANNEL_TOKEN:
        return MockLineAdapter()
    return LineAdapter()


def get_calendar_gateway(provider: str) -> CalendarGateway:
    return GoogleCalendarAdapter() if provider == "google" else IcsCalendarAdapter()


def line_configured() -> bool:
    return bool(config.LINE_CHANNEL_TOKEN) or config.MOCK


def google_configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)
