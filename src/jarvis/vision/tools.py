"""Agent tools for local OCR, screen analysis and one-shot camera analysis."""

from __future__ import annotations

import asyncio

from jarvis.core.tools.base import Tool, ToolError, ToolResult
from jarvis.vision.capture import (
    capture_active_window,
    capture_camera,
    capture_screen,
    decode_base64_image,
    ocr_image,
)
from jarvis.vision.engine import VisionEngine


def create_tools(engine: VisionEngine) -> list[Tool]:
    async def screen_ocr(args: dict) -> ToolResult:
        try:
            capture = capture_active_window if bool(args.get("active_window")) else capture_screen
            image = await asyncio.to_thread(capture)
            text = await asyncio.to_thread(ocr_image, image)
            return ToolResult(
                output=(text or "Текст на снимке не распознан")[:12000],
                untrusted=True,
            )
        except Exception as exc:
            raise ToolError(f"OCR экрана не удался: {exc}") from exc

    async def vision_ask(args: dict) -> ToolResult:
        question = str(args.get("question", "")).strip()
        if not question:
            raise ToolError("Укажите вопрос к изображению")
        source = str(args.get("source", "image"))
        registry_confirmed = bool(args.pop("_jarvis_registry_confirmed", False))
        if not engine.config.local_only and not registry_confirmed:
            raise ToolError("Облачная Vision требует подтверждения владельца")
        try:
            encoded = args.get("image")
            if encoded:
                image = decode_base64_image(
                    str(encoded), max_bytes=engine.config.max_image_bytes
                )
                source = str(args.get("source", "image"))
            elif source == "camera":
                image = await asyncio.to_thread(
                    capture_camera, int(args.get("camera_index", engine.config.camera_index))
                )
            elif source == "window":
                image = await asyncio.to_thread(capture_active_window)
            elif source == "screen":
                image = await asyncio.to_thread(capture_screen)
            else:
                raise ToolError("source должен быть image, screen, window или camera")
            result = await engine.analyze(image, question, source=source)
            return ToolResult(output=result.text, untrusted=True)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"Vision не удалось: {exc}") from exc

    async def status(_args: dict) -> ToolResult:
        return ToolResult(
            output=(
                f"Vision: enabled={engine.config.enabled}, local_only={engine.config.local_only}, "
                f"model_configured={bool(engine.model)}, endpoint_configured={bool(engine.base_url)}"
            )
        )

    image_properties = {
        "question": {"type": "string"},
        "source": {"type": "string", "enum": ["image", "screen", "window", "camera"]},
        "image": {
            "type": "string",
            "description": "Base64 JPEG/PNG или data URL; если пусто — захват по source",
        },
        "camera_index": {"type": "integer", "minimum": 0},
    }
    return [
        Tool(
            name="screen_ocr",
            description="Локально распознать текст на снимке экрана или активного Windows-окна.",
            parameters={
                "type": "object",
                "properties": {"active_window": {"type": "boolean"}},
            },
            handler=screen_ocr,
            side_effect="read",
            returns_untrusted=True,
            timeout=60,
            source="vision",
        ),
        Tool(
            name="vision_ask",
            description=(
                "Ответить на вопрос о переданном изображении, снимке экрана или одном кадре камеры. "
                "По умолчанию изображение не отправляется в облако."
            ),
            parameters={"type": "object", "properties": image_properties, "required": ["question"]},
            handler=vision_ask,
            # A cloud vision request transmits the image off the PC.  Keep the
            # default local-only mode read-only, but require confirmation when
            # cloud transmission is explicitly enabled.
            side_effect="outbound" if not engine.config.local_only else "read",
            returns_untrusted=True,
            timeout=120,
            source="vision",
            meta={"registry_confirmed": True},
        ),
        Tool(
            name="vision_status",
            description="Показать статус локального/облачного Vision без секретов.",
            parameters={"type": "object", "properties": {}},
            handler=status,
            side_effect="read",
            source="vision",
        ),
    ]


__all__ = ["create_tools"]
