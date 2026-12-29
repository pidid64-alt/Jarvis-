"""Local bilingual speech recognition and text-to-speech facade.

Recognition is performed by Vosk on the CPU.  Models are downloaded only when
first needed, extracted without path traversal, and cached per language.  No
microphone audio is sent to a cloud service by this module.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import urllib.request
import wave
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from jarvis.speech import clean_for_speech, speak, speak_sync

__all__ = [
    "clean_for_speech",
    "speak",
    "speak_sync",
    "transcribe_wav",
    "transcribe_wav_sync",
]

log = logging.getLogger(__name__)

_VOSK_MODELS = {
    "ru": (
        "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip",
        "vosk-model-small-ru-0.22",
    ),
    "en": (
        "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
        "vosk-model-small-en-us-0.15",
    ),
}
# Kept for compatibility with older callers/imports.
_VOSK_URL, _VOSK_DIRNAME = _VOSK_MODELS["ru"]
_max_model_bytes = 250_000_000
_models: dict[tuple[str, str], object] = {}


def _language(language: str) -> str:
    value = (language or "ru").lower().replace("_", "-").split("-")[0]
    if value not in _VOSK_MODELS:
        raise ValueError(f"Локальная STT-модель недоступна для языка {language!r}")
    return value


def _model_dir(data_dir: Path, language: str = "ru") -> Path:
    return Path(data_dir) / _VOSK_MODELS[_language(language)][1]


def _download(url: str, destination: Path) -> None:
    """Download to a sibling temporary file with a hard size limit."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
            while chunk := response.read(131072):
                if output.tell() + len(chunk) > _max_model_bytes:
                    raise RuntimeError("Speech model is unexpectedly large")
                output.write(chunk)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _safe_extract(archive: zipfile.ZipFile, destination: Path) -> None:
    """Extract only regular files below *destination* (no symlinks/.. members)."""
    root = destination.resolve()
    for member in archive.infolist():
        name = PurePosixPath(member.filename)
        if name.is_absolute() or ".." in name.parts:
            raise RuntimeError(f" unsafe path in speech model archive: {member.filename}")
        mode = member.external_attr >> 16
        if mode & 0o170000 == 0o120000:  # symbolic link
            raise RuntimeError("Symbolic links are not allowed in speech models")
        target = (destination / Path(*name.parts)).resolve()
        if root != target and root not in target.parents:
            raise RuntimeError("Speech model archive escapes its destination")
        if member.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as source, target.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)


def ensure_model(data_dir: Path, language: str = "ru") -> Path:
    """Return a local Vosk model directory, downloading it atomically if needed."""
    lang = _language(language)
    target = _model_dir(Path(data_dir), lang)
    if (target / "conf").exists():
        return target
    url, dirname = _VOSK_MODELS[lang]
    target.parent.mkdir(parents=True, exist_ok=True)
    archive_path = target.parent / (dirname + ".zip")
    if not archive_path.exists():
        log.info("Downloading local %s speech model", lang)
        _download(url, archive_path)
    temporary = target.parent / (dirname + ".unpacking")
    if temporary.exists():
        # A previous interrupted extraction is never reused.
        import shutil

        shutil.rmtree(temporary)
    temporary.mkdir()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            _safe_extract(archive, temporary)
        unpacked = temporary / dirname
        if not (unpacked / "conf").exists():
            raise RuntimeError("Speech model archive has an unexpected layout")
        if target.exists():
            import shutil

            shutil.rmtree(target)
        os.replace(unpacked, target)
    finally:
        import shutil

        shutil.rmtree(temporary, ignore_errors=True)
    archive_path.unlink(missing_ok=True)
    if not (target / "conf").exists():
        raise RuntimeError("Speech model was unpacked incorrectly")
    return target


def _model(language: str, data_dir: Path):
    lang = _language(language)
    key = (lang, str(_model_dir(data_dir, lang)))
    if key not in _models:
        from vosk import Model

        _models[key] = Model(str(ensure_model(data_dir, lang)))
    return _models[key]


def transcribe_wav_sync(
    wav_bytes: bytes, data_dir: Path, language: str = "ru"
) -> str:
    """Transcribe a 16 kHz, mono, 16-bit WAV clip using an offline model.

    ``language='auto'`` is opt-in multilingual mode and lazily tries both local
    models; it never sends audio to a cloud service.
    """
    if (language or "").lower().replace("_", "-") == "auto":
        candidates = []
        for candidate in ("ru", "en"):
            try:
                candidates.append(transcribe_wav_sync(wav_bytes, data_dir, candidate))
            except Exception:
                # A missing optional language model must not disable the other
                # language or turn into a cloud fallback.
                continue
        return max(candidates, key=len) if candidates else ""
    from vosk import KaldiRecognizer

    lang = _language(language)
    with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
        if reader.getframerate() != 16000 or reader.getnchannels() != 1:
            raise ValueError("Нужен WAV 16 кГц, моно")
        if reader.getsampwidth() != 2:
            raise ValueError("Нужен WAV с 16-битными PCM-сэмплами")
        recognizer = KaldiRecognizer(_model(lang, Path(data_dir)), 16000)
        parts = []
        while True:
            chunk = reader.readframes(4000)
            if not chunk:
                break
            if recognizer.AcceptWaveform(chunk):
                parts.append(json.loads(recognizer.Result()).get("text", ""))
        parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
    return " ".join(part for part in parts if part).strip()


async def transcribe_wav(
    wav_bytes: bytes, data_dir: Path, language: str = "ru"
) -> str:
    return await asyncio.to_thread(transcribe_wav_sync, wav_bytes, Path(data_dir), language)


def release_models() -> None:
    """Drop cached Vosk models so a low-memory machine can unload them."""
    _models.clear()


if __name__ == "__main__":
    # Keep the old voice-model installer entry point available.
    from jarvis.voice_models import install

    from jarvis.config import get_settings

    install(get_settings().data_dir)
