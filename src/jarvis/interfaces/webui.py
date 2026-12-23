"""Jarvis desktop and browser interface."""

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

from jarvis import speech
from jarvis.core.tools.base import ConfirmRequest
from jarvis.interfaces.preferences import (
    DEFAULTS,
    key_for,
    load_preferences,
    save_preferences,
    valid,
)
from jarvis.interfaces.runtime import Runtime, switch_provider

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


class SpeechController:
    """One interruptible Windows speaker shared by the connected clients."""

    def __init__(self, hub: WebHub, data_dir: Path):
        self.hub = hub
        self.data_dir = data_dir
        self.task: asyncio.Task | None = None
        self.warming: asyncio.Task | None = None
        self.status = {"state": "idle", "preview": False, "fallback": False}
        self.release: asyncio.TimerHandle | None = None

    def _update(self, state: str, preview: bool = False, fallback: bool = False):
        status = {"state": state, "preview": preview, "fallback": fallback}
        if self.status != status:
            self.status = status
            self.hub.publish_nowait({"type": "speech", **status})

    def prepare(self, question: str, prefs: dict):
        if not (
            prefs["tts_enabled"]
            and prefs["tts_voice"] == "calm"
            and speech.installed(self.data_dir)
        ):
            return
        if self.warming is None or self.warming.done():
            language, _ = next(speech.speech_parts(question[:600]), ("ru", ""))
            self.warming = asyncio.create_task(
                asyncio.to_thread(speech.warm_up, self.data_dir, language)
            )
        self._release_later()

    def _release_later(self):
        if self.release:
            self.release.cancel()
        self.release = asyncio.get_running_loop().call_later(180, speech.release_models)

    def stop(self) -> asyncio.Task | None:
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
        self._update("idle")
        return task

    def play(self, text: str, prefs: dict, *, preview: bool = False):
        self.stop()
        if self.release:
            self.release.cancel()
        self._update("preparing", preview)

        async def run():
            task = asyncio.current_task()

            def started(fallback: bool):
                if self.task is task:
                    self._update("speaking", preview, fallback)

            result = "idle"
            try:
                await speech.speak(
                    text,
                    prefs["tts_rate"],
                    profile=prefs["tts_voice"],
                    data_dir=self.data_dir,
                    started=started,
                )
            except Exception as exc:
                log.warning("Speech playback failed (%s)", type(exc).__name__)
                result = "error"
            finally:
                if self.task is task:
                    self.task = None
                    self._update(result, preview if result == "error" else False)
                if self.task is None:
                    self._release_later()

        self.task = asyncio.create_task(run())


def create_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Jarvis Web UI")
    hub = WebHub()
    state = {
        "session": "web-main",
        "settings": load_preferences(runtime.settings.data_dir),
    }

    settings = runtime.settings
    speaker = SpeechController(hub, settings.data_dir)

    def _current_model() -> dict:
        saved_base = state["settings"].get("llm_base_url")
        saved_model = state["settings"].get("llm_model")
        return {
            "base_url": saved_base or settings.llm_base_url,
            "model": saved_model or settings.llm_model,
            "active_model": saved_model or settings.llm_model,
            "has_key": bool(
                key_for(saved_base or settings.llm_base_url, state["settings"], settings)
            ),
        }

    info = {
        "model": _current_model()["model"],
        "provider": "openai_compat" if state["settings"]["llm_model"] else settings.llm_provider,
        "gmail": bool(
            getattr(runtime, "gmail", None) or (runtime.google and runtime.google.authorized)
        ),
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

    @app.get("/api/speech")
    async def speech_status() -> JSONResponse:
        return JSONResponse({**speaker.status, "installed": speech.installed(settings.data_dir)})

    @app.post("/api/speech/preview")
    async def speech_preview(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Некорректный JSON") from None
        if (
            not isinstance(payload, dict)
            or set(payload) != {"tts_voice", "tts_rate"}
            or not all(valid(k, v) for k, v in payload.items())
        ):
            raise HTTPException(400, "Проверьте голос и скорость речи")
        if hub.busy:
            return JSONResponse({"message": "Дождитесь ответа Джарвиса"}, status_code=409)
        speaker.play(speech.PREVIEW, payload, preview=True)
        return JSONResponse({"status": "ok"})

    @app.post("/api/speech/stop")
    async def stop_speech() -> JSONResponse:
        task = speaker.stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        return JSONResponse({"status": "ok"})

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
        speaker.stop()
        speaker.prepare(text, state["settings"])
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
                for secret in (state["settings"]["llm_api_key"], settings.llm_api_key):
                    if secret and secret != "local":
                        answer = answer.replace(secret, "[скрыто]")
                await hub.publish({"type": "answer", "text": answer})
                if state["settings"]["tts_enabled"]:
                    speaker.play(answer, state["settings"])
            except asyncio.CancelledError:
                # Остановлено пользователем — сообщаем и выходим без «ошибки».
                hub.publish_nowait({"type": "stopped"})
            except Exception:
                log.error("Ошибка обработки веб-сообщения")
                await hub.publish(
                    {
                        "type": "answer",
                        "text": "Не удалось получить ответ. Проверьте подключение и настройки модели.",
                    }
                )
            finally:
                hub.busy = False

        task = asyncio.create_task(run())
        state["task"] = task
        return JSONResponse({"status": "ok"})

    @app.post("/api/stop")
    async def stop() -> JSONResponse:
        """Остановить текущую генерацию (кнопка ⏹ в чате)."""
        speaker.stop()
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
        speaker.stop()
        state["session"] = f"web-{uuid.uuid4().hex[:8]}"
        await hub.publish({"type": "reset"})
        return JSONResponse({"status": "ok"})

    def public_settings():
        return {k: v for k, v in state["settings"].items() if k != "llm_api_key"}

    @app.get("/api/settings")
    async def get_settings() -> JSONResponse:
        return JSONResponse(public_settings())

    @app.post("/api/settings")
    async def post_settings(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"status": "error"}, status_code=400)
        if not isinstance(payload, dict):
            raise HTTPException(400)
        values = {k: v for k, v in payload.items() if k in DEFAULTS and not k.startswith("llm_")}
        if not all(valid(k, v) for k, v in values.items()):
            raise HTTPException(400, "Некорректное значение")
        state["settings"] = save_preferences(settings.data_dir, values)
        if not state["settings"]["tts_enabled"] or speaker.status["preview"]:
            speaker.stop()
        await hub.publish({"type": "settings", "settings": public_settings()})
        return JSONResponse({"status": "ok", "settings": public_settings()})

    @app.get("/api/model")
    async def get_model() -> JSONResponse:
        return JSONResponse({"presets": LLM_PRESETS, "current": _current_model()})

    @app.post("/api/model")
    async def post_model(request: Request) -> JSONResponse:
        """Горячая смена модели: проверяем эндпоинт и подменяем провайдера."""
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {"status": "error", "message": "некорректный JSON"}, status_code=400
            )
        if not isinstance(payload, dict) or not all(
            isinstance(payload.get(k, ""), str) for k in ("base_url", "model", "api_key")
        ):
            raise HTTPException(400)
        base_url = payload.get("base_url", "").strip().rstrip("/")
        model = payload.get("model", "").strip()
        api_key = payload.get("api_key", "").strip()
        if (
            not valid("llm_base_url", base_url)
            or not valid("llm_model", model)
            or (api_key and not valid("llm_api_key", api_key))
        ):
            return JSONResponse(
                {"status": "error", "message": "Проверьте адрес API, модель и ключ"},
                status_code=400,
            )
        saved = state["settings"]
        key = api_key or key_for(base_url, saved, settings) or "local"
        if not api_key and base_url == saved["llm_base_url"].rstrip("/"):
            api_key = saved["llm_api_key"]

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
        except httpx.HTTPError:
            return JSONResponse(
                {"status": "error", "message": "Сервер недоступен"}, status_code=400
            )

        from jarvis.core.llm.openai_compat import OpenAICompatProvider

        new_provider = OpenAICompatProvider(
            base_url=base_url, api_key=key, default_model=model, timeout=settings.llm_timeout
        )
        if hub.busy or state["settings"] is not saved:
            await new_provider.close()
            return JSONResponse(
                {"status": "error", "message": "Повторите после завершения текущей операции"},
                status_code=409,
            )
        state["settings"] = save_preferences(
            runtime.settings.data_dir,
            {"llm_base_url": base_url, "llm_model": model, "llm_api_key": api_key},
        )
        old = runtime.llm
        switch_provider(runtime, new_provider)
        info["model"] = model
        info["provider"] = "openai_compat"
        if old is not None and old is not new_provider:
            try:
                await old.close()
            except Exception:
                log.debug("Старый провайдер не закрылся чисто", exc_info=True)
        log.info("Модель переключена")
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
        except Exception:
            log.error("Ошибка распознавания")
            return JSONResponse(
                {"status": "error", "message": "Ошибка распознавания"}, status_code=500
            )
        return JSONResponse({"status": "ok", "text": text})

    return app
