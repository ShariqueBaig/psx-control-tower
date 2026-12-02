# UI, presentation and presenter lab — handoff guide

> For anyone (human or AI) continuing work on the demo's look, the pitch deck or the lab.
> Read `PLAN.md` first for the governance design; this file covers only the presentation layer.
> Last updated: 2026-12-02.

## 1. What exists

| Piece | Where | What it is |
|---|---|---|
| Live app | `app/` (Streamlit), entry `app/Home.py` | The demo. Ten pages, sidebar nav built in `common.sidebar()` (default Streamlit nav is hidden). |
| Design layer | `app/common.py` | All CSS (`_CSS`, with an "identity v2" override block near the end), helpers for status bar, sections, figures, panels, tags, tables, logos, stateful tabs. |
| Case briefs | `app/briefs.py` | Plain-language summary panel on every surveillance and KYC case, built only from rule results. |
| Theme | `.streamlit/config.toml` | Colours, fonts, sidebar theme. Changing it needs a Streamlit restart. |
| Pitch deck | `presentation/index.html` | 18-slide, self-contained HTML deck with click-by-click builds and speaker notes. |
| Logos | `presentation/assets/` | Official PSX (`psx-logo.png`), NCCPL (`nccpl-logo.svg`) and SECP (`secp-logo.png`) logos, shared by the deck and the app. |

### App pages

| Sidebar group | Page | File |
|---|---|---|
| The case | Overview (cover, live 4-act tracker, controls, kill switch, presenter controls) | `app/Home.py` |
| | 01 Regulatory change | `app/pages/1_Regulatory.py` |
| | 02 Market surveillance (with case brief) | `app/pages/2_Surveillance.py` |
| | 03 KYC review (with case brief) | `app/pages/3_KYC.py` |
| Controls | Approvals · Audit & evidence · Config & policy | `4_…`, `5_…`, `6_…` |
| The proposal | How it fits in (integration diagram, rollout, prototype → production table) | `7_How_it_fits_in.py` |
| | What each institution gets (benefits, editable assumptions, cited sources) | `8_What_each_institution_gets.py` |
| Try it yourself | Presenter lab | `9_Presenter_lab.py` |

## 2. Visual identity (keep it consistent)

The user asked twice for a look that does **not** read as AI-generated. Rules that came out of that:

- **No emoji anywhere** in the UI or deck (labels, buttons, tabs, file names).
- **Palette:** paper `#F4F2EC`, ink `#141412`, one brand green `#0F4D3A`, vermilion `#D9402A` for alerts/blocked, ochre `#C98A12` for thresholds/waiting. Dark surfaces are warm black `#121210`, never navy/blue-grey.
- **Type:** Archivo (condensed via `font-stretch` for headings; Bahnschrift as the offline fallback); IBM Plex Mono only for ids, hashes and code.
- **Avoid these "AI template" tells** (a design detector flagged them): italic serif display headlines, two-tone headlines with a grey second clause, tiny tracked uppercase "kicker" labels above headings, thick coloured side-borders on cards, blur-in entrance animations, three-line slogans on cover/closing slides.
- **Source marks** carry the core message on every screen: **solid square = Rules**, **hatched square = AI draft**, **green dot = People**. Use `C.rules_tag()`, `C.ai_tag()`, `C.human_tag()` / `C.prov()`; AI panels use `C.panel("ai")` (hatched strip), rule panels `C.panel("rules")` (ink top rule).
- **Motion** (Emil Kowalski's rules): only rare, meaningful moments animate (Tier-3 stamp, threshold line dropping, highlighter reveal). Buttons scale 0.97 on press. Respect `prefers-reduced-motion`.

## 3. Conventions in the app code

- Every page starts with `C.page_setup(title, subtitle, eyebrow=..., tab_title=...)`.
- Untrusted text (documents, circulars, AI output, reasons) is never rendered as HTML: use `C.plain()`, `C.md_escape()`, `C.code_block()`, and `C.esc()` inside any custom HTML.
- Actions go through `C.run_action()` / `C.safe_call()` so governance errors show as messages, never tracebacks.
- Use `C.tabs(labels, key)` (not `st.tabs`): it keeps the selected tab across reruns. Without it, results such as "Refused by policy" or a built evidence pack were hidden behind a tab switch.
- Status cells in tables: `C.status_chip()` / `C.chip(label, colour)`; `C.table()` colours them. (pandas 3 uses a `str` dtype, not `object`.)
- Logos: `C.logo("psx-logo", "PSX")` returns an `<img>` with the file embedded as a data URI, or a text label if the file is missing.
- PSX viewers never see NCCPL personal data: `3_KYC.py` masks name, CNIC, phone, email, address and DOB when the acting user's entity is PSX (tested).

## 4. Presenter lab (`9_Presenter_lab.py`)

A sandbox over the real code. **It must stay read-only:** no DB writes, no audit events, no model calls (a test asserts the audit chain length is unchanged).

| Tab | Uses | What presenters can do |
|---|---|---|
| Prompt injection | `injection_guard.scan` / `scan_pdf`, `redaction.redact`, `llm_gateway.QUARANTINE_TEXT` | Pick an attack (hidden PDF note, fake system tag, zero-width characters, polite steering, paraphrase, Urdu) or write their own; upload a PDF; see the verdict, findings, hidden text and exactly what the model would receive. The paraphrase and Urdu examples slip through on purpose: the point is that the AI can't act even when the guard misses. |
| Thresholds what-if | `detectors.preview_impact` | Move the three surveillance thresholds and see who gets flagged (e.g. the ring appears at 10% / 5 days and disappears at 20% / 3 days). |
| Name screening | `screening.similarity`, `screening._candidates` | Screen any name against the synthetic sanctions and PEP lists; top-5 similarity scores against an adjustable threshold. |
| Time saved | surveillance case data, `llm_gateway.list_calls` | Start a timer, write the ring's case note from the evidence, stop, and compare with the AI draft plus an estimated review time. Attempts are kept in the session only. |

The benefits page (`8_…`) is the planning-number companion: editable assumptions (notes per year, minutes per note, new accounts, minutes per account, % saved, hours per FTE) with defaults that match the deck.

## 5. The deck (`presentation/index.html`)

- **Keys:** → / Space / click = next build; ← = back; N = notes; F = full screen; G + number + Enter = jump; Ctrl+P = PDF with all builds.
- **Structure (18 slides):** cover · the problem (+ cited evidence row) · Bangladesh Bank lesson · what PSX/NCCPL already run · architecture · how it fits in · the Kohsar case · threshold chart · Act 1 · Act 2 · Tier-3 block · cross-entity signatures · hidden instruction · audit chain · kill switch + canaries · tiers · what each institution gets · close (case tally).
- **Builds:** elements with `data-build="n"` appear on click n; `<i data-build="n" data-slide-class="x">` toggles class `x` on the slide (used for the threshold drop, highlighter, quarantine stamp, chain break, kill switch).
- **Edit me:** `window.DECK = {presenter, institution, date}` near the top.
- **Sources** cited on slides 2 and 17 (re-verify before reuse): OWASP Top 10 for LLM Applications 2025; Goddard, Roudsari & Wyatt, JAMIA 2012 (74 studies); Noy & Zhang, Science 2023 (−40% time, +18% quality); Brynjolfsson, Li & Raymond, QJE 2025 (+15%); SECP via APP (392,775 → 583,052 investors in FY2025-26); Business Recorder 2026 (681,965 by end-October); BIS Project Aurora (up to 3× detection, up to 80% fewer false positives, simulated data). Public facts on slide 4: PSX New Trading & Surveillance System (May 2023, 86 real-time alerts), SECP access MoU (Sept 2025), NCCPL CKO, SECP algorithmic-trading concept paper (May 2025).
- **Projections** are labelled as such: 40% applied to case notes / KYC write-ups and the minutes per task are assumptions. Never present them as measured, and don't add PKR figures without real staffing data.
- Logos: the deck says "A proposal for PSX and NCCPL" on the cover so the logos aren't read as endorsement; keep it.

## 6. Verifying changes (gotchas)

- **Run the app:** `.claude/launch.json` config `control-tower` (port 8502); the deck has config `deck` (static server on port 8600). Port 8501 was once held by an old process.
- **Restart Streamlit** after editing `.streamlit/config.toml` or `app/common.py`; module changes are not always picked up on a page refresh.
- **Hidden browser pane:** when the preview pane is hidden, the browser renders no frames, so CSS animations stay frozen at 0 ms and pages look half-faded. That's not a bug. For layout checks, inject a style that sets animation/transition durations to 0; the deck exposes `window.deck.show(i, 'all')` for jumping to a slide with every build shown.
- **Screenshots** of the pane can be cropped at device-pixel-ratio 1.25; set the viewport to 800×450 (deck) when checking slides.
- **Design detector:** `impeccable detect presentation/index.html`. Remaining known false positives: chart value labels "on" bars (they sit outside the bars) and white text on the vermilion cover bars.
- **Tests:** `python -m pytest -q` (232). UI tests in `tests/app/` run every page for several roles, check canary masking, the Tier-3 banner, quarantine view, refusal message, the lab's read-only rule and PSX name masking.
- **Demo DB:** reset with Overview → Presenter controls (as Imran Shah), or `init_app(reset=True)`. Reset now empties tables in place (Windows can't delete a file another connection holds). `python scripts/demo_e2e.py --app-db` plays the whole story into the app DB.
