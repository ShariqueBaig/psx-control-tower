"""Sanctions / PEP name screening (deterministic, KP-02 step 3).

Similarity = difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() against every
sanctions name, sanctions alias and PEP name. A hit is any score >= `kyc.name_match_threshold`.
"""
from __future__ import annotations

from difflib import SequenceMatcher

from ctower.core import config_registry, data_access

THRESHOLD_KEY = "kyc.name_match_threshold"


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, (a or "").lower().strip(), (b or "").lower().strip()).ratio()


def _candidates() -> list[dict]:
    out: list[dict] = []
    for _, r in data_access.sanctions_list().iterrows():
        names = [r["name"]] + [a.strip() for a in str(r.get("aliases") or "").split(";") if a.strip()]
        for i, n in enumerate(names):
            out.append({"list_type": "sanctions", "list_name": r.get("list_name") or "sanctions",
                        "entry_id": r["entry_id"], "list_entry_name": r["name"], "matched_name": n,
                        "matched_on": "name" if i == 0 else "alias",
                        "detail": r.get("notes") or "", "country": r.get("country") or ""})
    for _, r in data_access.pep_list().iterrows():
        out.append({"list_type": "pep", "list_name": "PEP list", "entry_id": r["entry_id"],
                    "list_entry_name": r["name"], "matched_name": r["name"], "matched_on": "name",
                    "detail": r.get("position") or "", "country": r.get("country") or ""})
    return out


def screen_names(names: list[str], threshold: float | None = None) -> dict:
    """Screen each distinct name. Returns
    {threshold, names_screened, lists_checked, hits: [...], best_match: {...}|None}.
    hits are de-duplicated per (list entry), keeping the best score; sorted by score desc."""
    if threshold is None:
        threshold = float(config_registry.get(THRESHOLD_KEY))
    names = [n for n in dict.fromkeys(n.strip() for n in names if n and n.strip())]
    best: dict | None = None
    hits: dict[str, dict] = {}
    for cand in _candidates():
        for name in names:
            s = round(similarity(name, cand["matched_name"]), 4)
            rec = {**cand, "screened_name": name, "score": s}
            if best is None or s > best["score"]:
                best = rec
            if s >= threshold:
                key = f"{cand['list_type']}:{cand['entry_id']}"
                if key not in hits or s > hits[key]["score"]:
                    hits[key] = rec
    return {
        "threshold": threshold,
        "names_screened": names,
        "lists_checked": ["SYNTHETIC-SANCTIONS-LIST (names + aliases)", "PEP list"],
        "hits": sorted(hits.values(), key=lambda h: -h["score"]),
        "best_match": best,
    }
