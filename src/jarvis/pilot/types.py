"""Data contracts shared by Pilot and its desktop backends."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class DesktopElement:
    id: int
    name: str
    type: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    password: bool = False
    raw: Any = field(default=None, compare=False, repr=False)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "password": self.password,
        }


@dataclass(frozen=True)
class WindowSnapshot:
    window: str
    elements: list[DesktopElement] = field(default_factory=list)
    text: str = ""
    hwnd: int = 0

    def as_dict(self) -> dict:
        return {
            "window": self.window,
            "elements": [element.as_dict() for element in self.elements],
            "text": self.text,
        }


@dataclass(frozen=True)
class PilotAction:
    type: Literal["open", "click", "type", "press", "scroll", "wait", "done", "say"]
    target: str = ""
    element_id: int | None = None
    text: str = ""
    keys: str = ""
    direction: str = "down"
    steps: int = 3
    milliseconds: int = 500
    double: bool = False
    right: bool = False
    app: str = ""

    def safe_args(self) -> dict:
        """Arguments for audit/confirmation, with typed text never dumped blindly."""
        result: dict[str, Any] = {"type": self.type}
        if self.target:
            result["target"] = self.target[:200]
        if self.app:
            result["app"] = self.app[:200]
        if self.element_id is not None:
            result["element_id"] = self.element_id
        if self.type in ("press", "scroll"):
            result["keys" if self.type == "press" else "direction"] = (
                self.keys if self.type == "press" else self.direction
            )
        if self.type == "wait":
            result["milliseconds"] = self.milliseconds
        if self.type == "scroll":
            result["steps"] = self.steps
        if self.type == "type":
            # The engine separately rejects credentials; do not put them in audit.
            result["text"] = "[typed text]" if self.text else ""
        return result


@dataclass
class PilotResult:
    ok: bool
    message: str
    action: PilotAction | None = None
    observation: str = ""
    retries: int = 0


@dataclass
class PilotRunResult:
    status: str  # completed | stopped | error | busy | disabled
    message: str
    steps: int = 0
    observations: list[str] = field(default_factory=list)


__all__ = [
    "DesktopElement",
    "PilotAction",
    "PilotResult",
    "PilotRunResult",
    "WindowSnapshot",
]
