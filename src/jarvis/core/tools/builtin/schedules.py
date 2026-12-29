"""Persistent timers and alarms built on the existing SQLite job queue."""

from __future__ import annotations

from datetime import datetime

from jarvis.core.tools.base import Tool, ToolResult
from jarvis.memory.store import MemoryStore
from jarvis.scheduler import runner


def _text(args: dict) -> str:
    return str(args.get("text", "")).strip()


async def _jobs(memory: MemoryStore, kind: str) -> list[dict]:
    return [job for job in await memory.list_jobs() if job["kind"] == kind]


# The helpers below are async because MemoryStore is async; keeping them in the
# handlers makes the tool schemas small and explicit.
def create_tools(memory: MemoryStore) -> list[Tool]:
    async def create_timer(args: dict) -> ToolResult:
        text = _text(args)
        if not text:
            return ToolResult(output="Ошибка: укажите текст таймера.")
        try:
            seconds = float(args.get("seconds", 0))
        except (TypeError, ValueError):
            return ToolResult(output="Ошибка: seconds должен быть числом.")
        if not 1 <= seconds <= 604800:
            return ToolResult(output="Ошибка: таймер должен быть от 1 секунды до 7 дней.")
        job_id = await memory.add_job(
            "timer", runner.compute_in_minutes(seconds / 60), payload={"text": text}
        )
        return ToolResult(output=f"Таймер создан (id={job_id}): {text}")

    async def list_timers(_args: dict) -> ToolResult:
        jobs = await _jobs(memory, "timer")
        if not jobs:
            return ToolResult(output="Таймеров нет.")
        lines = [
            f"[id={job['id']}] {datetime.fromtimestamp(job['next_run']):%d.%m %H:%M:%S} — "
            f"{job['payload'].get('text', '')}"
            for job in jobs[:30]
        ]
        return ToolResult(output="Таймеры:\n" + "\n".join(lines))

    async def create_alarm(args: dict) -> ToolResult:
        text = _text(args)
        if not text:
            return ToolResult(output="Ошибка: укажите текст будильника.")
        try:
            if args.get("at"):
                next_run = runner.compute_at(str(args["at"]))
                repeat = None
            elif args.get("daily_time"):
                next_run = runner.compute_daily(str(args["daily_time"]))
                repeat = runner._DAY_SECONDS
            else:
                return ToolResult(output="Ошибка: укажите at или daily_time.")
        except ValueError as exc:
            return ToolResult(output=f"Ошибка: {exc}")
        job_id = await memory.add_job(
            "alarm", next_run, interval_seconds=repeat, payload={"text": text}
        )
        when = datetime.fromtimestamp(next_run).strftime("%d.%m.%Y %H:%M")
        return ToolResult(output=f"Будильник создан (id={job_id}): {when} — {text}")

    async def list_alarms(_args: dict) -> ToolResult:
        jobs = await _jobs(memory, "alarm")
        if not jobs:
            return ToolResult(output="Будильников нет.")
        lines = [
            f"[id={job['id']}] {datetime.fromtimestamp(job['next_run']):%d.%m %H:%M}"
            f"{' (ежедневно)' if job['interval_seconds'] else ''} — "
            f"{job['payload'].get('text', '')}"
            for job in jobs[:30]
        ]
        return ToolResult(output="Будильники:\n" + "\n".join(lines))

    async def delete_job(args: dict, kind: str) -> ToolResult:
        try:
            job_id = int(args.get("id", 0))
        except (TypeError, ValueError):
            return ToolResult(output="Ошибка: id должен быть числом.")
        jobs = {job["id"]: job for job in await memory.list_jobs()}
        if job_id not in jobs or jobs[job_id]["kind"] != kind:
            return ToolResult(output=f"Задание {kind} id={job_id} не найдено.")
        await memory.delete_job(job_id)
        return ToolResult(output=f"Задание {kind} id={job_id} удалено.")

    empty = {"type": "object", "properties": {}}
    return [
        Tool(
            "create_timer",
            "Создать постоянный таймер: seconds от 1 до 604800.",
            {
                "type": "object",
                "properties": {"text": {"type": "string"}, "seconds": {"type": "number", "minimum": 1, "maximum": 604800}},
                "required": ["text", "seconds"],
            },
            create_timer,
            side_effect="write",
        ),
        Tool("list_timers", "Показать активные таймеры.", empty, list_timers, side_effect="read"),
        Tool(
            "create_alarm",
            "Создать будильник: at ('ГГГГ-ММ-ДД ЧЧ:ММ') или daily_time ('ЧЧ:ММ').",
            {
                "type": "object",
                "properties": {"text": {"type": "string"}, "at": {"type": "string"}, "daily_time": {"type": "string"}},
                "required": ["text"],
            },
            create_alarm,
            side_effect="write",
        ),
        Tool("list_alarms", "Показать активные будильники.", empty, list_alarms, side_effect="read"),
        Tool(
            "delete_timer",
            "Удалить таймер по id; требует подтверждения.",
            {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
            lambda args: delete_job(args, "timer"),
            side_effect="high_stakes",
        ),
        Tool(
            "delete_alarm",
            "Удалить будильник по id; требует подтверждения.",
            {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
            lambda args: delete_job(args, "alarm"),
            side_effect="high_stakes",
        ),
    ]


__all__ = ["create_tools"]
