"""Shared data-loss prevention for memory, audit records and device sync.

This module is a defence-in-depth boundary, not a prompt-injection filter.  It
never attempts to execute external content; callers still use ToolRegistry's
confirmation policy.  Secrets are rejected before persistent memory writes and
redacted before audit/device payloads.
"""

from __future__ import annotations

import re
from typing import Any


class SensitiveDataError(ValueError):
    """Raised when a value contains credentials or other data that must not persist."""


# Look for labelled assignments rather than rejecting the ordinary word
# "password" in a normal conversation.  Quoted values and spaces are included.
_ASSIGNMENT = re.compile(
    r"(?i)\b(?:password|passwd|passcode|pin|otp|one[- ]time code|api[_ -]?key|"
    r"access[_ -]?token|auth[_ -]?token|refresh[_ -]?token|secret|private[_ -]?key|"
    r"cvv|cvc|card(?:\s+number)?)\b"
    r"\s*(?:is|=|:|—|-)\s*(?:[\"']?)(?P<value>[^\r\n,;]{1,300}?)(?:[\"']?)(?=\s*(?:[,;]|\n|$))"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.=~+/]{12,}")
_API_KEY = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{12,}|pk-[A-Za-z0-9_-]{12,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,})"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----.*?"
    r"-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    re.DOTALL,
)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_SENSITIVE_KEY = re.compile(
    r"(?i)(?:password|passwd|passcode|\bpin\b|\botp\b|api[_ -]?key|"
    r"(?:access|auth|refresh)[_ -]?token|\btoken\b|secret|private[_ -]?key|cvv|cvc|card[_ -]?number)"
)


def _luhn_valid(digits: str) -> bool:
    total = 0
    parity = len(digits) % 2
    for index, char in enumerate(digits):
        value = int(char)
        if index % 2 == parity:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def contains_sensitive_data(value: Any) -> bool:
    """Return True for credential-like values and possible payment cards.

    Dictionaries are inspected by both key and value.  This matters for device
    metadata and tool arguments, where a secret may be stored under a key rather
    than embedded in a sentence.
    """
    if isinstance(value, dict):
        return any(
            _SENSITIVE_KEY.search(str(key)) or contains_sensitive_data(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(contains_sensitive_data(item) for item in value)
    if not isinstance(value, str) or not value.strip():
        return False
    if (
        _ASSIGNMENT.search(value)
        or _BEARER.search(value)
        or _API_KEY.search(value)
        or _PRIVATE_KEY.search(value)
    ):
        return True
    for match in _CARD.finditer(value):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_valid(digits):
            return True
    return False


def redact_sensitive_data(value: Any) -> Any:
    """Recursively redact secrets without mutating the caller's value.

    Sensitive dictionary keys are redacted even when their value is not a
    string.  Strings are shortened only around the detected credential; if a
    whole value is a secret, a single marker is returned.
    """
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key_text = str(key)
            result[key_text] = (
                "[REDACTED]" if _SENSITIVE_KEY.search(key_text) else redact_sensitive_data(item)
            )
        return result
    if isinstance(value, (list, tuple)):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, set):
        return [redact_sensitive_data(item) for item in value]
    if not isinstance(value, str):
        return value
    if not contains_sensitive_data(value):
        return value
    labelled = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", value)
    labelled = _ASSIGNMENT.sub(lambda match: match.group(0).split(match.group("value"), 1)[0] + "[REDACTED]", labelled)
    labelled = _BEARER.sub("Bearer [REDACTED]", labelled)
    labelled = _API_KEY.sub("[REDACTED]", labelled)
    if labelled == value:
        # Card numbers and any unrecognised credential-like whole value must not
        # leak through the fallback path.
        return "[REDACTED]"
    if contains_sensitive_data(labelled):
        return "[REDACTED]"
    return labelled


def assert_safe_for_memory(value: Any) -> None:
    """Reject credentials before they reach persistent memory or sync import."""
    if contains_sensitive_data(value):
        raise SensitiveDataError(
            "Пароли, API-ключи, коды, приватные ключи и банковские данные "
            "нельзя сохранять в долговременной памяти."
        )


class SecurityManager:
    """Stateless facade used by tools and device adapters."""

    def check_memory_text(self, text: str) -> None:
        assert_safe_for_memory(text)

    def redact(self, value: Any) -> Any:
        return redact_sensitive_data(value)


__all__ = [
    "SensitiveDataError",
    "SecurityManager",
    "assert_safe_for_memory",
    "contains_sensitive_data",
    "redact_sensitive_data",
]
