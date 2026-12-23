"""Веб-интерфейс Джарвиса v3: FastAPI + SSE + самодостаточная страница.

Дизайн: тёмная «стеклянная» тема, живой фон, аватары, экран приветствия,
панель настроек с горячей сменой модели (пресеты + свой эндпоинт),
голосовые ответы и распознавание речи.

Запуск: `jarvis web` → http://127.0.0.1:8080
       `jarvis web --host 0.0.0.0` → плюс доступ с телефона в той же Wi-Fi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from jarvis.core.tools.base import ConfirmRequest
from jarvis.interfaces.runtime import Runtime

log = logging.getLogger("jarvis.webui")

_STATIC_DIR = Path(__file__).with_name("static")
_STATIC_ASSETS = {"style.css": "text/css", "app.js": "application/javascript"}

_CONFIRM_TIMEOUT = 600.0

# Пресеты провайдеров для переключения модели в настройках (все бесплатные).
LLM_PRESETS = [
    {
        "id": "ollama-cloud",
        "name": "Ollama Cloud — бесплатно",
        "base_url": "https://ollama.com/v1",
        "models": ["gpt-oss:20b-cloud", "gemma4:31b-cloud"],
        "key_hint": "ключ: ollama.com → Settings → API keys",
    },
    {
        "id": "groq",
        "name": "Groq — быстро, бесплатно",
        "base_url": "https://api.groq.com/openai/v1",
        "models": ["qwen/qwen3.8-27b", "llama-3.3-70b-versatile"],
        "key_hint": "ключ: console.groq.com → API Keys",
    },
    {
        "id": "github",
        "name": "GitHub Models — бесплатно",
        "base_url": "https://models.github.ai/inference",
        "models": ["openai/gpt-oss-120b", "openai/gpt-4.1-mini"],
        "key_hint": "ключ: github.com/settings/tokens (право Models)",
    },
    {
        "id": "local-8787",
        "name": "Локальный сервер (kimi-web)",
        "base_url": "http://127.0.0.1:8787/v1",
        "models": ["kimi-web"],
        "key_hint": "ваш web2api-сервер: только разговор, инструменты (поиск, чтение сайтов, память) он не умеет",
    },
    {
        "id": "local-ollama",
        "name": "Локальная Ollama (офлайн)",
        "base_url": "http://localhost:11434/v1",
        "models": ["qwen3:1.7b", "qwen2.5:1.5b"],
        "key_hint": "нужен запущенный ollama serve",
    },
]


@dataclass
class WebHub:
    """Широковещательные события для браузера + подтверждения кнопками."""

    clients: set = field(default_factory=set)
    pending: dict = field(default_factory=dict)
    busy: bool = False

    async def publish(self, event: dict) -> None:
        for queue in list(self.clients):
            try:
                queue.put_nowait(event)
            except Exception:
                self.clients.discard(queue)

    def publish_nowait(self, event: dict) -> None:
        """Синхронная публикация — безопасна внутри отменённой задачи."""
        for queue in list(self.clients):
            try:
                queue.put_nowait(event)
            except Exception:
                self.clients.discard(queue)

    async def stream(self):
        queue: asyncio.Queue = asyncio.Queue()
        self.clients.add(queue)
        try:
            yield ": connected\n\n"
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            self.clients.discard(queue)

    async def confirm(self, request: ConfirmRequest) -> bool:
        request_id = uuid.uuid4().hex[:12]
        await self.publish(
            {
                "type": "confirm",
                "id": request_id,
                "tool": request.tool.name,
                "reason": request.reason,
                "args": request.args,
            }
        )
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self.pending[request_id] = future
        try:
            return await asyncio.wait_for(future, timeout=_CONFIRM_TIMEOUT)
        except TimeoutError:
            await self.publish({"type": "confirm_expired", "id": request_id})
            return False
        finally:
            self.pending.pop(request_id, None)

    def resolve(self, request_id: str, approved: bool) -> bool:
        future = self.pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(approved)
        return True


def _make_observer(hub: WebHub):
    def observer(event: str, **details) -> None:
        tool = details.get("tool", "")
        payload: dict = {"type": f"tool_{event}", "tool": tool}
        if event == "error":
            payload["error"] = details.get("error", "")
        if event == "done":
            payload["seconds"] = round(details.get("seconds", 0), 1)
        asyncio.ensure_future(hub.publish(payload))

    return observer


# ---------- настройки (data/settings.json) ----------

_DEFAULT_SETTINGS = {
    "tts_enabled": True,
    "tts_rate": 185,
    "voice_autosend": True,
    "llm_base_url": "",
    "llm_model": "",
    "llm_api_key": "",
}

_ALLOWED_SETTINGS = set(_DEFAULT_SETTINGS)


def _load_app_settings(data_dir: Path) -> dict:
    try:
        stored = json.loads((Path(data_dir) / "settings.json").read_text(encoding="utf-8"))
        return {**_DEFAULT_SETTINGS, **stored}
    except Exception:
        return dict(_DEFAULT_SETTINGS)


def _save_app_settings(data_dir: Path, values: dict) -> dict:
    clean = {k: v for k, v in values.items() if k in _ALLOWED_SETTINGS}
    merged = {**_load_app_settings(data_dir), **clean}
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    (Path(data_dir) / "settings.json").write_text(
        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return merged


def create_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Jarvis Web UI")
    hub = WebHub()
    state = {
        "session": "web-main",
        "settings": _load_app_settings(runtime.settings.data_dir),
    }

    settings = runtime.settings

    def _current_model() -> dict:
        saved_base = state["settings"].get("llm_base_url")
        saved_model = state["settings"].get("llm_model")
        return {
            "base_url": saved_base or settings.llm_base_url,
            "model": saved_model or settings.llm_model,
            "active_model": settings.llm_model,  # обновляется после смены
            "has_key": bool(state["settings"].get("llm_api_key") or settings.llm_api_key),
        }

    info = {
        "model": _current_model()["model"],
        "provider": settings.llm_provider,
        "tools": len(runtime.registry.all()),
        "telegram": bool(runtime.telegram),
        "google": runtime.google is not None and runtime.google.authorized,
        "scheduler": runtime.scheduler is not None,
    }

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html", media_type="text/html")

    @app.get("/static/{asset_name}")
    async def static_asset(asset_name: str) -> FileResponse:
        if asset_name not in _STATIC_ASSETS:
            raise HTTPException(status_code=404, detail="Asset not found")
        return FileResponse(_STATIC_DIR / asset_name, media_type=_STATIC_ASSETS[asset_name])

    @app.get("/api/status")
    async def status() -> JSONResponse:
        return JSONResponse({"busy": hub.busy, **info})

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        return StreamingResponse(
            hub.stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/chat")
    async def chat(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {"status": "error", "message": "некорректный JSON (нужен UTF-8)"}, status_code=400
            )
        text = str(payload.get("text", "")).strip()
        if not text:
            return JSONResponse({"status": "error", "message": "пустой запрос"}, status_code=400)
        if hub.busy:
            return JSONResponse({"status": "busy"}, status_code=409)
        hub.busy = True

        async def run() -> None:
            try:
                await hub.publish({"type": "thinking"})
                assert runtime.agent is not None
                runtime.agent._confirmer = hub.confirm
                runtime.registry._observer = _make_observer(hub)
                try:
                    answer = await runtime.agent.handle(text, state["session"])
                finally:
                    runtime.agent._confirmer = None
                    runtime.registry._observer = None
                await hub.publish({"type": "answer", "text": answer})
                # Озвучка ответа, если включена в настройках.
                if state["settings"].get("tts_enabled"):
                    from jarvis.voice import clean_for_speech, speak

                    spoken = clean_for_speech(answer)
                    if spoken:
                        asyncio.create_task(
                            speak(spoken, rate=int(state["settings"].get("tts_rate", 185)))
                        )
            except asyncio.CancelledError:
                # Остановлено пользователем — сообщаем и выходим без «ошибки».
                hub.publish_nowait({"type": "stopped"})
            except Exception as e:
                log.exception("Ошибка обработки веб-сообщения")
                await hub.publish({"type": "answer", "text": f"[Ошибка] {e}"})
            finally:
                hub.busy = False

        task = asyncio.create_task(run())
        state["task"] = task
        return JSONResponse({"status": "ok"})

    @app.post("/api/stop")
    async def stop() -> JSONResponse:
        """Остановить текущую генерацию (кнопка ⏹ в чате)."""
        task = state.get("task")
        was_running = task is not None and not task.done()
        if was_running:
            task.cancel()
        # Ожидающие подтверждения тоже закрываем как «отклонено».
        for request_id in list(hub.pending):
            hub.resolve(request_id, False)
        return JSONResponse({"status": "ok" if was_running else "idle"})

    @app.post("/api/confirm")
    async def confirm(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"status": "error"}, status_code=400)
        ok = hub.resolve(str(payload.get("id", "")), bool(payload.get("approved")))
        return JSONResponse({"status": "ok" if ok else "stale"})

    @app.post("/api/reset")
    async def reset() -> JSONResponse:
        state["session"] = f"web-{uuid.uuid4().hex[:8]}"
        await hub.publish({"type": "reset"})
        return JSONResponse({"status": "ok"})

    @app.get("/api/settings")
    async def get_settings() -> JSONResponse:
        return JSONResponse(state["settings"])

    @app.post("/api/settings")
    async def post_settings(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"status": "error"}, status_code=400)
        state["settings"] = _save_app_settings(runtime.settings.data_dir, payload)
        await hub.publish({"type": "settings", "settings": state["settings"]})
        return JSONResponse({"status": "ok", "settings": state["settings"]})

    @app.get("/api/model")
    async def get_model() -> JSONResponse:
        return JSONResponse({"presets": LLM_PRESETS, "current": _current_model()})

    @app.post("/api/model")
    async def post_model(request: Request) -> JSONResponse:
        """Горячая смена модели: проверяем эндпоинт и подменяем провайдера."""
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"status": "error", "message": "некорректный JSON"}, status_code=400)
        base_url = str(payload.get("base_url", "")).strip().rstrip("/")
        model = str(payload.get("model", "")).strip()
        api_key = str(payload.get("api_key", "")).strip()
        if not base_url or not model:
            return JSONResponse(
                {"status": "error", "message": "нужны base_url и model"}, status_code=400
            )
        key = api_key or state["settings"].get("llm_api_key") or settings.llm_api_key or "local"

        # Проверяем доступность эндпоинта (список моделей — дешёвый запрос).
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(
                    f"{base_url}/models", headers={"Authorization": f"Bearer {key}"}
                )
            if resp.status_code == 401:
                return JSONResponse(
                    {"status": "error", "message": "ключ отклонён (401) — проверьте API key"},
                    status_code=400,
                )
            if resp.status_code >= 400:
                return JSONResponse(
                    {
                        "status": "error",
                        "message": f"эндпоинт ответил {resp.status_code} — сервер доступен?",
                    },
                    status_code=400,
                )
        except Exception as e:
            return JSONResponse(
                {"status": "error", "message": f"эндпоинт недоступен: {e}"}, status_code=400
            )

        from jarvis.core.llm.openai_compat import OpenAICompatProvider

        new_provider = OpenAICompatProvider(
            base_url=base_url, api_key=key, default_model=model, timeout=settings.llm_timeout
        )
        old = runtime.llm
        runtime.llm = new_provider
        assert runtime.agent is not None
        runtime.agent.set_llm(new_provider)
        info["model"] = model
        state["settings"] = _save_app_settings(
            runtime.settings.data_dir, {"llm_base_url": base_url, "llm_model": model, "llm_api_key": api_key}
        )
        if old is not None and old is not new_provider:
            try:
                await old.close()
            except Exception:
                log.debug("Старый провайдер не закрылся чисто", exc_info=True)
        log.info("Модель переключена: %s @ %s", model, base_url)
        await hub.publish({"type": "model_changed", "model": model})
        return JSONResponse({"status": "ok", "model": model})

    @app.post("/api/voice")
    async def voice(request: Request) -> JSONResponse:
        """WAV (16 кГц моно 16 бит) в теле запроса → распознанный текст."""
        from jarvis.voice import transcribe_wav

        audio = await request.body()
        if len(audio) < 100:
            return JSONResponse({"status": "error", "message": "пустая запись"}, status_code=400)
        try:
            text = await transcribe_wav(audio, Path(runtime.settings.data_dir))
        except Exception as e:
            log.exception("Ошибка распознавания")
            return JSONResponse({"status": "error", "message": str(e)[:200]}, status_code=500)
        return JSONResponse({"status": "ok", "text": text})

    return app
