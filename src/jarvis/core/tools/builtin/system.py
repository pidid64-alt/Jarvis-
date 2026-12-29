"""Fast local system commands backed by real OS APIs.

Read-only queries and state changes are separate tools.  This matters because
ToolRegistry's confirmation policy is attached to a tool, not to an individual
argument: a read must not accidentally inherit the mutation's safety class (or
vice versa).
"""

from __future__ import annotations

import asyncio
import ctypes
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from jarvis.core.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from jarvis.core.tools.registry import ToolRegistry


def _run(command: list[str], *, timeout: float = 8) -> str:
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[:300])
    return (result.stdout or result.stderr).strip()


def current_time() -> str:
    now = datetime.now().astimezone()
    return f"{now:%d.%m.%Y %H:%M:%S} ({now.tzname()})"


def battery_status() -> str:
    if sys.platform == "win32":
        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_ubyte),
                ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte),
                ("Reserved1", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]

        status = SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return (
                f"Батарея: {status.BatteryLifePercent}%; "
                f"питание от сети: {'да' if status.ACLineStatus else 'нет'}"
            )
    for supply in Path("/sys/class/power_supply").glob("*"):
        try:
            capacity = (supply / "capacity").read_text().strip()
            state = (supply / "status").read_text().strip()
            return f"Батарея ({supply.name}): {capacity}%, {state}"
        except OSError:
            continue
    return "Состояние батареи недоступно на этом устройстве"


def _windows_volume(value: int | None) -> str:
    try:
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except ImportError as exc:
        raise RuntimeError("Для громкости Windows установите pycaw") from exc
    devices = AudioUtilities.GetSpeakers()
    interface = devices.Activate(IAudioEndpointVolume._iid_, 0, None)
    volume = interface.QueryInterface(IAudioEndpointVolume)
    if value is None:
        return f"Громкость: {round(volume.GetMasterVolumeLevelScalar() * 100)}%"
    volume.SetMasterVolumeLevelScalar(value / 100, None)
    return f"Громкость установлена: {value}%"


def volume_status(value: int | None = None) -> str:
    if value is not None and not 0 <= value <= 100:
        raise ValueError("Громкость должна быть от 0 до 100")
    if sys.platform == "win32":
        return _windows_volume(value)
    if shutil.which("pactl"):
        if value is None:
            return _run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"])
        return f"Громкость установлена: {value}%"
    if shutil.which("amixer"):
        if value is None:
            return _run(["amixer", "get", "Master"])
        _run(["amixer", "set", "Master", f"{value}%"])
        return f"Громкость установлена: {value}%"
    raise RuntimeError("Не найден backend громкости (pycaw/pactl/amixer)")


def media_command(action: str = "status") -> str:
    actions = {
        "play": "play",
        "pause": "pause",
        "next": "next",
        "previous": "previous",
        "status": "status",
    }
    if action not in actions:
        raise ValueError("Действие медиа: play, pause, next, previous или status")
    if sys.platform == "win32":
        codes = {"play": 0xB3, "pause": 0xB3, "next": 0xB0, "previous": 0xB1}
        if action == "status":
            return "Активный плеер на Windows не определён; используйте media keys"
        code = codes[action]
        ctypes.windll.user32.keybd_event(code, 0, 0, 0)
        ctypes.windll.user32.keybd_event(code, 0, 0x0002, 0)
        return f"Отправлена media command: {action}"
    if not shutil.which("playerctl"):
        raise RuntimeError("Для Linux media commands установите playerctl")
    if action == "status":
        return _run(["playerctl", "status"])
    _run(["playerctl", actions[action]])
    return f"Медиа: {action}"


def brightness_status(value: int | None = None) -> str:
    if value is not None and not 0 <= value <= 100:
        raise ValueError("Яркость должна быть от 0 до 100")
    if sys.platform == "win32":
        if value is not None:
            script = (
                "$namespaces = Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods; "
                f"$namespaces | ForEach-Object {{ $_.WmiSetBrightness(0, {value}) }}"
            )
            _run(["powershell", "-NoProfile", "-Command", script])
            return f"Яркость установлена: {value}%"
        output = _run([
            "powershell", "-NoProfile", "-Command",
            "Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness | "
            "Select-Object -ExpandProperty CurrentBrightness",
        ])
        return f"Яркость: {output}"
    if not shutil.which("brightnessctl"):
        raise RuntimeError("Для яркости установите brightnessctl")
    if value is None:
        return _run(["brightnessctl", "get"]) + "%"
    _run(["brightnessctl", "set", f"{value}%"])
    return f"Яркость установлена: {value}%"


def lock_screen() -> str:
    if sys.platform == "win32":
        if not ctypes.windll.user32.LockWorkStation():
            raise RuntimeError("Windows не заблокировала сеанс")
        return "Сеанс Windows заблокирован"
    for command in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"]):
        if shutil.which(command[0]):
            _run(command)
            return "Экран заблокирован"
    raise RuntimeError("Блокировка экрана недоступна на этой системе")


def _error(prefix: str, exc: Exception) -> ToolResult:
    return ToolResult(output=f"{prefix}: {exc}")


def create_tools() -> list[Tool]:
    async def time_tool(_args: dict) -> ToolResult:
        return ToolResult(output=current_time())

    async def battery_tool(_args: dict) -> ToolResult:
        return ToolResult(output=await asyncio.to_thread(battery_status))

    async def volume_tool(_args: dict) -> ToolResult:
        try:
            return ToolResult(output=await asyncio.to_thread(volume_status))
        except (ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка громкости", exc)

    async def set_volume_tool(args: dict) -> ToolResult:
        try:
            value = int(args["value"])
            return ToolResult(output=await asyncio.to_thread(volume_status, value))
        except (KeyError, ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка громкости", exc)

    async def brightness_tool(_args: dict) -> ToolResult:
        try:
            return ToolResult(output=await asyncio.to_thread(brightness_status))
        except (ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка яркости", exc)

    async def set_brightness_tool(args: dict) -> ToolResult:
        try:
            value = int(args["value"])
            return ToolResult(output=await asyncio.to_thread(brightness_status, value))
        except (KeyError, ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка яркости", exc)

    async def media_status_tool(_args: dict) -> ToolResult:
        try:
            return ToolResult(output=await asyncio.to_thread(media_command, "status"))
        except (ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка медиа", exc)

    async def media_tool(args: dict) -> ToolResult:
        try:
            return ToolResult(
                output=await asyncio.to_thread(media_command, str(args.get("action", "")))
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return _error("Ошибка медиа", exc)

    async def lock_tool(_args: dict) -> ToolResult:
        try:
            return ToolResult(output=await asyncio.to_thread(lock_screen))
        except (RuntimeError, OSError) as exc:
            return _error("Не удалось заблокировать экран", exc)

    empty = {"type": "object", "properties": {}}
    value_schema = {
        "type": "object",
        "properties": {"value": {"type": "integer", "minimum": 0, "maximum": 100}},
        "required": ["value"],
    }
    return [
        Tool("system_time", "Текущая локальная дата, время и часовой пояс.", empty, time_tool, timeout=10),
        Tool("system_battery", "Процент батареи и питание от сети.", empty, battery_tool, timeout=10),
        Tool("system_volume", "Прочитать текущую громкость без изменения настройки.", empty, volume_tool, timeout=15),
        Tool(
            "system_set_volume", "Установить громкость от 0 до 100; требует подтверждения.",
            value_schema, set_volume_tool, side_effect="high_stakes", timeout=20,
        ),
        Tool("system_brightness", "Прочитать текущую яркость экрана.", empty, brightness_tool, timeout=15),
        Tool(
            "system_set_brightness", "Установить яркость от 0 до 100; требует подтверждения.",
            value_schema, set_brightness_tool, side_effect="high_stakes", timeout=20,
        ),
        Tool("system_media_status", "Прочитать состояние медиа-плеера.", empty, media_status_tool, timeout=15),
        Tool(
            "system_media", "Управлять воспроизведением: play, pause, next или previous; требует подтверждения.",
            {
                "type": "object",
                "properties": {"action": {"type": "string", "enum": ["play", "pause", "next", "previous"]}},
                "required": ["action"],
            },
            media_tool, side_effect="high_stakes", timeout=20,
        ),
        Tool(
            "system_lock", "Заблокировать текущий сеанс; требует подтверждения.",
            empty, lock_tool, side_effect="high_stakes", timeout=20,
        ),
    ]


_QUICK_PATTERNS = [
    (re.compile(r"^(?:time|date|время|дата|который час)\??$", re.I), "system_time", {}),
    (re.compile(r"^(?:battery|батарея|заряд|уровень заряда)\??$", re.I), "system_battery", {}),
    (re.compile(r"^(?:volume|громкость)\??$", re.I), "system_volume", {}),
    (re.compile(r"^(?:brightness|яркость)\??$", re.I), "system_brightness", {}),
    (re.compile(r"^(?:media status|состояние медиа|медиа статус)\??$", re.I), "system_media_status", {}),
    (re.compile(r"^(?:lock|заблокируй|заблокировать экран|блокировка экрана)[.!?]?$", re.I), "system_lock", {}),
]


def parse_quick_command(text: str) -> tuple[str, dict] | None:
    """Parse only unambiguous, short local commands; never parse prose as a mutation."""
    normalized = " ".join((text or "").strip().split())
    for pattern, name, args in _QUICK_PATTERNS:
        if pattern.fullmatch(normalized):
            return name, dict(args)
    match = re.fullmatch(
        r"(?:set\s+)?(?:volume|громкость)\s+(?:to\s+)?(\d{1,3})[.!?]?",
        normalized,
        re.I,
    )
    if match:
        return "system_set_volume", {"value": int(match.group(1))}
    match = re.fullmatch(
        r"(?:set\s+)?(?:brightness|яркость)\s+(?:to\s+)?(\d{1,3})[.!?]?",
        normalized,
        re.I,
    )
    if match:
        return "system_set_brightness", {"value": int(match.group(1))}
    match = re.fullmatch(
        r"(?:media\s+)?(play|pause|next|previous|включить|пауза|следующий|предыдущий)[.!?]?",
        normalized,
        re.I,
    )
    if match:
        aliases = {"включить": "play", "пауза": "pause", "следующий": "next", "предыдущий": "previous"}
        action = aliases.get(match.group(1).lower(), match.group(1).lower())
        return "system_media", {"action": action}
    return None


async def execute_quick_command(
    text: str, registry: "ToolRegistry", confirmer
) -> ToolResult | None:
    """Execute a deterministic command through the normal policy/audit gate."""
    parsed = parse_quick_command(text)
    if parsed is None:
        return None
    name, args = parsed
    return await registry.execute(name, args, confirmer)


__all__ = [
    "battery_status", "brightness_status", "create_tools", "current_time",
    "execute_quick_command", "lock_screen", "media_command", "parse_quick_command",
    "volume_status",
]
