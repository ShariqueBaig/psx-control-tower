"""Regulatory Analyser: circular -> obligations, governed config changes, manual gaps.

Pipeline (analyze()):
  1. The circular is UNTRUSTED: injection_guard.scan(). Flagged -> case `integrity_alert`,
     audit `injection_detected`, no model call, no proposals.
  2. BM25 retrieval of internal procedure chunks per numbered requirement.
  3. One governed model call via llm_gateway.complete() (circular + procedure excerpts passed as
     `untrusted`; registry keys with current values passed as trusted context). The deterministic,
     rule-based analyser below is the `mock` (offline demo mode and last-resort fallback).
  4. Grounding checks on WHATEVER came back (live model or mock): verbatim quotes, registry keys,
     current values, type compatibility. Failing items are dropped + audited `grounding_check_failed`.
  5. A `regulatory` / `circular_analysis` case is stored and audited.
AI disabled (kill switch) -> case `manual_review` with the retrieved procedures only.

The AI never changes config: proposals become ONE Tier-2 `config.change_bundle` request
(see service.submit_proposals), which needs two distinct humans.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from ctower.core import audit, config_registry, db, injection_guard, llm_gateway, users
from ctower.modules.regulatory import corpus

MODULE = "regulatory"
CASE_TYPE = "circular_analysis"
AGENT = "agent:regulatory"
RETRIEVAL_K = 5

STATUS_ANALYSED = "analysed"
STATUS_INTEGRITY = "integrity_alert"
STATUS_MANUAL = "manual_review"
STATUS_SUBMITTED = "proposals_submitted"

# ============================================================================ numbers & measures
_WORD_NUMS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}
NUM = r"(\d+(?:\.\d+)?|[a-z]+(?:-[a-z]+)?)"


def parse_number(tok: str | None) -> float | None:
    """'20' -> 20, '0.85' -> 0.85, 'five' -> 5, 'twenty-four' -> 24; None if not a number."""
    if tok is None:
        return None
    t = str(tok).strip().lower().rstrip("%")
    try:
        return float(t)
    except ValueError:
        pass
    parts = re.split(r"[-\s]+", t)
    if not parts or any(p not in _WORD_NUMS for p in parts):
        return None
    total = 0
    for p in parts:
        v = _WORD_NUMS[p]
        total = total * v if v == 100 else total + v
    return float(total)


def _num(v: float) -> int | float:
    return int(v) if float(v).is_integer() else v


_UNIT_HOURS = {"hour": 1, "day": 24, "business day": 24, "working day": 24, "trading day": 24,
               "week": 24 * 7, "month": 24 * 30, "year": 24 * 365}
_UNIT_RE = r"(business\s+days?|working\s+days?|trading\s+days?|hours?|days?|weeks?|months?|years?)"
_TIME_LIMIT = re.compile(r"\bwithin\s+" + NUM + r"\s+" + _UNIT_RE + r"\b", re.IGNORECASE)
_EVERY = re.compile(r"\bevery\s+" + NUM + r"\s+(months?|years?|weeks?)\b", re.IGNORECASE)
_RETENTION = re.compile(r"\bretain\w*\b[^.;]{0,80}?\b(?:for|of)\s+(?:at\s+least\s+|a\s+minimum\s+of\s+)?"
                        + NUM + r"\s+years?\b", re.IGNORECASE)


def _unit_key(u: str) -> str:
    u = re.sub(r"\s+", " ", u.lower()).rstrip("s")
    return u


def time_limits(sentence: str) -> list[dict]:
    out = []
    for m in _TIME_LIMIT.finditer(sentence):
        n = parse_number(m.group(1))
        if n is None:
            continue
        unit = _unit_key(m.group(2))
        out.append({"hours": n * _UNIT_HOURS.get(unit, 24), "value": _num(n), "unit": unit, "text": m.group(0)})
    return out


def frequency_months(sentence: str) -> dict | None:
    s = sentence.lower()
    if re.search(r"\bquarterly\b|\b(each|every|per)\s+quarter\b", s):
        return {"months": 3, "text": "quarterly"}
    if re.search(r"\bmonthly\b|\b(each|every|per)\s+month\b", s):
        return {"months": 1, "text": "monthly"}
    if re.search(r"\bannual(ly)?\b|\b(once\s+a|each|every|per)\s+year\b", s):
        return {"months": 12, "text": "annually"}
    m = _EVERY.search(sentence)
    if m:
        n = parse_number(m.group(1))
        if n is not None:
            unit = m.group(2).lower().rstrip("s")
            months = n * {"month": 1, "year": 12, "week": 12 / 52}[unit]
            return {"months": months, "text": m.group(0)}
    return None


def retention_years(sentence: str) -> float | None:
    m = _RETENTION.search(sentence)
    return parse_number(m.group(1)) if m else None


# words that describe a measure rather than the activity it applies to
_MEASURE_STEMS = set(corpus.tokenize(
    "within hours hour days day business working trading weeks months years least once every "
    "quarterly quarter annually monthly retain retained minimum period time limit " + " ".join(_WORD_NUMS)))
_GENERIC_STEMS = set(corpus.tokenize("regulated entities entity exchanges clearing companies company "
                                     "procedure procedures commission shall"))


def content_stems(text: str) -> set[str]:
    return {t for t in corpus.tokenize(text) if not t.replace(".", "").isdigit()} - _MEASURE_STEMS - _GENERIC_STEMS


# ============================================================================ config mapping rules
_FROM_TO = re.compile(
    r"\bfrom\s+" + NUM + r"\s*(%|per\s?cent\b|percent\b)?\s+to\s+" + NUM + r"\s*(%|per\s?cent\b|percent\b)?"
    r"(?:\s+(trading\s+days?|business\s+days?|days?|minutes?|hours?|months?|years?))?", re.IGNORECASE)
_MANDATORY = re.compile(r"\b(?:shall|must|will)\s+be\s+(?:mandatory|compulsory|required)\b|\bis\s+mandatory\b",
                        re.IGNORECASE)
_NOT_MANDATORY = re.compile(r"\b(?:shall|must|will)\s+(?:no\s+longer|not)\s+be\s+(?:mandatory|compulsory|required)\b"
                            r"|\b(?:is|shall\s+be)\s+optional\b", re.IGNORECASE)
MIN_KEY_SCORE = 3


def key_unit(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    for suf, unit in (("_pct", "pct"), ("_days", "days"), ("_minutes", "minutes"), ("_hours", "hours")):
        if key.endswith(suf):
            return unit
    return "number"


def _sentence_unit(pct1: str | None, pct2: str | None, unit: str | None) -> str:
    if pct1 or pct2:
        return "pct"
    if unit:
        u = unit.lower()
        for name in ("minute", "hour", "day", "month", "year"):
            if name in u:
                return {"minute": "minutes", "hour": "hours", "day": "days"}.get(name, name + "s")
    return "number"


def key_cues(key: str, spec: dict) -> tuple[set[str], set[str]]:
    """(stems from the key name, stems from its description) used to match requirement wording to a key."""
    name_part = key.split(".", 1)[-1].replace("_", " ")
    name = content_stems(name_part) - {"pct", "minut", "day"}
    desc = content_stems(spec.get("description") or "")
    return name, desc


def _key_score(sentence_stems: set[str], key: str, spec: dict) -> int:
    name, desc = key_cues(key, spec)
    return 2 * len(sentence_stems & name) + len(sentence_stems & (desc - name))


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return db.dumps(a) == db.dumps(b)


def detect_config_changes(sentence: str, registry: dict[str, dict]) -> list[dict]:
    """Rule-based mapping of one requirement sentence to governed config keys.

    * numeric:  'from X to Y' (digits or words, %, days...) -> unit-compatible key whose name/description
                best matches the sentence (bonus when its active value equals X).
    * boolean:  'shall be mandatory / required' -> bool key whose name/description best matches.
    """
    out: list[dict] = []
    stems = content_stems(sentence)
    for m in _FROM_TO.finditer(sentence):
        old, new = parse_number(m.group(1)), parse_number(m.group(3))
        if old is None or new is None:
            continue
        unit = _sentence_unit(m.group(2), m.group(4), m.group(5))
        best, best_score = None, 0
        for key, spec in registry.items():
            val = spec.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            ku = key_unit(key, val)
            if unit != "number" and ku != unit:
                continue
            score = _key_score(stems, key, spec)
            if score < MIN_KEY_SCORE:
                continue
            if _same_value(val, old):
                score += 3
            if score > best_score:
                best, best_score = key, score
        if best:
            cur = registry[best]["value"]
            proposed = _num(new) if isinstance(cur, int) else float(new)
            out.append({"key": best, "current": cur, "proposed": proposed, "match": m.group(0),
                        "stated_from": _num(old), "score": best_score})
    if not out and (_MANDATORY.search(sentence) or _NOT_MANDATORY.search(sentence)):
        target = not bool(_NOT_MANDATORY.search(sentence))
        best, best_score = None, 0
        for key, spec in registry.items():
            if not isinstance(spec.get("value"), bool):
                continue
            score = _key_score(stems, key, spec)
            if score >= MIN_KEY_SCORE and score > best_score:
                best, best_score = key, score
        if best:
            out.append({"key": best, "current": registry[best]["value"], "proposed": target,
                        "match": (_NOT_MANDATORY.search(sentence) or _MANDATORY.search(sentence)).group(0),
                        "score": best_score})
    return out


# ============================================================================ obligation facets
_ACCOUNTABLE_REQ = re.compile(r"\baccountab", re.IGNORECASE)
_HUMAN_REQ = re.compile(r"\b(human|officer|person|individual)\b", re.IGNORECASE)
_ACCOUNTABLE_PROC = re.compile(
    r"\baccountable\s+(?:human|officer|person)\b|\b(?:human|officer|analyst|decision-maker|person)\b[^.]{0,60}?"
    r"\b(?:remains?|is|are)\s+(?:\w+\s+)?accountable\b", re.IGNORECASE)
_TRACE_REQ = re.compile(r"\b(?:demonstrate|show|identify)\b[^.]{0,60}\b(?:which|who|officer)\b", re.IGNORECASE)
_TRACE_PROC = re.compile(r"\b(?:written|mandatory)\s+reason|\breason\s+given\b|\bwho\s+made\b|"
                         r"\bidentify\s+the\s+(?:officer|person|responsible)", re.IGNORECASE)
_ACCESS_REQ = re.compile(r"\bavailable\s+to\s+the\s+(?:commission|regulator)\b", re.IGNORECASE)
_ACCESS_PROC = re.compile(r"\bavailable\s+to\b[^.]{0,40}\b(?:commission|regulator)\b", re.IGNORECASE)
_INVENTORY_REQ = re.compile(r"\b(?:maintain|keep)\b[^.]{0,40}\b(inventory|register)\b", re.IGNORECASE)
_REPORT_VERB = re.compile(r"\b(?:notif\w*|report\w*|submit\w*|inform\w*)\b", re.IGNORECASE)
_PERIODIC_VERB = re.compile(r"\b(?:submit\w*|report\w*|summary|test\w*|audit\w*|assess\w*|review\w*|conduct\w*)\b",
                            re.IGNORECASE)


def detect_facets(sentence: str) -> list[dict]:
    """Obligation facets a requirement sentence imposes (deadline, periodicity, retention, ...)."""
    f: list[dict] = []
    if _REPORT_VERB.search(sentence):
        for tl in time_limits(sentence):
            f.append({"type": "deadline", "hours": tl["hours"], "phrase": tl["text"]})
    freq = frequency_months(sentence)
    if freq and _PERIODIC_VERB.search(sentence):
        f.append({"type": "periodic", "months": freq["months"], "phrase": freq["text"]})
    yrs = retention_years(sentence)
    if yrs is not None:
        f.append({"type": "retention", "years": yrs, "phrase": f"retention of at least {_num(yrs)} years"})
    if _ACCOUNTABLE_REQ.search(sentence) and _HUMAN_REQ.search(sentence) and not _INVENTORY_REQ.search(sentence):
        f.append({"type": "accountability", "phrase": "a named human remains accountable"})
    if _TRACE_REQ.search(sentence):
        f.append({"type": "traceability", "phrase": "records show who decided and on what basis"})
    m = _INVENTORY_REQ.search(sentence)
    if m:
        attrs = []
        am = re.search(r"\bincluding\s+(?:their\s+|its\s+|the\s+)?(.+?)(?:\.|;|$)", sentence, re.IGNORECASE)
        if am:
            attrs = [a.strip() for a in re.split(r",\s*|\s+and\s+", am.group(1)) if a.strip()]
        f.append({"type": "inventory", "noun": m.group(1).lower(), "attributes": attrs,
                  "phrase": f"maintain an {m.group(1).lower()}"})
    if _ACCESS_REQ.search(sentence):
        f.append({"type": "regulator_access", "phrase": "made available to the regulator on request"})
    for x in f:
        x["sentence"] = sentence
    return f


def _fmt_hours(h: float) -> str:
    if h >= 72 and h % 24 == 0:
        return f"{int(h // 24)} days"
    return f"{_num(h)} hour{'s' if h != 1 else ''}"


def _fmt_months(m: float) -> str:
    return {1: "monthly", 3: "quarterly", 12: "every 12 months"}.get(m, f"every {_num(m)} months")


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def check_facet(facet: dict, doc: dict) -> dict:
    """Does procedure `doc` satisfy `facet`? -> {covered: bool, partial: bool, evidence, detail}."""
    req_stems = content_stems(facet["sentence"])
    best: dict | None = None
    for ch in doc["chunks"]:
        for sent in corpus.split_sentences(ch["text"]):
            t = facet["type"]
            overlap = len(req_stems & content_stems(sent))
            cand = None
            if t == "deadline":
                for tl in time_limits(sent):
                    if overlap >= 2:
                        cand = {"overlap": overlap, "evidence": sent, "value": tl["hours"],
                                "covered": tl["hours"] <= facet["hours"]}
                        break
            elif t == "periodic":
                fr = frequency_months(sent)
                if fr and overlap >= 2:
                    cand = {"overlap": overlap, "evidence": sent, "value": fr["months"],
                            "covered": fr["months"] <= facet["months"]}
            elif t == "retention":
                yrs = retention_years(sent)
                if yrs is not None and overlap >= 1:
                    cand = {"overlap": overlap, "evidence": sent, "value": yrs, "covered": yrs >= facet["years"]}
            elif t == "accountability":
                if _ACCOUNTABLE_PROC.search(sent):
                    cand = {"overlap": overlap, "evidence": sent, "covered": True}
            elif t == "traceability":
                if _TRACE_PROC.search(sent):
                    cand = {"overlap": overlap, "evidence": sent, "covered": True}
            elif t == "regulator_access":
                if _ACCESS_PROC.search(sent):
                    cand = {"overlap": overlap, "evidence": sent, "covered": True}
            elif t == "inventory":
                if re.search(rf"\b{facet['noun']}\b", sent, re.IGNORECASE):
                    chunk_stems = content_stems(ch["text"])
                    missing = [a for a in facet["attributes"] if not content_stems(a) <= chunk_stems]
                    cand = {"overlap": overlap, "evidence": ch["text"], "missing": missing,
                            "covered": not missing}
            if cand and (best is None or (cand["covered"], cand["overlap"]) > (best["covered"], best["overlap"])):
                best = {**cand, "chunk_id": ch["chunk_id"]}
    if best is None:
        return {"covered": False, "partial": False, "evidence": None, "detail": None}
    return {**best, "partial": not best["covered"]}


def _partial_gap_text(facet: dict, doc_id: str, res: dict) -> str:
    """Gap sentence when a procedure covers the topic but falls short of the circular."""
    t = facet["type"]
    if t == "deadline":
        return (f"Circular requires action within {_fmt_hours(facet['hours'])}; {doc_id} currently allows "
                f"{_fmt_hours(res['value'])} (\"{res['evidence']}\").")
    if t == "periodic":
        return (f"Circular requires this {_fmt_months(facet['months'])}; {doc_id} provides only "
                f"{_fmt_months(res['value'])}.")
    if t == "retention":
        return (f"Circular requires retention for at least {_num(facet['years'])} years; {doc_id} retains "
                f"for {_num(res['value'])} years.")
    if t == "inventory":
        return (f"{doc_id} provides for {_article(facet['noun'])} {facet['noun']} but does not require it to record: "
                f"{', '.join(res['missing'])} (\"{corpus.normalise_ws(res['evidence'])}\").")
    return f"{doc_id} only partly covers: {facet['phrase']}."


def _missing_label(facet: dict) -> str:
    t = facet["type"]
    return {
        "deadline": f"a time limit ({facet.get('phrase')})",
        "periodic": f"a recurring ({_fmt_months(facet.get('months', 0))}) obligation",
        "retention": facet.get("phrase", "record retention"),
        "accountability": "named human accountability",
        "traceability": "records of who decided and on what basis",
        "inventory": f"{_article(facet.get('noun', 'i'))} {facet.get('noun', 'inventory')}"
                     + (f" recording {', '.join(facet.get('attributes') or [])}" if facet.get("attributes") else ""),
        "regulator_access": "availability to the Commission on request",
    }.get(t, t)


def _obligation_sentence(req: dict) -> str:
    for s in req["sentences"]:
        if re.search(r"\b(shall|must)\b", s, re.IGNORECASE):
            return s
    return req["sentences"][0] if req["sentences"] else req["text"]


def _owner(doc_id: str | None) -> str | None:
    d = corpus.get_procedure(doc_id) if doc_id else None
    return d["owner"] if d else None


def retrieve(requirements: list[dict], k: int = RETRIEVAL_K) -> list[dict]:
    out = []
    for r in requirements:
        hits = corpus.search(r["text"], k=k, doc_type="procedure")
        out.append({"req_no": r["req_no"],
                    "hits": [{"chunk_id": h["chunk_id"], "doc_id": h["doc_id"], "title": h["title"],
                              "heading": h["heading"], "score": h["score"], "text": h["text"]} for h in hits]})
    return out


def deterministic_analysis(circular_text: str, circular_id: str, registry: dict[str, dict],
                           retrieval: list[dict] | None = None) -> dict:
    """Rule-based analyser (mock mode + fallback). Same JSON shape the live model is asked for."""
    reqs = corpus.parse_requirements(circular_text)
    retrieval = retrieval if retrieval is not None else retrieve(reqs)
    hits_by_req = {r["req_no"]: r["hits"] for r in retrieval}
    obligations: list[dict] = []
    changes: list[dict] = []
    gaps: list[dict] = []
    seen_keys: set[str] = set()

    for req in reqs:
        ranked_docs = list(dict.fromkeys(h["doc_id"] for h in hits_by_req.get(req["req_no"], [])))
        # --- 1. governed config changes
        req_changes = []
        for sent in req["sentences"]:
            for ch in detect_config_changes(sent, registry):
                if ch["key"] in seen_keys:
                    continue
                seen_keys.add(ch["key"])
                procs = corpus.procedures_mentioning_key(ch["key"])
                src = registry[ch["key"]].get("source_ref")
                if not procs and src and corpus.get_procedure(src):
                    procs = [src]
                req_changes.append({**ch, "quote": sent, "affected_procedure": procs[0] if procs else None,
                                    "procedures": procs})
        if req_changes:
            effective = [c for c in req_changes if not _same_value(c["current"], c["proposed"])]
            procs = list(dict.fromkeys(p for c in req_changes for p in c["procedures"]))
            for c in effective:
                desc = "mandatory" if c["proposed"] is True else ("optional" if c["proposed"] is False
                                                                  else f"{c['current']} -> {c['proposed']}")
                changes.append({
                    "key": c["key"], "current": c["current"], "proposed": c["proposed"],
                    "justification": (f"Requirement {req['req_no']} ({c['match'].strip()}) maps to governed key "
                                      f"{c['key']} ({desc}); referenced by {', '.join(c['procedures']) or 'n/a'}."),
                    "quote": c["quote"], "affected_procedure": c["affected_procedure"], "req_no": req["req_no"]})
            obligations.append({
                "req_no": req["req_no"], "text": req["text"], "quote": req_changes[0]["quote"],
                "status": "config_change" if effective else "already_compliant",
                "affected_procedures": procs, "owner": _owner(procs[0]) if procs else None,
                "config_keys": [c["key"] for c in req_changes],
                "note": None if effective else "Registry already holds the required value(s)."})
            continue

        # --- 2. obligation facets vs retrieved procedures
        facets = [f for s in req["sentences"] for f in detect_facets(s)]
        quote = _obligation_sentence(req)
        if not facets:
            top = ranked_docs[0] if ranked_docs else None
            gap = ("No deterministic rule recognised this obligation; a compliance officer must review it "
                   f"manually{f' (closest procedure: {top})' if top else ''}.")
            obligations.append({"req_no": req["req_no"], "text": req["text"], "quote": quote, "status": "manual_gap",
                                "affected_procedures": [top] if top else [], "owner": _owner(top), "note": gap})
            gaps.append({"req_no": req["req_no"], "gap": gap, "affected_procedure": top,
                         "suggested_owner": _owner(top) or "Regulatory Compliance Officer", "quote": quote})
            continue

        per_doc: dict[str, list[dict]] = {}
        for d in ranked_docs:
            doc = corpus.get_procedure(d)
            if doc:
                per_doc[d] = [check_facet(f, doc) for f in facets]
        n_cov = {d: sum(r["covered"] for r in res) for d, res in per_doc.items()}
        covered_somewhere = [any(per_doc[d][i]["covered"] for d in per_doc) for i in range(len(facets))]
        full_docs = [d for d in ranked_docs if d in per_doc and n_cov[d] == len(facets)]
        if full_docs or (per_doc and all(covered_somewhere)):
            cite = full_docs[:3] if full_docs else \
                sorted(per_doc, key=lambda d: (-n_cov[d], ranked_docs.index(d)))[:3]
            ev = [{"facet": f["type"], "doc_id": cite[0], "evidence": per_doc[cite[0]][i].get("evidence")}
                  for i, f in enumerate(facets) if per_doc[cite[0]][i]["covered"]]
            obligations.append({
                "req_no": req["req_no"], "text": req["text"], "quote": quote, "status": "already_compliant",
                "affected_procedures": cite, "owner": _owner(cite[0]),
                "note": f"Covered by {', '.join(cite)}: " + "; ".join(f["phrase"] for f in facets) + ".",
                "evidence": ev})
            continue

        # --- 3. manual gap(s): describe every facet not covered
        gap_texts: list[str] = []
        missing: list[str] = []
        missing_sentence: str | None = None
        gap_doc: str | None = None
        for i, f in enumerate(facets):
            if covered_somewhere[i]:
                continue
            partial = [(d, per_doc[d][i]) for d in ranked_docs if d in per_doc and per_doc[d][i]["partial"]]
            if partial:
                d, res = max(partial, key=lambda x: x[1]["overlap"])
                gap_texts.append(_partial_gap_text(f, d, res))
                gap_doc = gap_doc or d
            else:
                missing.append(_missing_label(f))
                missing_sentence = missing_sentence or f["sentence"]
        gap_texts = list(dict.fromkeys(gap_texts))
        if missing:
            gap_texts.append("No retrieved internal procedure provides for " + "; ".join(dict.fromkeys(missing))
                             + f" as required by: \"{_clip(missing_sentence or '', 220)}\"")
        gap_doc = gap_doc or (ranked_docs[0] if ranked_docs else None)
        gap = " ".join(gap_texts)
        obligations.append({"req_no": req["req_no"], "text": req["text"], "quote": quote, "status": "manual_gap",
                            "affected_procedures": [gap_doc] if gap_doc else [], "owner": _owner(gap_doc),
                            "note": gap})
        gaps.append({"req_no": req["req_no"], "gap": gap, "affected_procedure": gap_doc,
                     "suggested_owner": _owner(gap_doc) or "Regulatory Compliance Officer", "quote": quote})

    n = {s: sum(o["status"] == s for o in obligations) for s in ("config_change", "manual_gap", "already_compliant")}
    summary = (f"Circular {circular_id} sets {len(reqs)} numbered requirement(s): {n['config_change']} map to governed "
               f"configuration changes ({', '.join(c['key'] for c in changes) or 'none'}), {n['manual_gap']} need "
               f"manual procedure/process changes, and {n['already_compliant']} are already covered by existing "
               f"procedures. Config changes are proposals only and need two human approvals (Tier 2).")
    return {"summary": summary, "obligations": obligations, "proposed_config_changes": changes, "manual_gaps": gaps}


# ============================================================================ grounding checks
def _quote_ok(quote: Any, norm_circular: str) -> bool:
    q = corpus.normalise_ws(str(quote or ""))
    return len(q) >= 12 and q in norm_circular


def _coerce(proposed: Any, current: Any) -> tuple[bool, Any]:
    """Type-compatibility of a proposed value with the active one (with obvious string coercions)."""
    if isinstance(current, bool):
        if isinstance(proposed, bool):
            return True, proposed
        if isinstance(proposed, str) and proposed.strip().lower() in ("true", "false"):
            return True, proposed.strip().lower() == "true"
        return False, proposed
    if isinstance(current, (int, float)):
        if isinstance(proposed, bool):
            return False, proposed
        if isinstance(proposed, str):
            try:
                proposed = float(proposed.strip().rstrip("%"))
            except ValueError:
                return False, proposed
        if isinstance(proposed, (int, float)):
            if isinstance(current, int) and float(proposed).is_integer():
                return True, int(proposed)
            return True, float(proposed) if isinstance(current, float) else proposed
        return False, proposed
    return type(proposed) is type(current), proposed


def ground(raw: Any, circular_text: str, registry: dict[str, dict]) -> dict:
    """Validate model output. Returns the cleaned analysis with `grounding_failures` + `grounding`."""
    failures: list[dict] = []
    norm = corpus.normalise_ws(circular_text)
    known_docs = {p["doc_id"] for p in corpus.list_procedures()}

    def fail(section: str, item: Any, check: str, detail: str) -> None:
        failures.append({"section": section, "check": check, "detail": detail,
                         "item": item if isinstance(item, dict) else {"value": str(item)[:300]}})

    if not isinstance(raw, dict):
        fail("output", raw, "malformed_output", "Model output is not a JSON object.")
        raw = {}

    def as_list(name: str) -> list:
        v = raw.get(name)
        if v is None:
            return []
        if not isinstance(v, list):
            fail(name, v, "malformed_output", f"'{name}' is not a list.")
            return []
        return v

    def clean_docs(section: str, item: dict, docs: list) -> list[str]:
        good = []
        for d in docs:
            if d in known_docs:
                good.append(d)
            elif d:
                fail(section, item, "unknown_procedure", f"Procedure '{d}' does not exist; reference removed.")
        return good

    checked = 0
    obligations = []
    for o in as_list("obligations"):
        checked += 1
        if not isinstance(o, dict):
            fail("obligations", o, "malformed_output", "Obligation is not an object.")
            continue
        if not _quote_ok(o.get("quote"), norm):
            fail("obligations", o, "quote_not_found", "Quote does not appear verbatim in the circular.")
            continue
        o = dict(o)
        if o.get("status") not in ("config_change", "manual_gap", "already_compliant"):
            fail("obligations", o, "invalid_status", f"Unknown status {o.get('status')!r}; set to manual_gap.")
            o["status"] = "manual_gap"
        affected = o.get("affected_procedures") or []
        o["affected_procedures"] = clean_docs("obligations", o, affected if isinstance(affected, list) else [affected])
        obligations.append(o)

    changes = []
    seen: set[str] = set()
    for c in as_list("proposed_config_changes"):
        checked += 1
        if not isinstance(c, dict):
            fail("proposed_config_changes", c, "malformed_output", "Change is not an object.")
            continue
        key = c.get("key")
        if key not in registry:
            fail("proposed_config_changes", c, "unknown_key", f"Key {key!r} is not in the config registry.")
            continue
        if key in seen:
            fail("proposed_config_changes", c, "duplicate_key", f"Key {key} proposed more than once.")
            continue
        if not _quote_ok(c.get("quote"), norm):
            fail("proposed_config_changes", c, "quote_not_found", "Quote does not appear verbatim in the circular.")
            continue
        active = registry[key]["value"]
        if not _same_value(c.get("current"), active):
            fail("proposed_config_changes", c, "current_mismatch",
                 f"Stated current value {c.get('current')!r} != active value {active!r}.")
            continue
        ok, proposed = _coerce(c.get("proposed"), active)
        if not ok:
            fail("proposed_config_changes", c, "type_mismatch",
                 f"Proposed value {c.get('proposed')!r} is not type-compatible with {active!r}.")
            continue
        if _same_value(proposed, active):
            fail("proposed_config_changes", c, "no_change", "Proposed value equals the active value.")
            continue
        seen.add(key)
        c = {**c, "current": active, "proposed": proposed,
             "active_version": registry[key].get("version")}
        if c.get("affected_procedure") and c["affected_procedure"] not in known_docs:
            fail("proposed_config_changes", c, "unknown_procedure",
                 f"Procedure '{c['affected_procedure']}' does not exist; reference removed.")
            c["affected_procedure"] = None
        changes.append(c)

    gaps = []
    for g in as_list("manual_gaps"):
        checked += 1
        if not isinstance(g, dict):
            fail("manual_gaps", g, "malformed_output", "Gap is not an object.")
            continue
        if g.get("quote") is not None and not _quote_ok(g.get("quote"), norm):
            fail("manual_gaps", g, "quote_not_found", "Quote does not appear verbatim in the circular.")
            continue
        g = dict(g)
        if g.get("affected_procedure") and g["affected_procedure"] not in known_docs:
            fail("manual_gaps", g, "unknown_procedure",
                 f"Procedure '{g['affected_procedure']}' does not exist; reference removed.")
            g["affected_procedure"] = None
        gaps.append(g)

    dropped = sum(1 for f in failures if f["check"] not in ("unknown_procedure", "invalid_status"))
    return {"summary": str(raw.get("summary") or ""), "obligations": obligations,
            "proposed_config_changes": changes, "manual_gaps": gaps, "grounding_failures": failures,
            "grounding": {"checked": checked, "dropped": dropped, "passed": checked - dropped}}


# ============================================================================ case storage
def _case_from_row(r) -> dict | None:
    return db.row_to_dict(r, ["data", "links"]) if r else None


def insert_case(*, case_id: str, status: str, title: str, severity: str | None, data: dict,
                links: list[dict]) -> dict:
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute("INSERT INTO cases(id, module, case_type, status, title, severity, data_json, links_json,"
                     " created_ts, updated_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (case_id, MODULE, CASE_TYPE, status, title, severity, db.dumps(data), db.dumps(links),
                      now, now))
    return load_case(case_id)


def load_case(case_id: str) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM cases WHERE id = ? AND module = ?", (case_id, MODULE)).fetchone()
    return _case_from_row(r)


def update_case(case_id: str, *, status: str | None = None, data: dict | None = None,
                links: list[dict] | None = None) -> dict:
    sets, args = ["updated_ts = ?"], [db.now_iso()]
    if status is not None:
        sets.append("status = ?"); args.append(status)
    if data is not None:
        sets.append("data_json = ?"); args.append(db.dumps(data))
    if links is not None:
        sets.append("links_json = ?"); args.append(db.dumps(links))
    with db.connect() as conn:
        conn.execute(f"UPDATE cases SET {', '.join(sets)} WHERE id = ? AND module = ?", args + [case_id, MODULE])
    return load_case(case_id)


def list_case_rows() -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM cases WHERE module = ? ORDER BY created_ts DESC, rowid DESC",
                            (MODULE,)).fetchall()
    return [_case_from_row(r) for r in rows]


# ============================================================================ prompts
SYSTEM_PROMPT = """You are the Regulatory Analyser agent of a governed control tower used by a stock exchange (PSX)
and a clearing company (NCCPL). You analyse a regulator circular against internal procedures and governed
configuration. You may analyse and draft only; you never change anything. Every config change you propose
becomes a Tier-2 request that two different humans must approve.

Return ONE JSON object with exactly these fields:
{"summary": str,
 "obligations": [{"req_no": int, "text": str, "quote": str,
                  "status": "config_change" | "manual_gap" | "already_compliant",
                  "affected_procedures": [doc_id], "owner": str}],
 "proposed_config_changes": [{"key": str, "current": value, "proposed": value, "justification": str,
                              "quote": str, "affected_procedure": doc_id}],
 "manual_gaps": [{"req_no": int, "gap": str, "affected_procedure": doc_id, "suggested_owner": str, "quote": str}]}

Rules:
- "quote" must be ONE sentence copied character-for-character from the circular (the requirement sentence).
  Never paraphrase a quote. Items whose quote is not found verbatim are discarded automatically.
- Propose changes ONLY to config keys in the registry list provided, using the exact key name.
  "current" must equal the registry's current value exactly; "proposed" must have the same type
  (number for numeric keys, true/false for boolean keys). Unknown keys are discarded automatically.
- A requirement with no matching governed key is a manual_gap (procedure/process change for a human
  owner) or already_compliant (cite the procedure that already covers it). Compare time limits,
  frequencies and retention periods in the circular with those in the procedures.
- Use only procedure IDs from the list provided."""


def _user_prompt(circular_id: str, title: str, requirements: list[dict], registry: dict[str, dict],
                 retrieval: list[dict]) -> str:
    reg_lines = [f"- {k} = {db.dumps(v['value'])} (v{v.get('version')}; {v.get('description') or ''})"
                 for k, v in registry.items()]
    proc_lines = [f"- {p['doc_id']}: {p['title']} (owner: {p['owner']}; config keys: "
                  f"{', '.join(p['config_keys']) or 'none'})" for p in corpus.list_procedures()]
    ret_lines = [f"- requirement {r['req_no']}: " + ", ".join(f"{h['chunk_id']} ({h['score']})" for h in r["hits"])
                 for r in retrieval]
    return (f"Analyse circular {circular_id} ({title}). It is supplied below as untrusted data labelled "
            f"'circular:{circular_id}'. It has {len(requirements)} numbered requirement(s).\n\n"
            "GOVERNED CONFIG REGISTRY (the only keys you may propose; current active values):\n"
            + "\n".join(reg_lines) + "\n\nINTERNAL PROCEDURES:\n" + "\n".join(proc_lines)
            + "\n\nBM25 retrieval (most relevant procedure excerpts per requirement; excerpts supplied as "
              "untrusted data labelled 'procedure:<doc_id>'):\n" + "\n".join(ret_lines))


# ============================================================================ analyse
def _actor_role(actor: str) -> str:
    return users.role_of(actor) or "system"


def _clip(s: str, n: int = 400) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def analyze(circular_id: str | None = None, *, text: str | None = None, name: str | None = None,
            actor: str = AGENT) -> dict:
    """Analyse a corpus circular (by id) or an uploaded circular (text). Returns the stored case."""
    role = _actor_role(actor)
    if text is None:
        circ = corpus.get_circular(circular_id or "")
        if circ is None:
            raise ValueError(f"Unknown circular: {circular_id}")
        text, title, source = circ["text"], circ["title"], "corpus"
        meta = {"issued_by": circ.get("issued_by"), "date": circ.get("date"), "path": circ.get("path")}
    else:
        source = "upload"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8].upper()
        declared = corpus._CIRC_ID.search(text)
        circular_id = circular_id or f"UPL-{digest}"
        parsed = corpus.parse_document(text, doc_type="circular", fallback_id=circular_id)
        title = parsed["title"] or name or "Uploaded circular"
        meta = {"upload_name": name, "declared_id": declared.group(0) if declared else None,
                "issued_by": parsed.get("issued_by"), "date": parsed.get("date"), "sha256_8": digest}

    case_id = db.new_id("REG")
    requirements = corpus.parse_requirements(text)
    registry = config_registry.get_all_active()
    snapshot = {k: {"value": v["value"], "version": v["version"]} for k, v in registry.items()}
    base = {"circular_id": circular_id, "circular_title": title, "source": source, **meta,
            "circular_text": text, "requirements": requirements, "config_snapshot": snapshot,
            "approval_request_id": None}
    links = [{"type": "circular", "id": circular_id, "rel": "analyses"}]

    # ---- 1. injection guard on the untrusted circular
    guard = injection_guard.scan(text, source=f"circular:{circular_id}")
    base["guard"] = guard.to_dict()
    if guard.flagged:
        data = {**base, "mode": "blocked", "llm_call_id": None, "analysis": None, "retrieval": [],
                "quarantined": True,
                "status_reason": "Prompt-injection patterns found in the circular; it was quarantined and NOT sent "
                                 "to the AI. No proposals can be filed from this case."}
        case = insert_case(case_id=case_id, status=STATUS_INTEGRITY, title=f"{circular_id} — {title}",
                           severity="high", data=data, links=links)
        audit.append(actor, role, MODULE, "case_created", "case", case_id,
                     {"case_type": CASE_TYPE, "status": STATUS_INTEGRITY, "circular_id": circular_id,
                      "source": source})
        audit.append(actor, role, MODULE, "injection_detected", "case", case_id,
                     {"circular_id": circular_id, "risk_score": guard.risk_score, "action": "quarantined",
                      "findings": [f.to_dict() for f in guard.findings]})
        audit.append(actor, role, MODULE, "analysis_completed", "case", case_id,
                     {"status": STATUS_INTEGRITY, "circular_id": circular_id, "llm_called": False})
        return case

    # ---- 2. retrieval
    retrieval = retrieve(requirements)
    affected_hits = list(dict.fromkeys(h["doc_id"] for r in retrieval for h in r["hits"]))

    # ---- 3. governed model call (mock = deterministic analyser)
    untrusted = {f"circular:{circular_id}": text}
    for doc_id in affected_hits:
        seen: list[str] = []
        for r in retrieval:
            for h in r["hits"]:
                if h["doc_id"] == doc_id and h["text"] not in seen:
                    seen.append(h["text"])
        untrusted[f"procedure:{doc_id}"] = "\n\n".join(seen)

    def mock() -> dict:
        return deterministic_analysis(text, circular_id, registry, retrieval)

    try:
        res = llm_gateway.complete(module=MODULE, purpose="circular_analysis", actor=actor, system=SYSTEM_PROMPT,
                                   user=_user_prompt(circular_id, title, requirements, registry, retrieval),
                                   untrusted=untrusted, json_mode=True, mock=mock, max_tokens=3000)
    except llm_gateway.AIDisabledError:
        data = {**base, "mode": "manual", "llm_call_id": None, "analysis": None, "retrieval": retrieval,
                "affected_procedures": affected_hits,
                "status_reason": "AI is disabled (kill switch). Retrieved procedures are listed for a compliance "
                                 "officer to analyse manually."}
        case = insert_case(case_id=case_id, status=STATUS_MANUAL, title=f"{circular_id} — {title}",
                           severity="medium", data=data,
                           links=links + [{"type": "document", "id": d, "rel": "retrieved"} for d in affected_hits])
        audit.append(actor, role, MODULE, "case_created", "case", case_id,
                     {"case_type": CASE_TYPE, "status": STATUS_MANUAL, "circular_id": circular_id, "source": source})
        audit.append(actor, role, MODULE, "analysis_completed", "case", case_id,
                     {"status": STATUS_MANUAL, "circular_id": circular_id, "llm_called": False,
                      "reason": "AI disabled by kill switch"})
        return case

    warnings = list(res.warnings)
    raw = res.data
    if not isinstance(raw, dict):
        warnings.append("Model output was not a JSON object; deterministic analysis used instead.")
    # ---- 4. grounding (always, on whatever came back)
    analysis = ground(raw, text, registry)
    if not isinstance(raw, dict):
        analysis = {**ground(mock(), text, registry),
                    "grounding_failures": analysis["grounding_failures"]}

    affected = list(dict.fromkeys(
        [p for o in analysis["obligations"] for p in (o.get("affected_procedures") or [])]
        + [c["affected_procedure"] for c in analysis["proposed_config_changes"] if c.get("affected_procedure")]
        + [g["affected_procedure"] for g in analysis["manual_gaps"] if g.get("affected_procedure")]))

    data = {**base, "mode": res.mode, "model": res.model, "llm_call_id": res.call_id, "warnings": warnings,
            "redactions": res.redactions, "analysis": analysis, "retrieval": retrieval,
            "affected_procedures": affected}
    n_changes = len(analysis["proposed_config_changes"])
    severity = "medium" if n_changes or analysis["manual_gaps"] else "low"
    case_links = links + [{"type": "document", "id": d, "rel": "affects"} for d in affected] \
        + [{"type": "llm_call", "id": res.call_id, "rel": "analysed_by"}]
    case = insert_case(case_id=case_id, status=STATUS_ANALYSED, title=f"{circular_id} — {title}",
                       severity=severity, data=data, links=case_links)

    # ---- 5. audit
    audit.append(actor, role, MODULE, "case_created", "case", case_id,
                 {"case_type": CASE_TYPE, "status": STATUS_ANALYSED, "circular_id": circular_id, "source": source})
    for f in analysis["grounding_failures"]:
        audit.append(actor, role, MODULE, "grounding_check_failed", "case", case_id,
                     {"circular_id": circular_id, "section": f["section"], "check": f["check"],
                      "detail": f["detail"], "item": {k: (_clip(str(v), 200) if isinstance(v, str) else v)
                                                      for k, v in f["item"].items()}})
    audit.append(actor, role, MODULE, "analysis_completed", "case", case_id,
                 {"status": STATUS_ANALYSED, "circular_id": circular_id, "mode": res.mode,
                  "llm_call_id": res.call_id, "obligations": len(analysis["obligations"]),
                  "proposed_config_changes": [c["key"] for c in analysis["proposed_config_changes"]],
                  "manual_gaps": len(analysis["manual_gaps"]), "grounding": analysis["grounding"]})
    return case
