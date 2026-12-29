"""Continuous local microphone loop with silence detection and wake-word gating.

The loop is deliberately independent of the AI agent.  It records only while
started by the user, stops on request, and never sends audio to a cloud STT
provider.  Voice ID, when enabled, is a fail-closed gate for commands.
"""

from __future__ import annotations

import io
import logging
import re
import struct
import threading
import wave
from collections.abc import Callable
from pathlib import Path

from jarvis.voice import transcribe_wav_sync
from jarvis.voice_id import VoiceID, VoiceIDError

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
CHANNELS = 1
CHUNK = 1024


def rms(data: bytes) -> float:
    """RMS amplitude of little-endian signed 16-bit PCM bytes."""
    count = len(data) // 2
    if not count:
        return 0.0
    samples = struct.unpack(f"<{count}h", data[: count * 2])
    return (sum(sample * sample for sample in samples) / count) ** 0.5


def frames_to_wav(frames: list[bytes], sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(CHANNELS)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(b"".join(frames))
    return buffer.getvalue()


def record_until_silence(
    *,
    sample_rate: int = SAMPLE_RATE,
    silence_threshold: float = 500,
    silence_seconds: float = 1.2,
    startup_silence_seconds: float = 8.0,
    max_seconds: float = 30.0,
    stop_event: threading.Event | None = None,
    on_speech: Callable[[], None] | None = None,
) -> bytes:
    """Record the default microphone until a real silence/end-of-speech boundary.

    ``sounddevice`` is imported only when recording starts.  The stop event is
    checked between blocks, so stopping the UI does not wait for a full clip.
    """
    if stop_event is None:
        stop_event = threading.Event()
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise RuntimeError(
            "Для микрофона установите optional-зависимость sounddevice"
        ) from exc

    chunks_per_second = sample_rate / CHUNK
    silence_chunks = max(1, round(silence_seconds * chunks_per_second))
    startup_chunks = max(1, round(startup_silence_seconds * chunks_per_second))
    max_chunks = max(1, round(max_seconds * chunks_per_second))
    frames: list[bytes] = []
    silence_count = 0
    has_speech = False
    try:
        with sd.RawInputStream(
            samplerate=sample_rate,
            channels=CHANNELS,
            dtype="int16",
            blocksize=CHUNK,
        ) as stream:
            for _ in range(max_chunks):
                if stop_event.is_set():
                    break
                raw, _ = stream.read(CHUNK)
                data = bytes(raw)
                frames.append(data)
                amplitude = rms(data)
                if amplitude > silence_threshold:
                    if not has_speech and on_speech is not None:
                        on_speech()
                    has_speech = True
                    silence_count = 0
                elif not has_speech and len(frames) >= startup_chunks:
                    break
                elif has_speech:
                    silence_count += 1
                    if silence_count >= silence_chunks:
                        break
    except Exception as exc:
        raise RuntimeError(f"Микрофон недоступен: {exc}") from exc
    return frames_to_wav(frames, sample_rate)


def wav_to_float(wav: bytes):
    """Convert a PCM WAV clip to the float array expected by Voice ID."""
    import numpy as np

    with wave.open(io.BytesIO(wav), "rb") as reader:
        if reader.getframerate() != SAMPLE_RATE or reader.getnchannels() != CHANNELS:
            raise ValueError("Voice ID needs 16 kHz mono PCM")
        if reader.getsampwidth() != 2:
            raise ValueError("Voice ID needs 16-bit PCM")
        samples = reader.readframes(reader.getnframes())
    return np.frombuffer(samples, dtype="<i2").astype(np.float32) / 32768.0


def split_wake_word(text: str, wake_word: str = "jarvis") -> tuple[bool, str]:
    """Return ``(heard_wake_word, command_text)`` without substring false positives."""
    normalized = " ".join((text or "").split())
    if not normalized:
        return False, ""
    # Vosk normally returns lowercase text.  Accept both Latin and Cyrillic
    # spellings, plus common polite prefixes, while preserving the original
    # string for the command slice (Cyrillic and Latin lengths can differ).
    words = [wake_word]
    if wake_word == "jarvis":
        words.append("джарвис")
    for word in words:
        pattern = re.compile(
            rf"(?i)(?<!\w)(?:(?:hey|okay|ok)\s+|(?:окей|эй)\s+)?{re.escape(word)}\b\s*[,!.:?]?\s*"
        )
        match = pattern.search(normalized)
        if match:
            return True, normalized[match.end() :].strip(" ,!.:?")
    return False, ""


class VoiceRuntime:
    """A stoppable background voice session shared by desktop interfaces."""

    def __init__(
        self,
        data_dir: Path,
        *,
        language: str = "ru",
        wake_word: str = "jarvis",
        wake_word_enabled: bool = True,
        voice_id: VoiceID | None = None,
        on_text: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_interrupt: Callable[[], None] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.language = language
        self.wake_word = wake_word
        self.wake_word_enabled = wake_word_enabled
        self.voice_id = voice_id
        self.on_text = on_text
        self.on_error = on_error
        self.on_interrupt = on_interrupt
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._record_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="jarvis-voice", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)
        self._thread = None

    def record_once(self) -> str:
        """Record and transcribe one clip synchronously (useful for CLI/UI)."""
        self._stop_event.clear()
        wav = record_until_silence(
            stop_event=self._stop_event, on_speech=self._interrupt
        )
        return self._process_wav(wav)

    def _transcribe(self, wav: bytes) -> str:
        if self.language == "auto":
            # Auto mode is explicitly opt-in and loads each local model only
            # when first used.  Prefer the recognition with actual text; if both
            # return text, prefer the one containing the configured wake word.
            candidates = []
            for language in ("ru", "en"):
                try:
                    candidates.append(transcribe_wav_sync(wav, self.data_dir, language))
                except Exception as exc:
                    log.debug("Local %s STT unavailable: %s", language, type(exc).__name__)
            if not candidates:
                return ""
            return max(
                candidates,
                key=lambda value: (
                    bool(split_wake_word(value, self.wake_word)[0]) if self.wake_word_enabled else False,
                    len(value),
                ),
            )
        return transcribe_wav_sync(wav, self.data_dir, self.language)

    def _interrupt(self) -> None:
        if self.on_interrupt is not None:
            try:
                self.on_interrupt()
            except Exception:
                log.debug("Voice interrupt callback failed", exc_info=True)

    def _process_wav(self, wav: bytes) -> str:
        if self.voice_id is not None and self.voice_id.config.enabled:
            try:
                audio = wav_to_float(wav)
                self.voice_id.require_owner(audio)
            except (VoiceIDError, ValueError, wave.Error) as exc:
                self._report(f"Голос не подтверждён: {exc}")
                return ""
        try:
            text = self._transcribe(wav)
        except Exception as exc:
            self._report(f"Распознавание речи не удалось: {type(exc).__name__}")
            return ""
        if not self.wake_word_enabled:
            return text
        heard, command = split_wake_word(text, self.wake_word)
        return command if heard else ""

    def _report(self, message: str) -> None:
        if self.on_error is not None:
            try:
                self.on_error(message)
            except Exception:
                log.debug("Voice error callback failed", exc_info=True)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._record_lock:
                    if self._stop_event.is_set():
                        break
                    wav = record_until_silence(
                        stop_event=self._stop_event, on_speech=self._interrupt
                    )
                if self._stop_event.is_set() or not wav:
                    break
                text = self._process_wav(wav)
                if text and self.on_text is not None and not self._stop_event.is_set():
                    self.on_text(text)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._report(str(exc))
                # A disconnected microphone should not spin at 100% CPU.
                self._stop_event.wait(1.0)


__all__ = [
    "VoiceRuntime",
    "frames_to_wav",
    "record_until_silence",
    "rms",
    "split_wake_word",
    "wav_to_float",
]
