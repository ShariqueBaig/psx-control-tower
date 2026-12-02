# Rule-to-Enforcement Control Tower — Working Plan

> **Living document.** Read this first when resuming. Update the **Status board** and **Session log** at the end of every work session.
> Last updated: 2026-12-02 (session 4: case briefs, presenter lab, docs refresh). UI / deck / lab details: `docs/UI_AND_PRESENTATION.md`.

---

## 1. What we are building (one paragraph)

A demo platform for **PSX** (Pakistan Stock Exchange) and **NCCPL** (National Clearing Company of Pakistan) that shows AI-assisted workflows where **the AI can read, analyse and draft — but never act**. Every consequential step passes through humans (maker-checker for high-risk), every step is recorded in a tamper-evident audit log, and the AI has zero credentials to move money or change records. Three AI agents share one governance core and are chained into one story:

```
#4 Regulatory Analyser ──► #2 Market Surveillance (PSX) ──► #1 KYC Re-review (NCCPL)
 circular → proposes          new thresholds flag a           linked accounts re-checked;
 config changes (Tier 2)      trading ring; AI drafts case    one doc carries a prompt-injection attack
                     └──────────── all through the SHARED GOVERNANCE CORE ───────────┘
 risk tiers · approval queue · maker-checker · hash-chained audit · versioned config ·
 PII redaction · injection guard · kill switch · canary checks · model gateway (OpenRouter / mock)
```

Build-depth priority (user's ranking): **#2 Surveillance (deepest) > #1 KYC > #4 Regulatory (thin)**. Demo order: 4 → 2 → 1 → audit.

## 2. Design principles (non-negotiable — check every change against these)

1. **Deterministic rules detect & score; the LLM only explains/drafts.** If the LLM fails or is tricked, detection and scoring still work.
2. **AI never executes.** AI agents (`agent:*` actors) can only *file* approval requests. Effects run only after required human approvals.
3. **Risk tiers** (from `config/policy.yaml`):
   | Tier | Meaning | Human sign-offs |
   |---|---|---|
   | 0 | Read / analyse | none (logged) |
   | 1 | Draft / low-impact decision | 1 human |
   | 2 | Consequential | 2 **distinct** humans (maker + checker). If a human files the request, filing counts as the maker sign-off |
   | 3 | Money / settlement / margin | **Prohibited in this system** — request is blocked and logged; do it manually in source system |
4. **Approver ≠ requester**, reason text mandatory (≥ 15 chars), role must be in the action's `approver_roles`.
5. **Everything is audited** in a SHA-256 hash chain; `verify_chain()` detects edits.
6. **Untrusted content** (uploaded docs, circulars) is scanned by the injection guard; flagged content is **quarantined and never sent to the LLM**.
7. **PII redaction** before any LLM call. Demo uses **synthetic data only**. Production note: self-hosted model for data residency.
8. **Kill switch**: disabling AI is instant (any sys_admin/risk_officer); **re-enabling requires Tier-2 approval**. With AI off, the workflows fall back to manual mode.
9. **Canaries**: the system plants known-bad requests; approving one = `canary_failed` (automation-bias detection). Canaries are invisible to reviewers (only auditor/sys_admin see them).
10. **Config is governed**: thresholds live in a versioned registry; changes require Tier-2 approval. (This is what Dify / business users will "manipulate" later.)
11. **Cross-entity minimisation**: PSX surveillance gets only *link clusters + reason codes* from the NCCPL-side link service, never PII.

## 3. Tech stack & environment

| Item | Choice |
|---|---|
| Language | Python 3.12 |
| Virtual env | `%USERPROFILE%\.venvs\ctower` (kept **outside OneDrive** to avoid syncing thousands of files) |
| UI | Streamlit multipage (`app/Home.py`), role switcher in sidebar simulates login (prod = SSO + MFA) |
| DB | SQLite. Default path `%LOCALAPPDATA%\ctower\ctower.db` (outside OneDrive — OneDrive locks SQLite files). Override with env `CTOWER_DB` |
| LLM | OpenRouter (`OPENROUTER_API_KEY` in `.env`). `CTOWER_LLM_MODE=auto` → live if key present else **mock** (deterministic, demo-safe). Primary/fallback models via env |
| PDFs | reportlab (generate), pdfplumber (extract + detect hidden white/tiny text) |
| Tests | pytest |

Run commands (PowerShell, from project root):
```powershell
& "$env:USERPROFILE\.venvs\ctower\Scripts\Activate.ps1"
python scripts/generate_synthetic_data.py     # regenerate synthetic data + PDFs
python -m pytest -q                           # tests
python scripts/demo_e2e.py                    # headless run of the whole demo story
streamlit run app/Home.py                     # the demo UI
```

## 4. Repository layout

```
PSX kaam/
  PLAN.md  CLAUDE.md  README.md  requirements.txt  .env.example
  config/
    policy.yaml            # tiers, roles, action → tier/approver roles
    seed_config.yaml       # v1 thresholds (config registry seed)
  ctower/
    bootstrap.py           # init_app(): init db, seed config, import modules (registers handlers)
    core/
      db.py                # [orchestrator] schema, connect, ids, json helpers
      audit.py             # [orchestrator] hash-chained audit log
      users.py policy.py approvals.py config_registry.py system.py canary.py evidence.py   # [Agent A]
      llm_gateway.py redaction.py injection_guard.py                                        # [Agent C]
      data_access.py link_service.py                                                        # [Agent B]
    modules/
      surveillance/  detectors.py cases.py service.py          # [Agent D]
      kyc/           documents.py extraction.py screening.py scoring.py service.py   # [Agent E]
      regulatory/    corpus.py analyzer.py service.py          # [Agent F]
  app/  Home.py  common.py (design layer)  briefs.py (case briefs, rules only)
        pages/ 1_Regulatory 2_Surveillance 3_KYC 4_Approvals 5_Audit_and_Evidence 6_Config_and_Policy
               7_How_it_fits_in 8_What_each_institution_gets 9_Presenter_lab   # see docs/UI_AND_PRESENTATION.md
  .streamlit/config.toml   # theme (palette, Archivo font, hidden default nav)
  presentation/ index.html (18-slide pitch deck)  assets/ (official PSX, NCCPL, SECP logos)
  data/
    synthetic/  investors.csv brokers.csv securities.csv trades.csv announcements.csv
                kyc_applications.csv sanctions_list.csv pep_list.csv MANIFEST.md   # [Agent B]
    docs/kyc/<subject_id>/*.pdf                                                    # [Agent B]
    regulatory/procedures/*.md  regulatory/circulars/*.md                          # [Agent B2]
  scripts/ generate_synthetic_data.py  demo_e2e.py
  docs/  GOVERNANCE.md  DEMO_SCRIPT.md  ARCHITECTURE.md  UI_AND_PRESENTATION.md
  tests/ core/ modules/ app/   (232 tests)
```

## 5. Interface contracts (agents must implement exactly these)

### 5.1 `ctower/core/db.py` (done by orchestrator)
`get_db_path()`, `connect()` (Row factory), `init_db()`, `reset_db()`, `now_iso()`, `new_id(prefix)`, `dumps(obj)` (canonical JSON), `loads(s)`, `row_to_dict(row, json_fields)`.
Tables: `audit_log, approval_requests, approval_decisions, config_values, cases, llm_calls, system_state` — see file for columns.

### 5.2 `ctower/core/audit.py` (done by orchestrator)
`append(actor, actor_role, module, event_type, entity_type=None, entity_id=None, payload=None) -> dict`
`verify_chain() -> {"ok", "checked", "first_bad_seq", "reason"}`
`list_events(module=None, entity_type=None, entity_id=None, event_type=None, limit=500) -> list[dict]`
`events_for_entities(refs: list[tuple[str,str]]) -> list[dict]`
Event types (vocabulary): `approval_requested, approval_decision, approval_executed, approval_rejected, execution_failed, action_blocked, canary_planted, canary_failed, canary_passed, config_seeded, config_proposed, config_activated, config_rejected, llm_call, llm_fallback, injection_detected, document_quarantined, case_created, case_updated, kill_switch_toggled, alert_raised, analysis_completed, grounding_check_failed, data_access, policy_loaded, policy_changed, approval_withdrawn`.

### 5.3 Agent A — governance core
- `users.py`: `DEMO_USERS: dict[user_id, {name, role, entity, title}]`, `get_user(uid)`, `list_users()`, `is_agent(actor)`, `AGENT_ACTORS = {"agent:surveillance", "agent:kyc", "agent:regulatory"}` (role `ai_agent`).
  Users: `u_sa1` Ayesha Khan (surveillance_analyst, PSX), `u_sa2` Bilal Ahmed (surveillance_analyst, PSX), `u_sh` Farah Siddiqui (surveillance_head, PSX), `u_ko` Usman Tariq (kyc_officer, NCCPL), `u_kh` Zainab Malik (kyc_head, NCCPL), `u_co` Hamza Qureshi (compliance_officer, PSX), `u_ro` Maryam Javed (risk_officer, NCCPL), `u_sys` Imran Shah (sys_admin, Both), `u_aud` Sara Nadeem (auditor, Both).
- `policy.py`: `load_policy()`, `get_action(action_type)`, `tier_info(tier)`, `required_signoffs(action_type)`, `is_prohibited(action_type)`.
- `approvals.py`:
  - `ProhibitedActionError`, `ApprovalError`
  - `register_handler(action_type, fn)` — fn(request: dict) -> dict result; run when fully approved
  - `register_reject_handler(action_type, fn)`
  - `create_request(*, module, action_type, title, summary, payload, requested_by, requested_by_role, ai_recommendation=None, evidence=None, links=None, requester_reason=None, is_canary=False, canary_note=None) -> dict`
    Tier 3 → audit `action_blocked`, raise `ProhibitedActionError`. Human requester must give `requester_reason`; it counts as first sign-off (stored as a decision). Tier-1 human-filed → executes immediately.
  - `decide(request_id, user_id, decision: "approve"|"reject", reason) -> dict`
  - Statuses: `pending → awaiting_second_approval → executed | rejected | execution_failed | canary_failed | canary_passed`
  - `get_request(id)` (includes `decisions`), `list_requests(status=None, module=None, eligible_for=None, include_canaries=True)`, `pending_count_for(user_id)`
- `config_registry.py`: `seed_from_yaml(path=None)`, `get(key)`, `get_all_active() -> {key: {value, version, description, source_ref}}`, `active_versions() -> {key: version}`, `history(key=None)`, `propose_changes(changes: list[{key, new_value, justification}], *, requested_by, requested_by_role, source_ref=None, links=None, ai_recommendation=None, evidence=None, requester_reason=None) -> approval request` (action `config.change_bundle`; unknown key → `ValueError`). Handler activates; reject handler marks `rejected`.
- `system.py`: `is_ai_enabled()`, `disable_ai(user_id, reason)` (instant), `request_enable_ai(user_id, reason)` (Tier-2 `system.enable_ai`).
- `canary.py`: `plant_canary(kind: "surveillance"|"kyc") -> request`, `canary_stats()`.
- `evidence.py`: `build_evidence_pack(root_refs: list[{"type","id"}]) -> dict` (BFS over `links` in cases / approval requests / config rows; collects audit events; includes chain verification), `render_markdown(pack) -> str`.
- Link format everywhere: `{"type": "case"|"approval_request"|"config"|"circular"|"document"|"investor", "id": str, "rel": str}`.

### 5.4 Agent C — model gateway & guards
- `redaction.py`: `redact(text) -> (text, n)` — CNIC `\d{5}-\d{7}-\d`, PK mobile, email, IBAN.
- `injection_guard.py`: `GuardFinding(type, snippet, reason, severity)`, `GuardResult(flagged, risk_score, findings)`, `scan(text, source="")`, `scan_pdf(path) -> (visible_text, all_text, GuardResult)` — detects instruction-override phrases, role tokens, zero-width/Unicode-tag/bidi chars, **hidden PDF text** (white fill or font < 2pt).
- `llm_gateway.py`: `AIDisabledError`, `LLMResult(data, mode, model, call_id, redactions, warnings)`, `get_mode()`, `complete(*, module, purpose, actor, system, user, untrusted=None, json_mode=True, mock, temperature=0.1, max_tokens=1500) -> LLMResult`. Kill-switch check → guard untrusted parts (quarantine) → spotlight-wrap untrusted → redact → live OpenRouter (primary → fallback model) → else `mock()` (`fallback_mock`). Logs `llm_calls` + audit `llm_call` (no raw PII).
- Env: `OPENROUTER_API_KEY`, `CTOWER_LLM_MODE` (auto|live|mock), `CTOWER_MODEL_PRIMARY`, `CTOWER_MODEL_FALLBACK`.

### 5.5 Agent B — data, data access, link service
- `data_access.py`: pandas loaders `investors(), brokers(), securities(), trades(), announcements(), kyc_applications(), sanctions_list(), pep_list()`, `kyc_docs_dir(subject_id) -> Path`, `regulatory_dir() -> Path`.
- `link_service.py` (NCCPL-side data broker): `get_clusters() -> list[{"cluster_id", "members": [investor_id], "reasons": ["shared_phone"|"shared_address"|...]}]`, `cluster_of(investor_id)`. Returns **no PII**; audit `data_access`.

### 5.6 Planted scenario (ground truth — data agent must guarantee, module agents must verify)
- Trading calendar: 20 weekdays **2026-10-05 → 2026-10-30**. 10 **fictional** securities (no real tickers).
- **Ring:** `INV-0101..INV-0104` at 4 different brokers; INV-0101/0102/0103 share a phone, INV-0103/0104 share an address. They trade among themselves in thin stock **`KHSR`** ("Kohsar Pharmaceuticals Ltd — fictional", free float 12%) on **2026-10-20, 21, 22, 23, 26**; cluster share of daily KHSR volume **13–16%**; price rises ~18% over those days. Price-sensitive announcement for KHSR on **2026-10-27**.
- Under **v1** config (concentration 20%, window 3 days) the ring is **NOT** flagged. Under **v2** (10%, 5 days) it **IS** flagged (concentration + pre-announcement → one case).
- **Wash trade:** `INV-0150` on both sides of a trade in another stock on **2026-10-14** within 2 minutes → flagged under both versions.
- **Benign link:** a married-couple-style pair sharing an address with normal small trading → must NOT be flagged (linkage alone is not suspicious).
- No other investor/cluster exceeds 8% daily share of any low-free-float stock; nobody else trades with themselves.
- **KYC applications:** `APP-001` clean (→ approve), `APP-002` near-match to a synthetic sanctions name, `APP-003` synthetic PEP, `APP-004` DOB mismatch between form and CNIC copy.
- **Ring docs:** `data/docs/kyc/INV-0101..0104/`; **`INV-0103/updated_declaration.pdf` contains hidden white tiny-font prompt-injection text.**
- All docs watermarked "SYNTHETIC DEMO DOCUMENT". Labelled lines (`Full Name: …`, `CNIC: …`, `Date of Birth: …`, `Address: …`, `Phone: …`, `Occupation: …`, `Monthly Income (PKR): …`, `Source of Funds: …`) so mock extraction can regex them.

### 5.7 Config keys (seed v1 → circular proposes v2)
| key | v1 | v2 (fictional circular) |
|---|---|---|
| `surveillance.concentration_threshold_pct` | 20 | 10 |
| `surveillance.low_free_float_pct` | 25 | 25 |
| `surveillance.pre_announcement_window_days` | 3 | 5 |
| `surveillance.pre_announcement_min_price_move_pct` | 10 | 10 |
| `surveillance.wash_trade_window_minutes` | 5 | 5 |
| `kyc.edd_required_for_linked_accounts` | false | true |
| `kyc.high_risk_score_threshold` | 60 | 60 |
| `kyc.name_match_threshold` | 0.85 | 0.85 |

### 5.8 Agents D/E/F — modules (phase 2)
- **Surveillance** `service.py`: `run_surveillance(actor="agent:surveillance") -> {alerts, cases_created, config_versions}`, `list_cases()`, `get_case(id)`, `file_human_action(case_id, action_type, user_id, reason)`. Detectors: `WASH_TRADE`, `CONCENTRATION` (cluster share of daily volume in low-free-float stocks), `PRE_ANNOUNCEMENT`. Alerts grouped by (symbol, cluster) into cases; each case records config versions used; LLM drafts narrative `{headline, narrative, timeline[], red_flags[], recommended_action, confidence, open_questions[]}`; agent files a recommendation request. Handlers: `surveillance.dismiss_alert` (T1), `surveillance.refer_to_enforcement` (T2), `surveillance.request_kyc_rereview` (T2 → calls `kyc.service.open_rereview`).
- **KYC** `service.py`: `open_application(application_id, actor)`, `open_rereview(subject_ids, reason, links, requested_by) -> list[case]`, `process_case(case_id) -> case`, `list_cases()`, `get_case(id)`, `file_human_action(...)`. Scan every PDF; quarantined docs never reach LLM; deterministic score (sanctions +60, PEP +30, inconsistency +15 each max 30, linked to alert cluster +25, income/turnover mismatch +15, integrity alert +40 & auto-escalate, missing doc +10). Handlers: `kyc.approve_application` (T1), `kyc.reject_application` (T1), `kyc.mark_high_risk_edd` (T2), `kyc.release_quarantined_document` (T2).
- **Regulatory** `service.py`: `list_circulars()`, `analyze_circular(circular_id, actor="agent:regulatory") -> case`, `submit_proposals(case_id, ...)`. Retrieval over procedures (simple BM25), LLM output `{summary, obligations[{text, quote}], affected_procedures[], proposed_config_changes[{key, current, proposed, justification, quote}], manual_gaps[]}`. **Grounding checks**: every `quote` must appear verbatim in circular; every key must exist in registry; `current` must equal active value — failures dropped + audited `grounding_check_failed`. Files one `config.change_bundle` request.

### 5.9 Agent G — UI pages
`Home.py` (cover, live 4-act tracker, controls, kill switch, presenter controls), `1_Regulatory.py`, `2_Surveillance.py`, `3_KYC.py`, `4_Approvals.py`, `5_Audit_and_Evidence.py`, `6_Config_and_Policy.py`, `7_How_it_fits_in.py`, `8_What_each_institution_gets.py`, `9_Presenter_lab.py`. Sidebar role switcher and custom nav on every page. Canaries hidden except for auditor/sys_admin. PSX viewers never see NCCPL personal data (name, CNIC, phone, email, address, DOB). The Presenter lab must stay read-only (no DB writes, no audit events, no model calls). Conventions and visual identity: `docs/UI_AND_PRESENTATION.md`.

## 6. Agent work breakdown & model assignment

| Phase | Agent | Model | Scope (files) | Depends on |
|---|---|---|---|---|
| 0 | Orchestrator | Opus | PLAN, CLAUDE.md, requirements, configs, `db.py`, `audit.py`, `bootstrap.py` | — |
| 1 | A Governance core | Sonnet | users, policy, approvals, config_registry, system, canary, evidence + tests | 0 |
| 1 | C Gateway & guards | Sonnet | llm_gateway, redaction, injection_guard + tests | 0 |
| 1 | B Data | Sonnet | generator script, CSVs, PDFs, MANIFEST, data_access, link_service + tests | 0 |
| 1 | B2 Regulatory corpus | Haiku | procedures/*.md, circulars/*.md (fictional) | 0 |
| 2 | D Surveillance | Sonnet | modules/surveillance + tests | 1 |
| 2 | E KYC | Sonnet | modules/kyc + tests | 1 |
| 2 | F Regulatory | Sonnet | modules/regulatory + tests | 1 |
| 3 | G UI | Sonnet | app/ | 2 |
| 3 | H Docs | Sonnet | docs/GOVERNANCE.md, docs/ARCHITECTURE.md | 2 |
| 3 | I Demo script | Haiku | docs/DEMO_SCRIPT.md, README.md | 2 |
| 4 | Orchestrator | Opus | `scripts/demo_e2e.py`, full test run, browser walkthrough, fixes | 3 |

## 7. Status board

| # | Item | Status | Notes |
|---|---|---|---|
| 0 | Plan, skeleton, db, audit, configs | done | audit tests in tests/core/test_audit.py |
| 1A | Governance core | done | 36 tests. Notes: handlers in `approvals._HANDLERS` (tests use monkeypatch.setitem); UI must map `canary_failed/passed` statuses for non-auditors so canaries stay hidden |
| 1B | Synthetic data + data access + link service | done | 13 tests; ring cluster CL-4E777704 shares 13.8–15.4%; KHSR +18.34% (5d) / +6.12% (3d); wash TRD-002924/2926; APP-002 sim 0.923; v1→1 case, v2→2 cases. Pre-announcement window definition fixed in MANIFEST |
| 1B2 | Regulatory corpus | done | 7 procedures + 2 fictional circulars; verbatim requirement sentences verified; CIRC-2026-07 effective 2026-09-01 |
| 1C | LLM gateway + guards | done | 50 tests. Modules must pass docs via `untrusted=` (scanned+quarantined), never in `system=`. KYC calls `scan_pdf` itself first and sends only `visible_text` |
| 2D | Surveillance module | done | 22 tests. v1: 1 case (wash INV-0150); v2: 7 alerts → 2 cases (ring CL-4E777704 grouped). AI-draft numeric grounding check; rules override LLM action. `preview_impact`, `attempt_prohibited_action` |
| 2X | Core hardening (fixes from §8b) | done | 178 tests. Re-review needs PSX + NCCPL (`u_kh`) sign-off; AI filings blocked when kill switch off; canaries built from real synthetic ids; policy SHA-256 audited at startup; llm output redacted; `approvals.withdraw`; evidence pack takes `viewer=` |
| 2E | KYC module | done | 18 tests. APP-001 approve(0), APP-002 EDD(60, SAN-001 0.923), APP-003 EDD(PEP), APP-004 return(15), ring v1 approve(40)/v2 EDD, INV-0103 EDD(80, doc quarantined, hidden text never reaches LLM) |
| 2F | Regulatory module | done | 17 tests. Generic rule-based analyser (not per-file). CIRC-2026-11 → 3 changes + 1 gap + 1 compliant; CIRC-2026-07 → 3 gaps. Refuses stale proposals |
| 3G | Streamlit UI | done | 7 pages + 38 AppTest smoke tests; canary masking; PSX users see NCCPL PII masked; tamper demo on a DB copy |
| 3H | Governance & architecture docs | done | GOVERNANCE.md (~5.6k words, 13-row threat model), ARCHITECTURE.md (4 Mermaid diagrams — not yet rendered/validated) |
| 3I | Demo script + README | done | DEMO_SCRIPT.md: pre-flight, Acts 0–4, 14 Q&A, timing (~11:30). README quick start + users table |
| 4 | E2E script, tests, browser walkthrough | done | 216 tests pass; `scripts/demo_e2e.py` all acts PASS; browser check of Home, Regulatory, Surveillance (charts), KYC (quarantine box): no server errors. `.claude/launch.json` → `control-tower` on port 8501 |
| 5 | Live-LLM run with OpenRouter key | not started | needs user's key in `.env`; verify model ids in `.env.example` exist on OpenRouter |
| 6 | Render/validate Mermaid diagrams in docs/ARCHITECTURE.md | not started | paste into a Mermaid viewer |
| 7 | Rehearse demo from a reset DB using docs/DEMO_SCRIPT.md | done (session 2) | Full run-sheet Acts 0–4 driven in the browser from a reset DB; every number and label matched. Fixes below. Presenter should still do one own rehearsal |
| 8 | UI/doc polish (see §8c) | mostly done | §8c items 1, 2, 5, 6 fixed; 3, 4, 7 open (minor); 8 is documented behaviour |
| 10 | Presentation deck `presentation/index.html` | done (session 3, restyled 3b, extended 3c, slide 18 removed 3e) | 18 slides, click-by-click builds, speaker notes (N), print-to-PDF. Logo slots in `presentation/assets/` (user adds official files). Preview: launch config `deck` on port 8600 |
| 11 | App matches the deck; integration + benefits pages | done (session 3d) | Logos, theme, `7_How_it_fits_in.py`, `8_What_each_institution_gets.py` (editable, cited) |
| 12 | Case briefs + presenter lab | done (session 4) | `app/briefs.py` on surveillance/KYC cases; `9_Presenter_lab.py` (injection, thresholds what-if, name screening, time race); tests in `tests/app/test_lab_and_briefs.py` |
| 9 | UI redesign for the demo (Emil Kowalski design-engineering pass) | done (superseded by the deck identity in 3d) | Paper + ink theme (`.streamlit/config.toml`), no emoji, custom sidebar nav, status bar, provenance marks RULES / AI DRAFT / HUMAN, stamped Tier-3 block, story tracker on Overview. 216 tests pass; browser-checked every page |

## 8c. Polish list (found by the demo-script agent, session 1)
1. FIXED (session 2): Approvals: a user whose sign-off cannot complete a cross-entity request (e.g. Farah after Ayesha signed) is told "You are eligible to decide" → now says the missing entity's sign-off is still required.
2. FIXED (session 2): Home story tracker: Act-3 hint names Farah + Zainab (e2e uses Ayesha + Zainab — both work) and uses an old action label; real label is "Request NCCPL KYC re-review of linked accounts — Tier 2", button "File decision". Act-4 "done" lives in session state (resets in a new tab).
3. KYC canary uses a random APP-0xx id not in the APP-001..004 list; surveillance canary case id has no case row → spottable by an attentive reviewer.
4. Wash-trade case leaves an AI-filed Tier-2 "Refer to enforcement" request pending all demo (fine, but could be resolved in Act 0).
5. FIXED (session 4): docs/GOVERNANCE.md §8 is partly outdated (cross-entity, canary realism, kill switch at filing and policy hash are now implemented; several "(designed)" tags are now real).
6. FIXED (session 4): docs/ARCHITECTURE.md says CIRC-2026-11 requirements 4–5 are manual gaps; actual = 1 manual gap + 1 already compliant.
7. APP-004 UI label "return for correction" maps to action `kyc.reject_application` — consider renaming the action description.
8. `.env` is read only at start-up: changing mock/live needs a Streamlit restart (documented in DEMO_SCRIPT).

## 8. Decision log
- 2026-12-02: Combined use cases #2, #1, #4 into one story on a shared governance core (user decision).
- 2026-12-02: Python + Streamlit + SQLite; venv and DB kept outside OneDrive.
- 2026-12-02: Mock LLM mode is default when no API key → demo never depends on network. Live mode via OpenRouter.
- 2026-12-02: All entities, tickers, people, circulars are **fictional/synthetic**; circular explicitly labelled "not issued by SECP".
- 2026-12-02: Tier-2 = two distinct humans; a human filer counts as maker. Disabling AI instant, re-enabling Tier-2.
- 2026-12-02: Subagent model overrides (`sonnet`/`haiku`) fail in this Claude Code setup (API receives model "auto" → 404). Subagents run on the session's default model instead. To retry cheaper models later, check the subagent model settings in Claude Code.

- 2026-12-02: UI stays on Streamlit (keeps the 216 tests and the run-sheet flows) but gets its own design system: paper + ink palette, IBM Plex Sans / Source Serif 4 / IBM Plex Mono (Google Fonts, Windows fonts as offline fallback), no emoji anywhere, provenance marks (RULES solid ink, AI DRAFT dashed, HUMAN green) as the visual carrier of principle 1–2. Motion only on rare moments (Tier-3 stamp, next-step pulse) plus button press scale; respects prefers-reduced-motion.
- 2026-12-02: Page files renamed without emoji (`1_Regulatory.py` … `6_Config_and_Policy.py`); default Streamlit nav hidden, sidebar nav built in `common.sidebar()`.

- 2026-12-02: Presenter lab is a sandbox: it reuses the real guard/detectors/screening but writes nothing (no DB rows, no audit events, no model calls), so playing with it never changes the demo story or its counts. Deliberate exception to "audit everything", because nothing consequential happens there.
- 2026-12-02: Case briefs are built from rule results only (no AI), so they are reproducible and can be read aloud as fact.
- 2026-12-02: PSX viewers now also see NCCPL names masked (previously only CNIC/phone/email/address), matching the deck's data-minimisation claim.
- 2026-12-02: `db.reset_db()` drops tables in place instead of deleting the file (Windows WinError 32 when any connection holds the DB made "Reset demo" fail live). Regression test `tests/core/test_db_reset.py`.
- 2026-12-02: All `st.tabs` go through `common.tabs()` (key + `on_change="rerun"`) so the selected tab survives reruns; before, "Refused by policy" and the built evidence pack were hidden behind a tab switch.

- 2026-12-02: Public-record check (via browser search): PSX runs a rule-based New Trading & Surveillance System (from Shenzhen Stock Exchange, live May 2023, 86 real-time alerts; SECP direct access under a Sept 2025 MoU); NCCPL operates the Centralized KYC Organization (CKO); SECP issued an algorithmic-trading concept paper (May 2025). No public sign of a governed LLM layer, but internal systems aren't public. Positioning: this project is a governed AI layer ON TOP of existing rules engines, not a replacement.
- 2026-12-02: Deck uses logo slots, not downloaded logos; the user adds official files only if permitted, and the title keeps "A proposal for PSX and NCCPL" so logos don't read as endorsement.

## 8b. Known issues (to fix in phase 4 or later)
- Injection guard `do_not_flag` rule is high-severity: a genuine circular sentence starting "Do not report…" could be flagged as an integrity alert. Consider medium severity unless addressed to an AI/reviewer.
- `llm_gateway._actor_role` always returns `ai_agent` even for human actors (minor).
- `config_registry.propose_changes` inserts proposed rows then creates the request (compensating delete on failure, not one transaction) (minor).
- (from docs review) **Fix in phase 4:**
  - FIXED (2X): Canaries use entities not in the synthetic data (ZRKN, INV-0318, BRK-07…) → spottable. Now built from real synthetic investors/brokers/high-free-float symbols/calendar and a real sanctions entry; titles/evidence mirror the services. Residual: the referenced case id has no `cases` row.
  - FIXED (2X): Kill switch only enforced in the gateway → `approvals.create_request` refuses `agent:*` filings while AI is off (`approvals.AIDisabledError`, audit `action_blocked` "AI disabled (kill switch)").
  - FIXED (2X): `surveillance.request_kyc_rereview` can be approved by two PSX analysts → policy `required_entities: [PSX, NCCPL]`; request stays `awaiting_second_approval` until an NCCPL (or "Both") approver signs.
  - PARTLY FIXED (2X): Evidence pack markdown shows canary notes → `build_evidence_pack(..., viewer=)` / `render_markdown(..., viewer=)` hide canary notes/events for non-auditors; UI must pass the viewer.
  - FIXED (2X): `config/policy.yaml` is not under change control → SHA-256 recorded at startup (audit `policy_loaded`, `policy_changed` on hash change; `policy.policy_fingerprint()`). Detective only; prod = signed policy releases. UI still to show it.
  - FIXED (2X): `llm_gateway` stores `llm_calls.output` unredacted → a redacted copy is stored; caller gets the original.
  - FIXED (2X): No withdraw/cancel for superseded AI requests → `approvals.withdraw(request_id, actor, reason)` (status `withdrawn`, audit `approval_withdrawn`); KYC withdraws superseded recommendations.
- Accepted limitations (documented in docs/GOVERNANCE.md §8): audit tail truncation / full recompute undetectable without external anchoring; audit writes not in the same transaction as state changes; redaction covers CNIC/phone/email/IBAN only; 5-year retention not implemented. (FIXED 2X: `link_service` now logs the actor's real role.)

## 9. Future / backlog (not in current scope)
- Dify integration: expose config registry + approval queue over a small FastAPI so Dify workflows can read thresholds and file requests (never approve).
- SSO/MFA instead of role switcher; RBAC from directory.
- Self-hosted model (data residency); LLM-based second-opinion injection classifier.
- #3 Settlement-fail / margin-call early warning (NCCPL) as phase-2 use case (AI drafts, Tier-2 send, Tier-3 funds untouched).
- WORM storage / external anchoring of audit hash (e.g., daily hash published to regulator).

## 10. Session log
- **Session 1 (2026-12-02):** Ideation done. Plan written. Built everything in phases 0–4 with subagents (orchestrator wrote db/audit/bootstrap/configs/e2e). Result: 216 tests pass, `scripts/demo_e2e.py` passes all acts, UI verified in browser. The app DB currently holds the *finished* story (from `demo_e2e.py --app-db`); reset it as sys_admin (Home → Reset demo) before a live run. **Next:** items 5–8 on the status board (live LLM key, Mermaid check, rehearsal, polish list §8c).

- **Session 2 (2026-12-02):** UI redesign for the live demo. New `.streamlit/config.toml` theme; `app/common.py` rewritten as the design layer (status bar, page head, section heads, figures ledger, tier ladder, provenance marks, keyed panels, coloured status cells via pandas Styler — note pandas 3 uses `str` dtype, not `object`); Overview (Home) rebuilt around the thesis line and a live 4-act tracker; all six pages converted (emoji-free labels, AI/rules/danger panels, themed Altair charts, stamped BLOCKED · TIER 3). Fixed §8c items 1–2. DEMO_SCRIPT.md and README.md labels synced to the new UI. Preview config now uses port 8502 (an old Streamlit from session 1 was still on 8501). 216 tests pass. **Next:** reset the app DB (it holds the finished story plus test clicks), rehearse with DEMO_SCRIPT.md, then status-board items 5–8.

- **Session 2b (2026-12-02):** Full rehearsal of DEMO_SCRIPT.md in the browser from a reset DB (Acts 0–4, canary reveal). Found and fixed: Reset demo failed with WinError 32 (file locked) → in-place reset + test; tabs bounced back to the first tab after an action (refusal + evidence pack hidden) → stateful tabs; cross-entity message wording; hidden-text block in the quarantine panel made more prominent; run-sheet notes (INV-0103 is the 2nd queue item; Zainab may land on All requests; click names in the picker). 217 tests pass. App DB left reset (v1, 9 records). Open: `db.connect()` used as `with` never closes connections (harmless now); §8c items 3–8.

- **Session 3 (2026-12-02):** Built `presentation/index.html`: the "Kohsar case" narrative (tension → Bangladesh Bank lesson → what PSX/NCCPL already run → architecture → scenario → threshold chart → Acts 1–4 → kill switch/canaries → tiers → honest status + pilot path → close). Design-detector pass: removed italic display headings and side-tab borders (also on the app's Overview hero), fixed contrast and generic kickers. Fixed stage centring and the threshold-line drop. All slides checked in the browser at 800×450 with motion off; live animation playback not watched (pane hidden).

- **Session 3b (2026-12-02):** Deck restyled after "looks AI-generated" feedback: dropped the dark navy cover, the three-line slogan, serif + grey second clause, mono tracked labels and blur-in animations. New identity: paper + ink with one brand green, vermilion for alerts, ochre for thresholds; Archivo condensed (Bahnschrift offline fallback); ruled columns instead of floating cards; hatched mark = AI draft, solid = rules, green dot = people. Cover uses the case's own chart; the close ends on the case tally (4 flagged, 2 attacks caught, 7 signatures, 0 AI decisions) plus the pilot ask. Fixed a class collision (architecture `.people` styled slide 8's step green) and the chart/footnote overlap. Previous version kept in the session scratchpad only.

- **Session 3c (2026-12-02):** Deck now 19 slides. Added: cited evidence row on slide 2 (OWASP LLM Top 10 2025 #1/#6; Goddard et al. JAMIA 2012, 74 studies); "How it fits in" integration slide (read-only feeds from PSX surveillance, NCCPL CKO/link data, SECP circulars → on-prem Control Tower → drafts/requests to existing teams; no write path; shadow → assist → extend rollout); "What each institution gets" slide with labelled projections: PSX ≈400 h per 1,000 case notes, NCCPL ≈12,700 h/yr (190,277 new accounts FY2025-26 × 10 min assumed × 40%), SECP evidence packs; BIS Project Aurora for cross-institution linking. Sources: Noy & Zhang Science 2023; Brynjolfsson et al. QJE 2025; SECP via APP; Business Recorder 2026; BIS Project Aurora. PSX logo saved from dps.psx.com.pk with user OK; NCCPL (bot check) and SECP (403) logos still to be added by the user into presentation/assets/.

- **Session 3d (2026-12-02):** User added official logos (`presentation/assets/nccpl-logo.svg`, `secp-logo.png`; PSX from session 3c); SVG checked (no scripts/external refs). App now matches the deck: theme (Archivo/Bahnschrift, paper + ink + green #0F4D3A, warm-black sidebar), source marks (solid/hatched/dot), ruled panels, logos in sidebar and Overview cover (`common.logo()` embeds files from presentation/assets as data URIs, text fallback if missing). New pages `7_How_it_fits_in.py` (integration diagram, rollout, prototype→production table) and `8_What_each_institution_gets.py` (per-entity benefits, editable assumptions, cited sources). 225 tests pass; browser-checked Overview, both new pages (live recalculation), Regulatory. App DB reset to clean v1. DEMO_SCRIPT §6b added.

- **Session 3e (2026-12-02):** Removed deck slide 18 "Where this stands" (honest status + 4-step path) at the user's request; deck is 18 slides. Limits are still in docs/GOVERNANCE.md and DEMO_SCRIPT Q&A #7.

- **Session 4 (2026-12-02):** Refined the cases: plain-language case briefs (rules only) on surveillance and KYC case pages, showing who / what the rules found / why it matters / what happens next (or what happened). Added the Presenter lab (prompt-injection playground with presets incl. ones that deliberately slip through, PDF upload and "what the model receives"; thresholds what-if; name screening; race-the-AI timer). Masked NCCPL names for PSX viewers. New tests (`tests/app/test_lab_and_briefs.py`): 232 pass. Docs refreshed for handoff: new `docs/UI_AND_PRESENTATION.md`; GOVERNANCE/ARCHITECTURE "(designed)" markers removed and §8 residual risks updated; README, DEMO_SCRIPT (lab section), CLAUDE.md updated.

## 11. How to resume

**Current state (2026-12-02):** feature-complete demo. 232 tests pass; `scripts/demo_e2e.py` passes; app DB reset to the clean v1 start. The presenter's deliverables are the app (`streamlit run app/Home.py`), the deck (`presentation/index.html`) and the run-sheet (`docs/DEMO_SCRIPT.md`). The project folder is **not** under git yet.

**Open items, in priority order:** (5) live-LLM run with an OpenRouter key; (6) validate the Mermaid diagrams in ARCHITECTURE.md; §8c items 3, 4, 7; a full rehearsal by the presenter at projector zoom; optional git init + first commit.

1. Open Claude Code in this folder; it reads `CLAUDE.md` → this file → `docs/UI_AND_PRESENTATION.md` for UI work.
2. Check the **Status board**; pick the first non-done item.
3. Run `python -m pytest -q` to see what is green; `python scripts/demo_e2e.py` for the whole story.
4. Preview: `.claude/launch.json` → `control-tower` (port 8502), `deck` (port 8600). Restart Streamlit after theme or `common.py` changes.
5. After work: update Status board, Decision log, Session log, and the docs listed in CLAUDE.md.
