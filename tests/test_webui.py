from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from hatchling.builders.wheel import WheelBuilder

from jarvis.config import Settings
from jarvis.interfaces.webui import WebHub, create_app


def _runtime(data_dir: Path):
    return SimpleNamespace(
        settings=Settings(
            _env_file=None, data_dir=data_dir, llm_model="", llm_provider="openai_compat"
        ),
        registry=SimpleNamespace(all=list),
        telegram=None,
        google=None,
        scheduler=None,
    )


def test_index_and_static_assets_are_served(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = TestClient(create_app(_runtime(tmp_path)))

    index = client.get("/")
    assert index.status_code == 200
    assert index.headers["content-type"].startswith("text/html")
    assert "/static/style.css" in index.text
    assert "/static/app.js" in index.text

    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert ":root" in css.text

    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("application/javascript")
    assert "fetch('/api/chat'" in script.text


def test_static_route_only_serves_known_assets(tmp_path):
    client = TestClient(create_app(_runtime(tmp_path)))

    response = client.get("/static/%2e%2e%2fwebui.py")
    assert response.status_code == 404
    assert client.get("/static/missing.js").status_code == 404


def test_existing_status_api_remains_available(tmp_path):
    response = TestClient(create_app(_runtime(tmp_path))).get("/api/status")

    assert response.status_code == 200
    assert response.json() == {
        "busy": False,
        "model": "",
        "provider": "openai_compat",
        "tools": 0,
        "telegram": False,
        "google": False,
        "gmail": False,
        "scheduler": False,
    }


def test_wheel_contains_frontend_assets(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = Path(next(WheelBuilder(str(repo)).build(directory=str(dist), versions=["standard"])))

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())

    assert {
        "jarvis/interfaces/static/index.html",
        "jarvis/interfaces/static/style.css",
        "jarvis/interfaces/static/app.js",
    } <= names


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        None,
        {"tts_rate": 119},
        {"tts_rate": 261},
        {"tts_enabled": 1},
        {"voice_autosend": "false"},
        {"font_size": 17},
        {"reduced_motion": 0},
    ],
)
def test_invalid_preferences(tmp_path, invalid):
    client = TestClient(create_app(_runtime(tmp_path)))
    assert client.post("/api/settings", json=invalid).status_code == 400
    assert not (tmp_path / "settings.json").exists()


def test_public_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "llm_api_key": "private",
                "llm_model": "model",
                "llm_base_url": "https://example.org",
                "tts_rate": "bad",
                "unknown": True,
            }
        )
    )
    events = []

    async def capture(self, event):
        events.append(event)

    monkeypatch.setattr(WebHub, "publish", capture)
    client = TestClient(create_app(_runtime(tmp_path)))
    result = client.get("/api/settings")
    assert result.json()["tts_rate"] == 185
    assert "private" not in result.text
    result = client.post(
        "/api/settings",
        json={
            "unknown": 1,
            "llm_api_key": "other",
            "tts_rate": 192,
            "font_size": 19,
            "reduced_motion": True,
        },
    )
    assert result.status_code == 200
    assert "private" not in result.text and "llm_api_key" not in str(events)
    assert events[0]["settings"] == result.json()["settings"]
    assert "unknown" not in path.read_text() and "private" in path.read_text()
    assert TestClient(create_app(_runtime(tmp_path))).get("/api/settings").json()["font_size"] == 19


def test_model_swap(tmp_path, monkeypatch):
    auth = []

    async def models(self, url, headers):
        auth.append(headers["Authorization"])
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "get", models)
    rt = _runtime(tmp_path)
    rt.llm = None
    rt.memory = None
    rt.registry.unregister = lambda name: None
    rt.registry.register = lambda tool: None
    rt.agent = SimpleNamespace(set_llm=lambda llm: None)
    client = TestClient(create_app(rt))
    for url in ["file:///tmp", "https://user:secret@example.org", "https://example.org?key=bad"]:
        assert client.post("/api/model", json={"base_url": url, "model": "a"}).status_code == 400
    for model, extra in [
        ("a", {"api_key": "private"}),
        ("b", {}),
        ("c", {"api_key": ""}),
        ("d", {"base_url": "https://other.example"}),
    ]:
        payload = {"base_url": "https://example.org", "model": model, **extra}
        assert client.post("/api/model", json=payload).status_code == 200
        result = client.get("/api/model")
        assert "private" not in result.text
        assert (
            result.json()["current"]["active_model"]
            == client.get("/api/status").json()["model"]
            == model
        )
        assert rt.llm.default_model == model
    assert auth == ["Bearer private"] * 3 + ["Bearer local"]
