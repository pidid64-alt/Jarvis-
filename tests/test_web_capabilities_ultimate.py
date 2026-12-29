from __future__ import annotations

import base64
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from jarvis.config import Settings
from jarvis.interfaces.webui import WebHub, create_app


def _runtime(tmp_path):
    return SimpleNamespace(
        settings=Settings(
            _env_file=None,
            data_dir=tmp_path,
            llm_model="",
            llm_provider="openai_compat",
        ),
        config=SimpleNamespace(
            pilot=SimpleNamespace(enabled=False),
            vision=SimpleNamespace(enabled=False, local_only=True),
        ),
        registry=SimpleNamespace(all=list),
        telegram=None,
        google=None,
        scheduler=None,
        agent=None,
        llm=None,
        pilot=None,
        vision=None,
        device_manager=None,
    )


def _wait_for(predicate) -> None:
    for _ in range(200):
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "background web task did not publish its result"


def test_capabilities_and_voice_routes_use_fake_runtime(tmp_path, monkeypatch):
    instances = []

    class FakeVoiceRuntime:
        def __init__(self, data_dir, **kwargs):
            self.data_dir = data_dir
            self.kwargs = kwargs
            self.running = False
            instances.append(self)

        def start(self):
            self.running = True

        def stop(self):
            self.running = False

    monkeypatch.setattr("jarvis.voice_runtime.VoiceRuntime", FakeVoiceRuntime)
    rt = _runtime(tmp_path)
    rt.pilot = object()
    rt.vision = object()
    rt.device_manager = object()
    with TestClient(create_app(rt)) as client:
        capabilities = client.get("/api/capabilities")
        assert capabilities.status_code == 200
        assert capabilities.json() == {
            "pilot": True,
            "vision": True,
            "devices": True,
            "continuous_voice": False,
        }
        assert client.post("/api/voice/start", json=[]).status_code == 400
        assert client.post(
            "/api/voice/start", json={"speech_language": "de"}
        ).status_code == 400
        started = client.post(
            "/api/voice/start",
            json={"speech_language": "en", "wake_word_enabled": False},
        )
        assert started.status_code == 200
        assert started.json()["running"] is True
        assert instances[-1].kwargs["language"] == "en"
        assert instances[-1].kwargs["wake_word_enabled"] is False
        assert client.get("/api/capabilities").json()["continuous_voice"] is True
        assert client.post("/api/settings", json={"speech_language": "ru"}).status_code == 200
        assert len(instances) == 2
        assert instances[-1].kwargs["language"] == "ru"
        assert instances[-1].running is True
        assert client.post("/api/voice/stop").json()["running"] is False
        assert client.get("/api/capabilities").json()["continuous_voice"] is False


def test_pilot_route_requires_confirmation_and_publishes_result(tmp_path, monkeypatch):
    events = []
    approvals = []

    async def publish(self, event):
        events.append(event)

    async def approve(self, request):
        approvals.append(request)
        return True

    monkeypatch.setattr(WebHub, "publish", publish)
    monkeypatch.setattr(WebHub, "confirm", approve)

    class FakePilot:
        def __init__(self):
            self.config = SimpleNamespace(enabled=True)
            self._confirmer = None
            self.tasks = []

        def set_confirmer(self, confirmer):
            self._confirmer = confirmer

        async def run(self, task):
            self.tasks.append(task)
            return SimpleNamespace(status="completed", message="done", steps=1)

        def stop(self):
            pass

    pilot = FakePilot()
    rt = _runtime(tmp_path)
    rt.pilot = pilot
    with TestClient(create_app(rt)) as client:
        assert client.post("/api/pilot", json={}).status_code == 400
        assert client.post("/api/pilot", json=[]).status_code == 400
        response = client.post("/api/pilot", json={"task": "open notepad"})
        assert response.status_code == 200
        _wait_for(lambda: pilot.tasks == ["open notepad"])
        _wait_for(lambda: any(event.get("type") == "answer" for event in events))
    assert len(approvals) == 1
    assert approvals[0].tool.name == "pilot_run"
    assert pilot._confirmer is None


def test_vision_route_decodes_local_image_without_capture(tmp_path, monkeypatch):
    events = []

    async def publish(self, event):
        events.append(event)

    monkeypatch.setattr(WebHub, "publish", publish)

    class FakeVision:
        def __init__(self):
            self.config = SimpleNamespace(local_only=True, max_image_bytes=1000)
            self.calls = []

        async def analyze(self, image, question, *, source):
            self.calls.append((image, question, source))
            return SimpleNamespace(text="local result", provider="fake", source=source)

    vision = FakeVision()
    rt = _runtime(tmp_path)
    rt.vision = vision
    encoded = base64.b64encode(b"\xff\xd8\xfflocal-test").decode("ascii")
    with TestClient(create_app(rt)) as client:
        response = client.post(
            "/api/vision",
            json={"question": "What is shown?", "source": "image", "image": encoded},
        )
        assert response.status_code == 200
        _wait_for(lambda: len(vision.calls) == 1)
        _wait_for(lambda: any(event.get("type") == "vision" for event in events))
    assert vision.calls[0][0] == b"\xff\xd8\xfflocal-test"
    assert vision.calls[0][1:] == ("What is shown?", "image")
    assert any(event.get("type") == "answer" for event in events)


def test_chat_rejects_non_object_json_without_touching_agent(tmp_path):
    rt = _runtime(tmp_path)
    with TestClient(create_app(rt)) as client:
        response = client.post("/api/chat", json=[])
        assert response.status_code == 400
        assert response.json()["status"] == "error"
