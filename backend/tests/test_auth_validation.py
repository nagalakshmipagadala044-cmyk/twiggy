"""Unit tests for registration validation and the login throttle. No database or network."""
from __future__ import annotations

import time

import pytest

from app.auth.throttle import FailureThrottle
from app.auth.validation import normalize_email, validate_password


def test_email_is_trimmed_and_lowercased():
    assert normalize_email("  Judge.Test1@Example.COM ") == "judge.test1@example.com"


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "not-an-email", "a@", "@example.com", "a b@example.com", "a@@example.com", 123, None],
)
def test_invalid_emails_are_rejected(bad):
    with pytest.raises(ValueError):
        normalize_email(bad)


def test_email_over_254_characters_is_rejected():
    with pytest.raises(ValueError):
        normalize_email("a" * 250 + "@example.com")


def test_good_password_is_accepted():
    assert validate_password("Test12345", "judge@example.com") == "Test12345"
    assert validate_password("correct-horse-battery-9") == "correct-horse-battery-9"


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("short1", "at least 8"),
        ("a" * 129 + "1", "at most 128"),
        ("12345678901", "at least one letter"),
        ("onlyletters", "at least one digit"),
        ("aaaaaaa1", "repetitive"),
        ("Password123", "too common"),
        ("QWERTY123", "too common"),
    ],
)
def test_password_rules_name_the_failed_rule(bad, reason):
    with pytest.raises(ValueError) as exc:
        validate_password(bad)
    assert reason in str(exc.value)


def test_password_must_not_match_or_contain_email_name():
    with pytest.raises(ValueError):
        validate_password("judge.test1@example.com", "judge.test1@example.com")
    with pytest.raises(ValueError):
        validate_password("Xjudge.test1X9", "judge.test1@example.com")


def test_error_messages_never_contain_the_password():
    secret = "Secretpw9"
    for candidate in (secret.lower(), "short1"):
        try:
            validate_password(candidate)
        except ValueError as exc:
            assert candidate not in str(exc)


def test_throttle_blocks_after_max_failures_and_resets():
    throttle = FailureThrottle(max_failures=3, window_seconds=60)
    key = "email:a@example.com"
    assert throttle.retry_after(key) is None
    for _ in range(3):
        throttle.record_failure(key)
    assert throttle.retry_after(key) is not None
    assert throttle.retry_after("email:other@example.com") is None
    throttle.reset(key)
    assert throttle.retry_after(key) is None


def test_throttle_does_not_extend_block_with_failures_while_blocked():
    throttle = FailureThrottle(max_failures=2, window_seconds=60)
    for _ in range(10):
        throttle.record_failure("k")
    assert throttle.retry_after("k") <= 60


def test_throttle_window_expires():
    throttle = FailureThrottle(max_failures=2, window_seconds=0.05)
    throttle.record_failure("k")
    throttle.record_failure("k")
    assert throttle.retry_after("k") is not None
    time.sleep(0.08)
    assert throttle.retry_after("k") is None
