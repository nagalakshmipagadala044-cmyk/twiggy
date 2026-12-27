"""Email normalization and password validation helpers for registration."""
from __future__ import annotations

import re

MAX_EMAIL_LENGTH = 254
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_REPEAT_RUN_RE = re.compile(r"(.)\1{3,}")
_TRAILING_NON_ALPHA_RE = re.compile(r"[\d!@#$%^&*._-]+$")

_COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "password",
        "passw0rd",
        "qwerty",
        "qwertyuiop",
        "letmein",
        "welcome",
        "admin",
        "administrator",
        "iloveyou",
        "monkey",
        "dragon",
        "football",
        "changeme",
        "trustno1",
        "abc",
        "abcd",
        "asdf",
        "asdfgh",
        "zxcvbn",
        "twiggy",
        "genie",
    }
)


def normalize_email(value: object) -> str:
    """Trim, lowercase, and validate an email address."""
    if not isinstance(value, str):
        raise ValueError("Email must be a string")
    cleaned = value.strip().lower()
    if not cleaned:
        raise ValueError("Email is required")
    if len(cleaned) > MAX_EMAIL_LENGTH:
        raise ValueError("Email must be at most 254 characters")
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("Invalid email address")
    local, domain = cleaned.split("@", 1)
    if not local or len(local) > 64 or not domain:
        raise ValueError("Invalid email address")
    if any(not label or label.startswith("-") or label.endswith("-") for label in domain.split(".")):
        raise ValueError("Invalid email address")
    return cleaned


def validate_password(password: object, email: str | None = None) -> str:
    """Validate password rules without ever echoing the password in errors."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError("Password must be at least 8 characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError("Password must be at most 128 characters")
    if not any(ch.isalpha() for ch in password):
        raise ValueError("Password must contain at least one letter")
    if not any(ch.isdigit() for ch in password):
        raise ValueError("Password must contain at least one digit")

    lowered = password.lower()
    if len(set(lowered)) <= 2 or _REPEAT_RUN_RE.search(lowered):
        raise ValueError("Password is too repetitive")

    base = _TRAILING_NON_ALPHA_RE.sub("", lowered)
    if lowered in _COMMON_PASSWORDS or base in _COMMON_PASSWORDS:
        raise ValueError("Password is too common")

    if isinstance(email, str) and email.strip():
        norm_email = email.strip().lower()
        local_part = norm_email.split("@", 1)[0]
        if lowered == norm_email or (len(local_part) >= 3 and local_part in lowered):
            raise ValueError("Password must not match or contain your email name")

    return password
