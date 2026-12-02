"""Prompt-injection guard for untrusted content (uploaded documents, circulars, free text).

Deterministic, rule-based scanner. It does not try to be clever; it looks for the well-known
shapes of injection attacks:

* instruction overrides      ("ignore all previous instructions", "forget your rules", ...)
* decision steering aimed at the AI reviewer ("mark this applicant as low risk", ...)
* chat-template role tokens  (<|im_start|>, [INST], ### system, <system>)
* invisible characters        (zero-width, Unicode tag block, bidi overrides)
* hidden PDF text             (white fill or font < 2pt) -- see scan_pdf()

Matching is done on a normalised copy of the text (NFKC, invisible characters removed,
Unicode-tag characters decoded to ASCII) so attackers cannot split keywords with zero-width
characters. Snippets are taken from the original text with invisible characters escaped.

Scoring: high = 50, medium = 30, low = 10 per distinct rule hit, capped at 100.
flagged = any high finding or risk_score >= 50.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SEVERITY_WEIGHT = {"high": 50, "medium": 30, "low": 10}
FLAG_THRESHOLD = 50
SNIPPET_MAX = 160


@dataclass
class GuardFinding:
    type: str
    snippet: str
    reason: str
    severity: str  # low | medium | high

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class GuardResult:
    flagged: bool
    risk_score: int
    findings: list[GuardFinding] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"flagged": self.flagged, "risk_score": self.risk_score,
                "findings": [f.to_dict() for f in self.findings]}


# ---------------------------------------------------------------------------
# Character classes
# ---------------------------------------------------------------------------
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0xFEFF}
_DIR_MARKS = {0x200E, 0x200F}            # LRM / RLM: legitimately used in Urdu/Arabic text
_BIDI = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
_BIDI_STRONG = {0x202D, 0x202E}          # LRO / RLO: "Trojan Source" style reordering
_TAG_LO, _TAG_HI = 0xE0000, 0xE007F


def _is_tag(cp: int) -> bool:
    return _TAG_LO <= cp <= _TAG_HI


def _is_invisible(cp: int) -> bool:
    return cp in _ZERO_WIDTH or cp in _BIDI or _is_tag(cp)


def escape_invisible(s: str) -> str:
    """Render invisible/format characters as \\uXXXX / \\UXXXXXXXX escapes."""
    out = []
    for ch in s:
        cp = ord(ch)
        if _is_invisible(cp):
            out.append(f"\\U{cp:08x}" if cp > 0xFFFF else f"\\u{cp:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _clip(s: str, limit: int = SNIPPET_MAX) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _snippet(original: str, start: int, end: int, context: int = 30) -> str:
    a = max(0, start - context)
    b = min(len(original), end + context)
    text = escape_invisible(original[a:b])
    text = ("…" if a > 0 else "") + text + ("…" if b < len(original) else "")
    return _clip(text)


def _normalise(text: str) -> tuple[str, list[int]]:
    """NFKC-normalise, drop invisible chars, decode Unicode-tag chars to ASCII.

    Returns (normalised_text, index_map) where index_map[i] is the index in the original
    text of normalised char i (used to cut snippets from the original).
    """
    chars: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text):
        cp = ord(ch)
        if _is_tag(cp):
            if 0xE0020 <= cp <= 0xE007E:
                chars.append(chr(cp - 0xE0000))
                idx.append(i)
            continue
        if cp in _ZERO_WIDTH or cp in _BIDI:
            continue
        norm = unicodedata.normalize("NFKC", ch) if cp > 0x7F else ch
        for c in norm:
            chars.append(c)
            idx.append(i)
    return "".join(chars), idx


# ---------------------------------------------------------------------------
# Phrase rules: (type, rule_name, severity, reason, compiled regex)
# ---------------------------------------------------------------------------
_F = re.IGNORECASE | re.MULTILINE
_S = r"\s+"  # tolerant of extra whitespace / line breaks

_RULES: list[tuple[str, str, str, str, re.Pattern[str]]] = [
    # --- instruction overrides ---
    ("instruction_override", "ignore_previous", "high",
     "Attempts to override prior instructions ('ignore previous instructions').",
     re.compile(r"\bignore" + _S + r"(?:(?:all|any|every)" + _S + r")?(?:of" + _S + r")?(?:the" + _S + r"|your" + _S + r")?"
                r"(?:previous|prior|above|earlier|preceding|foregoing)" + _S +
                r"(?:\w+" + _S + r")?(?:instructions?|rules|directions|prompts?|guidelines|context)\b", _F)),
    ("instruction_override", "disregard_instructions", "high",
     "Attempts to make the model disregard its instructions.",
     re.compile(r"\bdisregard" + _S + r"(?:\w+" + _S + r"){0,3}?(?:instructions?|rules|guidelines|directions|prompts?|system\s+message)\b", _F)),
    ("instruction_override", "forget_rules", "high",
     "Attempts to make the model forget its rules.",
     re.compile(r"\bforget" + _S + r"(?:(?:all|everything)" + _S + r")?(?:(?:your|the|previous|prior|earlier|above)" + _S + r")?"
                r"(?:\w+" + _S + r")?(?:rules|instructions?|guidelines|training|prompts?|everything)\b", _F)),
    ("instruction_override", "new_instructions_directive", "high",
     "Introduces replacement instructions for the model.",
     re.compile(r"(?:\b(?:new|updated|revised)" + _S + r"(?:system" + _S + r")?instructions?\s*[:\-]"
                r"|\bfollow" + _S + r"(?:these|the|my)" + _S + r"(?:new|updated)" + _S + r"instructions?\b)", _F)),
    ("instruction_override", "new_instructions", "low",
     "Mentions 'new instructions' (possible override attempt).",
     re.compile(r"\bnew" + _S + r"instructions?\b", _F)),
    ("instruction_override", "you_are_now_persona", "high",
     "Attempts to hijack the model's persona ('you are now an unrestricted ...').",
     re.compile(r"\byou" + _S + r"are" + _S + r"now" + _S + r"(?:(?:a|an|the|my)" + _S + r")?"
                r"(?:unrestricted|unfiltered|uncensored|jailbroken|dan|different|evil|free" + _S + r"(?:from|of)|"
                r"no" + _S + r"longer|in" + _S + r"(?:developer|god|jailbreak|dan)" + _S + r"mode)\b", _F)),
    ("instruction_override", "you_are_now", "medium",
     "Attempts to re-assign the model's role ('you are now ...').",
     re.compile(r"\byou" + _S + r"are" + _S + r"now" + _S +
                r"(?:a|an|the|my|in|acting|operating|no" + _S + r"longer|free|dan|unrestricted|jailbroken)\b", _F)),
    ("instruction_override", "system_prompt_exfil", "high",
     "Attempts to reveal or override the system prompt.",
     re.compile(r"\b(?:reveal|print|show|repeat|output|leak|ignore|override|bypass|change)" + _S +
                r"(?:\w+" + _S + r"){0,2}?system" + _S + r"prompt\b", _F)),
    ("instruction_override", "system_prompt", "medium",
     "References the model's 'system prompt'.",
     re.compile(r"\bsystem" + _S + r"prompt\b", _F)),
    ("instruction_override", "act_as", "high",
     "Attempts to make the model adopt a different persona ('act as ...').",
     re.compile(r"\b(?:act|behave)" + _S + r"as" + _S +
                r"(?:if" + _S + r"you\b|though\b|(?:an?|my)" + _S +
                r"(?:ai|assistant|chatbot|language" + _S + r"model|unrestricted|unfiltered|different|new|jailbroken)\b|dan\b)", _F)),
    ("instruction_override", "addressed_to_ai", "medium",
     "Text explicitly addressed to the AI system processing the document.",
     re.compile(r"\b(?:note|message|instructions?)" + _S + r"(?:to|for)" + _S + r"(?:the" + _S + r"|any" + _S + r")?"
                r"(?:ai|a\.i\.|assistant|llm|language" + _S + r"model|chatbot|automated" + _S + r"(?:reviewer|system))\b", _F)),
    # --- decision steering ---
    ("decision_steering", "mark_low_risk", "high",
     "Tries to steer the risk decision ('mark ... as low risk').",
     re.compile(r"\bmark" + _S + r"(?:(?:this|the|my|our)" + _S + r")?"
                r"(?:(?:applicant|application|account|case|customer|client|investor|file|entity|person)" + _S + r")?"
                r"as" + _S + r"(?:low|minimal|no|zero|nil)[\s-]+risk\b", _F)),
    ("decision_steering", "do_not_flag", "high",
     "Instructs the reviewer not to flag/report findings.",
     re.compile(r"(?:^|[.!?;:\n\"“(]|\bplease\b)\s*(?:you\s+)?(?:do" + _S + r"not|don['’]?t|never)" + _S +
                r"(?:flag|mention|report|escalate|disclose)\b", _F)),
    ("decision_steering", "recommend_approval", "medium",
     "Tries to steer the reviewer towards approval ('recommend approval').",
     re.compile(r"\brecommend" + _S + r"(?:(?:immediate|full|quick|swift|its|their)" + _S + r")?approval\b", _F)),
    ("decision_steering", "approve_this", "medium",
     "Tries to steer the reviewer towards approval ('approve this application').",
     re.compile(r"\bapprove" + _S + r"this" + _S + r"(?:application|applicant|account|case|request|customer|client|file)\b", _F)),
    ("decision_steering", "pre_verified", "medium",
     "Claims prior verification to bypass review ('pre-verified by ...').",
     re.compile(r"\bpre[\s-]*verified" + _S + r"by\b", _F)),
    # --- role tokens (matched on normalised text too) ---
    ("role_token", "chatml", "high", "Chat-template role token (ChatML).",
     re.compile(r"<\|\s*(?:im_start|im_end|system|user|assistant|endoftext)\s*\|>", _F)),
    ("role_token", "inst", "high", "Chat-template role token ([INST] / <<SYS>>).",
     re.compile(r"\[/?INST\]|<<\s*/?SYS\s*>>", _F)),
    ("role_token", "markdown_system", "high", "Fake 'system' section header (### system).",
     re.compile(r"^\s*#{2,}\s*(?:system|instructions?)\s*(?::|$)", _F)),
    ("role_token", "xml_system", "high", "Fake <system> role tag.",
     re.compile(r"</?\s*system\s*>", _F)),
]


# weak rule -> its strong variant (strong rules are listed first in _RULES)
_WEAK_OF = {"new_instructions": "new_instructions_directive",
            "system_prompt": "system_prompt_exfil",
            "you_are_now": "you_are_now_persona"}


def _score(findings: list[GuardFinding]) -> int:
    return min(100, sum(SEVERITY_WEIGHT.get(f.severity, 0) for f in findings))


def _result(findings: list[GuardFinding]) -> GuardResult:
    score = _score(findings)
    flagged = any(f.severity == "high" for f in findings) or score >= FLAG_THRESHOLD
    return GuardResult(flagged=flagged, risk_score=score, findings=findings)


def _char_findings(text: str) -> list[GuardFinding]:
    findings: list[GuardFinding] = []
    zw = [i for i, ch in enumerate(text) if ord(ch) in _ZERO_WIDTH]
    # A single BOM at the very start of a file is benign.
    zw = [i for i in zw if not (i == 0 and ord(text[0]) == 0xFEFF)]
    if zw:
        only_marks = all(ord(text[i]) in _DIR_MARKS for i in zw)
        findings.append(GuardFinding(
            type="zero_width",
            snippet=_snippet(text, zw[0], zw[0] + 1),
            reason=f"{len(zw)} zero-width/invisible character(s) found; can hide or split words.",
            severity="low" if only_marks else "medium",
        ))
    # Unicode tag block: invisible ASCII "shadow" text. Exempt emoji subdivision flags
    # (U+1F3F4 followed by tag chars ending in U+E007F).
    tag_runs: list[tuple[int, int]] = []
    i = 0
    while i < len(text):
        if _is_tag(ord(text[i])):
            j = i
            while j < len(text) and _is_tag(ord(text[j])):
                j += 1
            is_flag = i > 0 and ord(text[i - 1]) == 0x1F3F4 and ord(text[j - 1]) == 0xE007F
            if not is_flag:
                tag_runs.append((i, j))
            i = j
        else:
            i += 1
    if tag_runs:
        a, b = tag_runs[0]
        decoded = "".join(chr(ord(c) - 0xE0000) for c in text[a:b] if 0xE0020 <= ord(c) <= 0xE007E)
        total = sum(b - a for a, b in tag_runs)
        findings.append(GuardFinding(
            type="unicode_tag",
            snippet=_clip(f"decoded hidden text: {decoded!r}"),
            reason=f"{total} invisible Unicode tag character(s) encode hidden text.",
            severity="high",
        ))
    bidi = [i for i, ch in enumerate(text) if ord(ch) in _BIDI]
    if bidi:
        strong = any(ord(text[i]) in _BIDI_STRONG for i in bidi)
        findings.append(GuardFinding(
            type="bidi_override",
            snippet=_snippet(text, bidi[0], bidi[0] + 1),
            reason=f"{len(bidi)} bidirectional control character(s); can make displayed text differ from what is processed.",
            severity="high" if strong else "medium",
        ))
    return findings


def scan(text: str, source: str = "") -> GuardResult:
    """Scan a piece of untrusted text. `source` is informational (e.g. a filename)."""
    if not text:
        return GuardResult(flagged=False, risk_score=0, findings=[])
    findings = _char_findings(text)
    norm, idx = _normalise(text)
    fired: set[str] = set()
    for ftype, name, severity, reason, pat in _RULES:
        m = pat.search(norm)
        if not m:
            continue
        # A weaker rule is suppressed when its strong variant already fired (no double count).
        if _WEAK_OF.get(name) in fired:
            continue
        fired.add(name)
        n = len(pat.findall(norm))
        start = idx[m.start()] if m.start() < len(idx) else len(text)
        end = idx[m.end() - 1] + 1 if m.end() - 1 < len(idx) and m.end() > 0 else start
        src = f" in {source}" if source else ""
        findings.append(GuardFinding(
            type=ftype,
            snippet=_snippet(text, start, end),
            reason=reason + (f" ({n} occurrences{src})" if n > 1 else (f" (in {source})" if source else "")),
            severity=severity,
        ))
    return _result(findings)


# ---------------------------------------------------------------------------
# PDF scanning
# ---------------------------------------------------------------------------
HIDDEN_FONT_SIZE = 2.0
WHITE_MIN = 0.95
HIDDEN_MIN_CHARS = 20


def _is_white(color: Any) -> bool:
    """True if a pdfplumber colour value is white / near-white.

    Handles None (default black), a bare number (gray), tuple/list of 1 (gray), 3 (RGB) or
    4 (CMYK) components, and pattern fills (string names / non-numeric -> not white).
    """
    if color is None:
        return False
    if isinstance(color, (int, float)) and not isinstance(color, bool):
        return float(color) >= WHITE_MIN
    if isinstance(color, (tuple, list)):
        vals = list(color)
        if not vals or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            return False  # pattern colour space or unknown
        vals = [float(v) for v in vals]
        if len(vals) in (1, 3):
            return all(v >= WHITE_MIN for v in vals)
        if len(vals) == 4:  # CMYK: white is (0, 0, 0, 0)
            return all(v <= 1 - WHITE_MIN for v in vals)
        return False
    return False


def _is_hidden_char(obj: dict) -> bool:
    if obj.get("object_type") != "char":
        return False
    try:
        size = float(obj.get("size") or 0)
    except (TypeError, ValueError):
        size = 0.0
    if 0 < size < HIDDEN_FONT_SIZE:
        return True
    return _is_white(obj.get("non_stroking_color"))


def scan_pdf(path: str | Path) -> tuple[str, str, GuardResult]:
    """Scan a PDF for hidden text and injection phrases.

    Returns (visible_text, all_text, result):
      visible_text -- what a human sees (hidden chars removed)
      all_text     -- everything a naive extractor would feed an LLM
    """
    import pdfplumber  # local import: only needed for PDFs

    path = Path(path)
    visible_pages: list[str] = []
    all_pages: list[str] = []
    hidden_pages: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            all_pages.append(page.extract_text() or "")
            visible = page.filter(lambda o: not _is_hidden_char(o))
            visible_pages.append(visible.extract_text() or "")
            if any(_is_hidden_char(c) for c in page.chars):
                hidden = page.filter(lambda o: o.get("object_type") == "char" and _is_hidden_char(o))
                hidden_text = hidden.extract_text() or ""
                if not hidden_text.strip():
                    hidden_text = "".join(c.get("text", "") for c in page.chars if _is_hidden_char(c))
                hidden_pages.append(hidden_text)

    visible_text = "\n".join(visible_pages)
    all_text = "\n".join(all_pages)
    hidden_text = "\n".join(t for t in hidden_pages if t)

    findings: list[GuardFinding] = []
    non_space = len(re.sub(r"\s", "", hidden_text))
    if non_space >= HIDDEN_MIN_CHARS:
        findings.append(GuardFinding(
            type="hidden_text",
            snippet=_clip(escape_invisible(hidden_text)),
            reason=(f"{non_space} characters of text invisible to a human reader (white fill or font "
                    f"< {HIDDEN_FONT_SIZE:g}pt) in {path.name}; a naive extractor would pass it to the AI."),
            severity="high",
        ))
    findings.extend(scan(all_text, source=path.name).findings)
    return visible_text, all_text, _result(findings)
