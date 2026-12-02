"""How it fits in: read-only feeds from existing PSX / NCCPL / SECP sources, drafts and requests out to existing teams."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402

user = C.page_setup("Fits around what's already there: read-only in, requests out.",
                    "The Control Tower reads exports from systems PSX and NCCPL already run. Its only output is drafts "
                    "and approval requests to the teams who already do this work. Nothing is written back.",
                    eyebrow="The proposal · How it fits in", tab_title="How it fits in")

PSX, NCCPL, SECP = (C.logo("psx-logo", "PSX"), C.logo("nccpl-logo", "NCCPL"), C.logo("secp-logo", "SECP"))

C.html_block(
    "<div class='ct-intg'>"
    "<div class='ct-stack'><div class='ct-eyebrow'>Existing systems · unchanged</div>"
    f"<div class='ct-sys'>{PSX}<b>Trading &amp; Surveillance System</b><span>alerts and trade records, read-only export</span></div>"
    f"<div class='ct-sys'>{NCCPL}<b>Centralized KYC (CKO)</b><span>KYC records and documents, read-only</span></div>"
    f"<div class='ct-sys'>{NCCPL}<b>Investor link data</b><span>shares only cluster ids and reason codes</span></div>"
    f"<div class='ct-sys'>{SECP}<b>Circulars and notices</b><span>public text, scanned before use</span></div></div>"
    "<div class='ct-pipe'><i>→</i>read<br>only</div>"
    "<div class='ct-hub'><div class='ct-k'>Control Tower · on premises</div><h3>Governance core + 3 AI agents</h3>"
    "<p>Runs inside the institutions' own network. A self-hosted model keeps data in Pakistan; redaction stays on "
    "either way.</p><p style='color:#B9B5A9'>Risk tiers, maker–checker, injection guard, kill switch, hash-chained "
    "audit, canary tests.</p></div>"
    "<div class='ct-pipe'><i>→</i>drafts &amp;<br>requests</div>"
    "<div class='ct-stack'><div class='ct-eyebrow'>Existing teams · same workflow</div>"
    "<div class='ct-team'><b>PSX surveillance &amp; compliance</b><span>review AI drafts, sign decisions</span></div>"
    "<div class='ct-team'><b>NCCPL KYC</b><span>reviews flagged files, opens EDD</span></div>"
    "<div class='ct-team'><b>Risk and IT security</b><span>kill switch, canary results</span></div>"
    "<div class='ct-team'><b>SECP</b><span>receives evidence packs</span></div></div>"
    "</div>"
    "<div class='ct-nowrite'>No write path into trading, KYC or settlement systems. Anything touching money is "
    "blocked by design (Tier 3).</div>")

C.section("Rollout", eyebrow="Proposed · each phase can be switched off with the kill switch")
p1, p2, p3 = st.columns(3, gap="large")
for col, (k, h, body) in zip((p1, p2, p3), (
        ("Phase 1 · shadow", "Drafts run alongside analysts",
         "Nobody acts on them yet. Compare draft quality and time against today's notes."),
        ("Phase 2 · assist", "Analysts work from the drafts",
         "Maker–checker and the audit chain go live on one alert family."),
        ("Phase 3 · extend", "KYC and circular analysis",
         "Real sign-in (SSO, MFA) and an external anchor for the audit chain."))):
    with col:
        C.html_block(f"<div class='ct-ent'><div class='ct-eyebrow'>{C.esc(k)}</div>"
                     f"<div class='ct-section' style='margin:4px 0 6px 0'><div class='ct-h'>{C.esc(h)}</div></div>"
                     f"<div class='ct-muted'>{C.esc(body)}</div></div>")

C.section("From prototype to production", eyebrow="What changes, module by module",
          note="Only the data feeds and the model endpoint change. The governance core (tiers, approvals, audit, "
               "guard, kill switch) is the same code in both.")
C.table([
    {"part": "Market data", "in the prototype": "data_access.py reads synthetic CSVs",
     "in production": "read-only export from the PSX surveillance system (alerts, trades)", "access": "read only"},
    {"part": "Account links", "in the prototype": "link_service.py over synthetic investors",
     "in production": "NCCPL link service: cluster ids + reason codes, no personal data to PSX", "access": "read only"},
    {"part": "KYC documents", "in the prototype": "synthetic PDFs in data/docs",
     "in production": "CKO document store", "access": "read only"},
    {"part": "Circulars", "in the prototype": "fictional markdown circulars",
     "in production": "SECP circulars and notices (public)", "access": "read only"},
    {"part": "Model", "in the prototype": "offline mock or OpenRouter",
     "in production": "self-hosted model inside the network", "access": "no outbound data"},
    {"part": "People and sign-in", "in the prototype": "demo switcher",
     "in production": "SSO + MFA with directory roles", "access": "identity only"},
    {"part": "Decisions and audit", "in the prototype": "SQLite with a SHA-256 chain",
     "in production": "same chain, anchored outside the system (WORM / published hash)", "access": "own store only"},
])
st.caption("Proposed integration points. Exact interfaces depend on PSX and NCCPL systems, which this prototype "
           "has not seen. All data in the demo is synthetic.")
