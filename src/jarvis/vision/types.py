"""Vision result types and errors."""

from __future__ import annotations

from dataclasses import dataclass


class VisionUnavailable(RuntimeError):
    """A capture, OCR or vision backend is not available."""


@dataclass
class VisionResult:
    text: str
    source: str  # screen | window | camera | image
    provider: str  # local-ocr | ollama | openai-compatible | injected
    ocr_text: str = ""

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "source": self.source,
            "provider": self.provider,
            "ocr_text": self.ocr_text,
        }


__all__ = ["VisionResult", "VisionUnavailable"]
