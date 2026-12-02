"""What each institution gets: benefits per entity with cited sources and editable, clearly labelled assumptions."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import common as C  # noqa: E402

user = C.page_setup("What each institution gets, and roughly how much.",
                    "Measured effects from published studies, applied to assumptions you can change below. "
                    "The pilot's job is to replace every assumption with a measurement.",
                    eyebrow="The proposal · Benefits", tab_title="What each institution gets")

SAVING_STUDY = 40          # Noy & Zhang, Science 2023: -40% time on professional writing tasks
NEW_ACCOUNTS_FY26 = 190_277  # SECP via APP: 392,775 (1 Jul 2025) -> 583,052 (30 Jun 2026)

# ------------------------------------------------------------------ assumptions (editable)
with st.expander("Assumptions behind the projections (change them live)", expanded=False):
    a1, a2, a3 = st.columns(3)
    notes = a1.number_input("PSX case notes per year", min_value=0, value=1000, step=100,
                            help="Not public. 1,000 is a round planning figure; replace with PSX's own count.")
    note_min = a1.number_input("Minutes to write one case note today", min_value=0, value=60, step=5,
                               help="Assumption, to be measured in the pilot's shadow phase.")
    accounts = a2.number_input("New investor accounts per year", min_value=0, value=NEW_ACCOUNTS_FY26, step=1000,
                               help="FY2025-26 figure from SECP (190,277 new accounts).")
    kyc_min = a2.number_input("Minutes of KYC write-up per new account", min_value=0, value=10, step=1,
                              help="Assumption, to be measured in the pilot.")
    saving = a3.slider("Time saved on drafting (%)", 0, 60, SAVING_STUDY,
                       help="40% is the measured effect for professional writing (Noy & Zhang, Science 2023).")
    fte_h = a3.number_input("Working hours per full-time person per year", min_value=1000, value=1900, step=50)

psx_h = notes * note_min / 60 * saving / 100
kyc_h = accounts * kyc_min / 60 * saving / 100
kyc_fte = kyc_h / fte_h if fte_h else 0

PSX, NCCPL, SECP = (C.logo("psx-logo", "PSX"), C.logo("nccpl-logo", "NCCPL"), C.logo("secp-logo", "SECP"))
ref = lambda n: f"<span class='ct-ref'>[{n}]</span>"  # noqa: E731

c1, c2, c3 = st.columns(3, gap="large")
with c1:
    C.html_block(
        f"<div class='ct-ent'><div class='ct-eh'>{PSX}<b>Pakistan Stock Exchange</b></div>"
        "<div class='ct-role'>Market surveillance and regulatory change</div><ul>"
        "<li>Case notes drafted for every alert; analysts review instead of writing from scratch</li>"
        "<li>New circulars mapped to thresholds in minutes, every quote checked</li>"
        "<li>The impact of a threshold change is visible before anyone signs</li></ul>"
        f"<div class='ct-proj'><div class='ct-k'>Projection · analyst writing time back</div>"
        f"<div class='ct-v'>≈ {psx_h:,.0f} hours / year</div>"
        f"<p>{notes:,} notes × {note_min} min × {saving}% saved.{ref(1)} A field study of 5,172 agents found "
        f"+15% productivity with an AI assistant.{ref(2)}</p></div></div>")
with c2:
    C.html_block(
        f"<div class='ct-ent'><div class='ct-eh'>{NCCPL}<b>National Clearing Company</b></div>"
        "<div class='ct-role'>KYC, onboarding and re-review</div><ul>"
        f"<li>190,277 new investor accounts in FY2025-26, up 48%;{ref(3)} 681,965 investors by October 2026{ref(4)}</li>"
        "<li>Every document scanned; hidden instructions quarantined before any model reads them</li>"
        "<li>Personal data stays at NCCPL; PSX sees only link codes</li></ul>"
        f"<div class='ct-proj'><div class='ct-k'>Projection · reviewer time back</div>"
        f"<div class='ct-v'>≈ {kyc_h:,.0f} hours / year</div>"
        f"<p>about {kyc_fte:.1f} full-time reviewers: {accounts:,} accounts × {kyc_min} min × {saving}% saved,{ref(1)} "
        f"at {fte_h:,} hours a year.</p></div></div>")
with c3:
    C.html_block(
        f"<div class='ct-ent'><div class='ct-eh'>{SECP}<b>Securities &amp; Exchange Commission</b></div>"
        "<div class='ct-role'>Supervision</div><ul>"
        "<li>An evidence pack per case: circular, threshold version, every signature with its reason</li>"
        "<li>A chain check that shows if any record was changed afterwards</li>"
        f"<li>Controls mapped to the OWASP Top 10 for LLM Applications{ref(6)}</li></ul>"
        "<div class='ct-proj'><div class='ct-k'>Built into the design, not projected</div>"
        "<div class='ct-v'>100%</div>"
        "<p>of consequential actions carry two named signatures or are blocked. In the demo story: 7 of 7 "
        "signed; both attacks caught and logged.</p></div></div>")

C.html_block(
    "<div class='ct-joint'><div class='ct-v'>up to 3×</div><p>Linking data across institutions finds more: the "
    "BIS's Project Aurora detected up to 3 times more laundering schemes and cut false positives by up to 80% "
    f"versus siloed rules, on simulated data.{ref(5)} The PSX–NCCPL link service is a small, privacy-preserving "
    "step in that direction.</p></div>")

C.section("Sources", eyebrow="Checked December 2026")
st.markdown(
    "1. Noy & Zhang, *Experimental evidence on the productivity effects of generative AI*, Science 381 (2023): "
    "time −40%, quality +18%. [doi:10.1126/science.adh2586](https://www.science.org/doi/10.1126/science.adh2586)\n"
    "2. Brynjolfsson, Li & Raymond, *Generative AI at Work*, Quarterly Journal of Economics 140(2), 2025. "
    "[academic.oup.com](https://academic.oup.com/qje/article/140/2/889/7990658)\n"
    "3. SECP press release via APP: investors 392,775 (1 Jul 2025) → 583,052 (30 Jun 2026). "
    "[app.com.pk](https://www.app.com.pk/business/stock-market-investor-accounts-record-historic-48-growth/)\n"
    "4. Business Recorder, 2026: investor base 681,965 at end of October. "
    "[brecorder.com](https://www.brecorder.com/news/40447476)\n"
    "5. BIS Innovation Hub, Project Aurora, phase 1. [bis.org/project/aurora](https://www.bis.org/project/aurora)\n"
    "6. OWASP Gen AI Security Project, Top 10 for LLM Applications 2025. "
    "[genai.owasp.org](https://genai.owasp.org/llm-top-10/)")
st.caption("Applying the measured 40% to case notes and KYC write-ups, and the minutes per task, are assumptions. "
           "PSX's case volume is not public; 1,000 is a planning figure. No PKR savings are shown because staffing "
           "costs are not public.")
