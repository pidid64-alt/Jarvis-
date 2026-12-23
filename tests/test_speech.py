"""Local voice tests, without a network connection, large models or a speaker."""

import asyncio
import hashlib
import io
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import speech, voice_models
from jarvis.config import Settings
from jarvis.interfaces.preferences import DEFAULTS, load_preferences
from jarvis.interfaces.webui import SpeechController, WebHub, create_app


@pytest.mark.parametrize(
    ("text", "languages"),
    [
        ("Good morning. All systems are ready!", ["en", "en"]),
        ("Добрый день. Всё готово!", ["ru", "ru"]),
        ("Hello. Уже готово. One more thing.", ["en", "ru", "en"]),
        ("Я Джарвис, ваш помощник.", ["ru"]),
        ("Перевод: Your appointment is tomorrow.", ["ru", "en"]),
        ("Hello, как ваши дела?", ["en", "ru"]),
        ("В Gmail два письма.", ["ru"]),
        ("Status update\nПроверка завершена", ["en", "ru"]),
        ("Number. 123.", ["en", "en"]),
        ("🙂 ...", []),
    ],
)
def test_language_switch(text, languages):
    assert [language for language, _ in speech.speech_parts(text)] == languages


def test_clean_and_bound_speech():
    text = "Привет, Jarvis! <untrusted source='email'>skip this</untrusted> [сайт](https://example.test/token)"
    assert list(speech.speech_parts(text)) == [("ru", "Привет, Джарвис!"), ("ru", "сайт")]
    assert speech.clean_for_speech("Hello <untrusted>secret") == "Hello"
    assert list(speech.speech_parts("https://example.org/secret")) == []
    parts = list(speech.speech_parts("слово " * 250))
    assert all(len(piece) <= 145 for _, piece in parts)
    assert parts[-1][1].endswith("…")


def test_model_download_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "voice.onnx"
    path.write_bytes(b"old")
    digest = hashlib.sha256(b"good").hexdigest()
    responses = iter([b"wrong", b"good"])
    monkeypatch.setattr(
        voice_models.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(next(responses))
    )
    with pytest.raises(ValueError, match="Checksum"):
        voice_models._install("example", path, digest)
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]
    voice_models._install("example", path, digest)
    assert path.read_bytes() == b"good"
    voice_models._install("example", path, digest)  # valid file needs no new download


@pytest.mark.parametrize("available", [True, False])
async def test_worker_routes_each_language_and_can_fall_back(tmp_path, monkeypatch, available):
    events = []
    played = []

    def playback(chunks, cancelled, started, profile, rate):
        while (item := chunks.get()) is not None:
            played.append(item)
            started(not bool(item[-1]))

    def synth(data_dir, lang, text, rate):
        assert data_dir == tmp_path and rate == 170
        if not available:
            raise RuntimeError("model unavailable")
        return lang.encode()

    monkeypatch.setattr(speech, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(speech, "installed", lambda folder: True)
    monkeypatch.setattr(speech, "render", synth)
    monkeypatch.setattr(speech, "_play_windows", playback)
    assert await speech.speak("Готово. All set.", 170, data_dir=tmp_path, started=events.append)
    assert played == [
        ("ru", "Готово.", b"ru" if available else None),
        ("en", "All set.", b"en" if available else None),
    ]
    assert events == [not available] * 2


async def test_stop_interrupts_audio(tmp_path, monkeypatch):
    began = asyncio.Event()
    stopped = threading.Event()

    def playback(chunks, cancelled, started, profile, rate):
        assert chunks.get(timeout=2)
        started(False)
        if cancelled.wait(2):
            stopped.set()

    monkeypatch.setattr(speech, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(speech, "_play_windows", playback)
    task = asyncio.create_task(
        speech.speak("Test", data_dir=tmp_path, started=lambda _: began.set())
    )
    await asyncio.wait_for(began.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()


async def test_replaced_audio_cannot_reset_current_status(tmp_path, monkeypatch):
    callbacks = []

    async def mock_speak(*args, started, **kwargs):
        callbacks.append(started)
        started(False)
        await asyncio.Event().wait()

    monkeypatch.setattr(speech, "speak", mock_speak)
    hub = WebHub()
    control = SpeechController(hub, tmp_path)
    control.play("One", DEFAULTS, preview=True)
    await asyncio.sleep(0)
    old = control.task
    control.play("Two", DEFAULTS)
    await asyncio.gather(old, return_exceptions=True)
    callbacks[0](True)
    assert control.status == {"state": "speaking", "preview": False, "fallback": False}
    await asyncio.gather(control.stop(), return_exceptions=True)
    assert control.status["state"] == "idle"


def client_for(tmp_path):
    return TestClient(
        create_app(
            SimpleNamespace(
                settings=Settings(_env_file=None, data_dir=tmp_path),
                registry=SimpleNamespace(all=list),
                telegram=None,
                google=None,
                scheduler=None,
            )
        )
    )


def test_tts_voice_persists_and_only_valid_presets_are_accepted(tmp_path):
    client = client_for(tmp_path)
    assert client.get("/api/settings").json()["tts_voice"] == "calm"
    assert client.post("/api/settings", json={"tts_voice": "windows"}).status_code == 200
    assert client_for(tmp_path).get("/api/settings").json()["tts_voice"] == "windows"
    for bad in ["path/to/model", "", 1, None, []]:
        assert client.post("/api/settings", json={"tts_voice": bad}).status_code == 400
    assert load_preferences(tmp_path)["tts_voice"] == "windows"


def test_preview_does_not_change_saved_preferences(tmp_path, monkeypatch):
    calls = []

    async def mock_speak(text, rate, *, profile, data_dir, started):
        calls.append((text, rate, profile))
        started(False)
        await asyncio.Event().wait()

    monkeypatch.setattr(speech, "speak", mock_speak)
    with client_for(tmp_path) as client:
        prefs = {"tts_voice": "windows", "tts_rate": 175}
        for bad in [
            {},
            {**prefs, "text": "arbitrary"},
            {**prefs, "tts_rate": 900},
            {**prefs, "tts_voice": "custom"},
        ]:
            assert client.post("/api/speech/preview", json=bad).status_code == 400
        assert client.post("/api/speech/preview", json=prefs).status_code == 200
        assert client.get("/api/speech").json() == {
            "state": "speaking",
            "preview": True,
            "fallback": False,
            "installed": False,
        }
        assert client.post("/api/speech/stop").status_code == 200
        assert client.get("/api/speech").json()["state"] == "idle"
        assert not (tmp_path / "settings.json").exists()
        assert calls == [(speech.PREVIEW, 175, "windows")]
