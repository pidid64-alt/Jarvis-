"""Pilot: observable Windows automation with an explicit emergency stop."""

from jarvis.pilot.engine import PilotEngine, parse_command, parse_commands
from jarvis.pilot.types import DesktopElement, PilotAction, PilotResult, PilotRunResult, WindowSnapshot
from jarvis.pilot.windows import PilotUnavailable, WindowsDesktop

__all__ = [
    "DesktopElement",
    "PilotAction",
    "PilotEngine",
    "PilotResult",
    "PilotRunResult",
    "PilotUnavailable",
    "WindowsDesktop",
    "WindowSnapshot",
    "parse_command",
    "parse_commands",
]
