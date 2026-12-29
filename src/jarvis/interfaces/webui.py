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
from jarvis.core.tools.base import ConfirmRequest, Tool
from jarvis.core.tools.builtin.system import execute_quick_command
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


class VoiceController:
    """Own the optional continuous microphone without blocking the web loop."""

    def __init__(self, hub: WebHub, data_dir: Path, speaker=None):
        self.hub = hub
        self.data_dir = data_dir
        self.speaker = speaker
        self.runtime = None

    @property
    def running(self) -> bool:
        return bool(self.runtime and self.runtime.running)

    def start(self, prefs: dict) -> None:
        if self.running:
            return
        from jarvis.voice_id import VoiceID, VoiceIDConfig
        from jarvis.voice_runtime import VoiceRuntime

        loop = asyncio.get_running_loop()
        voice_id = None
        if prefs.get("voice_id_enabled", False):
            voice_id = VoiceID(
                self.data_dir,
                VoiceIDConfig(
                    enabled=True,
                    threshold=float(prefs.get("voice_id_threshold", 0.55)),
                ),
            )

        def on_text(text: str) -> None:
            loop.call_soon_threadsafe(
                self.hub.publish_nowait, {"type": "voice_command", "text": text}
            )

        def on_error(message: str) -> None:
            loop.call_soon_threadsafe(
                self.hub.publish_nowait, {"type": "voice_error", "message": message}
            )

        def on_interrupt() -> None:
            if self.speaker is not None:
                loop.call_soon_threadsafe(self.speaker.stop)

        self.runtime = VoiceRuntime(
            self.data_dir,
            language=prefs.get("speech_language", "ru"),
            wake_word="jarvis",
            wake_word_enabled=prefs.get("wake_word_enabled", True),
            voice_id=voice_id,
            on_text=on_text,
            on_error=on_error,
            on_interrupt=on_interrupt,
        )
        self.runtime.start()

    async def stop(self) -> None:
        runtime, self.runtime = self.runtime, None
        if runtime is not None:
            await asyncio.to_thread(runtime.stop)

    def status(self) -> dict:
        return {"running": self.running, "continuous": self.running}


def create_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Jarvis Web UI")
    hub = WebHub()
    state = {
        "session": "web-main",
        "settings": load_preferences(runtime.settings.data_dir),
    }

    settings = runtime.settings
    speaker = SpeechController(hub, settings.data_dir)
    voice_controller = VoiceController(hub, settings.data_dir, speaker)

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

    def capability_tool(name: str, side_effect: str = "high_stakes") -> Tool:
        async def handler(_args: dict):
            return None

        return Tool(
            name=name,
            description="JARVIS capability confirmation",
            parameters={"type": "object", "properties": {}},
            handler=handler,
            side_effect=side_effect,  # type: ignore[arg-type]
            source="capability",
        )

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

    @app.get("/api/capabilities")
    async def capabilities() -> JSONResponse:
        return JSONResponse(
            {
                "pilot": getattr(runtime, "pilot", None) is not None,
                "vision": getattr(runtime, "vision", None) is not None,
                "devices": getattr(runtime, "device_manager", None) is not None,
                "continuous_voice": voice_controller.running,
            }
        )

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
        if not isinstance(payload, dict):
            return JSONResponse(
                {"status": "error", "message": "JSON object required"}, status_code=400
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
                runtime.registry._observer = _make_observer(hub)
                if runtime.agent is not None:
                    runtime.agent._confirmer = hub.confirm
                try:
                    quick = await execute_quick_command(text, runtime.registry, hub.confirm)
                    if quick is not None:
                        answer = quick.output
                    else:
                        assert runtime.agent is not None
                        answer = await runtime.agent.handle(text, state["session"])
                finally:
                    if runtime.agent is not None:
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
        """Stop generation, Pilot, and the optional continuous microphone."""
        speaker.stop()
        await voice_controller.stop()
        pilot = getattr(runtime, "pilot", None)
        stop_pilot = getattr(pilot, "stop", None)
        if callable(stop_pilot):
            stop_pilot()
        tasks = [state.get(key) for key in ("task", "pilot_task", "vision_task")]
        running_tasks = [task for task in tasks if task is not None and not task.done()]
        for task in running_tasks:
            task.cancel()
        was_running = bool(running_tasks)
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
        voice_keys = {
            "continuous_listening",
            "speech_language",
            "wake_word_enabled",
            "voice_id_enabled",
            "voice_id_threshold",
        }
        if "continuous_listening" in values and not state["settings"]["continuous_listening"]:
            await voice_controller.stop()
        elif voice_controller.running and voice_keys.intersection(values):
            await voice_controller.stop()
            voice_controller.start(state["settings"])
        elif state["settings"]["continuous_listening"] and "continuous_listening" in values:
            voice_controller.start(state["settings"])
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

    @app.post("/api/pilot")
    async def pilot_endpoint(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        task = str(payload.get("task", "")).strip() if isinstance(payload, dict) else ""
        if not task or len(task) > 4000:
            raise HTTPException(400, "Pilot task must contain 1–4000 characters")
        if hub.busy:
            return JSONResponse({"status": "busy"}, status_code=409)
        hub.busy = True

        async def run_pilot() -> None:
            engine = getattr(runtime, "pilot", None)
            previous_confirmer = None
            try:
                approved = await hub.confirm(
                    ConfirmRequest(
                        tool=capability_tool("pilot_run"),
                        args={"task": task},
                        reason="Pilot will observe the PC and perform bounded desktop actions",
                    )
                )
                if not approved:
                    await hub.publish({"type": "answer", "text": "Pilot action was declined"})
                    return
                if engine is None:
                    from jarvis.pilot.engine import PilotEngine

                    config = runtime.config.pilot.model_copy(update={"enabled": True})
                    engine = PilotEngine(
                        llm=runtime.llm,
                        config=config,
                        confirmer=hub.confirm,
                        audit=getattr(runtime, "audit", None),
                    )
                    runtime.pilot = engine
                engine.config.enabled = True
                previous_confirmer = engine._confirmer
                engine.set_confirmer(hub.confirm)
                result = await engine.run(task)
                await hub.publish(
                    {
                        "type": "answer",
                        "text": f"[{result.status}] {result.message} (steps: {result.steps})",
                    }
                )
            except asyncio.CancelledError:
                await hub.publish({"type": "stopped"})
            except Exception:
                log.exception("Pilot web request failed")
                await hub.publish({"type": "answer", "text": "Pilot could not complete the request"})
            finally:
                if engine is not None:
                    engine.set_confirmer(previous_confirmer)
                hub.busy = False

        state["pilot_task"] = asyncio.create_task(run_pilot())
        return JSONResponse({"status": "ok"})

    @app.post("/api/vision")
    async def vision_endpoint(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(400, "JSON object required")
        question = str(payload.get("question", "")).strip()
        source = str(payload.get("source", "image"))
        encoded = payload.get("image")
        if not question or len(question) > 1000 or source not in {"image", "screen", "window", "camera"}:
            raise HTTPException(400, "Invalid vision request")
        if hub.busy:
            return JSONResponse({"status": "busy"}, status_code=409)
        hub.busy = True

        async def run_vision() -> None:
            engine = getattr(runtime, "vision", None)
            try:
                if engine is None:
                    from jarvis.vision.engine import VisionEngine

                    engine = VisionEngine(
                        runtime.config.vision,
                        base_url=settings.vision_base_url,
                        api_key=settings.vision_api_key,
                        model=settings.vision_model,
                        timeout=settings.vision_timeout,
                    )
                    runtime.vision = engine
                if not engine.config.local_only:
                    approved = await hub.confirm(
                        ConfirmRequest(
                            tool=capability_tool("vision_ask", "outbound"),
                            args={"question": question, "source": source, "cloud": True},
                            reason="The image will be sent to the configured vision provider",
                        )
                    )
                    if not approved:
                        await hub.publish({"type": "answer", "text": "Vision request was declined"})
                        return
                if encoded:
                    from jarvis.vision.capture import decode_base64_image

                    image = decode_base64_image(str(encoded), max_bytes=engine.config.max_image_bytes)
                else:
                    from jarvis.vision.capture import capture_active_window, capture_camera, capture_screen

                    capture = {
                        "screen": capture_screen,
                        "window": capture_active_window,
                        "camera": capture_camera,
                    }.get(source)
                    if capture is None:
                        raise ValueError("An image is required for source=image")
                    image = await asyncio.to_thread(capture)
                result = await engine.analyze(image, question, source=source)
                await hub.publish(
                    {
                        "type": "vision",
                        "text": result.text,
                        "provider": result.provider,
                        "source": result.source,
                    }
                )
                await hub.publish({"type": "answer", "text": result.text})
            except asyncio.CancelledError:
                await hub.publish({"type": "stopped"})
            except Exception as exc:
                log.warning("Vision web request failed: %s", type(exc).__name__)
                await hub.publish({"type": "answer", "text": f"Vision unavailable: {type(exc).__name__}"})
            finally:
                hub.busy = False

        state["vision_task"] = asyncio.create_task(run_vision())
        return JSONResponse({"status": "ok"})

    @app.post("/api/voice/start")
    async def start_continuous_voice(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(400, "JSON object required")
        allowed = {
            key: value
            for key, value in payload.items()
            if key in {"speech_language", "wake_word_enabled", "voice_id_enabled", "voice_id_threshold"}
        }
        if not all(valid(key, value) for key, value in allowed.items()):
            raise HTTPException(400, "Invalid voice settings")
        prefs = {**state["settings"], **allowed}
        voice_controller.start(prefs)
        return JSONResponse({"status": "ok", **voice_controller.status()})

    @app.post("/api/voice/stop")
    async def stop_continuous_voice() -> JSONResponse:
        await voice_controller.stop()
        return JSONResponse({"status": "ok", "running": False})

    @app.post("/api/voice")
    async def voice(request: Request) -> JSONResponse:
        """WAV (16 кГц моно 16 бит) в теле запроса → распознанный текст."""
        from jarvis.voice import transcribe_wav

        audio = await request.body()
        if len(audio) < 100:
            return JSONResponse({"status": "error", "message": "пустая запись"}, status_code=400)
        try:
            text = await transcribe_wav(
                audio,
                Path(runtime.settings.data_dir),
                language=state["settings"].get("speech_language", "ru"),
            )
        except Exception:
            log.error("Ошибка распознавания")
            return JSONResponse(
                {"status": "error", "message": "Ошибка распознавания"}, status_code=500
            )
        return JSONResponse({"status": "ok", "text": text})

    @app.on_event("shutdown")
    async def shutdown_capabilities() -> None:
        await voice_controller.stop()
        speaker.stop()
        pilot = getattr(runtime, "pilot", None)
        stop_pilot = getattr(pilot, "stop", None)
        if callable(stop_pilot):
            stop_pilot()

    return app
