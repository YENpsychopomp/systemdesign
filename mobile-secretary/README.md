# 移動秘書 Mobile Secretary

> 115-1 系統分析與設計 第 5 組｜上傳一段會議錄音，摘要、待辦、行事曆一次搞定

上傳會議錄音 → iAI 語音辨識成逐字稿 → LLM 整理討論重點、決議與待辦任務（內容／負責人／期限）→ 一鍵把摘要推播到 LINE、把任務寫進行事曆。摘要與任務都可以手動修改。

## 快速開始

```bash
pip install -r requirements.txt
cp .env.example .env          # Windows：copy .env.example .env
# 編輯 .env，至少填 IAI_API_KEY
uvicorn app.main:app --port 8080
```

用瀏覽器開 http://localhost:8080 → 註冊帳號 → 上傳錄音。

Windows 也可以直接雙擊 `啟動移動秘書.bat`（會自動安裝套件、啟動伺服器、打開瀏覽器）。

- 需要能連到 eric49.iai.nkust.edu.tw 的網路（校內或 VPN）。
- 沒有 iAI 金鑰也想先看流程：`.env` 設 `MOCK=1`。
- API 文件：http://localhost:8080/docs
- 執行測試：`pip install pytest` 後執行 `python -m pytest tests`
- 資料存在 `data/mobile_secretary.db`（SQLite），伺服器重啟後資料都還在；處理到一半的會議會標記為「處理中斷」，按「重新處理」只補做沒完成的部分。

## 五大功能模組

| 模組 | 功能 | 在哪裡 |
|---|---|---|
| 1 帳號管理 | 註冊與登入、綁定 LINE、綁定行事曆 | 登入頁、「設定」 |
| 2 音檔管理 | 上傳會議音檔、語音辨識、歷史會議查詢（名稱／內容／日期）與刪除 | 「會議」 |
| 3 會議摘要 | 自動產生摘要（重點、決議、待確認）、擷取待辦任務、檢視與編輯 | 會議頁右側「摘要」「任務」 |
| 4 任務管理 | 依狀態／期限／負責人篩選與排序、新增修改、更新狀態（待辦／進行中／已完成） | 「任務」 |
| 5 自動化整合 | 摘要送 LINE、任務寫入行事曆、失敗通知與重送 | 會議頁上方按鈕、「設定 → 傳送紀錄」 |

另外：AI 助理（針對會議提問、產生正式會議紀錄等）、逐字稿 AI 挑錯字、任務「交給 Agent」產生提示詞（企劃書未來延伸）。

## 處理流程

`等待中 → 辨識中 → 摘要中 → 完成`（失敗則為「失敗」，可重新處理）

1. **辨識中**：音檔轉成 16kHz 單聲道、壓縮切段（每次 < 1MB），送 iAI ASR；「專有名詞」會一起當提示；結果用 OpenCC 在本機轉台灣繁體。
2. **摘要中**：LLM 產生 JSON 格式的摘要與任務。期限用「會議日期」換算（例如「下禮拜三」→ 實際日期）。逐字稿超過 12,000 字會先分段整理再彙整。
3. **完成**：刪除原始音檔（NFR-04），逐字稿、摘要、任務存在資料庫。

## 設定 LINE（UC08）

> LINE Notify 已於 2025/3/31 停止服務。現在改用 **LINE 官方帳號 + Messaging API**：
> 機器人加入小組群組後，系統把摘要**推播到群組**。Messaging API 目前沒有建立「群組記事本」的功能，
> 需要的話可以在 LINE 裡把這則訊息存到記事本。

1. 到 [LINE Developers](https://developers.line.biz/) 建立 Provider 與 **Messaging API channel**（會同時建立 LINE 官方帳號）。
2. 在 channel 的「Messaging API」分頁發行 **Channel access token**，填到 `.env` 的 `LINE_CHANNEL_TOKEN`；「Basic settings」的 **Channel secret** 填到 `LINE_CHANNEL_SECRET`。
3. 在 LINE Official Account Manager 開啟「允許加入群組」。
4. 取得群組 ID（擇一）：
   - **用 webhook（推薦）**：用 [ngrok](https://ngrok.com/) 把本機開到公開網址（`ngrok http 8080`），在 channel 的 Webhook URL 填 `https://xxxx.ngrok-free.app/api/line/webhook` 並開啟 Use webhook。把機器人拉進群組後在群組輸入「綁定」，機器人會回覆群組 ID，設定頁也會列出來可以直接選。
   - 只想送給自己：channel「Basic settings」最下面的 **Your user ID**（U 開頭）。
5. 在「設定 → 綁定 LINE」貼上 ID → 「傳送測試訊息」確認。

免費方案每月有訊息則數上限，課堂展示足夠。

## 設定行事曆（UC09）

**方式一：.ics 行事曆（不用任何金鑰，預設）**
「設定 → 綁定行事曆 → 使用 .ics 行事曆」。寫入的任務會：
- 可以在任務頁「下載 .ics」匯入 Google／Apple／Outlook；
- 系統部署到公開網址（並設定 `APP_BASE_URL`）後，可以把「訂閱網址」加到 Google 日曆（其他日曆 →「透過網址新增」），之後寫入的任務會自動出現。
- 每個任務也有「Google」按鈕，可以用 Google 日曆範本手動加入。

**方式二：直接寫入 Google 日曆（需要 OAuth）**
1. [Google Cloud Console](https://console.cloud.google.com/) 建立專案 → 啟用 **Google Calendar API**。
2. 「OAuth 同意畫面」選外部、加入組員的 Gmail 為測試使用者。
3. 「憑證 → 建立 OAuth 用戶端 ID → 網頁應用程式」，已授權的重新導向 URI 填 `http://localhost:8080/api/google/callback`（部署後改成正式網址）。
4. 把用戶端 ID／密鑰填到 `.env` 的 `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET`，重新啟動。
5. 「設定 → 連結 Google 日曆」。任務以期限寫成全天事件；再寫一次會更新同一個事件，不會重複。

沒有期限的任務不會寫入，結果會顯示「N 項沒有期限」。

## 架構（對應作業 4 設計類別）

```
app/
  main.py                控制器：AccountController、MeetingController、SummaryController、TaskController
  services/
    auth.py              AuthService（PBKDF2 密碼雜湊、登入憑證）
    audio.py             AudioStorageService＋音檔切段、送 ASR
    processing.py        MeetingProcessingService（辨識 → 摘要，狀態機）
    integration.py       IntegrationService（LINE、行事曆、DeliveryRecord、重送）
  adapters/
    base.py              介面：SpeechRecognizer、Summarizer、LineGateway、CalendarGateway；SummaryResult、CalendarResult
    iai.py               IAIAsrAdapter、LlmAdapter
    line.py              LineAdapter（Messaging API）
    calendar.py          GoogleCalendarAdapter、IcsCalendarAdapter
  retry.py               RetryExecutor（最多 3 次，NFR-07）
  llm_client.py          呼叫 iAI（分流、忙碌時暫停、重試）
  db.py                  SQLite 資料表（領域模型）
  prompts.py             所有 Prompt（含版本號）
static/index.html        前端（單頁）
tests/                   單元測試（24 項）
docs/需求對照表.md        FR／NFR 與實作對照
```

要換 ASR、LLM、LINE 或行事曆供應商：在 `adapters/` 新增一個實作對應介面的類別，再到 `adapters/__init__.py` 換掉即可（NFR-08）。

## API 一覽

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/api/auth/register`、`/api/auth/login`、`/api/auth/logout` | 帳號（UC01） |
| GET／PUT／DELETE | `/api/bindings`、`/api/bindings/line`、`/api/bindings/calendar/ics`、`/api/bindings/{channel}` | 綁定（UC02） |
| GET | `/api/google/connect`、`/api/google/callback` | Google 日曆 OAuth |
| POST | `/api/line/webhook` | LINE webhook（記錄群組 ID） |
| POST | `/api/meetings` | 上傳音檔（UC03），回 202 |
| GET | `/api/meetings?q=&date_from=&date_to=` | 歷史會議查詢（UC10） |
| GET／PATCH／DELETE | `/api/meetings/{id}` | 會議詳情、修改標題／日期／逐字稿、刪除 |
| POST | `/api/meetings/{id}/reprocess` | 失敗後重新處理 |
| PUT | `/api/meetings/{id}/summary` | 編輯摘要（UC06） |
| POST | `/api/meetings/{id}/send-line` | 摘要送 LINE（UC08） |
| GET／POST／PATCH／DELETE | `/api/tasks`、`/api/tasks/{id}` | 任務管理（UC07） |
| POST | `/api/tasks/calendar` | 任務寫入行事曆（UC09） |
| GET | `/api/tasks/export.ics`、`/api/calendar/{token}.ics` | 下載／訂閱 .ics |
| GET／POST | `/api/deliveries`、`/api/deliveries/{id}/resend` | 傳送紀錄、重新傳送（FR-15） |
| POST | `/api/chat` | AI 助理（SSE 串流） |

## 常見問題

- **413 Request Entity Too Large**：學校伺服器限制單次上傳約 1MB，程式會自動壓縮切段、遇到 413 再切小；仍失敗就把 `ASR_MAX_MB` 調小。
- **502 Bad Gateway／摘要失敗**：學校模型伺服器忙碌。程式會分流並自動暫停重試；還是失敗時逐字稿會保留，稍後按「重新處理」只會重做摘要。
- **getaddrinfo failed**：網路或 VPN 瞬斷，會自動重試；斷太久就等網路恢復再按「重新處理」。
- **逐字稿是簡體**：沒有安裝 `opencc-python-reimplemented`，請重新 `pip install -r requirements.txt`。
- **LINE 回 400**：ID 錯誤，或機器人不在那個群組裡。
- **Qwen3.8-Flash-Next 回 502**：學校的模型暫時故障。`.env` 的 `CHAT_MODEL` 可以先改成 `nemotron-omni-30b`（2026/12/1 實測可用）再重新啟動。登入後開 `http://localhost:8080/api/diag/llm?model=模型名稱`，可以測試某個模型現在能不能用。
