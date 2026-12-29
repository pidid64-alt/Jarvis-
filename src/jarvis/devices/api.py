"""FastAPI routes for the paired PC ↔ Android channel.

Local administration routes never trust forwarding headers.  Remote routes
require a registered device, a bearer pairing token and AES-GCM payloads.
The server itself does not bind a public socket; see the CLI/device server.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from jarvis.devices.manager import DeviceManager
from jarvis.devices.security import DeviceSecurityError, decrypt_json, encrypt_json
from jarvis.devices.sync import SyncEngine
from jarvis.security import redact_sensitive_data

log = logging.getLogger(__name__)
CommandHandler = Callable[[str, dict, Any], Awaitable[str]]
_MAX_BODY = 2 * 1024 * 1024


def _local_request(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    if request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
        return False
    return host in {"127.0.0.1", "::1", "testclient"}


def _secure_remote_request(request: Request) -> bool:
    if _local_request(request):
        return True
    # A trusted TLS reverse proxy can set this flag explicitly. Forwarding
    # headers alone are never sufficient: by default only a loopback proxy is
    # trusted, or an explicit comma-separated JARVIS_DEVICE_TRUSTED_PROXIES list.
    if os.environ.get("JARVIS_DEVICE_TRUST_PROXY") == "1":
        proxy_hosts = {
            item.strip()
            for item in os.environ.get("JARVIS_DEVICE_TRUSTED_PROXIES", "").split(",")
            if item.strip()
        }
        client_host = (request.client.host if request.client else "") or ""
        trusted = (
            client_host in proxy_hosts
            if proxy_hosts
            else client_host in {"127.0.0.1", "::1", "testclient"}
        )
        return trusted and request.headers.get("x-forwarded-proto") == "https"
    return request.url.scheme == "https"


def _unauthorized(detail: str = "Pairing required") -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=403)


def _transport_refusal(request: Request) -> JSONResponse | None:
    if _secure_remote_request(request):
        return None
    return _unauthorized("Remote device access requires HTTPS/VPN")


def _authenticate(request: Request, manager: DeviceManager):
    authorization = request.headers.get("authorization", "")
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    device_id = request.headers.get("x-jarvis-device", "")
    record = manager.authenticate(token, device_id)
    if record is None:
        return None, None, _unauthorized()
    return token, record, None


def _encrypted_payload(request: Request, token: str, device_id: str, body: bytes) -> Any:
    if len(body) > _MAX_BODY:
        raise DeviceSecurityError("Device payload is too large")
    if request.headers.get("x-jarvis-encrypted") != "1":
        raise DeviceSecurityError("Encrypted device payload required")
    try:
        envelope = json.loads(body)
        payload = envelope["payload"]
        if not isinstance(payload, str):
            raise TypeError("payload must be a string")
    except (ValueError, KeyError, TypeError) as exc:
        raise DeviceSecurityError("Invalid encrypted envelope") from exc
    return decrypt_json(payload, token, device_id, associated_data="jarvis-device-v1")


def _encrypted_response(value: Any, token: str, device_id: str) -> JSONResponse:
    return JSONResponse(
        {
            "v": 1,
            "payload": encrypt_json(
                value, token, device_id, associated_data="jarvis-device-v1"
            ),
        }
    )


def _error(exc: Exception, status: int = 400) -> JSONResponse:
    # Do not reflect arbitrary exception text into logs/clients; exceptions can
    # contain provider responses or user data.
    detail = str(redact_sensitive_data(str(exc)))[:300]
    return JSONResponse({"detail": detail}, status_code=status)


def register_device_routes(
    router: APIRouter,
    manager: DeviceManager,
    sync: SyncEngine,
    *,
    command_handler: CommandHandler | None = None,
    stop_callback: Callable[[], None] | None = None,
) -> None:
    @router.get("/.well-known/agent.json")
    async def agent_card() -> JSONResponse:
        return JSONResponse(
            {
                "name": "JARVIS paired device",
                "description": "Authenticated personal device channel; no public control API",
                "version": "1.0",
                "authentication": {"schemes": ["bearer", "aes-gcm"]},
            }
        )

    @router.get("/api/devices/status")
    async def device_status(request: Request) -> JSONResponse:
        if not _local_request(request):
            return _unauthorized("Local administration only")
        return JSONResponse({"paired": manager.paired, "devices": manager.status()})

    @router.post("/api/devices/pair")
    async def pair(request: Request) -> JSONResponse:
        if not _local_request(request):
            return _unauthorized("Pairing can only be created on the PC")
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            pairing = manager.pair(
                str(payload.get("base_url", "")), name=str(payload.get("name", "JARVIS PC"))
            )
            return JSONResponse(
                {
                    "payload": pairing.payload,
                    "qr": pairing.qr_data_url,
                    # Returned only to the local PC administration route.
                    "token": pairing.token,
                }
            )
        except (ValueError, DeviceSecurityError) as exc:
            return _error(exc)

    @router.delete("/api/devices/pair")
    async def unpair(request: Request) -> JSONResponse:
        if not _local_request(request):
            return _unauthorized("Unpairing can only be performed on the PC")
        manager.unpair()
        return JSONResponse({"status": "unpaired"})

    @router.post("/api/devices/register")
    async def register(request: Request) -> JSONResponse:
        refusal = _transport_refusal(request)
        if refusal is not None:
            return refusal
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            record = manager.register(
                str(payload.get("token", "")),
                str(payload.get("device_id", "")),
                str(payload.get("name", "")),
            )
            return JSONResponse({"device": record.as_dict()})
        except (ValueError, DeviceSecurityError) as exc:
            return _error(exc, 403)

    @router.post("/api/devices/{device_id}/permissions")
    async def permissions(device_id: str, request: Request) -> JSONResponse:
        if not _local_request(request):
            return _unauthorized("Permissions are PC-local")
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            record = manager.set_permissions(
                device_id,
                commands=payload.get("commands") if "commands" in payload else None,
                memory=payload.get("memory") if "memory" in payload else None,
            )
            return JSONResponse({"device": record.as_dict()})
        except (KeyError, ValueError, TypeError) as exc:
            return _error(exc)

    @router.post("/api/devices/{device_id}/facts/{fact_id}/grant")
    async def grant_fact(device_id: str, fact_id: int, request: Request) -> JSONResponse:
        if not _local_request(request):
            return _unauthorized("Memory grants are PC-local")
        try:
            payload = await request.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("allowed"), bool):
                raise ValueError("allowed must be boolean")
            await sync.grant_fact(fact_id, device_id, allowed=payload["allowed"])
            return JSONResponse({"status": "ok"})
        except (KeyError, ValueError, TypeError) as exc:
            return _error(exc, 404)

    @router.post("/api/devices/command")
    async def command(request: Request) -> JSONResponse:
        transport_refusal = _transport_refusal(request)
        if transport_refusal is not None:
            return transport_refusal
        token, record, refusal = _authenticate(request, manager)
        if refusal is not None:
            return refusal
        assert token is not None and record is not None
        try:
            body = await request.body()
            payload = _encrypted_payload(request, token, record.id, body)
            if not isinstance(payload, dict):
                raise ValueError("command payload must be an object")
            event_id = str(payload.get("event_id", ""))
            action = str(payload.get("command", "")).strip()
            if action not in {"chat", "status", "pilot", "pilot_stop"}:
                raise ValueError("unsupported device command")
            # Status is read-only and stopping is always safe; both remain
            # available before command permission is granted. Chat and Pilot
            # actions need explicit consent from the PC owner.
            if action not in {"status", "pilot_stop"}:
                manager.require_command_permission(record)
            if not await sync.reserve_command(record.id, event_id):
                return _encrypted_response({"status": "duplicate"}, token, record.id)
            if action == "pilot_stop":
                if stop_callback is not None:
                    stop_callback()
                result = "stopped"
            elif command_handler is None:
                result = "Command handler is not configured"
            else:
                result = await command_handler(action, payload, record)
            return _encrypted_response({"status": "ok", "result": result}, token, record.id)
        except DeviceSecurityError as exc:
            return _error(exc, 403)
        except Exception as exc:
            log.warning("Device command rejected: %s", type(exc).__name__)
            return _error(exc)

    @router.post("/api/devices/stop")
    async def emergency_stop(request: Request) -> JSONResponse:
        transport_refusal = _transport_refusal(request)
        if transport_refusal is not None:
            return transport_refusal
        _token, record, refusal = _authenticate(request, manager)
        if refusal is not None:
            return refusal
        assert record is not None
        if stop_callback is not None:
            stop_callback()
        return JSONResponse({"status": "stopped", "device": record.id})

    @router.post("/api/devices/sync")
    async def sync_in(request: Request) -> JSONResponse:
        transport_refusal = _transport_refusal(request)
        if transport_refusal is not None:
            return transport_refusal
        token, record, refusal = _authenticate(request, manager)
        if refusal is not None:
            return refusal
        assert token is not None and record is not None
        try:
            payload = _encrypted_payload(request, token, record.id, await request.body())
            if not isinstance(payload, dict):
                raise ValueError("sync payload must be an object")
            history = payload.get("history", [])
            memory = payload.get("memory", [])
            if history:
                manager.require_command_permission(record)
            if memory:
                manager.require_memory_permission(record)
            result = {
                "history": await sync.import_history(record.id, history),
                "memory": await sync.import_memory(record.id, memory),
            }
            return _encrypted_response(result, token, record.id)
        except DeviceSecurityError as exc:
            return _error(exc, 403)
        except Exception as exc:
            return _error(exc)

    @router.get("/api/devices/sync")
    async def sync_out(request: Request) -> JSONResponse:
        transport_refusal = _transport_refusal(request)
        if transport_refusal is not None:
            return transport_refusal
        token, record, refusal = _authenticate(request, manager)
        if refusal is not None:
            return refusal
        assert token is not None and record is not None
        try:
            since = max(0, int(request.query_params.get("since", "0")))
            kind = request.query_params.get("kind", "history")
            if kind == "history":
                value = await sync.export_history(record.id, since=since)
            elif kind == "memory":
                value = await sync.export_memory(record.id, since=since)
            else:
                raise ValueError("kind must be history or memory")
            return _encrypted_response({"entries": value, "since": since}, token, record.id)
        except DeviceSecurityError as exc:
            return _error(exc, 403)
        except Exception as exc:
            return _error(exc)


__all__ = ["register_device_routes"]
