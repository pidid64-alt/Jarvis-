from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from hatchling.builders.wheel import WheelBuilder

from jarvis.config import Settings
from jarvis.interfaces.webui import create_app


def _runtime(data_dir: Path):
    return SimpleNamespace(
        settings=Settings(_env_file=None, data_dir=data_dir, llm_model="", llm_provider="openai_compat"),
        registry=SimpleNamespace(all=list),
        telegram=None,
        google=None,
        scheduler=None,
    )


def test_index_and_static_assets_are_served(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = TestClient(create_app(_runtime(tmp_path)))

    index = client.get('/')
    assert index.status_code == 200
    assert index.headers['content-type'].startswith('text/html')
    assert '/static/style.css' in index.text
    assert '/static/app.js' in index.text

    css = client.get('/static/style.css')
    assert css.status_code == 200
    assert css.headers['content-type'].startswith('text/css')
    assert ':root' in css.text

    script = client.get('/static/app.js')
    assert script.status_code == 200
    assert script.headers['content-type'].startswith('application/javascript')
    assert "fetch('/api/chat'" in script.text


def test_static_route_only_serves_known_assets(tmp_path):
    client = TestClient(create_app(_runtime(tmp_path)))

    response = client.get('/static/%2e%2e%2fwebui.py')
    assert response.status_code == 404
    assert client.get('/static/missing.js').status_code == 404


def test_existing_status_api_remains_available(tmp_path):
    response = TestClient(create_app(_runtime(tmp_path))).get('/api/status')

    assert response.status_code == 200
    assert response.json() == {
        'busy': False,
        'model': '',
        'provider': 'openai_compat',
        'tools': 0,
        'telegram': False,
        'google': False,
        'scheduler': False,
    }


def test_wheel_contains_frontend_assets(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    dist = tmp_path / 'dist'
    dist.mkdir()
    wheel = Path(next(WheelBuilder(str(repo)).build(directory=str(dist), versions=['standard'])))

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())

    assert {
        'jarvis/interfaces/static/index.html',
        'jarvis/interfaces/static/style.css',
        'jarvis/interfaces/static/app.js',
    } <= names
