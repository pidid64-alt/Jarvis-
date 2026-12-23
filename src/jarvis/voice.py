"""Voice facade for local bilingual speech and offline Vosk transcription."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import urllib.request
import wave
import zipfile
from pathlib import Path

from jarvis.speech import clean_for_speech, speak, speak_sync

__all__ = ["clean_for_speech", "speak", "speak_sync", "transcribe_wav", "transcribe_wav_sync"]

log = logging.getLogger("jarvis.voice")

_VOSK_URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
_VOSK_DIRNAME = "vosk-model-small-ru-0.22"

_model = None  # кеш Vosk-модели


# ---------- STT: распознавать речь ----------


def _model_dir(data_dir: Path) -> Path:
    return Path(data_dir) / _VOSK_DIRNAME


def ensure_model(data_dir: Path) -> Path:
    """Скачивает и распаковывает модель Vosk при первом запуске."""
    target = _model_dir(Path(data_dir))
    if (target / "conf").exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    zip_path = target.parent / (_VOSK_DIRNAME + ".zip")
    if not zip_path.exists():
        log.info("Скачиваю модель распознавания речи (%s)…", _VOSK_URL)
        urllib.request.urlretrieve(_VOSK_URL, zip_path)
    log.info("Распаковываю модель Vosk…")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(target.parent)
    zip_path.unlink(missing_ok=True)
    if not (target / "conf").exists():
        raise RuntimeError("Модель Vosk распакована некорректно")
    return target


def transcribe_wav_sync(wav_bytes: bytes, data_dir: Path) -> str:
    """WAV (16 кГц, моно, 16 бит) → текст. Русский, офлайн."""
    from vosk import KaldiRecognizer, Model

    global _model
    if _model is None:
        _model = Model(str(ensure_model(data_dir)))
    with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
        if reader.getframerate() != 16000 or reader.getnchannels() != 1:
            raise ValueError("Нужен WAV 16 кГц, моно")
        recognizer = KaldiRecognizer(_model, 16000)
        parts = []
        while True:
            chunk = reader.readframes(4000)
            if not chunk:
                break
            if recognizer.AcceptWaveform(chunk):
                parts.append(json.loads(recognizer.Result()).get("text", ""))
        parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
    return " ".join(p for p in parts if p).strip()


async def transcribe_wav(wav_bytes: bytes, data_dir: Path) -> str:
    return await asyncio.to_thread(transcribe_wav_sync, wav_bytes, data_dir)
