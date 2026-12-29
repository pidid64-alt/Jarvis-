from __future__ import annotations

from jarvis.config import ApprovalsConfig
from jarvis.core.audit import AuditLog
from jarvis.core.tools.builtin import system
from jarvis.core.tools.builtin.schedules import create_tools as create_schedule_tools
from jarvis.core.tools.policy import Policy
from jarvis.core.tools.registry import ToolRegistry
from jarvis.memory.db import Database
from jarvis.memory.store import MemoryStore
from jarvis.memory.vector import EmbeddingEngine
from jarvis.scheduler.runner import Scheduler


async def _memory(tmp_path):
    db = Database(tmp_path / "jobs.db")
    await db.connect()
    return db, MemoryStore(db, EmbeddingEngine(False))


async def test_timer_and_alarm_are_persistent(tmp_path):
    db, memory = await _memory(tmp_path)
    registry = ToolRegistry(Policy(ApprovalsConfig()), AuditLog(db))
    for tool in create_schedule_tools(memory):
        registry.register(tool)
    created = await registry.execute("create_timer", {"text": "стирка", "seconds": 60}, None)
    assert "ид=" not in created.output
    timers = await registry.execute("list_timers", {}, None)
    assert "стирка" in timers.output
    alarm = await registry.execute(
        "create_alarm", {"text": "встать", "daily_time": "07:30"}, None
    )
    assert "ид=" not in alarm.output
    jobs = await memory.list_jobs()
    assert {job["kind"] for job in jobs} == {"timer", "alarm"}

    class Notifier:
        def __init__(self):
            self.messages = []

        async def send(self, text):
            self.messages.append(text)
            return True

    notifier = Notifier()
    scheduler = Scheduler(memory, notifier)
    for job in jobs:
        await scheduler._dispatch(job)
    assert any("Таймер" in message for message in notifier.messages)
    assert any("Будильник" in message for message in notifier.messages)
    await db.close()


async def test_quick_system_mutation_uses_registry_confirmation(tmp_path, monkeypatch):
    db, _memory_store = await _memory(tmp_path)
    registry = ToolRegistry(Policy(ApprovalsConfig()), AuditLog(db))
    for tool in system.create_tools():
        registry.register(tool)
    calls = []
    monkeypatch.setattr(system, "volume_status", lambda value=None: calls.append(value) or "ok")

    async def reject(_request):
        return False

    denied = await system.execute_quick_command("громкость 50", registry, reject)
    assert denied is not None and calls == []

    async def approve(_request):
        return True

    approved = await system.execute_quick_command("громкость 50", registry, approve)
    assert approved is not None and calls == [50]
    assert system.parse_quick_command("время")[0] == "system_time"
    await db.close()
