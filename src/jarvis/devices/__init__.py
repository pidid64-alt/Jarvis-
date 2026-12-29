"""Optional, authenticated PC ↔ Android integration."""

from jarvis.devices.client import DeviceClient
from jarvis.devices.manager import DeviceManager, DeviceRecord, Pairing, parse_pairing_payload
from jarvis.devices.security import DeviceSecurityError
from jarvis.devices.sync import SyncEngine

__all__ = [
    "DeviceClient",
    "DeviceManager",
    "DeviceRecord",
    "DeviceSecurityError",
    "Pairing",
    "SyncEngine",
    "parse_pairing_payload",
]
