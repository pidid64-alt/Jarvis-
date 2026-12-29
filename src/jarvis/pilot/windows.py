"""Real Windows UI Automation and input backend for Pilot.

No Windows API is imported on non-Windows systems.  The backend uses the
accessibility tree to find controls and the real mouse/keyboard only after the
Pilot engine has performed its confirmation gate.
"""

from __future__ import annotations

import ctypes
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from jarvis.pilot.types import DesktopElement, WindowSnapshot
from jarvis.security import contains_sensitive_data

log = logging.getLogger(__name__)

_RISKY_NAME = re.compile(
    r"(?i)\b(?:delete|remove|erase|format|uninstall|install|send|post|publish|"
    r"submit|buy|pay|purchase|transfer|empty recycle|reset|sign out|log ?out|"
    r"shut ?down|restart|turn off|allow|grant|accept|agree)\b"
)
_SECRET_FIELD = re.compile(r"(?i)pass(?:word|code)?|\bpin\b|\botp\b|cvv|card number")
_RISKY_KEYS = {
    "alt+f4",
    "ctrl+a",
    "ctrl+w",
    "ctrl+shift+w",
    "shift+delete",
    "delete",
    "ctrl+shift+delete",
    "ctrl+alt+delete",
    "backspace",
    "shift+backspace",
    "ctrl+backspace",
    "win+l",
}
_KEYS = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "pageup": 0x21,
    "pagedown": 0x22,
    "home": 0x24,
    "end": 0x23,
    "insert": 0x2D,
    "printscreen": 0x2C,
}
_KEYS.update({f"f{number}": 0x6F + number for number in range(1, 13)})


class PilotUnavailable(RuntimeError):
    """The requested desktop capability is not available on this machine."""


def normalize_keys(combo: str) -> str:
    aliases = {"control": "ctrl", "del": "delete", "escape": "esc", "return": "enter"}
    keys = [aliases.get(part.strip().lower(), part.strip().lower()) for part in combo.split("+") if part.strip()]
    modifiers = [key for key in ("ctrl", "shift", "alt", "win") if key in keys]
    rest = [key for key in keys if key not in ("ctrl", "shift", "alt", "win")]
    return "+".join(modifiers + rest)


def risky_keys(combo: str) -> bool:
    return normalize_keys(combo) in _RISKY_KEYS


def risky_name(name: str) -> bool:
    return bool(_RISKY_NAME.search(name or ""))


class WindowsDesktop:
    """Windows desktop adapter; all methods are synchronous and thread-offloaded."""

    def __init__(self) -> None:
        self._auto = None
        self._pressed: set[int] = set()

    @staticmethod
    def available() -> bool:
        if sys.platform != "win32":
            return False
        try:
            import uiautomation  # noqa: F401
        except ImportError:
            return False
        return True

    def _backend(self):
        if sys.platform != "win32":
            raise PilotUnavailable("Pilot desktop control supports Windows only")
        if self._auto is None:
            try:
                import uiautomation as auto
            except ImportError as exc:
                raise PilotUnavailable(
                    "Установите uiautomation для управления окнами Windows"
                ) from exc
            self._auto = auto
        return self._auto

    @staticmethod
    def _user32():
        if sys.platform != "win32":
            raise PilotUnavailable("Windows input is unavailable")
        return ctypes.windll.user32

    def _window(self, app: str = ""):
        auto = self._backend()
        if not app.strip():
            hwnd = self._user32().GetForegroundWindow()
            if not hwnd:
                raise PilotUnavailable("Не найдено активное окно")
            return auto.ControlFromHandle(hwnd)
        try:
            window = (
                auto.WindowSearchControl()
                .FromName(app.strip())
                .MaxSearchDepth(2)
                .FindFirst()
            )
        except Exception as exc:
            raise PilotUnavailable(f"Окно {app!r} не найдено") from exc
        if window is None:
            raise PilotUnavailable(f"Окно {app!r} не найдено")
        return window

    def _children(self, control):
        auto = self._backend()
        try:
            return list(control.FindAll(auto.TreeScope_Children)) or []
        except Exception:
            try:
                return list(control.GetChildren()) or []
            except Exception:
                return []

    def snapshot(self, app: str = "") -> WindowSnapshot:
        auto = self._backend()
        try:
            with auto.UIAutomationInitializerInThread():
                window = self._window(app)
                name = str(getattr(window, "Name", "") or app or "Active window")
                hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0)
                elements: list[DesktopElement] = []
                texts: list[str] = []
                seen: set[int] = set()

                def visit(control, depth: int = 0) -> None:
                    if depth > 5 or len(elements) >= 400 or id(control) in seen:
                        return
                    seen.add(id(control))
                    try:
                        control_type = str(getattr(control, "ControlType", "") or "")
                        control_name = str(getattr(control, "Name", "") or "").strip()
                        rect = getattr(control, "BoundingRectangle", None)
                        password = bool(getattr(control, "IsPassword", False))
                        if control_name or control_type in {"Text", "Document", "Edit"}:
                            x = y = width = height = 0
                            if rect is not None:
                                x, y = int(rect.left), int(rect.top)
                                width, height = int(rect.right - rect.left), int(rect.bottom - rect.top)
                            elements.append(
                                DesktopElement(
                                    id=len(elements) + 1,
                                    name=control_name[:300],
                                    type=control_type,
                                    x=x,
                                    y=y,
                                    width=max(0, width),
                                    height=max(0, height),
                                    password=password,
                                    raw=control,
                                )
                            )
                        if control_type in {"Text", "Document", "Edit", "Title"} and control_name:
                            texts.append(control_name)
                    except Exception:
                        pass
                    for child in self._children(control):
                        visit(child, depth + 1)

                visit(window)
                return WindowSnapshot(
                    window=name[:300],
                    elements=elements,
                    text="\n".join(texts)[:12000],
                    hwnd=hwnd,
                )
        finally:
            pass

    def _find_element(self, snapshot: WindowSnapshot, element_id=None, name: str = "") -> DesktopElement:
        if element_id is not None:
            for element in snapshot.elements:
                if element.id == int(element_id):
                    return element
            raise PilotUnavailable(f"Элемент #{element_id} отсутствует; обновите список элементов")
        wanted = name.strip().casefold()
        matches = [e for e in snapshot.elements if e.name.casefold() == wanted]
        if len(matches) != 1:
            if not matches:
                raise PilotUnavailable(f"Элемент {name!r} не найден")
            raise PilotUnavailable(f"Элемент {name!r} неоднозначный; используйте его #id")
        return matches[0]

    @staticmethod
    def _focus(hwnd: int) -> None:
        if hwnd:
            user32 = WindowsDesktop._user32()
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)

    @staticmethod
    def _mouse_click(x: int, y: int, *, double: bool = False, right: bool = False) -> None:
        user32 = WindowsDesktop._user32()
        user32.SetCursorPos(int(x), int(y))
        down = 0x0002 if right else 0x0000
        up = 0x0004 if right else 0x0004
        if right:
            down, up = 0x0008, 0x0010
        user32.mouse_event(down, 0, 0, 0, 0)
        user32.mouse_event(up, 0, 0, 0, 0)
        if double:
            user32.mouse_event(down, 0, 0, 0, 0)
            user32.mouse_event(up, 0, 0, 0, 0)

    def click(self, *, element_id=None, name: str = "", app: str = "", double: bool = False, right: bool = False) -> str:
        snapshot = self.snapshot(app)
        element = self._find_element(snapshot, element_id, name)
        if element.password:
            raise PilotUnavailable("Не нажимаю на поле пароля автоматически")
        if not element.width or not element.height:
            raise PilotUnavailable("У элемента нет видимого прямоугольника")
        self._focus(snapshot.hwnd)
        self._mouse_click(
            element.x + element.width // 2,
            element.y + element.height // 2,
            double=double,
            right=right,
        )
        return f"Нажат элемент {element.name or '#' + str(element.id)}"

    def type_text(self, text: str, *, element_id=None, field: str = "", app: str = "") -> str:
        if not isinstance(text, str) or len(text) > 4000:
            raise ValueError("Текст для ввода должен быть строкой длиной до 4000 символов")
        if contains_sensitive_data(text):
            raise PilotUnavailable("Pilot не вводит пароли, коды, ключи и банковские данные")
        snapshot = self.snapshot(app)
        element = None
        if element_id is not None or field.strip():
            element = self._find_element(snapshot, element_id, field)
        if element is not None and element.password:
            raise PilotUnavailable("Целевое поле помечено Windows как поле пароля")
        if element is None and any(item.password for item in snapshot.elements):
            raise PilotUnavailable("На экране есть поле пароля; укажите другое поле вручную")
        self._focus(snapshot.hwnd)
        if element is not None:
            self._mouse_click(element.x + max(1, element.width // 2), element.y + max(1, element.height // 2))
        try:
            focused = self._backend().GetFocusedControl()
            if focused is not None and bool(getattr(focused, "IsPassword", False)):
                raise PilotUnavailable("Фокус находится в поле пароля")
        except PilotUnavailable:
            raise
        except Exception:
            pass
        for char in text:
            if char == "\n":
                self.press("enter")
            elif char == "\r":
                continue
            else:
                self._send_unicode(char)
        return f"Введён текст в {element.name if element else snapshot.window}"

    @staticmethod
    def _send_unicode(char: str) -> None:
        """Send one Unicode character through SendInput (including Cyrillic)."""
        if sys.platform != "win32":
            raise PilotUnavailable("Unicode input requires Windows")

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wV", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]

        class InputUnion(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("data", InputUnion)]

        event = INPUT()
        event.type = 1  # INPUT_KEYBOARD
        event.data.ki.wScan = ord(char)
        event.data.ki.dwFlags = 0x0004  # KEYEVENTF_UNICODE
        sent = WindowsDesktop._user32().SendInput(1, ctypes.byref(event), ctypes.sizeof(event))
        if sent != 1:
            raise PilotUnavailable("Windows не принял Unicode-ввод")
        event.data.ki.dwFlags |= 0x0002  # KEYEVENTF_KEYUP
        WindowsDesktop._user32().SendInput(1, ctypes.byref(event), ctypes.sizeof(event))

    def press(self, keys: str, *, allow_risky: bool = False) -> str:
        combo = normalize_keys(keys)
        if not combo or (risky_keys(combo) and not allow_risky):
            raise PilotUnavailable(f"Небезопасная или пустая комбинация: {keys!r}")
        parts = combo.split("+")
        codes = []
        for part in parts:
            if part not in _KEYS:
                raise PilotUnavailable(f"Неизвестная клавиша: {part}")
            codes.append(_KEYS[part])
        user32 = self._user32()
        for code in codes:
            user32.keybd_event(code, 0, 0, 0)
            self._pressed.add(code)
        for code in reversed(codes):
            user32.keybd_event(code, 0, 0x0002, 0)
            self._pressed.discard(code)
        return f"Нажата комбинация {combo}"

    def scroll(self, direction: str = "down", steps: int = 3, *, app: str = "") -> str:
        if direction not in {"up", "down", "left", "right"}:
            raise ValueError("Направление прокрутки: up, down, left или right")
        steps = max(1, min(int(steps), 20))
        snapshot = self.snapshot(app)
        self._focus(snapshot.hwnd)
        user32 = self._user32()
        if snapshot.elements:
            target = snapshot.elements[0]
            x, y = target.x + target.width // 2, target.y + target.height // 2
        else:
            from ctypes import wintypes

            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            x, y = point.x, point.y
        user32.SetCursorPos(int(x), int(y))
        delta = 120 * steps
        if direction in {"up", "left"}:
            delta = -delta
        event = 0x0800 if direction in {"up", "down"} else 0x1000
        for _ in range(steps):
            user32.mouse_event(event, 0, 0, delta // steps, 0)
        return f"Прокрутка {direction}: {steps}"

    def open(self, target: str) -> str:
        target = target.strip()
        if not target:
            raise ValueError("Пустой target")
        parts = urlsplit(target)
        if parts.scheme:
            if parts.scheme not in {"http", "https"}:
                raise PilotUnavailable("Pilot открывает только HTTP(S) ссылки")
            import os

            os.startfile(target)  # Windows shell association, no shell=True
            return f"Открыта ссылка {target}"
        exe = target if target.lower().endswith(".exe") else target + ".exe"
        if shutil.which(target) or shutil.which(exe):
            subprocess.Popen([shutil.which(target) or shutil.which(exe)], shell=False)
        else:
            import os

            os.startfile(target)
        return f"Запущено приложение {target}"

    def list_windows(self) -> list[dict]:
        if sys.platform != "win32":
            raise PilotUnavailable("Список окон поддерживается только в Windows")
        user32 = self._user32()
        found: list[dict] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value.strip()
            if title:
                found.append({"hwnd": int(hwnd), "title": title})
            return True

        user32.EnumWindows(callback, 0)
        return found

    def switch(self, title: str) -> str:
        matches = [w for w in self.list_windows() if title.casefold() in w["title"].casefold()]
        if len(matches) != 1:
            raise PilotUnavailable(f"Найдено {len(matches)} окон с таким названием")
        if not self._user32().SetForegroundWindow(matches[0]["hwnd"]):
            raise PilotUnavailable("Windows не разрешил переключение окна")
        return f"Открыто окно {matches[0]['title']}"

    def release_all(self) -> None:
        if sys.platform == "win32":
            for code in list(self._pressed):
                self._user32().keybd_event(code, 0, 0x0002, 0)
            self._pressed.clear()

    def close(self) -> None:
        self.release_all()


__all__ = [
    "PilotUnavailable",
    "WindowsDesktop",
    "normalize_keys",
    "risky_keys",
    "risky_name",
]
