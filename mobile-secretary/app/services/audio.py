"""AudioStorageService 與音檔處理：儲存／刪除音檔、轉檔、切段、送語音辨識（FR-04、FR-05）。

音檔一律轉成 16kHz 單聲道並壓縮切段，每次送出 < ASR_MAX_MB（學校伺服器擋 1MB 以上），
遇到 413 自動切更小、伺服器不吃 mp3 自動改 flac。
"""
import asyncio
import contextvars
import shutil
import subprocess
import uuid
import wave
from pathlib import Path

from fastapi import UploadFile

from .. import config, llm_client
from ..adapters import get_speech_recognizer

ALLOWED_EXT = {".mp3", ".wav", ".m4a", ".mp4", ".webm", ".ogg", ".flac", ".aac"}
current_hint: contextvars.ContextVar[str] = contextvars.ContextVar("hint", default="")
_sems: dict[str, asyncio.Semaphore] = {}


def _asr_sem() -> asyncio.Semaphore:
    return _sems.setdefault("asr", asyncio.Semaphore(config.ASR_CONCURRENCY))


class AudioStorageService:
    @staticmethod
    async def save(file: UploadFile) -> Path:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in ALLOWED_EXT:
            raise ValueError(f"不支援的格式 {ext or '(無副檔名)'}，請上傳：{', '.join(sorted(ALLOWED_EXT))}")
        dest = config.UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
        limit = config.MAX_UPLOAD_MB * 1024 * 1024
        size = 0
        with dest.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise ValueError(f"檔案超過 {config.MAX_UPLOAD_MB} MB 上限")
                out.write(chunk)
        return dest

    @staticmethod
    def delete(path: str | Path | None) -> None:
        if path:
            Path(path).unlink(missing_ok=True)


# ---------- 音檔切段 ----------

def ffmpeg_exe() -> str | None:
    """優先用系統的 ffmpeg；沒有的話用 pip 套件 imageio-ffmpeg 內建的版本（Windows 免安裝）。"""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate() or 1)


def split_audio(path: Path, workdir: Path) -> list[tuple[float, Path]]:
    """一律轉成 16kHz 單聲道 wav（ASR 伺服器最不會出錯的格式），並依 SEGMENT_SECONDS 切段。"""
    exe = ffmpeg_exe()
    if not exe:
        if path.suffix.lower() in (".wav", ".mp3", ".flac"):
            return [(0.0, path)]
        raise RuntimeError(f"找不到 ffmpeg，無法轉換 {path.suffix} 音檔。請執行 pip install imageio-ffmpeg，或改上傳 wav／mp3")
    proc = subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
         "-f", "segment", "-segment_time", str(config.SEGMENT_SECONDS), "-reset_timestamps", "1",
         "-c:a", "pcm_s16le", str(workdir / "seg_%03d.wav")],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"音檔轉換失敗（檔案可能損毀或不是音訊）：{proc.stderr.strip()[-300:]}")
    result, t = [], 0.0
    for f in sorted(workdir.glob("seg_*.wav")):
        d = wav_duration(f)
        if d < 0.3:  # 切到最後的極短殘段，略過
            continue
        result.append((t, f))
        t += d
    if not result:
        raise RuntimeError("音檔裡沒有可辨識的聲音")
    return result


# 各格式每秒大約幾 bytes（16kHz 單聲道），用來估算一次可以送幾秒
_BYTES_PER_SEC = {"mp3": 6000, "flac": 26000, "wav": 32000}
_ENCODE_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "48k"],
    "flac": ["-c:a", "flac"],
    "wav": ["-c:a", "pcm_s16le"],
}
_MIN_PIECE_SEC = 5.0
_state = {"format": None}  # auto 模式下記住伺服器能吃的格式


def _asr_format() -> str:
    f = config.ASR_AUDIO_FORMAT
    if f in _ENCODE_ARGS:
        return f
    return _state["format"] or "mp3"


def _encode_piece(src: Path, start: float, dur: float, fmt: str, out: Path) -> Path:
    proc = subprocess.run(
        [ffmpeg_exe() or "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}",
         "-i", str(src), "-ac", "1", "-ar", "16000", *_ENCODE_ARGS[fmt], str(out)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"音檔編碼失敗：{proc.stderr.strip()[-300:]}")
    return out


async def transcribe_range(src: Path, start: float, dur: float, workdir: Path) -> str:
    """把 src 的 [start, start+dur) 壓縮後送 ASR；太大就對半切，遇到 413 也對半切。"""
    limit = config.ASR_MAX_MB * 1024 * 1024
    fmt = _asr_format()
    if dur > _MIN_PIECE_SEC and dur * _BYTES_PER_SEC[fmt] > limit:
        return await _split_and_transcribe(src, start, dur, workdir)
    out = workdir / f"{src.stem}_{start:09.2f}_{uuid.uuid4().hex[:6]}.{fmt}"  # 每段每塊都要唯一，避免併行時互相覆蓋
    await asyncio.to_thread(_encode_piece, src, start, dur, fmt, out)
    try:
        if out.stat().st_size > limit and dur > _MIN_PIECE_SEC:
            return await _split_and_transcribe(src, start, dur, workdir)
        async with _asr_sem():
            return await get_speech_recognizer().transcribe(out, prompt=current_hint.get())
    except llm_client.UpstreamError as e:
        if e.status == 413 and dur > _MIN_PIECE_SEC:
            config.ASR_MAX_MB = max(0.1, config.ASR_MAX_MB * 0.5)  # 伺服器上限比預期小，之後都用更小的段
            return await _split_and_transcribe(src, start, dur, workdir)
        if e.status == 400 and config.ASR_AUDIO_FORMAT == "auto" and fmt == "mp3":
            _state["format"] = "flac"  # 伺服器解不開 mp3，改用 flac 並記住
            return await transcribe_range(src, start, dur, workdir)
        if e.status == 413:
            raise llm_client.UpstreamError("伺服器上傳上限太小，連 5 秒的音訊都送不進去，請調小 ASR_MAX_MB 或詢問平台管理者", 413) from e
        raise
    finally:
        out.unlink(missing_ok=True)


async def _split_and_transcribe(src: Path, start: float, dur: float, workdir: Path) -> str:
    fmt = _asr_format()
    piece = max(_MIN_PIECE_SEC, config.ASR_MAX_MB * 1024 * 1024 * 0.9 / _BYTES_PER_SEC[fmt])
    n = max(2, int(-(-dur // piece)))
    step = dur / n
    texts = await asyncio.gather(*(transcribe_range(src, start + k * step, step, workdir) for k in range(n)))
    return " ".join(t.strip() for t in texts if t.strip())


