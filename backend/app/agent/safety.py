"""Deterministic confirmation matching and guardrail safety helpers."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

HIGH_VALUE_THRESHOLD_PAISE = 200_000  # Rs 2,000

GUARDRAIL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ALLERGEN_CONFLICT",
        "DIET_CONFLICT",
        "BUDGET_EXCEEDED",
        "UNKNOWN_SAFETY_DATA",
        "RESTAURANT_CLOSED",
        "DISH_UNAVAILABLE",
        "DIFFERENT_RESTAURANT",
    }
)

# Negations, hedges, or edit intents must never confirm an order.
_BLOCKED_WORDS: frozenset[str] = frozenset(
    {
        "no",
        "nope",
        "nah",
        "not",
        "never",
        "wait",
        "hold",
        "stop",
        "change",
        "cancel",
        "maybe",
        "later",
        "modify",
        "remove",
        "swap",
        "actually",
        "dont",
        "don't",
        "instead",
        "but",
        "however",
        "unless",
    }
)

_EXPLICIT_AFFIRMATIVES: frozenset[str] = frozenset(
    {
        "yes",
        "y",
        "yeah",
        "confirm",
        "place it",
        "go ahead",
        "order it",
        "ok place",
        "ok place it",
        "yes place it",
        "yes confirm",
    }
)

_AFFIRMATIVE_PREFIXES: tuple[str, ...] = (
    "yes place it",
    "yes confirm",
    "ok place it",
    "ok place",
    "place it",
    "go ahead",
    "order it",
    "confirm",
    "yeah",
    "yes",
    "y",
)

_AMOUNT_RE = re.compile(
    r"(?:rs\.?|inr|₹)?\s*(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d{1,2}))?\s*(paise|rs\.?|inr)?",
    re.IGNORECASE,
)


def format_rupees(paise: int) -> str:
    """Format integer paise as a human-readable rupee string."""
    rupees, rem = divmod(paise, 100)
    if rem == 0:
        return f"Rs {rupees:,}"
    return f"Rs {rupees:,}.{rem:02d}"


def _normalize_text(text: str) -> str:
    cleaned = re.sub(r"[.,!]+", " ", text.lower())
    return " ".join(cleaned.split())


def _has_negation_or_hedge(raw_text: str, normalized: str) -> bool:
    if "?" in raw_text:
        return True
    tokens = set(normalized.split())
    return bool(tokens & _BLOCKED_WORDS)


def is_explicit_affirmative(message: str) -> bool:
    """Return True only for strict explicit affirmative phrases with no hedges."""
    if not message or not message.strip():
        return False
    normalized = _normalize_text(message)
    if not normalized or _has_negation_or_hedge(message, normalized):
        return False
    return normalized in _EXPLICIT_AFFIRMATIVES


def _extract_paise_amounts(raw_text: str) -> list[int]:
    amounts: list[int] = []
    for match in _AMOUNT_RE.finditer(raw_text):
        whole = match.group(1).replace(",", "")
        frac = match.group(2)
        unit = (match.group(3) or "").lower()
        if unit == "paise" and frac is None:
            amounts.append(int(whole))
            continue
        try:
            dec = Decimal(f"{whole}.{frac}" if frac is not None else whole)
        except InvalidOperation:
            continue
        amounts.append(int(dec * 100))
    return amounts


def is_high_value_confirmation(message: str, expected_total_paise: int) -> bool:
    """Require explicit affirmative phrasing AND the exact previewed total amount."""
    if not message or not message.strip():
        return False
    normalized = _normalize_text(message)
    if not normalized or _has_negation_or_hedge(message, normalized):
        return False

    has_affirmative = any(
        normalized == prefix or normalized.startswith(prefix + " ")
        for prefix in _AFFIRMATIVE_PREFIXES
    )
    if not has_affirmative:
        return False

    amounts = _extract_paise_amounts(message)
    if not amounts:
        return False
    return expected_total_paise in amounts


def format_guardrail_error(code: str, message: str) -> str:
    """Build a plain-language message for guardrail rejections without retrying."""
    if code == "ALLERGEN_CONFLICT":
        return f"I can't add that dish due to an allergen conflict ({message}). Would you like me to search for a safe alternative?"
    if code == "DIET_CONFLICT":
        return f"I can't add that dish because it conflicts with your diet ({message}). Would you like me to search for a safe alternative?"
    if code == "BUDGET_EXCEEDED":
        return f"That would exceed your budget ({message}). Would you like me to look for a lower-priced option?"
    if code == "UNKNOWN_SAFETY_DATA":
        return "I can't add that dish because its allergen safety data is incomplete. Would you like me to search for a safe alternative?"
    if code == "RESTAURANT_CLOSED":
        return "That restaurant is currently closed. Would you like me to search for an open alternative?"
    if code == "DISH_UNAVAILABLE":
        return "That dish is currently unavailable. Would you like me to search for an alternative?"
    return f"That action couldn't be completed ({code}: {message}). Would you like me to search for a safe alternative?"
