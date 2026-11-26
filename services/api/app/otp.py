"""Identifier + one-time-code extraction (typed or spoken) and constant-time verification.

Models never decide whether credentials are valid: Decision 1 only says *that* the user is
giving a code; this module extracts it and compares it in constant time.
"""

from __future__ import annotations

import hmac
import re

_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "for": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_ACCOUNT_RE = re.compile(r"\ba\s*\.?\s*c\b\s*[-–#:]?\s*((?:\d[\s-]*){4})(?!\d)", re.I)
# A maximal run of digits, allowing separators between them ("427 199", "4-2-7-1-9-9").
_DIGIT_RUN_RE = re.compile(r"\d(?:[\s.,\-–]*\d)*")


def spoken_to_digits(text: str) -> str:
    """'four two seven, double one' → '4 2 7, 1 1'. Only used where a code/number is expected."""
    out: list[str] = []
    tokens = re.findall(r"[a-zA-Z]+|\d|[^\sa-zA-Z\d]", text)
    repeat = 1
    for tok in tokens:
        low = tok.lower()
        if low in ("double", "triple"):
            repeat = 2 if low == "double" else 3
            continue
        digit = _DIGIT_WORDS.get(low)
        if digit is not None:
            out.extend([digit] * repeat)
        else:
            out.append(tok)
        repeat = 1
    return " ".join(out)


def extract_code(text: str) -> str | None:
    """The first run of exactly 6 digits; longer runs (phone numbers, 7-digit typos) never count."""
    for candidate in (text, spoken_to_digits(text)):
        for run in _DIGIT_RUN_RE.findall(candidate):
            digits = re.sub(r"\D", "", run)
            if len(digits) == 6:
                return digits
    return None


def _spoken_email(text: str) -> str:
    return re.sub(r"\s+dot\s+", ".", re.sub(r"\s+at\s+", "@", text.strip(), flags=re.I), flags=re.I)


def extract_identifier(text: str) -> str | None:
    """An email or an account number like 'AC-1042' (also 'a c one zero four two')."""
    for candidate in (text, _spoken_email(text)):
        if match := _EMAIL_RE.search(candidate):
            return match.group(0).lower().rstrip(".")
    if match := _ACCOUNT_RE.search(spoken_to_digits(text)):
        return "AC-" + re.sub(r"\D", "", match.group(1))
    return None


_RAW_ACCOUNT_RE = re.compile(r"\bac\s*[-–#:]?\s*\d{4}\b", re.I)


def strip_identifiers(text: str) -> str:
    """Remove emails and account numbers so their digits can't merge into a code ("AC-5390 771405")."""
    return _RAW_ACCOUNT_RE.sub(" ", _EMAIL_RE.sub(" ", text))


def digits_in(text: str) -> str:
    """Every digit the caller said or typed, in order, ignoring emails and account numbers."""
    return re.sub(r"\D", "", spoken_to_digits(strip_identifiers(text)))


def strip_credentials(text: str) -> str:
    """The question without emails, account numbers or codes (for search queries and summaries)."""
    cleaned = _DIGIT_RUN_RE.sub(" ", strip_identifiers(text))
    label = r"\b(my )?(account( number)?|e-?mail|code|verification code)( is)?\b[:,]?"
    cleaned = re.sub(label, " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+([,.?!])", r"\1", re.sub(r"\s{2,}", " ", cleaned))
    cleaned = re.sub(r"(\s+(and|&))+\s*$", "", cleaned.strip(" ,.-"), flags=re.I)
    return cleaned.strip(" ,.-") or text


def extract_code_after_identifiers(text: str) -> str | None:
    return extract_code(strip_identifiers(text))


def normalize_identifier(identifier: str) -> str:
    identifier = identifier.strip()
    if "@" in identifier:
        return identifier.lower()
    digits = re.sub(r"\D", "", identifier)
    return f"AC-{digits}" if digits else identifier.upper()


def codes_match(expected: str, provided: str) -> bool:
    return hmac.compare_digest(expected.encode(), provided.encode())
