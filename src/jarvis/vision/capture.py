"""On-demand screen, window and camera capture plus local OCR.

No camera or screen stream is kept open.  Heavy imaging dependencies are
imported lazily so the ordinary text assistant remains lightweight.
"""

from __future__ import annotations
import base64
import io
import json
import logging
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.vision.types import VisionUnavailable

log = logging.getLogger(__name__)


def validate_image(data: bytes, *, max_bytes: int = 8_000_000) -> bytes:
    if not isinstance(data, bytes) or not data:
        raise ValueError("Пустое изображение")
    if len(data) > max_bytes:
        raise ValueError(f"Изображение больше лимита {max_bytes} байт")
    if not (data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")):
        raise ValueError("Поддерживаются только JPEG и PNG")
    return data


def image_base64(data: bytes) -> str:
    return base64.b64encode(validate_image(data)).decode("ascii")


def decode_base64_image(value: str, *, max_bytes: int = 8_000_000) -> bytes:
    """Decode a bare base64 string or a data URL, rejecting other formats."""
    if value.startswith("data:"):
        header, separator, value = value.partition(",")
        if not separator or not header.startswith("data:image/"):
            raise ValueError("Некорректный data URL изображения")
        if "base64" not in header:
            raise ValueError("Ожидается base64-изображение")
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ValueError("Некорректный base64 изображения") from exc
    return validate_image(raw, max_bytes=max_bytes)


def _pil_image(data: bytes):
    from PIL import Image

    return Image.open(io.BytesIO(data))


def capture_screen(*, all_screens: bool = True) -> bytes:
    """Capture the current desktop as JPEG bytes, only when explicitly called."""
    try:
        from PIL import ImageGrab
    except ImportError as exc:
        raise VisionUnavailable("Для снимка экрана установите Pillow") from exc
    try:
        image = ImageGrab.grab(all_screens=all_screens)
        return _encode_jpeg(image)
    except Exception as exc:
        raise VisionUnavailable(f"Не удалось сделать снимок экрана: {exc}") from exc


def capture_active_window() -> bytes:
    """Capture the foreground window using its UI Automation bounds on Windows."""
    if sys.platform != "win32":
        # On other desktops a full-screen capture is the only portable fallback;
        # callers receive the source label and can ask for OCR of that image.
        return capture_screen(all_screens=False)
    try:
        import uiautomation as auto
        from PIL import ImageGrab

        with auto.UIAutomationInitializerInThread():
            hwnd = auto.GetForegroundWindow() if hasattr(auto, "GetForegroundWindow") else None
            if hwnd is None:
                import ctypes

                hwnd = ctypes.windll.user32.GetForegroundWindow()
            window = auto.ControlFromHandle(hwnd)
            rect = window.BoundingRectangle
            box = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError("empty window bounds")
            return _encode_jpeg(ImageGrab.grab(bbox=box, all_screens=True))
    except Exception as exc:
        raise VisionUnavailable(f"Не удалось захватить активное окно: {exc}") from exc


def capture_camera(index: int = 0, *, timeout: float = 5.0) -> bytes:
    """Read one frame from a PC webcam and release the device immediately."""
    try:
        import cv2
    except ImportError as exc:
        raise VisionUnavailable("Для веб-камеры установите opencv-python-headless") from exc
    capture = cv2.VideoCapture(int(index))
    try:
        if not capture.isOpened():
            raise VisionUnavailable(f"Камера {index} недоступна")
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = capture.read()
        if not ok or frame is None:
            raise VisionUnavailable("Камера не вернула кадр")
        # OpenCV uses BGR; convert before handing the image to an AI provider.
        import cv2 as _cv2

        frame = _cv2.cvtColor(frame, _cv2.COLOR_BGR2RGB)
        from PIL import Image

        return _encode_jpeg(Image.fromarray(frame))
    finally:
        capture.release()


def _encode_jpeg(image: Any, *, quality: int = 85) -> bytes:
    from PIL import Image

    if not isinstance(image, Image.Image):
        raise TypeError("Expected a PIL image")
    output = io.BytesIO()
    image.convert("RGB").save(output, format="JPEG", quality=quality, optimize=True)
    data = output.getvalue()
    return validate_image(data)


def ocr_image(data: bytes, *, language: str = "ru+eng") -> str:
    """Recognize text locally with Windows OCR or an installed Tesseract."""
    validate_image(data)
    if sys.platform == "win32":
        script = Path(__file__).with_name("ocr.ps1")
        if not script.is_file():
            raise VisionUnavailable("Не найден Windows OCR script")
        with tempfile.TemporaryDirectory(prefix="jarvis-ocr-") as folder:
            image_path = Path(folder) / "image.png"
            _pil_image(data).save(image_path)
            try:
                result = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script),
                        str(image_path),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=45,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise VisionUnavailable(f"Windows OCR unavailable: {exc}") from exc
        if result.returncode:
            raise VisionUnavailable(result.stderr.strip() or "Windows OCR failed")
        try:
            payload = json.loads(result.stdout)
        except ValueError as exc:
            raise VisionUnavailable("Windows OCR returned invalid JSON") from exc
        if isinstance(payload, dict):
            payload = payload.get("lines", [])
        if not isinstance(payload, list):
            raise VisionUnavailable("Windows OCR returned an unexpected result")
        lines: list[str] = []
        for line in payload:
            if isinstance(line, str):
                lines.append(line)
            elif isinstance(line, list):
                # Accept the older [word, x, y, width, height] representation
                # as well as the current array-of-strings format.
                lines.append(" ".join(str(word[0]) for word in line if isinstance(word, list) and word))
        return "\n".join(lines).strip()
    try:
        import pytesseract
        from PIL import Image

        return pytesseract.image_to_string(Image.open(io.BytesIO(data)), lang=language).strip()
    except ImportError as exc:
        raise VisionUnavailable(
            "Локальный OCR недоступен: установите Windows OCR или pytesseract + Tesseract"
        ) from exc
    except Exception as exc:
        raise VisionUnavailable(f"OCR failed: {exc}") from exc


__all__ = [
    "capture_active_window",
    "capture_camera",
    "capture_screen",
    "decode_base64_image",
    "image_base64",
    "ocr_image",
    "validate_image",
]
