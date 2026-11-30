"""讀取 .env 設定。所有模型名稱、網址都可以在 .env 改，不用動程式。"""
import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


BASE_URL = os.getenv("IAI_BASE_URL", "https://eric49.iai.nkust.edu.tw/c217/v1").rstrip("/")
API_KEY = os.getenv("IAI_API_KEY", "")

CHAT_MODEL = os.getenv("CHAT_MODEL", "Qwen3.8-Flash-Next")
CORRECT_MODEL = os.getenv("CORRECT_MODEL") or CHAT_MODEL  # 「AI 檢查錯字」用的模型，預設同聊天模型
ASR_MODEL = os.getenv("ASR_MODEL", "qwen3-asr-1.7b")
ASR_LANGUAGE = os.getenv("ASR_LANGUAGE", "")  # 例如 zh；留空則不傳，由模型自動判斷

SEGMENT_SECONDS = int(os.getenv("SEGMENT_SECONDS", "300"))      # 逐字稿時間標記的段落長度（秒）
# 送 ASR 的音訊格式：auto = 先用 mp3（檔案小），伺服器不支援就自動改 flac；也可指定 mp3 / flac / wav
ASR_AUDIO_FORMAT = os.getenv("ASR_AUDIO_FORMAT", "auto").strip().lower()
# 每次送 ASR 的檔案大小上限（MB）。學校伺服器 nginx 擋 1MB 以上，預設 0.9
ASR_MAX_MB = float(os.getenv("ASR_MAX_MB", "0.9"))
# AI 檢查錯字：每次送多少字（AI 只回傳錯字清單，輸出很短，所以每次可以送比較多）
REFINE_CHUNK_CHARS = int(os.getenv("REFINE_CHUNK_CHARS", "2000"))
# 摘要完成後是否自動在背景請 AI 檢查逐字稿錯字（預設 0 = 要按按鈕才開始，減少學校伺服器負擔）
AUTO_REFINE = _bool("AUTO_REFINE", "0")
# 把「會議主題與專有名詞」傳給語音辨識模型當提示
ASR_USE_PROMPT = _bool("ASR_USE_PROMPT", "1")
ASR_PROMPT_CHARS = int(os.getenv("ASR_PROMPT_CHARS", "200"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "300"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "600"))
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "3"))  # NFR-07：外部服務失敗最多重試 3 次
NETWORK_ATTEMPTS = int(os.getenv("NETWORK_ATTEMPTS", "6"))  # 網路瞬斷（DNS 失敗、連線中斷）的重試次數，約撐 1 分鐘

# 同時送出的語音辨識請求數。伺服器常回 429 或逾時就調小（摘要與 AI 請求一律一次一個）
ASR_CONCURRENCY = max(1, int(os.getenv("ASR_CONCURRENCY", "2")))
# 分流：兩個請求之間至少間隔幾秒，避免一次灌進 IAI 雲端
ASR_INTERVAL = float(os.getenv("ASR_INTERVAL", "0.5"))
LLM_INTERVAL = float(os.getenv("LLM_INTERVAL", "2"))
# 伺服器回忙碌（429/5xx）時整體暫停的秒數：第一次 COOLDOWN_BASE，之後加倍到 COOLDOWN_MAX
COOLDOWN_BASE = float(os.getenv("COOLDOWN_BASE", "20"))
COOLDOWN_MAX = float(os.getenv("COOLDOWN_MAX", "120"))

# 關閉 Qwen3 的思考模式可以快很多。auto = 先嘗試關閉，伺服器不支援就自動改回；1 = 一律關閉；0 = 不處理
DISABLE_THINKING = os.getenv("DISABLE_THINKING", "auto").strip().lower()
if DISABLE_THINKING in ("true", "yes", "on"):
    DISABLE_THINKING = "1"
# 額外要附在 chat/completions 請求裡的 JSON，例如 {"top_p":0.8}
EXTRA_CHAT_BODY = json.loads(os.getenv("EXTRA_CHAT_BODY", "{}") or "{}")

VERIFY_SSL = _bool("VERIFY_SSL", "1")
MOCK = _bool("MOCK", "0")  # 1 = 不呼叫真的 API，用假資料展示流程

# ---------- 會議摘要（UC05：FR-07、FR-08）----------
SUMMARY_MODEL = os.getenv("SUMMARY_MODEL") or CHAT_MODEL
# 逐字稿超過這個字數就「先分段整理重點、再彙整」，避免一次塞太多給模型
SUMMARY_DIRECT_CHARS = int(os.getenv("SUMMARY_DIRECT_CHARS", "12000"))
SUMMARY_CHUNK_CHARS = int(os.getenv("SUMMARY_CHUNK_CHARS", "6000"))
TIMEZONE = os.getenv("TIMEZONE", "Asia/Taipei")

# ---------- 帳號（UC01：FR-01、FR-02；NFR-03）----------
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "14"))
COOKIE_SECURE = _bool("COOKIE_SECURE", "0")  # 部署到 HTTPS 時請設 1

# 系統對外網址（Google 登入回呼、行事曆訂閱網址會用到）
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8080").rstrip("/")

# ---------- LINE（UC08：FR-13）----------
# LINE Developers → Messaging API channel 的 Channel access token / Channel secret
LINE_CHANNEL_TOKEN = os.getenv("LINE_CHANNEL_TOKEN", "").strip()
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()
LINE_API_BASE = os.getenv("LINE_API_BASE", "https://api.line.me").rstrip("/")

# ---------- 行事曆（UC09：FR-14）----------
# 有填 Google OAuth 用戶端就能「綁定 Google 日曆、直接寫入」；沒填則用 .ics 行事曆（Google／Apple／Outlook 都能匯入或訂閱）
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_API_BASE = os.getenv("GOOGLE_API_BASE", "https://www.googleapis.com").rstrip("/")
GOOGLE_TOKEN_URL = os.getenv("GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
GOOGLE_AUTH_URL = os.getenv("GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth")

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "mobile_secretary.db"
