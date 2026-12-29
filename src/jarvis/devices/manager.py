"""Local pairing and per-device permission registry."""

from __future__ import annotations

import base64
import io
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from jarvis.devices.security import (
    DeviceSecurityError,
    new_pairing_token,
    read_secret,
    verify_token,
    write_secret,
)

_DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


@dataclass
class DeviceRecord:
    id: str
    name: str = ""
    created_at: float = field(default_factory=time.time)
    last_seen: float = 0.0
    commands_allowed: bool = False
    memory_allowed: bool = False

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "commands_allowed": self.commands_allowed,
            "memory_allowed": self.memory_allowed,
            "online": bool(self.last_seen and time.time() - self.last_seen < 300),
        }


@dataclass(frozen=True)
class Pairing:
    token: str
    payload: str
    qr_data_url: str | None = None


class DeviceManager:
    """Own the PC-side pairing secret and explicit per-device capabilities.

    A newly registered phone has no command or memory permission.  The token is
    only returned by local pairing/administration routes; device status never
    contains it.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.folder = self.data_dir / "devices"
        self.key_path = self.folder / "pairing.key"
        self.records_path = self.folder / "devices.json"
        self._records: dict[str, DeviceRecord] = {}
        self._lock = threading.RLock()
        self._load_records()

    def _load_records(self) -> None:
        try:
            raw = json.loads(self.records_path.read_text(encoding="utf-8"))
            items = raw.get("devices", []) if isinstance(raw, dict) else []
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, dict) or not _DEVICE_ID.fullmatch(str(item.get("id", ""))):
                    continue
                record = DeviceRecord(
                    id=str(item["id"]),
                    name=str(item.get("name", ""))[:80],
                    created_at=float(item.get("created_at") or time.time()),
                    last_seen=float(item.get("last_seen") or 0),
                    commands_allowed=bool(item.get("commands_allowed", False)),
                    memory_allowed=bool(item.get("memory_allowed", False)),
                )
                self._records[record.id] = record
        except (OSError, ValueError, TypeError):
            self._records = {}

    def _save_records(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.records_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"devices": [record.as_dict() for record in self._records.values()]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.records_path)
        try:
            self.records_path.chmod(0o600)
        except OSError:
            pass

    @property
    def paired(self) -> bool:
        try:
            return self.key_path.is_file() and bool(read_secret(self.key_path))
        except DeviceSecurityError:
            return False

    def pair(self, base_url: str, *, name: str = "JARVIS PC") -> Pairing:
        """Create/reuse a pairing secret and return manual + optional QR data."""
        base_url = base_url.strip().rstrip("/")
        parts = urlsplit(base_url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or "?" in base_url
            or "#" in base_url
            or any(char.isspace() for char in base_url)
            or len(base_url) > 2000
        ):
            raise ValueError("Некорректный адрес ПК")
        if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Для удалённого pairing нужен HTTPS/VPN адрес")
        with self._lock:
            token = read_secret(self.key_path) if self.paired else new_pairing_token()
            if not self.paired:
                write_secret(self.key_path, token)
        safe_name = name.strip()[:80] or "JARVIS PC"
        query = urlencode({"v": "1", "url": base_url, "token": token, "name": safe_name})
        payload = "jarvis://pair?" + query
        try:
            qr = self.qr_data_url(payload)
        except DeviceSecurityError:
            qr = None
        return Pairing(token=token, payload=payload, qr_data_url=qr)

    @staticmethod
    def qr_data_url(payload: str) -> str:
        try:
            import qrcode
        except ImportError as exc:
            raise DeviceSecurityError(
                "Для QR установите qrcode[pil]; вручную можно использовать pairing payload"
            ) from exc
        image = qrcode.make(payload)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")

    def unpair(self) -> None:
        with self._lock:
            self.key_path.unlink(missing_ok=True)
            self._records.clear()
            self._save_records()

    def register(self, token: str, device_id: str, name: str = "") -> DeviceRecord:
        """Complete phone registration after proving the pairing token."""
        with self._lock:
            stored = read_secret(self.key_path) if self.key_path.exists() else ""
            if not verify_token(stored, token):
                raise DeviceSecurityError("Неверный pairing token")
            if not _DEVICE_ID.fullmatch(device_id):
                raise DeviceSecurityError("Некорректный device id")
            record = self._records.get(device_id)
            if record is None:
                record = DeviceRecord(id=device_id, name=name.strip()[:80])
                self._records[device_id] = record
            else:
                record.last_seen = time.time()
                if name.strip():
                    record.name = name.strip()[:80]
            self._save_records()
            return record

    def authenticate(self, token: str | None, device_id: str | None) -> DeviceRecord | None:
        if not self.key_path.exists() or not device_id or not _DEVICE_ID.fullmatch(device_id):
            return None
        try:
            stored = read_secret(self.key_path)
        except DeviceSecurityError:
            return None
        if not verify_token(stored, token or ""):
            return None
        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                return None
            record.last_seen = time.time()
            self._save_records()
            return record

    def set_permissions(
        self, device_id: str, *, commands: bool | None = None, memory: bool | None = None
    ) -> DeviceRecord:
        with self._lock:
            record = self._records.get(device_id)
            if record is None:
                raise KeyError(device_id)
            if commands is not None:
                if not isinstance(commands, bool):
                    raise TypeError("commands must be boolean")
                record.commands_allowed = commands
            if memory is not None:
                if not isinstance(memory, bool):
                    raise TypeError("memory must be boolean")
                record.memory_allowed = memory
            self._save_records()
            return record

    def require_command_permission(self, record: DeviceRecord) -> None:
        if not record.commands_allowed:
            raise DeviceSecurityError("Команды этому устройству не разрешены локальным владельцем")

    def require_memory_permission(self, record: DeviceRecord) -> None:
        if not record.memory_allowed:
            raise DeviceSecurityError("Синхронизация памяти этому устройству не разрешена")

    def status(self) -> list[dict]:
        with self._lock:
            return [record.as_dict() for record in sorted(self._records.values(), key=lambda r: r.id)]

    def get(self, device_id: str) -> DeviceRecord | None:
        with self._lock:
            return self._records.get(device_id)


def parse_pairing_payload(payload: str) -> dict[str, str]:
    """Parse a phone-side QR payload without accepting arbitrary URLs/schemes."""
    if not isinstance(payload, str) or len(payload) > 4000:
        raise ValueError("Некорректный JARVIS pairing QR")
    parts = urlsplit(payload)
    if parts.scheme != "jarvis" or parts.netloc != "pair":
        raise ValueError("Некорректный JARVIS pairing QR")
    values = parse_qs(parts.query, max_num_fields=10)
    try:
        token = values["token"][0]
        base_url = values["url"][0]
    except (KeyError, IndexError) as exc:
        raise ValueError("QR не содержит token и url") from exc
    if len(token) < 20 or len(token) > 200:
        raise ValueError("Некорректный pairing token")
    target = urlsplit(base_url)
    if (
        target.scheme not in {"http", "https"}
        or not target.hostname
        or target.username
        or target.password
        or target.query
        or target.fragment
        or "?" in base_url
        or "#" in base_url
        or any(char.isspace() for char in base_url)
    ):
        raise ValueError("Некорректный адрес ПК")
    if target.scheme == "http" and target.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Удалённый pairing требует HTTPS/VPN")
    return {"token": token, "url": base_url.rstrip("/"), "name": values.get("name", ["JARVIS PC"])[0][:80]}


__all__ = ["DeviceManager", "DeviceRecord", "Pairing", "parse_pairing_payload"]
