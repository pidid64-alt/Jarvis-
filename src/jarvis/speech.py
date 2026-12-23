"""Local bilingual speech. Rendering and playback run away from the chat event loop."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import re
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

from jarvis.voice_models import MODELS

log = logging.getLogger("jarvis.speech")
PROFILES = ("calm", "windows", "classic")
PREVIEW = "Здравствуйте. Я Джарвис, ваш личный помощник. I'm here whenever you need me."
_RENDER_LOCK = threading.Lock()


def clean_for_speech(text: str, limit: int = 600) -> str:
    """Keep prose, without narrating markup, credentials in URLs, or tool payloads."""
    text = re.sub(
        r"<untrusted\b[^>]*>.*?(?:</untrusted>|$)", " ", text, flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(r"\x60{3}.*?(?:\x60{3}|$)", " ", text, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[\x60#*_>|<>\[\]]", " ", text)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    cleaned = "\n".join(lines).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rsplit(" ", 1)[0].rstrip() + "…"
    return cleaned


def speech_parts(text: str) -> Iterator[tuple[str, str]]:
    """Switch between clauses, keeping names and abbreviations with their sentence."""
    previous = "ru"
    for sentence in re.split(r"(?<=[.!?…;])\s+|\n+", clean_for_speech(text)):
        if re.search(r"[А-Яа-яЁё]", sentence):
            sentence = re.sub(r"(?i)\bjarvis\b(?=[,.!?]|$)", "Джарвис", sentence)
        groups: list[tuple[str, str]] = []
        # A comma in "Я Джарвис, ваш помощник" is a pause, not a new utterance.
        for phrase in re.split(r"(?<=[:,—–])\s+", sentence):
            ru = re.findall(r"[А-Яа-яЁё]+", phrase)
            en = re.findall(r"[A-Za-z]+", phrase)
            if not (ru or en or re.search(r"\d", phrase)):
                continue
            if ru or en:
                previous = "ru" if ru and (len(en) <= 1 or len(ru) >= len(en)) else "en"
            if previous == "ru":
                phrase = re.sub(r"\bjarvis\b", "Джарвис", phrase, flags=re.IGNORECASE)
            if groups and groups[-1][0] == previous:
                phrase = groups.pop()[1] + " " + phrase
            groups.append((previous, phrase))
        # Bound latency and the size of the neural model's working buffers.
        for lang, phrase in groups:
            for chunk in textwrap.wrap(phrase, width=145, break_on_hyphens=False):
                yield lang, chunk


def installed(data_dir: Path) -> bool:
    return all(
        (data_dir / "voices" / (name + suffix)).is_file()
        for name in MODELS.values()
        for suffix in (".onnx", ".onnx.json")
    )


@lru_cache(maxsize=2)
def _model(path: Path):
    import onnxruntime as ort
    from piper_tts import PiperConfig, PiperVoice

    cfg = json.loads(path.with_suffix(".onnx.json").read_text(encoding="utf-8"))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    session = ort.InferenceSession(
        str(path), sess_options=options, providers=["CPUExecutionProvider"]
    )
    return PiperVoice(config=PiperConfig.from_dict(cfg), session=session)


def warm_up(data_dir: Path, language: str) -> None:
    """Overlap loading one likely voice with the model's response time."""
    try:
        with _RENDER_LOCK:
            _model(data_dir / "voices" / (MODELS[language] + ".onnx"))
    except Exception as exc:
        # Normal playback can still fall back to installed Windows voices.
        log.debug("Could not warm up voice (%s)", type(exc).__name__)


def release_models() -> None:
    """Reclaim the model working sets after a conversation goes quiet."""
    _model.cache_clear()


def render(data_dir: Path, language: str, text: str, rate: int) -> bytes:
    """Generate mono PCM16 at 22,050 Hz, entirely in memory."""
    from piper_tts import SynthesisConfig

    # Piper shares its phonemizer between voices. Cancellation can leave one
    # inference finishing in a worker while a new request has already arrived.
    with _RENDER_LOCK:
        model = _model(data_dir / "voices" / (MODELS[language] + ".onnx"))
        config = SynthesisConfig(length_scale=1.12 * 185 / rate, volume=0.82)
        return b"".join(chunk.audio_int16_bytes for chunk in model.synthesize(text, config))


def _windows_voices(speaker, female: bool) -> dict:
    from win32com.client import Dispatch

    # OneCore includes Pavel on Windows builds where legacy SAPI lists only Irina.
    tokens = list(speaker.GetVoices())
    try:
        category = Dispatch("SAPI.SpObjectTokenCategory")
        category.SetId(r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices", False)
        tokens.extend(category.EnumerateTokens())
    except Exception:
        pass
    voices = {}
    for token in tokens:
        locale = int(token.GetAttribute("Language").split(";")[0], 16) & 0x3FF
        lang = {25: "ru", 9: "en"}.get(locale)
        if lang and (
            lang not in voices or token.GetAttribute("Gender") == ("Female" if female else "Male")
        ):
            voices[lang] = token
    return voices


def _play_windows(
    chunks, cancelled: threading.Event, started: Callable[[bool], None], profile: str, rate: int
) -> None:
    """Only this worker owns the Windows audio device and COM objects."""
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    try:
        speaker = Dispatch("SAPI.SpVoice")
        tokens = None
        while not cancelled.is_set():
            part = chunks.get()
            if part is None or cancelled.is_set():
                break
            lang, phrase, pcm = part
            if pcm:
                stream = Dispatch("SAPI.SpMemoryStream")
                fmt = Dispatch("SAPI.SpAudioFormat")
                fmt.Type = 22  # SAFT22kHz16BitMono
                stream.Format = fmt
                # A short pause separates sentences even when both are queued.
                stream.SetData(pcm + bytes(2205 * 2))
                speaker.SpeakStream(stream, 1)  # async, ordered by SAPI
            else:
                if tokens is None:
                    tokens = _windows_voices(speaker, profile == "classic")
                if lang not in tokens:
                    raise RuntimeError("No matching Windows voice")
                speaker.Voice = tokens[lang]
                speaker.Rate = round((rate - 185) / 19) - 1
                speaker.Speak(phrase, 1 | 16)  # async, plain text only
            started(profile == "calm" and not pcm)
        while not cancelled.is_set() and not speaker.WaitUntilDone(40):
            pass
        if cancelled.is_set():
            speaker.Speak("", 1 | 2)  # purge all queued audio
            speaker.WaitUntilDone(300)
    finally:
        pythoncom.CoUninitialize()


def _system_speak(text: str, rate: int) -> None:
    # Keep the original non-Windows web launch usable without Windows APIs.
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("rate", rate)
    engine.say(text)
    engine.runAndWait()


async def speak(
    text: str,
    rate: int = 185,
    *,
    profile: str = "calm",
    data_dir: Path = Path("data"),
    started: Callable[[bool], None] | None = None,
) -> bool:
    """Play one reply. Stop queued Windows audio on task cancellation."""
    parts = list(speech_parts(text))
    if not parts:
        return False
    if sys.platform != "win32":
        if started:
            started(True)
        await asyncio.to_thread(_system_speak, clean_for_speech(text), rate)
        return True

    loop = asyncio.get_running_loop()
    cancelled = threading.Event()
    chunks = queue.SimpleQueue()

    def notify(fallback: bool):
        if started and not cancelled.is_set():
            loop.call_soon_threadsafe(started, fallback)

    player = asyncio.create_task(
        asyncio.to_thread(_play_windows, chunks, cancelled, notify, profile, rate)
    )
    try:
        neural = profile == "calm" and installed(data_dir)
        for lang, phrase in parts:
            if player.done():
                break
            pcm = None
            if neural:
                try:
                    pcm = await asyncio.to_thread(render, data_dir, lang, phrase, rate)
                except Exception as exc:
                    log.warning("Local synthesis failed (%s), using Windows", type(exc).__name__)
                    neural = False
            chunks.put((lang, phrase, pcm))
        chunks.put(None)
        await asyncio.shield(player)
        return True
    finally:
        cancelled.set()
        chunks.put(None)
        if not player.done():
            await asyncio.shield(player)


def speak_sync(text: str, rate: int = 185) -> bool:
    try:
        return asyncio.run(speak(text, rate))
    except Exception as exc:
        log.warning("Speech failed (%s)", type(exc).__name__)
        return False
