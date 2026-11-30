"""模擬模式（MOCK=1）：不連 API，用假資料走完整流程，方便離線開發與展示。"""
import asyncio
import re
from pathlib import Path

_SAMPLES = [
    (
        "嗯那我们今天主要是要讨论那个移动秘书的进度 呃 目前ASR的部分仕祁那边已经可以串接IAI的语音识别了 "
        "然后摘要的部分我这边有在测Q问3.8 flash 目前算是唯一比较稳定的 那个nemo tron 120B测起来不太稳定",
        "那我們今天主要是要討論移動秘書的進度。目前 ASR 的部分，仕祁那邊已經可以串接 IAI 的語音辨識了。\n\n"
        "摘要的部分我這邊有在測 Qwen3.8-Flash，目前算是唯一比較穩定的；Nemotron 120B 測起來不太穩定。",
    ),
    (
        "然后前端的话诚轩那边要做左右两栏 左边是修正后的逐字稿 右边可以跟它聊天 让它帮忙整理摘要跟规划未来方向 "
        "LINE记事本跟行事历的整合育伸说下礼拜三之前可以先做一个版本 孟泽那边资料库的ERD要再改一下 把DeliveryRecord加进去",
        "前端的話，誠軒那邊要做左右兩欄：左邊是修正後的逐字稿，右邊可以跟它聊天，讓它幫忙整理摘要跟規劃未來方向。\n\n"
        "LINE 記事本跟行事曆的整合，育伸說下禮拜三之前可以先做一個版本。孟澤那邊資料庫的 ERD 要再改一下，把 DeliveryRecord 加進去。",
    ),
    (
        "那测试的部分我们12月8号之前要跑完 期末报告是12月16号 大家有问题吗 好 那就先这样 下次开会是礼拜五",
        "測試的部分我們 12 月 8 號之前要跑完，期末報告是 12 月 16 號。大家有問題嗎？好，那就先這樣，下次開會是禮拜五。",
    ),
]
_RAW_TO_FIXED = {raw: fixed for raw, fixed in _SAMPLES}
_counter: dict[str, int] = {}


async def transcribe(path: Path) -> str:
    await asyncio.sleep(1.2)
    m = re.search(r"seg_(\d{3})", path.name)
    idx = int(m.group(1)) if m else 0
    return _SAMPLES[idx % len(_SAMPLES)][0]


_MOCK_FIXES = [
    {"from": "Q問3.8 flash", "to": "Qwen3.8-Flash", "reason": "模型名稱"},
    {"from": "nemo tron", "to": "Nemotron", "reason": "模型名稱"},
    {"from": "語音識別", "to": "語音辨識", "reason": "台灣用語"},
]


async def chat(messages: list[dict]) -> str:
    await asyncio.sleep(1.0)
    user = messages[-1]["content"]
    if "會議記錄秘書" in messages[0]["content"]:
        import datetime as dt, json, re
        m = re.search(r"(\d{4}-\d{2}-\d{2})", user)
        d = dt.date.fromisoformat(m.group(1)) if m else dt.date.today()
        wed = d + dt.timedelta(days=(2 - d.weekday()) % 7 + 7)  # 下週三
        return json.dumps({
            "title": "移動秘書進度週會",
            "overview": "本週確認語音辨識已串接完成、摘要模型以 Qwen3.8-Flash 為主，並分配前端、LINE／行事曆整合與資料庫的工作。",
            "key_points": ["ASR 已能串接 iAI 語音辨識", "摘要模型目前以 Qwen3.8-Flash 最穩定，Nemotron 120B 不穩定",
                           "前端採左右兩欄：左逐字稿、右 AI 助理"],
            "decisions": ["測試在 12/8 前完成", "期末報告 12/16"],
            "open_issues": ["ERD 需補上 DeliveryRecord"],
            "tasks": [
                {"content": "完成 LINE 記事本與行事曆整合第一版", "owner": "育伸", "due_date": wed.isoformat()},
                {"content": "修改 ERD，加入 DeliveryRecord", "owner": "孟澤", "due_date": None},
                {"content": "完成前端左右兩欄介面", "owner": "誠軒", "due_date": None},
                {"content": "完成系統測試", "owner": "", "due_date": f"{d.year}-12-08"},
            ],
        }, ensure_ascii=False)
    if "【逐字稿片段】" in user:
        import json
        return json.dumps([f for f in _MOCK_FIXES if f["from"] in user], ensure_ascii=False)
    for raw, fixed in _RAW_TO_FIXED.items():
        if raw in user:
            return fixed
    return "（模擬回覆）"


_CANNED = {
    "摘要": """## 會議摘要

**主題**：移動秘書專題進度同步

### 討論重點
- ASR 已能串接 IAI 語音辨識（仕祁）
- 摘要模型目前以 **Qwen3.8-Flash** 最穩定；Nemotron 120B 不穩定
- 前端採左右兩欄：左逐字稿、右聊天（誠軒）

### 決議
- 測試於 **12/8** 前完成，期末報告 **12/16**

### 未解決
- ERD 需補上 `DeliveryRecord`（孟澤）""",
    "待辦": """| 任務 | 負責人 | 期限 | 備註 |
|---|---|---|---|
| LINE 記事本／行事曆整合第一版 | 育伸 | 下週三 | |
| ERD 加入 DeliveryRecord | 孟澤 | 未指定 | |
| 前端左右兩欄介面 | 誠軒 | 未指定 | |
| 系統測試 | 全員 | 12/8 | |""",
}


async def chat_stream(messages: list[dict]):
    q = messages[-1]["content"]
    text = next((v for k, v in _CANNED.items() if k in q), "（模擬模式）這是示範回覆。接上真正的 API 後，這裡會是模型依據逐字稿的回答。")
    for i in range(0, len(text), 6):
        await asyncio.sleep(0.03)
        yield text[i : i + 6]
