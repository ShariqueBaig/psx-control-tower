"""PII redaction applied to every outgoing LLM payload.

Replaces Pakistani identifiers with stable placeholder tokens so the model can still reason
about "the same person / the same phone" without seeing the value:

    CNIC   12345-1234567-1  or a standalone 13-digit run   -> [CNIC_1]
    PHONE  +92 300 1234567, 0092-300-1234567, 0300-1234567 -> [PHONE_1]
    EMAIL  someone@example.com                             -> [EMAIL_1]
    IBAN   PK36SCBL0000001123456702 (spaces allowed)       -> [IBAN_1]

The same value gets the same token within one call. Dates, prices, quantities and other
numbers are left alone (patterns are anchored so they never match inside longer numbers).
"""
from __future__ import annotations

import re

# Order matters: IBAN and email first (they contain digit runs), then CNIC, then phone.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("IBAN", re.compile(r"(?<![A-Za-z0-9])PK\d{2}[ ]?[A-Z]{4}(?:[ ]?\d{4}){4}(?![A-Za-z0-9])",
                        re.IGNORECASE)),
    ("EMAIL", re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")),
    ("CNIC", re.compile(r"(?<![\w-])\d{5}-\d{7}-\d(?![\w-])")),
    # Unhyphenated CNIC: exactly 13 digits, not part of a longer number / decimal / identifier.
    ("CNIC", re.compile(r"(?<![\w.,-])\d{13}(?![\w-]|[.,]\d)")),
    # International form: +92 / 0092 / 92 then 3xx and 7 digits, optional space/dash separators.
    ("PHONE", re.compile(r"(?<![\w+])(?:\+|00)?92[ -]?3\d{2}[ -]?\d{3}[ -]?\d{4}(?![\w-]|[.,]\d)")),
    # Local form: 03xx-xxxxxxx, 03xx xxx xxxx, 03xxxxxxxxx.
    ("PHONE", re.compile(r"(?<![\w.,+-])03\d{2}[ -]?\d{3}[ -]?\d{4}(?![\w-]|[.,]\d)")),
]


def _normalise(kind: str, value: str) -> str:
    """Canonical form so '0300-1234567' and '03001234567' share a token."""
    if kind == "EMAIL":
        return value.lower()
    v = re.sub(r"[\s-]", "", value).upper()
    if kind == "PHONE":
        if v.startswith("+"):
            v = v[1:]
        if v.startswith("0092"):
            v = v[2:]
        if v.startswith("03"):
            v = "92" + v[1:]
    return v


def redact(text: str) -> tuple[str, int]:
    """Return (redacted_text, number_of_replacements)."""
    if not text:
        return text or "", 0
    tokens: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}
    count = 0

    def make_repl(kind: str):
        def repl(m: re.Match[str]) -> str:
            nonlocal count
            key = (kind, _normalise(kind, m.group(0)))
            tok = tokens.get(key)
            if tok is None:
                counters[kind] = counters.get(kind, 0) + 1
                tok = f"[{kind}_{counters[kind]}]"
                tokens[key] = tok
            count += 1
            return tok
        return repl

    out = text
    for kind, pat in _PATTERNS:
        out = pat.sub(make_repl(kind), out)
    return out, count
