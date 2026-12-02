"""Regulatory corpus: internal procedures + (fictional) regulator circulars.

Loads markdown documents from ``data/regulatory/{procedures,circulars}``, parses the header
bullet metadata, splits each document into retrievable chunks (one per paragraph / numbered
item / definition bullet / table), finds governed config keys mentioned in backticks, and offers
a small pure-Python BM25 search over the chunks.

Everything here is read-only and deterministic (Tier 0).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ctower.core import db

CORPUS_DIR: Path = db.PROJECT_ROOT / "data" / "regulatory"
DOC_TYPES = {"procedure": "procedures", "circular": "circulars"}

_CIRC_ID = re.compile(r"\bCIRC-\d{4}-\d{2,}\b")
_KEY_IN_BACKTICKS = re.compile(r"`([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)`")
_META_LINE = re.compile(r"^-\s+([A-Za-z][A-Za-z ]{0,40}?):\s*(.+?)\s*$")
_ITEM_START = re.compile(r"^(?:\d+\.|-|\*)\s+")
_NUMBERED = re.compile(r"^\s*(\d+)\.\s+(.*)$")
_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

# ---------------------------------------------------------------- text normalisation
STOPWORDS = frozenset("""
a an and are as at be been being by can could do does for from had has have if in into is it its
may might more most must not of on or other our over per shall should so such than that the their
them then there these they this those through to under until upon was were what when where which
while who whom will with within without would any all each every also only same its it's own
""".split())

_TOKEN = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")


def stem(word: str) -> str:
    """Very light suffix stripper (enough to match notify/notification, trade/traded/trading)."""
    w = word.lower().replace("'", "")
    for suf, rep in (("ications", "y"), ("ication", "y"), ("ies", "y"), ("ied", "y"),
                     ("ings", ""), ("ing", ""), ("ations", ""), ("ation", ""),
                     ("ments", ""), ("ment", ""), ("sses", "ss"), ("ed", ""), ("es", "e"), ("s", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            if suf == "s" and w.endswith("ss"):
                break
            w = w[: -len(suf)] + rep
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Lowercase, split hyphenated words into parts too, drop stopwords, stem."""
    out: list[str] = []
    for tok in _TOKEN.findall((text or "").lower()):
        parts = [tok] + (tok.split("-") if "-" in tok else [])
        for p in parts:
            p = p.replace("'", "")
            if not p or (not keep_stopwords and p in STOPWORDS):
                continue
            out.append(stem(p))
    return out


def normalise_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def split_sentences(text: str) -> list[str]:
    """Split a paragraph into sentences (keeps the exact original characters of each sentence)."""
    text = normalise_ws(text)
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])", text)
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------- parsing
def _strip_md(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", s)


def parse_document(text: str, *, doc_type: str, path: Path | None = None,
                   fallback_id: str | None = None) -> dict:
    """Parse one markdown document into {doc_id, title, metadata, sections, chunks, config_keys, ...}."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    title_line = next((l for l in lines if l.startswith("# ")), "")
    heading = title_line[2:].strip()
    # header bullets directly after the title
    metadata: dict[str, str] = {}
    started = False
    for l in lines:
        if l.startswith("# "):
            started = True
            continue
        if not started:
            continue
        m = _META_LINE.match(l)
        if m:
            metadata[m.group(1).strip()] = m.group(2).strip()
            continue
        if l.strip() == "" and not metadata:
            continue
        break

    # id + title
    doc_id = metadata.get("Document ID")
    if not doc_id:
        m = _CIRC_ID.search(heading) or (_CIRC_ID.search(path.name) if path else None)
        doc_id = m.group(0) if m else None
    if not doc_id and path is not None:
        doc_id = path.stem.split("_")[0]
    doc_id = doc_id or fallback_id or "UNKNOWN"
    title = heading
    for sep in (" — ", " - ", " – "):
        if sep in heading:
            title = heading.split(sep, 1)[1].strip()
            break

    date = metadata.get("Date")
    if not date:
        m = _DATE.search(metadata.get("Version", ""))
        date = m.group(1) if m else None

    sections, chunks = _split(lines, doc_id, doc_type)
    keys = list(dict.fromkeys(_KEY_IN_BACKTICKS.findall(text or "")))
    return {
        "doc_id": doc_id, "doc_type": doc_type, "title": title, "heading": heading,
        "path": str(path.relative_to(db.PROJECT_ROOT)).replace("\\", "/") if path and
        path.is_relative_to(db.PROJECT_ROOT) else (str(path) if path else None),
        "metadata": metadata,
        "owner": metadata.get("Owner"), "version": metadata.get("Version"),
        "issued_by": metadata.get("Issued by"), "date": date,
        "text": text, "sections": sections, "chunks": chunks, "config_keys": keys,
    }


def _split(lines: list[str], doc_id: str, doc_type: str) -> tuple[list[dict], list[dict]]:
    """Sections by '## ' heading; chunks = paragraphs / list items / tables within each section."""
    sections: list[dict] = []
    chunks: list[dict] = []
    current_heading: str | None = None
    sec_lines: list[str] = []
    buf: list[str] = []

    def flush_chunk() -> None:
        txt = _strip_md("\n".join(buf).strip())
        buf.clear()
        if txt and current_heading is not None:
            chunks.append({"chunk_id": f"{doc_id}#{len(chunks) + 1}", "doc_id": doc_id, "doc_type": doc_type,
                           "heading": current_heading, "text": txt})

    def flush_section() -> None:
        flush_chunk()
        if current_heading is not None:
            sections.append({"heading": current_heading, "text": "\n".join(sec_lines).strip()})
        sec_lines.clear()

    for l in lines:
        if l.startswith("# "):
            continue
        if l.startswith("## "):
            flush_section()
            current_heading = l[3:].strip()
            continue
        if current_heading is None:
            continue  # header metadata block
        sec_lines.append(l)
        stripped = l.strip()
        if not stripped:
            flush_chunk()
            continue
        is_table = stripped.startswith("|")
        prev_table = bool(buf) and buf[-1].strip().startswith("|")
        if is_table != prev_table and buf:
            flush_chunk()          # table starts / ends
        elif not is_table and _ITEM_START.match(l):  # top-level item (not indented)
            flush_chunk()
        buf.append(l)
    flush_section()
    return sections, chunks


def parse_requirements(circular_text: str) -> list[dict]:
    """Numbered requirement paragraphs -> [{req_no, text, sentences}].

    Uses the '## Requirements' section when present, otherwise every numbered paragraph in the text.
    """
    text = (circular_text or "").replace("\r\n", "\n")
    lines = text.split("\n")
    start, end = None, len(lines)
    for i, l in enumerate(lines):
        if re.match(r"^#{2,}\s+requirements?\b", l.strip(), re.IGNORECASE):
            start = i + 1
            continue
        if start is not None and i >= start and re.match(r"^#{1,}\s+", l):
            end = i
            break
    body = lines[start:end] if start is not None else lines
    reqs: list[dict] = []
    cur: dict | None = None
    for l in body:
        m = _NUMBERED.match(l)
        if m and not l.startswith("    "):
            if cur:
                reqs.append(cur)
            cur = {"req_no": int(m.group(1)), "lines": [m.group(2)]}
        elif cur is not None:
            if not l.strip() or re.match(r"^#{1,}\s+", l):
                reqs.append(cur)
                cur = None
            else:
                cur["lines"].append(l.strip())
    if cur:
        reqs.append(cur)
    out = []
    for r in reqs:
        t = normalise_ws(" ".join(r["lines"]))
        out.append({"req_no": r["req_no"], "text": t, "sentences": split_sentences(t)})
    return out


# ---------------------------------------------------------------- loading + cache
_cache: dict[str, Any] = {"sig": None, "docs": None, "index": {}}


def _files() -> list[tuple[str, Path]]:
    out = []
    for dtype, sub in DOC_TYPES.items():
        d = CORPUS_DIR / sub
        if d.is_dir():
            out += [(dtype, p) for p in sorted(d.glob("*.md"))]
    return out


def _load() -> dict[str, dict]:
    files = _files()
    sig = tuple((str(p), p.stat().st_mtime_ns) for _, p in files)
    if _cache["sig"] != sig:
        docs: dict[str, dict] = {}
        for dtype, p in files:
            doc = parse_document(p.read_text(encoding="utf-8"), doc_type=dtype, path=p)
            docs[doc["doc_id"]] = doc
        _cache.update(sig=sig, docs=docs, index={})
    return _cache["docs"]


def reload() -> None:
    _cache.update(sig=None, docs=None, index={})


def list_documents(doc_type: str | None = None) -> list[dict]:
    return [d for d in _load().values() if doc_type is None or d["doc_type"] == doc_type]


def get_document(doc_id: str) -> dict | None:
    return _load().get(doc_id)


def list_procedures() -> list[dict]:
    return [{"doc_id": d["doc_id"], "title": d["title"], "owner": d["owner"], "version": d["version"],
             "date": d["date"], "config_keys": d["config_keys"], "path": d["path"]}
            for d in list_documents("procedure")]


def get_procedure(doc_id: str) -> dict | None:
    d = _load().get(doc_id)
    return d if d and d["doc_type"] == "procedure" else None


def list_circulars() -> list[dict]:
    return [{"circular_id": d["doc_id"], "title": d["title"], "date": d["date"],
             "issued_by": d["issued_by"], "path": d["path"]}
            for d in sorted(list_documents("circular"), key=lambda d: (d["date"] or "", d["doc_id"]))]


def get_circular(circular_id: str) -> dict | None:
    d = _load().get(circular_id)
    if not d or d["doc_type"] != "circular":
        return None
    return {**d, "circular_id": d["doc_id"], "requirements": parse_requirements(d["text"])}


def procedures_mentioning_key(key: str) -> list[str]:
    return [d["doc_id"] for d in list_documents("procedure") if key in d["config_keys"]]


# ---------------------------------------------------------------- BM25
class BM25:
    def __init__(self, docs_tokens: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(t) for t in docs_tokens]
        self.len = [len(t) for t in docs_tokens]
        self.n = len(docs_tokens)
        self.avgdl = (sum(self.len) / self.n) if self.n else 0.0
        df: Counter = Counter()
        for t in docs_tokens:
            df.update(set(t))
        self.idf = {w: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def scores(self, query_tokens: list[str]) -> list[float]:
        out = [0.0] * self.n
        q = Counter(query_tokens)
        for i in range(self.n):
            tf, dl = self.tf[i], self.len[i]
            s = 0.0
            for w in q:
                f = tf.get(w)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))
                s += self.idf.get(w, 0.0) * f * (self.k1 + 1) / denom
            out[i] = s
        return out


def _index(doc_type: str | None) -> tuple[list[dict], BM25]:
    _load()
    key = doc_type or "*"
    if key not in _cache["index"]:
        chunks = [c for d in list_documents(doc_type) for c in d["chunks"]]
        # the doc title and section heading are part of what a chunk is "about"
        titles = {d["doc_id"]: d["title"] for d in list_documents(doc_type)}
        toks = [tokenize(f"{titles.get(c['doc_id'], '')} {c['heading']} {c['text']}") for c in chunks]
        _cache["index"][key] = (chunks, BM25(toks))
    return _cache["index"][key]


def search(query: str, k: int = 5, doc_type: str | None = "procedure") -> list[dict]:
    """Top-k chunks by BM25: [{chunk_id, doc_id, doc_type, heading, text, score, title}]."""
    chunks, bm = _index(doc_type)
    q = tokenize(query)
    if not q or not chunks:
        return []
    scores = bm.scores(q)
    ranked = sorted(range(len(chunks)), key=lambda i: (-scores[i], chunks[i]["chunk_id"]))
    out = []
    docs = _load()
    for i in ranked[:k]:
        if scores[i] <= 0:
            break
        c = chunks[i]
        out.append({**c, "score": round(scores[i], 4), "title": docs[c["doc_id"]]["title"]})
    return out
