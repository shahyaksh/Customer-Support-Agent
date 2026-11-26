"""Spoken numbers → numerals, for retrieval readings of voice transcripts.

Speech-to-text often spells numbers out ("the forty nine dollar one", "ninety nine point nine percent"), and the
MiniLM cross-encoder can't match those to "$49" or "99.9%" in the policies: "Tell me more about the forty nine
dollar plan" scores 0.00 against *Plans at a glance*, "…the $49 plan" scores 0.85. ``numerals`` rewrites cardinal
numbers, money and percentages. It leaves alone:

* digit strings read one digit at a time ("four two seven one nine nine" is a code, not 32);
* a lone "one", which is usually a pronoun ("the forty nine dollar one").

It only ever adds a reading; the caller's words are always kept as said.
"""

from __future__ import annotations

import re

UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9}
TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
SCALES = {"hundred": 100, "thousand": 1000}
NUMBER_WORDS = {**UNITS, **TEENS, **TENS, **SCALES}
_TOKEN_RE = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*|\S")


def _value(words: list[str]) -> float | None:
    """Value of a run of number words, or None when it reads as separate digits ("four two seven")."""
    whole, decimals = (words[: words.index("point")], words[words.index("point") + 1:]) if "point" in words \
        else (words, [])
    total, current, last = 0, 0, ""
    for w in whole:
        if w == "and":
            continue
        if w in UNITS or w in TEENS:
            if last in UNITS or last in TEENS:
                return None  # two plain numbers in a row: digits read out, not one number
            current += NUMBER_WORDS[w]
        elif w in TENS:
            if last in UNITS or last in TEENS or last in TENS:
                return None
            current += TENS[w]
        elif w == "hundred":
            current = (current or 1) * 100
        elif w == "thousand":
            total, current = total + (current or 1) * 1000, 0
        last = w
    number = total + current
    if decimals:
        if not all(d in UNITS for d in decimals):
            return None
        return float(f"{number}." + "".join(str(UNITS[d]) for d in decimals))
    return number


def numerals(text: str) -> str:
    """Rewrite spelled-out numbers ("forty nine dollars" → "$49", "ninety nine point nine percent" → "99.9%")."""
    tokens = _TOKEN_RE.findall(text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        lower = tokens[i].lower()
        parts = lower.split("-")
        if not all(p in NUMBER_WORDS for p in parts):
            out.append(tokens[i])
            i += 1
            continue
        run: list[str] = []
        j = i
        while j < len(tokens):
            pieces = tokens[j].lower().split("-")
            if all(p in NUMBER_WORDS for p in pieces):
                run += pieces
            elif (tokens[j].lower() in ("and", "point") and j + 1 < len(tokens)
                  and tokens[j + 1].lower() in NUMBER_WORDS):
                run.append(tokens[j].lower())
            else:
                break
            j += 1
        value = _value(run)
        if value is None or run == ["one"]:  # digit strings and the pronoun "one" stay as words
            out.extend(tokens[i:j])
            i = j
            continue
        number = f"{value:g}" if isinstance(value, float) else str(value)
        unit = tokens[j].lower() if j < len(tokens) else ""
        if unit in ("dollar", "dollars", "bucks"):
            out.append(f"${number}")
            j += 1
        elif unit == "percent":
            out.append(f"{number}%")
            j += 1
        else:
            out.append(number)
        i = j
    return re.sub(r"\s+([?.!,%])", r"\1", " ".join(out)).replace("$ ", "$")
