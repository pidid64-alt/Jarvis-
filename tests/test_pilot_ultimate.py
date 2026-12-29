from __future__ import annotations

from jarvis.config import ApprovalsConfig, PilotConfig
from jarvis.core.audit import AuditLog
from jarvis.core.tools.policy import Policy
from jarvis.core.tools.registry import ToolRegistry
from jarvis.memory.db import Database
from jarvis.pilot.engine import PilotEngine, parse_command
from jarvis.pilot.tools import create_tools
from jarvis.pilot.types import PilotAction, WindowSnapshot


class FakeDesktop:
    def __init__(self):
        self.clicks = []
        self.opens = []

    def snapshot(self, app=""):
        return WindowSnapshot(window="Test window")

    def click(self, **kwargs):
        self.clicks.append(kwargs)
        return "clicked"

    def type_text(self, text, **kwargs):
        return "typed"

    def press(self, keys, **kwargs):
        return keys

    def scroll(self, *args, **kwargs):
        return "scrolled"

    def open(self, target):
        self.opens.append(target)
        return "opened"

    def release_all(self):
        pass


async def test_pilot_cannot_bypass_confirmation():
    desktop = FakeDesktop()
    engine = PilotEngine(desktop, config=PilotConfig(enabled=True, max_retries=0))
    result = await engine.perform(PilotAction("click", element_id=1), confirm=False)
    assert not result.ok
    assert desktop.clicks == []


async def test_registry_approval_reaches_pilot_once(tmp_path):
    db = Database(tmp_path / "test.db")
    await db.connect()
    desktop = FakeDesktop()
    engine = PilotEngine(desktop, config=PilotConfig(enabled=True, max_retries=0))
    registry = ToolRegistry(Policy(ApprovalsConfig()), AuditLog(db))
    for tool in create_tools(engine):
        registry.register(tool)

    async def approve(_request):
        return True

    result = await registry.execute("desktop_click", {"id": 1}, approve)
    assert result.output == "clicked"
    assert len(desktop.clicks) == 1

    async def reject(_request):
        return False

    denied = await registry.execute("desktop_click", {"id": 1}, reject)
    assert "отклон" in denied.output.lower()
    assert len(desktop.clicks) == 1
    await db.close()


async def test_deterministic_run_does_not_repeat_without_llm():
    desktop = FakeDesktop()
    engine = PilotEngine(
        desktop,
        config=PilotConfig(enabled=True, max_steps=4, max_retries=0, confirm_all_actions=False),
    )
    result = await engine.run("open notepad")
    assert result.status == "completed"
    assert desktop.opens == ["notepad"]


def test_parser_rejects_prose_and_sensitive_type():
    assert parse_command("please click delete") is None
    assert parse_command('type "password=secret"') is None
    assert parse_command('click #12 "Save"').element_id == 12
