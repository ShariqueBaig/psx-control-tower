"""KYC field extraction.

The deterministic baseline is a regex parser of the labelled lines every KYC document carries
(`Full Name: ...`, `CNIC: ...`). It runs locally (NCCPL side) on the raw visible text and its
values are the ones used for scoring.

The LLM extraction goes through the model gateway with the documents as `untrusted=` data.
The mock answer is the same parser applied to the *redacted* text (what the model actually
sees), so the llm_calls log never holds raw CNIC / phone / e-mail values. When a live model
disagrees with the regex baseline, the regex value is kept and the disagreement is recorded.
Redaction placeholders ([CNIC_1], ...) returned by the model are not disagreements.
"""
from __future__ import annotations

import re
from typing import Any

from ctower.core import llm_gateway, redaction

MODULE = "kyc"
ACTOR = "agent:kyc"

FIELDS = ["full_name", "cnic", "dob", "address", "phone", "email", "occupation",
          "monthly_income_pkr", "source_of_funds"]
LABELS = {
    "full_name": "Full Name",
    "cnic": "CNIC",
    "dob": "Date of Birth",
    "address": "Address",
    "phone": "Phone",
    "email": "Email",
    "occupation": "Occupation",
    "monthly_income_pkr": "Monthly Income (PKR)",
    "source_of_funds": "Source of Funds",
}
_LINE_RE = {f: re.compile(r"^[ \t]*" + re.escape(lbl) + r"[ \t]*:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
            for f, lbl in LABELS.items()}
_PLACEHOLDER = re.compile(r"^\[(?:CNIC|PHONE|EMAIL|IBAN)_\d+\]$")

SYSTEM_PROMPT = (
    "You are a KYC document extraction assistant at a clearing company. You only read documents "
    "and return the requested fields; you never make or change decisions."
)


def _to_int(v: str | None) -> int | None:
    if v is None:
        return None
    digits = re.sub(r"[^\d]", "", v)
    return int(digits) if digits else None


def parse_labelled(text: str) -> dict:
    """Deterministic parser: first occurrence of each labelled line; None if absent."""
    out: dict[str, Any] = {}
    for f, rx in _LINE_RE.items():
        m = rx.search(text or "")
        val = m.group(1).strip() if m else None
        out[f] = _to_int(val) if f == "monthly_income_pkr" else val
    return out


def normalise(field: str, value: Any) -> str | None:
    """Comparison form of a field value (used for consistency checks and LLM disagreement)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    s = str(value).strip()
    if field in ("cnic", "phone", "monthly_income_pkr"):
        d = re.sub(r"\D", "", s)
        if field == "phone" and d.startswith("92"):
            d = "0" + d[2:]
        return d or None
    if field == "email":
        return s.lower()
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return " ".join(s.split()) or None


def _user_prompt(doc_ids: list[str]) -> str:
    fields = ", ".join(FIELDS)
    return (
        "Extract these fields from each KYC document supplied below as untrusted data: "
        f"{fields}. Use null when a field is not present. monthly_income_pkr is an integer. "
        "Keep redaction placeholders such as [CNIC_1] exactly as they appear.\n"
        'Return JSON: {"documents": {"<doc label>": {"full_name": ..., ...}}} with one entry per '
        f"document label: {', '.join(doc_ids)}."
    )


def _mock(llm_texts: dict[str, str]):
    def run() -> dict:
        return {"documents": {doc_id: parse_labelled(redaction.redact(text)[0])
                              for doc_id, text in llm_texts.items()}}
    return run


def _disagreements(baseline: dict[str, dict], llm_docs: Any) -> list[dict]:
    out: list[dict] = []
    if not isinstance(llm_docs, dict):
        return [{"doc_id": None, "field": None, "note": "LLM output malformed; regex baseline used"}]
    for doc_id, base in baseline.items():
        got = llm_docs.get(doc_id)
        if not isinstance(got, dict):
            out.append({"doc_id": doc_id, "field": None, "note": "document missing from LLM output"})
            continue
        for f in FIELDS:
            lv = got.get(f)
            if lv is None or (isinstance(lv, str) and _PLACEHOLDER.match(lv.strip())):
                continue
            if normalise(f, lv) != normalise(f, base.get(f)):
                masked = f in ("cnic", "phone", "email")
                out.append({"doc_id": doc_id, "field": f,
                            "regex_value": "[redacted]" if masked else base.get(f),
                            "llm_value": "[redacted]" if masked else lv,
                            "kept": "regex"})
    return out


def extract_documents(llm_texts: dict[str, str], *, actor: str = ACTOR) -> dict:
    """Extract fields from clean/released documents.

    Returns {mode, call_id, model, per_doc: {doc_id: fields (regex baseline, raw)},
             disagreements: [...], warnings: [...], ai_disabled: bool}
    mode: "mock" | "live" | "fallback_mock" | "rules_only" (kill switch on) | "none" (no docs)
    """
    baseline = {doc_id: parse_labelled(text) for doc_id, text in llm_texts.items()}
    result = {"mode": "none", "call_id": None, "model": None, "per_doc": baseline,
              "disagreements": [], "warnings": [], "ai_disabled": False}
    if not llm_texts:
        return result
    try:
        res = llm_gateway.complete(module=MODULE, purpose="extract_fields", actor=actor,
                                   system=SYSTEM_PROMPT, user=_user_prompt(list(llm_texts)),
                                   untrusted=dict(llm_texts), mock=_mock(llm_texts))
    except llm_gateway.AIDisabledError:
        result.update(mode="rules_only", ai_disabled=True,
                      warnings=["AI disabled by kill switch: deterministic regex extraction only."])
        return result
    llm_docs = res.data.get("documents") if isinstance(res.data, dict) else None
    result.update(mode=res.mode, call_id=res.call_id, model=res.model,
                  warnings=list(res.warnings), disagreements=_disagreements(baseline, llm_docs))
    return result
