"""Async paired-device client with an encrypted, ordered offline retry queue."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import uuid
from pathlib import Path
from typing import Any

import httpx

from jarvis.devices.manager import parse_pairing_payload
from jarvis.devices.security import DeviceSecurityError, decrypt_json, encrypt_json

log = logging.getLogger(__name__)
_AAD = "jarvis-device-v1"
_ALLOWED_QUEUE_PATHS = {"/api/devices/command", "/api/devices/sync"}


class _TransientError(RuntimeError):
    pass


class DeviceClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        device_id: str,
        *,
        data_dir: Path | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.device_id = device_id
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self._client = client or httpx.AsyncClient(timeout=20)
        self._owns_client = client is None
        self._queue_path = (
            self.data_dir / "devices" / "offline-queue.json" if self.data_dir else None
        )
        self._background: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._queue_lock = asyncio.Lock()
        self._pending: list[dict] = []
        self._load_queue()

    @classmethod
    def from_pairing(
        cls,
        payload: str,
        *,
        data_dir: Path,
        device_id: str | None = None,
        name: str = "JARVIS Android",
    ) -> "DeviceClient":
        del name  # The PC assigns the display name during registration.
        values = parse_pairing_payload(payload)
        data_dir = Path(data_dir)
        identity_path = data_dir / "devices" / "device-id"
        if device_id is None:
            try:
                device_id = identity_path.read_text(encoding="utf-8").strip()
            except OSError:
                device_id = "phone-" + secrets.token_hex(6)
                identity_path.parent.mkdir(parents=True, exist_ok=True)
                identity_path.write_text(device_id, encoding="utf-8")
                try:
                    identity_path.chmod(0o600)
                except OSError:
                    pass
        if not device_id or len(device_id) > 64:
            raise ValueError("Invalid device id")
        return cls(values["url"], values["token"], device_id, data_dir=data_dir)

    def _headers(self, *, encrypted: bool = False) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "X-Jarvis-Device": self.device_id,
        }
        if encrypted:
            headers["X-Jarvis-Encrypted"] = "1"
        return headers

    def _load_queue(self) -> None:
        if self._queue_path is None or not self._queue_path.exists():
            return
        try:
            value = json.loads(self._queue_path.read_text(encoding="utf-8"))
            if not isinstance(value, list):
                raise ValueError("queue is not a list")
            for item in value:
                if (
                    not isinstance(item, dict)
                    or item.get("path") not in _ALLOWED_QUEUE_PATHS
                    or not isinstance(item.get("body"), dict)
                    or not isinstance(item["body"].get("payload"), str)
                ):
                    raise ValueError("invalid queue entry")
                self._pending.append({"path": item["path"], "body": item["body"]})
        except (OSError, ValueError, TypeError):
            # Do not delete a possibly important queue automatically.  A malformed
            # local file is surfaced as an empty in-memory queue only for this
            # process; the next explicit save will replace it atomically.
            log.warning("Could not read offline queue; leaving it untouched")
            self._pending = []

    def _save_queue(self) -> None:
        if self._queue_path is None:
            return
        self._queue_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._queue_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._pending, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self._queue_path)
        try:
            self._queue_path.chmod(0o600)
        except OSError:
            pass

    def _enqueue(self, path: str, payload: dict) -> dict:
        if path not in _ALLOWED_QUEUE_PATHS:
            raise ValueError("unsupported queue path")
        if len(self._pending) >= 100:
            raise DeviceSecurityError("Offline queue is full; connect and flush before sending more")
        body = {"payload": encrypt_json(payload, self.token, self.device_id, associated_data=_AAD)}
        self._pending.append({"path": path, "body": body})
        self._save_queue()
        return {"status": "queued", "position": len(self._pending)}

    async def _send(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None) -> httpx.Response:
        return await self._client.request(
            method,
            self.base_url + path,
            headers=self._headers(encrypted=body is not None),
            json=body,
            params=params,
        )

    @staticmethod
    def _retryable(response: httpx.Response) -> bool:
        return response.status_code == 429 or response.status_code >= 500

    async def _request_encrypted(
        self, method: str, path: str, payload: dict, *, params: dict | None = None
    ) -> dict:
        body = {"payload": encrypt_json(payload, self.token, self.device_id, associated_data=_AAD)}
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await self._send(method, path, body=body, params=params)
                if self._retryable(response):
                    raise _TransientError(f"HTTP {response.status_code}")
                if response.status_code >= 400:
                    # Authentication, permission and validation failures must be
                    # visible and must not be retried as an offline condition.
                    raise DeviceSecurityError(f"Server rejected device request ({response.status_code})")
                envelope = response.json()
                if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), str):
                    raise DeviceSecurityError("Server returned an unencrypted device response")
                value = decrypt_json(envelope["payload"], self.token, self.device_id, associated_data=_AAD)
                if not isinstance(value, dict):
                    raise DeviceSecurityError("Invalid decrypted device response")
                return value
            except _TransientError as exc:
                last_error = exc
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = exc
            except (httpx.HTTPError, DeviceSecurityError, ValueError) as exc:
                raise DeviceSecurityError(f"Device request failed: {type(exc).__name__}") from exc
            if attempt < 2:
                await asyncio.sleep(0.4 * (2**attempt))
        raise _TransientError(f"Device request unavailable: {type(last_error).__name__}")

    async def register(self) -> dict:
        response = await self._client.post(
            self.base_url + "/api/devices/register",
            json={"token": self.token, "device_id": self.device_id},
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise DeviceSecurityError("Invalid registration response")
        return value

    async def send_command(self, command: str, **arguments: Any) -> dict:
        if not isinstance(command, str) or not command.strip() or len(command) > 100:
            raise ValueError("Invalid device command")
        payload = {"command": command.strip(), "event_id": uuid.uuid4().hex, **arguments}
        try:
            return await self._request_encrypted("POST", "/api/devices/command", payload)
        except _TransientError:
            return self._enqueue("/api/devices/command", payload)

    async def push_sync(self, *, history: list[dict] | None = None, memory: list[dict] | None = None) -> dict:
        payload = {"history": history or [], "memory": memory or []}
        try:
            return await self._request_encrypted("POST", "/api/devices/sync", payload)
        except _TransientError:
            return self._enqueue("/api/devices/sync", payload)

    async def pull(self, *, since: int = 0, kind: str = "history") -> dict:
        if kind not in {"history", "memory"}:
            raise ValueError("kind must be history or memory")
        response = await self._client.get(
            self.base_url + "/api/devices/sync",
            headers=self._headers(),
            params={"since": since, "kind": kind},
        )
        if response.status_code >= 400:
            raise DeviceSecurityError(f"Server rejected sync request ({response.status_code})")
        envelope = response.json()
        if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), str):
            raise DeviceSecurityError("Server returned an unencrypted sync response")
        value = decrypt_json(envelope["payload"], self.token, self.device_id, associated_data=_AAD)
        if not isinstance(value, dict):
            raise DeviceSecurityError("Invalid decrypted sync response")
        return value

    async def flush(self) -> dict:
        """Retry queued writes in order; failed items remain queued."""
        async with self._queue_lock:
            flushed = 0
            errors: list[str] = []
            while self._pending:
                item = self._pending[0]
                try:
                    response = await self._send("POST", item["path"], body=item["body"])
                    if self._retryable(response):
                        break
                    if response.status_code >= 400:
                        errors.append(f"HTTP {response.status_code}")
                        # Keep the failed item and all later items: dropping or
                        # reordering commands would violate the user's intent.
                        break
                    flushed += 1
                    self._pending.pop(0)
                except (httpx.TransportError, httpx.TimeoutException, httpx.HTTPError, ValueError) as exc:
                    errors.append(type(exc).__name__)
                    break
            self._save_queue()
            return {"flushed": flushed, "pending": len(self._pending), "errors": errors}

    async def start_background(self, interval: float = 5.0) -> None:
        if self._background is not None and not self._background.done():
            return
        self._stop.clear()

        async def loop() -> None:
            while not self._stop.is_set():
                try:
                    await self.flush()
                except Exception:
                    log.debug("Offline queue flush failed", exc_info=True)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=max(0.5, interval))
                except TimeoutError:
                    pass

        self._background = asyncio.create_task(loop(), name="jarvis-device-sync")

    async def stop_background(self) -> None:
        self._stop.set()
        if self._background is not None:
            await asyncio.gather(self._background, return_exceptions=True)
            self._background = None

    async def close(self) -> None:
        await self.stop_background()
        if self._owns_client:
            await self._client.aclose()


__all__ = ["DeviceClient"]
