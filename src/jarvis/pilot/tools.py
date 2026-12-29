"""ToolRegistry adapters for desktop observation and Pilot actions."""

from __future__ import annotations

from jarvis.core.tools.base import Tool, ToolError, ToolResult
from jarvis.pilot.engine import PilotEngine, format_snapshot
from jarvis.pilot.types import PilotAction


def _action_from_args(kind: str, args: dict) -> PilotAction:
    app = str(args.get("app", "") or "")
    if kind == "click":
        element_id = args.get("id", args.get("element_id"))
        return PilotAction(
            "click",
            element_id=int(element_id) if element_id is not None else None,
            target=str(args.get("name", "") or ""),
            double=bool(args.get("double", False)),
            right=bool(args.get("right", False)),
            app=app,
        )
    if kind == "type":
        text = str(args.get("text", ""))
        return PilotAction(
            "type",
            text=text,
            element_id=int(args["id"]) if args.get("id") is not None else None,
            target=str(args.get("field", "") or ""),
            app=app,
        )
    if kind in {"press", "keys"}:
        return PilotAction("press", keys=str(args.get("keys", "")), app=app)
    if kind == "scroll":
        return PilotAction(
            "scroll",
            direction=str(args.get("direction", "down")),
            steps=int(args.get("steps", 3)),
            app=app,
        )
    raise ToolError(f"Неизвестное действие {kind}")


def create_tools(engine: PilotEngine) -> list[Tool]:
    async def elements(args: dict) -> ToolResult:
        try:
            snapshot = await __import__("asyncio").to_thread(
                engine._desktop.snapshot, str(args.get("app", "") or "")
            )
            return ToolResult(output=format_snapshot(snapshot), untrusted=True)
        except Exception as exc:
            raise ToolError(f"Не удалось прочитать окно: {exc}") from exc

    def action_handler(kind: str):
        async def handler(args: dict) -> ToolResult:
            action = _action_from_args(kind, args)
            # Registry approval is proved by an internal marker added by
            # ToolRegistry.  Without it the engine asks its own confirmer (or
            # fails closed), so a caller cannot bypass the safety gate.
            registry_confirmed = bool(args.pop("_jarvis_registry_confirmed", False))
            result = await engine.perform(action, confirm=False, confirmed=registry_confirmed)
            if not result.ok:
                raise ToolError(result.message)
            return ToolResult(output=result.message)

        return handler

    def action_tool(kind: str, description: str, properties: dict) -> Tool:
        return Tool(
            name=f"desktop_{kind}",
            description=description,
            parameters={"type": "object", "properties": properties},
            handler=action_handler(kind),
            # Every direct desktop mutation requires an explicit user decision.
            # This is intentionally stricter than the ordinary open_app tool.
            side_effect="high_stakes",
            returns_untrusted=False,
            timeout=45,
            source="pilot",
            meta={"registry_confirmed": True},
        )

    common_app = {"app": {"type": "string", "description": "Название окна; пусто — активное"}}
    return [
        Tool(
            name="desktop_elements",
            description="Прочитать активное Windows-окно, его текст и нумерованные элементы UI Automation.",
            parameters={
                "type": "object",
                "properties": common_app,
            },
            handler=elements,
            side_effect="read",
            returns_untrusted=True,
            timeout=30,
            source="pilot",
        ),
        action_tool(
            "click",
            "Нажать элемент Windows по #id или точному названию; требует подтверждения.",
            {
                **common_app,
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "double": {"type": "boolean"},
                "right": {"type": "boolean"},
            },
        ),
        action_tool(
            "type",
            "Ввести текст в поле Windows; секретные данные и поля паролей запрещены.",
            {
                **common_app,
                "id": {"type": "integer"},
                "field": {"type": "string"},
                "text": {"type": "string"},
            },
        ),
        action_tool(
            "keys",
            "Нажать клавиши или сочетание в активном окне; опасные комбинации требуют подтверждения.",
            {**common_app, "keys": {"type": "string"}},
        ),
        action_tool(
            "scroll",
            "Прокрутить окно Windows в указанном направлении.",
            {
                **common_app,
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "steps": {"type": "integer", "minimum": 1, "maximum": 20},
            },
        ),
        Tool(
            name="pilot_status",
            description="Показать состояние Pilot и доступность desktop backend.",
            parameters={"type": "object", "properties": {}},
            handler=lambda _args: _status(engine),
            side_effect="read",
            source="pilot",
        ),
        Tool(
            name="pilot_stop",
            description="Немедленно остановитьPilot и отпустить нажатые клавиши.",
            parameters={"type": "object", "properties": {}},
            handler=lambda _args: _stop(engine),
            # Stopping must never wait behind an outbound-action approval.
            side_effect="read",
            source="pilot",
        ),
    ]


async def _status(engine: PilotEngine) -> ToolResult:
    return ToolResult(output=str(engine.status()))


async def _stop(engine: PilotEngine) -> ToolResult:
    engine.stop()
    return ToolResult(output="Pilot остановлен")


__all__ = ["create_tools"]
