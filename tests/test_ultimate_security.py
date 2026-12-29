from __future__ import annotations

import pytest

from jarvis.security import (
    SensitiveDataError,
    assert_safe_for_memory,
    contains_sensitive_data,
    redact_sensitive_data,
)


def test_secret_detection_and_recursive_redaction():
    assert contains_sensitive_data("password = correct horse")
    assert contains_sensitive_data({"api_key": "abc"})
    assert contains_sensitive_data("Bearer abcdefghijklmnop")
    assert contains_sensitive_data("4111 1111 1111 1111")
    assert not contains_sensitive_data("Моя любимая музыка — рок")
    redacted = redact_sensitive_data({"password": "secret", "nested": ["Bearer abcdefghijklmnop"]})
    assert redacted["password"] == "[REDACTED]"
    assert "abcdefghijklmnop" not in str(redacted)
    with pytest.raises(SensitiveDataError):
        assert_safe_for_memory({"text": "ok", "meta": {"token": "secret"}})


def test_luhn_does_not_reject_ordinary_identifier():
    assert not contains_sensitive_data("ORDER-1234567890")
