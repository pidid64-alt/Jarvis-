"""Shared desktop preferences for startup and live updates."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from jarvis.speech import PROFILES

DEFAULTS = {
    "tts_enabled": True,
    "tts_rate": 185,
    "tts_voice": "calm",
    "voice_autosend": True,
    "font_size": 16,
    "reduced_motion": False,
    "llm_base_url": "",
    "llm_model": "",
    "llm_api_key": "",
}


def valid(name, value):
    if name not in DEFAULTS or type(value) is not type(DEFAULTS[name]):
        return False
    if name == "tts_voice":
        return value in PROFILES
    if name == "tts_rate":
        return 120 <= value <= 260
    if name == "font_size":
        return value in (14, 16, 19)
    if isinstance(value, str):
        if not value or value != value.strip() or not value.isprintable():
            return False
        if name == "llm_base_url":
            try:
                url = httpx.URL(value)
                return (
                    url.scheme in ("http", "https")
                    and bool(url.host)
                    and not url.userinfo
                    and not any(c in value for c in "?# \\")
                    and len(value) <= 2048
                )
            except (httpx.InvalidURL, ValueError):
                return False
        if name == "llm_api_key":
            return value.isascii() and len(value) <= 8192
        return len(value) <= 256
    return True


def load_preferences(data_dir: Path) -> dict:
    result = DEFAULTS.copy()
    try:
        stored = json.loads((data_dir / "settings.json").read_text("utf-8"))
    except (OSError, ValueError):
        return result
    if isinstance(stored, dict):
        result.update({k: v for k, v in stored.items() if valid(k, v)})
    if not result["llm_base_url"] or not result["llm_model"]:
        result.update(llm_base_url="", llm_model="", llm_api_key="")
    return result


def save_preferences(data_dir: Path, values: dict) -> dict:
    merged = {**load_preferences(data_dir), **values}
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=data_dir, mode="w", encoding="utf-8", delete=False) as f:
            tmp = Path(f.name)
            json.dump(merged, f, ensure_ascii=False, indent=2)
        tmp.replace(data_dir / "settings.json")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return merged


def key_for(url, saved, settings):
    if url.rstrip("/") == saved["llm_base_url"].rstrip("/") and saved["llm_api_key"]:
        return saved["llm_api_key"]
    if (
        url.rstrip("/") == settings.llm_base_url.rstrip("/")
        and settings.llm_provider != "anthropic"
    ):
        return settings.llm_api_key
    return ""
