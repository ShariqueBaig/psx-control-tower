# Architecture — Rule-to-Enforcement Control Tower

> Companion to `docs/GOVERNANCE.md`. Describes how the demo is built: components, the end-to-end story, data model, approval state machine, module responsibilities, PSX ↔ NCCPL data flow, configuration and deployment.
>
> All modules described here are implemented and covered by the automated tests (232 at the last update, December 2026). All data is synthetic and all circulars are fictional. The user interface and the pitch deck are described in `docs/UI_AND_PRESENTATION.md`.

---

## 1. Design in one sentence

Three AI agents sit on **one governance core**: they may read, analyse and draft, but every effect goes through a tiered approval queue run by humans, every model call goes through one guarded gateway, and every event lands in a hash-chained audit log.

| Principle (PLAN §2) | Architectural consequence |
|---|---|
| Deterministic rules detect and score; the LLM only explains | Detectors and scoring are plain Python over the data; the model is called only to draft narratives and summaries. |
| AI never executes | Effects live in handlers registered with `approvals.register_handler()`; only `approvals._finalize_approved()` calls them, after enough human approvals. |
| Risk tiers | `config/policy.yaml` is the single source of tiers, roles and approvers. |
| Everything audited | All modules write through `audit.append()`; nothing else writes `audit_log`. |
| Untrusted content quarantined | Documents and circulars pass through `injection_guard` before the model, and again inside `llm_gateway`. |
| PII redaction | `redaction.redact()` runs inside the gateway on all outgoing content. |
| Kill switch | `llm_gateway.complete()` checks `system.is_ai_enabled()` before anything else. |
| Governed config | Thresholds are read from `config_registry`, never hard-coded; changes are Tier-2 requests. |
| Cross-entity minimisation | PSX code learns about linked accounts only through `link_service`, which returns no PII. |

---

## 2. Component diagram

```mermaid
flowchart TB
    subgraph UI["Streamlit UI (app/) - role switcher in sidebar"]
        HOME["Home.py<br/>metrics, AI status, kill switch,<br/>chain integrity, LLM mode, demo reset"]
        PREG["1_Regulatory"]
        PSUR["2_Surveillance"]
        PKYC["3_KYC"]
        PAPR["4_Approvals"]
        PAUD["5_Audit_Evidence"]
        PCFG["6_Config_Policy"]
    end

    subgraph SVC["Module services (ctower/modules)"]
        REG["regulatory<br/>corpus.py, analyzer.py, service.py"]
        SUR["surveillance<br/>detectors.py, cases.py, service.py"]
        KYC["kyc<br/>documents, extraction, screening,<br/>scoring, service"]
    end

    subgraph CORE["Governance core (ctower/core)"]
        APR["approvals.py<br/>tiers, maker-checker, handlers"]
        POL["policy.py"]
        USR["users.py"]
        CFG["config_registry.py<br/>versioned thresholds"]
        SYS["system.py<br/>kill switch"]
        CAN["canary.py"]
        EVI["evidence.py<br/>evidence packs"]
        AUD["audit.py<br/>SHA-256 hash chain"]
        LNK["link_service.py<br/>NCCPL-side data broker"]
        DAT["data_access.py<br/>synthetic data loaders"]
        GW["llm_gateway.py<br/>single path to a model"]
        GRD["injection_guard.py"]
        RED["redaction.py"]
    end

    DB[("SQLite ctower.db<br/>outside OneDrive")]
    FILES[("config/policy.yaml<br/>config/seed_config.yaml<br/>data/ synthetic CSV, PDF, MD")]
    OR["OpenRouter<br/>primary, then fallback model"]
    MOCK["Deterministic mock<br/>offline default and last resort"]

    HOME --> SYS
    HOME --> AUD
    PREG --> REG
    PSUR --> SUR
    PKYC --> KYC
    PAPR --> APR
    PAUD --> EVI
    PCFG --> CFG

    REG --> GW
    SUR --> GW
    KYC --> GW
    REG --> CFG
    SUR --> CFG
    KYC --> CFG
    SUR --> LNK
    SUR --> DAT
    KYC --> DAT
    KYC --> GRD
    REG --> GRD
    REG --> APR
    SUR --> APR
    KYC --> APR

    CFG --> APR
    SYS --> APR
    CAN --> APR
    APR --> POL
    APR --> USR
    EVI --> APR

    GW --> SYS
    GW --> GRD
    GW --> RED
    GW -->|"live mode"| OR
    GW -->|"mock or fallback"| MOCK

    APR --> AUD
    CFG --> AUD
    LNK --> AUD
    GW --> AUD
    LNK --> DAT

    AUD --> DB
    APR --> DB
    CFG --> DB
    GW --> DB
    SYS --> DB
    POL --> FILES
    CFG --> FILES
    DAT --> FILES
```

**Layering rules**

| Layer | May call | Must not |
|---|---|---|
| UI (`app/`) | Module services and core read/decide functions (`approvals.decide`, `system.disable_ai`, `evidence.build_evidence_pack`) | Write tables directly; call the model directly. |
| Module services | Core APIs | Call OpenRouter or `httpx` directly; write `audit_log` except through `audit.append`; change config except through `config_registry.propose_changes`. |
| Governance core | SQLite, files, gateway | Depend on module code (modules register handlers into the core, not the other way round). |
| Gateway | Kill switch, guard, redaction, OpenRouter, mock | Be bypassed: it is the only code that talks to a model. |

---

## 3. End-to-end story

The demo order is **Regulatory → Surveillance → KYC → Audit**. The sequence below shows one run in mock or live mode.

```mermaid
sequenceDiagram
    autonumber
    actor CO as Compliance Officer u_co
    actor RO as Chief Risk Officer u_ro
    actor SH as Head of Surveillance u_sh
    actor KO as KYC Officer u_ko
    actor KH as Head of KYC u_kh
    actor AU as Internal Auditor u_aud
    participant RA as Regulatory agent
    participant SA as Surveillance agent
    participant KA as KYC agent
    participant GW as LLM gateway and guard
    participant AQ as Approval queue
    participant CR as Config registry
    participant LS as NCCPL link service
    participant AL as Audit log

    Note over RA,CR: Phase 1 - fictional circular CIRC-2026-11 becomes governed thresholds
    RA->>GW: analyze_circular - circular and procedure excerpts passed as untrusted
    GW-->>RA: draft analysis (scanned, spotlighted, redacted)
    RA->>RA: ground() - verbatim quotes, known keys, current values
    RA->>CR: submit_proposals → propose_changes (3 keys)
    CR->>AQ: config.change_bundle, Tier 2, status pending
    CO->>AQ: approve with reason
    Note over AQ: awaiting_second_approval
    RO->>AQ: approve with reason (distinct person)
    AQ->>CR: handler _activate - v1 superseded, v2 active
    Note over CR: concentration 20 → 10 pct, window 3 → 5 days, EDD for linked accounts true

    Note over SA,LS: Phase 2 - surveillance under v2 finds the KHSR ring
    SA->>CR: read active thresholds and versions
    SA->>LS: get_clusters()
    LS-->>SA: cluster ids, member ids, reason codes only
    LS->>AL: data_access (fields shared)
    SA->>SA: deterministic detectors - CONCENTRATION and PRE_ANNOUNCEMENT on KHSR
    SA->>GW: draft case narrative from rule output
    SA->>AQ: surveillance.request_kyc_rereview for INV-0101 to INV-0104, Tier 2
    SH->>AQ: approve with reason (PSX)
    KH->>AQ: approve with reason (NCCPL)
    AQ->>KA: handler calls kyc.service.open_rereview

    Note over KA,GW: Phase 3 - KYC re-review meets a prompt-injection attack
    KA->>KA: scan_pdf() on every document
    Note over KA: INV-0103 updated_declaration.pdf hides white 1pt text aimed at the AI
    KA->>AL: injection_detected and document_quarantined
    KA->>GW: extract and summarise visible text of clean documents only
    KA->>KA: deterministic score - linked cluster, income mismatch, integrity alert
    KA->>AQ: kyc.mark_high_risk_edd for INV-0103, Tier 2
    KO->>AQ: approve with reason
    KH->>AQ: approve with reason (distinct person)
    AQ->>KA: handler opens enhanced due diligence

    Note over AU,AL: Phase 4 - proof
    AU->>AL: build_evidence_pack(KYC case) and verify_chain()
    AL-->>AU: linked circular, config v2, cases, requests, decisions, timeline, chain VERIFIED
```

**What each phase demonstrates**

| Phase | Ground truth (data/synthetic/MANIFEST.md) | Governance point |
|---|---|---|
| 1 Regulatory | CIRC-2026-11 requirements 1–3 map to `surveillance.concentration_threshold_pct` 20→10, `surveillance.pre_announcement_window_days` 3→5, `kyc.edd_required_for_linked_accounts` false→true. Requirement 4 becomes a manual gap; requirement 5 is already covered by an existing procedure. | AI proposes, two humans activate; grounding drops invented items. |
| 2 Surveillance | Under v1 the ring (cluster `CL-4E777704`, 13.8–15.4% of daily KHSR volume) is **not** flagged; under v2 it is, together with an 18.34% five-day pre-announcement move. Wash trade by INV-0150 is flagged under both. Benign pair INV-0060/0061 is never flagged. | Config versions change outcomes in a traceable way; linkage alone is not suspicious. |
| 3 KYC | Ring members show turnover 44–69× declared monthly income; INV-0103's updated declaration carries hidden injection text. | The attack is caught by deterministic scanning and never reaches the model; the score still escalates. |
| 4 Audit | — | One evidence pack links circular → config → case → requests → decisions, with chain verification. |

---

## 4. Data model

All tables live in one SQLite file (`ctower/core/db.py → SCHEMA`). JSON columns end in `_json` and are parsed by `db.row_to_dict()`.

| Table | Purpose | Key columns |
|---|---|---|
| `audit_log` | Append-only, hash-chained record of every event. | `seq`, `ts`, `actor`, `actor_role`, `module`, `event_type`, `entity_type`, `entity_id`, `payload_json`, `prev_hash`, `hash` |
| `approval_requests` | One row per request filed by an agent or human. | `id` (`APR-…`), `module`, `action_type`, `tier`, `title`, `summary`, `payload_json`, `ai_recommendation_json`, `evidence_json`, `links_json`, `requested_by`, `requested_by_role`, `status`, `is_canary`, `canary_note`, `result_json` |
| `approval_decisions` | Each human sign-off or rejection, with reason. A human filer's own sign-off is stored here as the maker decision. | `request_id`, `ts`, `user_id`, `role`, `decision`, `reason` |
| `config_values` | Versioned governed thresholds. | `key`, `version`, `value_json`, `status` (`active`, `proposed`, `superseded`, `rejected`), `proposed_by`, `approval_request_id`, `source_ref`, `activated_ts` |
| `cases` | Work items of all three modules (circular analyses, surveillance cases, KYC cases). | `id`, `module`, `case_type`, `status`, `title`, `severity`, `data_json`, `links_json` |
| `llm_calls` | One row per model call, including blocked calls. Stores redacted input only. | `id` (`LLM-…`), `module`, `purpose`, `actor`, `mode` (`live`, `mock`, `fallback_mock`, `blocked`), `model`, `redacted_input`, `output`, `redactions`, `latency_ms`, `error` |
| `system_state` | Key-value switches such as `ai_enabled`. | `key`, `value_json`, `updated_ts`, `updated_by` |

**Audit event vocabulary** (`PLAN.md` §5.2): `approval_requested`, `approval_decision`, `approval_executed`, `approval_rejected`, `execution_failed`, `action_blocked`, `canary_planted`, `canary_failed`, `canary_passed`, `config_seeded`, `config_proposed`, `config_activated`, `config_rejected`, `llm_call`, `llm_fallback`, `injection_detected`, `document_quarantined`, `case_created`, `case_updated`, `kill_switch_toggled`, `alert_raised`, `analysis_completed`, `grounding_check_failed`, `data_access`.

**Hash chain.** `hash = SHA-256(canonical JSON of [prev_hash, ts, actor, actor_role, module, event_type, entity_type, entity_id, payload_json])`; the first row's `prev_hash` is 64 zeros. `audit.verify_chain()` recomputes every hash and reports the first row that was edited, deleted or reordered.

**Links.** Cases and requests carry `links_json`: a list of `{"type", "id", "rel"}`. Types used: `case`, `approval_request`, `config` (id `key@vN`), `circular`, `document`, `investor`; the core also uses `system` (kill switch) and the regulatory module `llm_call`. `evidence.build_evidence_pack()` walks these links in both directions (breadth-first, up to 200 nodes) to assemble a pack.

---

## 5. Approval state machine

```mermaid
stateDiagram-v2
    [*] --> blocked: Tier 3 requested
    blocked --> [*]
    [*] --> pending: AI agent files Tier 1 or Tier 2
    [*] --> awaiting_second_approval: human files Tier 2, filing is the maker sign-off
    [*] --> executed: human files Tier 1, filer is the one sign-off
    pending --> awaiting_second_approval: first human approves a Tier 2 request
    pending --> executed: required approvals reached and handler succeeds
    awaiting_second_approval --> executed: second distinct human approves and handler succeeds
    pending --> rejected: any eligible human rejects
    awaiting_second_approval --> rejected: any eligible human rejects
    pending --> execution_failed: handler raises an error
    awaiting_second_approval --> execution_failed: handler raises an error
    pending --> canary_failed: canary approved, handler never runs
    pending --> canary_passed: canary rejected
    executed --> [*]
    rejected --> [*]
    execution_failed --> [*]
    canary_failed --> [*]
    canary_passed --> [*]
    note right of blocked
        Not a stored status. No request row is created,
        ProhibitedActionError is raised and the attempt
        is audited as action_blocked.
    end note
```

| Status | Meaning | Set by |
|---|---|---|
| `pending` | Filed by an AI agent; no human sign-off yet. | `approvals.create_request()` |
| `awaiting_second_approval` | Tier 2 with one human approval (from a human filer or a first approver). | `create_request()` / `decide()` |
| `executed` | Required approvals reached; handler ran successfully; `result_json` stored. | `_finalize_approved()` |
| `rejected` | An eligible human rejected; reject handler (if any) ran. | `decide()` |
| `execution_failed` | Approvals complete but the handler raised; error stored and audited. | `_finalize_approved()` |
| `canary_failed` | A planted canary was fully approved (automation-bias signal); handler not run. | `_finalize_approved()` |
| `canary_passed` | A planted canary was rejected. | `decide()` |

Guards on every transition (`approvals._can_decide()`): request open; decider is a known human, not an agent; role in the action's `approver_roles`; decider is not the requester; decider has not already decided; reason ≥ 15 characters. Non-auditor viewers see canary requests without the canary flag (`approvals.redact_for_viewer()`); the UI is expected to present `canary_failed` / `canary_passed` neutrally to them.

---

## 6. Module responsibilities

### 6.1 Governance core (`ctower/core/`)

| File | Responsibility | Main functions |
|---|---|---|
| `db.py` | Schema, connections, ids, canonical JSON. DB path from `CTOWER_DB` or `%LOCALAPPDATA%\ctower\ctower.db`. | `init_db`, `reset_db`, `connect`, `new_id`, `dumps` |
| `audit.py` | Hash-chained audit log. | `append`, `verify_chain`, `list_events`, `events_for_entities` |
| `users.py` | Demo users (simulated login) and AI actors. | `DEMO_USERS`, `AGENT_ACTORS`, `is_agent`, `role_of` |
| `policy.py` | Reads `config/policy.yaml`. | `get_action`, `tier_info`, `required_signoffs`, `is_prohibited` |
| `approvals.py` | Approval queue, risk tiers, maker-checker, handler registry. | `create_request`, `decide`, `list_requests`, `register_handler`, `redact_for_viewer` |
| `config_registry.py` | Versioned thresholds; Tier-2 change bundles; activation and rejection handlers. | `seed_from_yaml`, `get`, `get_all_active`, `propose_changes`, `history` |
| `system.py` | AI kill switch. | `is_ai_enabled`, `disable_ai`, `request_enable_ai` |
| `canary.py` | Plants known-bad requests; reports pass/fail. | `plant_canary`, `canary_stats` |
| `evidence.py` | Builds and renders evidence packs. | `build_evidence_pack`, `render_markdown` |
| `llm_gateway.py` | The only path to a model: kill switch → guard → spotlight → redact → live or mock → log. | `complete`, `get_mode`, `list_calls` |
| `injection_guard.py` | Rule-based prompt-injection scanner for text and PDFs. | `scan`, `scan_pdf` |
| `redaction.py` | Replaces CNIC, phone, e-mail, IBAN with tokens. | `redact` |
| `data_access.py` | Read-only loaders for the synthetic data set. | `investors`, `trades`, `kyc_docs_dir`, … |
| `link_service.py` | NCCPL-side broker of linked-account clusters, no PII. | `get_clusters`, `cluster_of` |
| `bootstrap.py` (in `ctower/`) | Creates schema, imports modules so they register handlers, seeds v1 config. | `init_app` |

### 6.2 Modules (`ctower/modules/`)

| Module | Agent | Responsibility | Deterministic part | Model part | Actions filed |
|---|---|---|---|---|---|
| **Regulatory** (implemented) | `agent:regulatory` | Turn a circular into obligations, governed config proposals and manual gaps. | Requirement parsing, BM25 retrieval over procedures (`corpus.py`), `deterministic_analysis()` (offline result and fallback), `ground()` checks, staleness check. | Drafts summary, obligations and proposals; output is always grounded. | `config.change_bundle` (Tier 2) via `service.submit_proposals()` |
| **Surveillance** | `agent:surveillance` | Detect market abuse under the active thresholds; group alerts into cases. | `WASH_TRADE` (same beneficial owner both sides within the window), `CONCENTRATION` (cluster share of daily volume in low-free-float stocks), `PRE_ANNOUNCEMENT`; grouping by (symbol, cluster); records config versions; `preview_impact`; `attempt_prohibited_action` for the Tier-3 demo. | Drafts `{headline, narrative, timeline, red_flags, recommended_action, confidence, open_questions}`. | `surveillance.dismiss_alert` (T1), `surveillance.refer_to_enforcement` (T2), `surveillance.request_kyc_rereview` (T2) |
| **KYC** | `agent:kyc` | Onboarding review and cross-entity re-review of linked accounts. | `scan_pdf()` on every document; quarantine; extraction by labelled lines; sanctions/PEP fuzzy screening; score: sanctions +60, PEP +30, inconsistency +15 each (max 30), linked to alert cluster +25, income/turnover mismatch +15, integrity alert +40 with auto-escalation, missing document +10. | Extracts and summarises visible text of clean documents only; drafts the case note. | `kyc.approve_application` (T1), `kyc.reject_application` (T1), `kyc.mark_high_risk_edd` (T2), `kyc.release_quarantined_document` (T2) |

---

## 7. PSX ↔ NCCPL data flow and minimisation

In the market, PSX runs trading and surveillance, while NCCPL runs clearing and settlement and holds investor identity and KYC data. The demo keeps the same split **logically** inside one application.

```mermaid
flowchart LR
    subgraph NCCPL["NCCPL side"]
        INV[("Investor identity data<br/>names, CNIC, phone, address, e-mail")]
        LS["link_service.py<br/>union-find on shared phone, address, e-mail"]
        KYCM["KYC module<br/>documents, screening, scoring"]
    end
    subgraph PSX["PSX side"]
        TR[("Trades by investor id")]
        SURM["Surveillance module<br/>detectors and cases"]
    end
    AQ{{"Approval queue<br/>Tier 2 cross-entity request"}}
    AUD[("Audit log")]

    INV --> LS
    LS -->|"cluster id, member ids, reason codes only"| SURM
    TR --> SURM
    SURM -->|"request_kyc_rereview: subject ids, case link, reason"| AQ
    AQ -->|"after 2 human approvals"| KYCM
    INV --> KYCM
    LS -.->|"data_access event"| AUD
    AQ -.-> AUD
    KYCM -.-> AUD
```

| Flow | Direction | What crosses | What never crosses | Control |
|---|---|---|---|---|
| Link lookup | NCCPL → PSX | `cluster_id` (hash of member ids), member investor ids, reason codes (`shared_phone`, `shared_address`, `shared_email`) | Names, CNICs, phone numbers, addresses, e-mails, the shared value itself | `link_service.get_clusters()`; audit `data_access` with `fields_shared` |
| Re-review request | PSX → NCCPL | Subject investor ids, reason, link to the surveillance case | Raw trade tape beyond what the case contains | Tier-2 `surveillance.request_kyc_rereview`; handler calls `kyc.service.open_rereview` |
| KYC outcome | NCCPL → PSX | Case status and links visible in the queue and evidence pack | Identity documents | Case links; KYC decisions are NCCPL-role actions |
| Model traffic | Either → external model | Redacted text; untrusted content in spotlight tags | Quarantined documents; CNIC, phone, e-mail, IBAN values | `llm_gateway.complete()` |

**Honest note.** Investor ids are pseudonymous identifiers, not anonymous ones. In the demo both sides run in one process and one database, so the separation is enforced by code paths and audit, not by network or database permissions. Production would deploy the two sides separately with a formal API (see GOVERNANCE.md §9).

---

## 8. Configuration and environment

### 8.1 Files

| File | Content | Change process |
|---|---|---|
| `config/policy.yaml` | Tiers, roles, `canary_visible_roles`, `min_reason_length`, actions with tier and `approver_roles`. | File edit (demo). Production: change control. |
| `config/seed_config.yaml` | v1 thresholds with description and source procedure. Seeded once per key. | After seeding, only via Tier-2 `config.change_bundle`; editing the file does not change existing keys. |
| `.env` (from `.env.example`) | Environment variables below. Never committed (`.gitignore`). | Local. |

### 8.2 Governed thresholds (seed v1 and the circular's v2)

| Key | v1 | v2 | Source procedure |
|---|---|---|---|
| `surveillance.concentration_threshold_pct` | 20 | 10 | SP-04 |
| `surveillance.low_free_float_pct` | 25 | 25 | SP-04 |
| `surveillance.pre_announcement_window_days` | 3 | 5 | SP-07 |
| `surveillance.pre_announcement_min_price_move_pct` | 10 | 10 | SP-07 |
| `surveillance.wash_trade_window_minutes` | 5 | 5 | SP-02 |
| `kyc.edd_required_for_linked_accounts` | false | true | KP-05 |
| `kyc.high_risk_score_threshold` | 60 | 60 | KP-02 |
| `kyc.name_match_threshold` | 0.85 | 0.85 | KP-02 |

### 8.3 Environment variables

| Variable | Default | Effect |
|---|---|---|
| `CTOWER_LLM_MODE` | `auto` | `auto` = live if `OPENROUTER_API_KEY` is set, else mock; `live`; `mock` (network-free, deterministic). |
| `OPENROUTER_API_KEY` | empty | Enables live calls. Scrubbed from any stored error text. |
| `CTOWER_MODEL_PRIMARY` | `anthropic/claude-sonnet-4.5` | First model tried in live mode. |
| `CTOWER_MODEL_FALLBACK` | `google/gemini-2.5-flash` | Tried if the primary fails; then the deterministic mock (`fallback_mock`). |
| `CTOWER_DB` | `%LOCALAPPDATA%\ctower\ctower.db` | SQLite path. Tests set it to a temporary file. Kept outside OneDrive because OneDrive file locking breaks SQLite. |

Gateway constants (`llm_gateway.py`): HTTP timeout 60 s, default `max_tokens` 1500 (regulatory analysis uses 3000), temperature 0.1, logs truncated at 20,000 characters.

---

## 9. Deployment: demo vs production

| Aspect | Demo (this repository) | Production direction |
|---|---|---|
| Runtime | Python 3.12, virtual env at `%USERPROFILE%\.venvs\ctower`, `streamlit run app/Home.py`; `scripts/demo_e2e.py` for a headless run | Containerised services per entity behind the corporate network |
| Identity | Sidebar role switcher (`users.DEMO_USERS`) | SSO + MFA, directory-based roles, step-up for Tier 2 |
| Database | Single SQLite file, local | Managed, replicated database; separate PSX and NCCPL stores |
| Audit integrity | Hash chain + `verify_chain()` | Plus HSM-signed checkpoints, WORM storage, external anchoring, SIEM feed |
| Model | Mock by default; OpenRouter in live mode with redaction | Self-hosted model inside the controlled environment; gateway unchanged |
| Data | Synthetic only (`scripts/generate_synthetic_data.py`, seed 42) | Real data under data-protection controls; model validation |
| Entity separation | Logical (code paths, audit) | Physical/network separation with an audited link-service API |
| Config for business users | Streamlit config page; Tier-2 bundles | Dify front end that can read and file but never approve; same Tier-2 control |
| Testing | `python -m pytest -q` (core and module tests, temp DB, mock mode) | Plus red-team programme, load and resilience testing |

**Run commands (PowerShell, project root)**

```powershell
& "$env:USERPROFILE\.venvs\ctower\Scripts\Activate.ps1"
python scripts/generate_synthetic_data.py   # regenerate synthetic data and PDFs
python -m pytest -q                         # tests
python scripts/demo_e2e.py                  # headless run of the whole story
streamlit run app/Home.py                   # demo UI
```

---

## 10. User interface and presentation

The Streamlit app (`app/`) and the pitch deck (`presentation/index.html`) share one visual identity and the official logos in `presentation/assets/`. Pages: Overview, 01 Regulatory change, 02 Market surveillance, 03 KYC review, Approvals, Audit & evidence, Config & policy, How it fits in, What each institution gets, Presenter lab. Case pages open with a plain-language brief built from rule results (`app/briefs.py`, no AI). The Presenter lab is a read-only sandbox over the real guard, detectors and screening code. Details, conventions and verification tips: `docs/UI_AND_PRESENTATION.md`.
