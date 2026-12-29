"""Standalone FastAPI application for the optional paired-device channel."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, APIRouter
from fastapi.responses import JSONResponse

from jarvis.devices.api import register_device_routes


def _stop_pilot(runtime: Any) -> None:
    pilot = getattr(runtime, "pilot", None)
    if pilot is not None:
        pilot.stop()


class DeviceCommandController:
    """Serialize device chat and deny outbound actions by default.

    Android is a companion/read channel, not a public remote-control API.  A
    paired device may request chat/status and stop Pilot.  Tools that would
    send, delete, mutate or otherwise leave the local read-only path are denied;
    the PC owner can use the normal CLI/web confirmation flow for such actions.
    """

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime
        self._lock = asyncio.Lock()

    async def handle(self, action: str, payload: dict, record: Any) -> str:
        if action == "status":
            pilot = getattr(self.runtime, "pilot", None)
            vision = getattr(self.runtime, "vision", None)
            return json.dumps(
                {
                    "agent": self.runtime.agent is not None,
                    "pilot_running": bool(pilot and pilot.running),
                    "vision_enabled": vision is not None,
                    "device": record.id,
                },
                ensure_ascii=False,
            )
        if action == "pilot":
            return "Pilot actions must be started on the PC; remote stop is available"
        if action != "chat":
            raise ValueError("unsupported device command")
        text = str(payload.get("text", "")).strip()
        if not text or len(text) > 4000:
            raise ValueError("chat text must contain 1–4000 characters")
        agent = self.runtime.agent
        if agent is None:
            return "AI Core is not configured; use a local system command instead"
        async with self._lock:
            previous = agent._confirmer

            async def deny_outbound(_request):
                # Device permission is not confirmation for an outbound action.
                return False

            agent._confirmer = deny_outbound
            try:
                return await agent.handle(text, f"device:{record.id}")
            finally:
                agent._confirmer = previous


def create_device_app(runtime: Any) -> FastAPI:
    manager = getattr(runtime, "device_manager", None)
    sync = getattr(runtime, "device_sync", None)
    if manager is None or sync is None:
        raise RuntimeError("Device services are not initialized")
    app = FastAPI(title="JARVIS paired device channel")
    controller = DeviceCommandController(runtime)
    router = APIRouter()

    async def command_handler(action: str, payload: dict, record: Any) -> str:
        return await controller.handle(action, payload, record)

    register_device_routes(
        router,
        manager,
        sync,
        command_handler=command_handler,
        stop_callback=lambda: _stop_pilot(runtime),
    )
    app.include_router(router)

    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "paired": manager.paired})

    return app


__all__ = ["DeviceCommandController", "create_device_app"]
