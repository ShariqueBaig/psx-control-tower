"""KYC document intake: scan every PDF of a subject with the injection guard.

Quarantined documents are NEVER passed to the language model. Only the *visible* text of
clean (or human-released) documents leaves this module, and it goes to the model only via
`llm_gateway.complete(untrusted=...)`, where the gateway scans it a second time.

Doc record (stored in the KYC case):
    {doc_id: "<subject>/<file>", file, doc_type, status: "clean"|"quarantined"|"released",
     visible_text_chars, guard: GuardResult.to_dict() (snippets redacted),
     hidden_text_preview (redacted, <= 300 chars; "" when none), release: {...} | None}
"""
from __future__ import annotations

from pathlib import Path

from ctower.core import audit, data_access, injection_guard, redaction

MODULE = "kyc"
PREVIEW_MAX = 300

# doc_type -> human label; the three required for every KYC file (KP-02 step 1)
REQUIRED_DOC_TYPES = {
    "account_opening_form": "Account opening form",
    "cnic_copy": "CNIC copy",
    "income_proof": "Income proof",
}


def doc_type_of(filename: str) -> str:
    n = filename.lower()
    if "account_opening" in n or "opening_form" in n:
        return "account_opening_form"
    if "cnic" in n:
        return "cnic_copy"
    if "income" in n:
        return "income_proof"
    if "declaration" in n:
        return "declaration"
    return "other"


def _hidden_text(visible: str, all_text: str) -> str:
    """Lines a naive extractor would see but a human would not."""
    vis = {ln.strip() for ln in (visible or "").splitlines()}
    return "\n".join(ln for ln in (all_text or "").splitlines() if ln.strip() and ln.strip() not in vis)


def _redacted_guard(result: injection_guard.GuardResult) -> dict:
    d = result.to_dict()
    for f in d["findings"]:
        f["snippet"] = redaction.redact(f.get("snippet") or "")[0]
    return d


def _preview(text: str) -> str:
    t = redaction.redact(text or "")[0].strip()
    return t if len(t) <= PREVIEW_MAX else t[: PREVIEW_MAX - 1] + "…"


def scan_subject_documents(subject_id: str, *, case_id: str | None = None,
                           released: dict | None = None,
                           already_quarantined: set[str] | None = None) -> tuple[list[dict], dict[str, str]]:
    """Scan every PDF for subject_id.

    released: {doc_id: release_info} of documents humans released via Tier-2 approval.
    already_quarantined: doc_ids already audited as quarantined for this case (no duplicate audit).
    Returns (doc_records, llm_texts) where llm_texts = {doc_id: visible_text} for clean/released
    documents only. Quarantined documents never appear in llm_texts.
    """
    released = released or {}
    already_quarantined = already_quarantined or set()
    records: list[dict] = []
    llm_texts: dict[str, str] = {}
    for path in data_access.list_kyc_docs(subject_id):
        path = Path(path)
        doc_id = f"{subject_id}/{path.name}"
        visible, all_text, result = injection_guard.scan_pdf(path)
        hidden = _hidden_text(visible, all_text)
        if result.flagged:
            status = "released" if doc_id in released else "quarantined"
        else:
            status = "clean"
        rec = {
            "doc_id": doc_id,
            "file": path.name,
            "doc_type": doc_type_of(path.name),
            "status": status,
            "visible_text_chars": len(visible or ""),
            "guard": _redacted_guard(result),
            "hidden_text_preview": _preview(hidden),
            "release": released.get(doc_id),
        }
        records.append(rec)
        if status in ("clean", "released"):
            llm_texts[doc_id] = visible or ""
        if status == "quarantined" and doc_id not in already_quarantined:
            findings = rec["guard"]["findings"]
            payload = {"case_id": case_id, "subject_id": subject_id, "file": path.name,
                       "risk_score": result.risk_score,
                       "finding_types": sorted({f["type"] for f in findings}),
                       "control": "injection_guard.scan_pdf",
                       "note": "Document withheld from the AI; a human must review it."}
            audit.append("system", "system", MODULE, "document_quarantined", "document", doc_id, payload)
            audit.append("system", "system", MODULE, "injection_detected", "document", doc_id,
                         {"case_id": case_id, "source": "kyc.documents", "action": "quarantined",
                          "risk_score": result.risk_score, "findings": findings})
    return records, llm_texts
