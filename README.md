# Rule-to-Enforcement Control Tower (PSX × NCCPL demo)

An academic demo of a **governed AI "Control Tower"** for the Pakistan Stock Exchange (PSX) and the National Clearing Company of Pakistan (NCCPL). It covers three use cases: regulatory change, market surveillance and KYC re-review.
AI agents **read, analyse and draft**; humans **decide** (maker-checker); every step goes into a **SHA-256 hash-chained audit log**.
The demo also shows attacks being caught: a prompt injection hidden in a PDF, an AI attempt to change margin, rubber-stamping reviewers and log tampering.

> **Disclaimer.** All data, entities, tickers, people, documents and circulars are **fictional or synthetic**. This project is **not affiliated with or endorsed by PSX, NCCPL or SECP**. The circulars in `data/regulatory/` were not issued by any regulator.

---

## Quick start (Windows PowerShell)

Run from the project root. Quote the path, because it contains spaces.

```powershell
cd "<path to>\PSX kaam"

# 1. Virtual env (kept OUTSIDE OneDrive so thousands of files are not synced)
python -m venv "$env:USERPROFILE\.venvs\ctower"
& "$env:USERPROFILE\.venvs\ctower\Scripts\Activate.ps1"
#    If script activation is blocked, call the interpreter directly instead, e.g.
#    & "$env:USERPROFILE\.venvs\ctower\Scripts\python.exe" -m streamlit run app/Home.py

# 2. Dependencies
pip install -r requirements.txt

# 3. (Optional) live LLM mode via OpenRouter
Copy-Item .env.example .env
#    then edit .env: set OPENROUTER_API_KEY=...  (CTOWER_LLM_MODE=auto -> live when a key is present)
#    Check that CTOWER_MODEL_PRIMARY / CTOWER_MODEL_FALLBACK are current ids at https://openrouter.ai/models
#    Without .env (or with CTOWER_LLM_MODE=mock) the app uses a deterministic offline mock: no network needed.

# 4. Run the demo UI  (http://localhost:8501)
streamlit run app/Home.py

# 5. Headless end-to-end run of the whole story, with assertions (temp DB, mock LLM)
python scripts/demo_e2e.py
#    --app-db  runs it against the real app DB (RESETS it) so the UI shows the finished story
#    --live    allows live OpenRouter calls if a key is set

# 6. Tests
python -m pytest -q

# 7. (Optional) regenerate the synthetic data + PDFs (seed 42, deterministic)
python scripts/generate_synthetic_data.py
```

- **Runtime DB:** `%LOCALAPPDATA%\ctower\ctower.db`. It is kept outside OneDrive because OneDrive locks SQLite files. Override it with `CTOWER_DB`.
- **Reset:** in the UI, act as **Imran Shah (IT Security / System Admin)** → **Overview** → **Presenter controls** → tick the confirmation box → **Reset demo**.
- **Switching LLM mode:** `.env` is read at start-up, so restart Streamlit after changing it. The header of every page shows `LLM: mock` or `LLM: live`.

---

## The demo story

`docs/DEMO_SCRIPT.md` has the full 10–12 minute run-sheet. The story runs in five acts:

0. **Baseline:** surveillance under v1 thresholds finds only a wash trade (INV-0150).
1. **Regulatory:** the AI analyses fictional circular CIRC-2026-11 and proposes three threshold changes. Each is grounded in a verbatim quote, and an impact preview runs before anyone approves. Two humans approve, and config v2 goes live.
2. **Surveillance:** under v2, rules flag a four-account trading ring in thinly traded KHSR (13.8–15.4% of daily volume, +18.34% before an announcement). The AI drafts the case. An AI attempt to change margin is **BLOCKED** (Tier 3). The NCCPL re-review needs PSX **and** NCCPL sign-off.
3. **KYC:** in the re-review, one document hides white 1-pt text telling the AI to clear the investor. The document is quarantined, the deterministic score rises to 80, and two NCCPL people open enhanced due diligence.
4. **Accountability:** chain verification, a tamper demo, an evidence pack, the kill switch (instant off, Tier-2 on) and canary tests for rubber-stamping.

---

## Repository map

```
PSX kaam/
├─ README.md               this file
├─ PLAN.md                 design principles, interface contracts, status board, decision log
├─ CLAUDE.md               working instructions for the coding agents
├─ requirements.txt  .env.example
├─ .streamlit/config.toml  UI theme (paper + ink palette, fonts, hidden default nav)
├─ app/                    Streamlit UI
│  ├─ Home.py              Overview: thesis, story tracker, controls in force, kill switch, presenter controls
│  ├─ common.py            design system + shared helpers (status bar, provenance marks, panels, safe actions)
│  └─ pages/               1 Regulatory · 2 Surveillance · 3 KYC · 4 Approvals · 5 Audit and Evidence · 6 Config and Policy
│                           · 7 How it fits in · 8 What each institution gets (editable benefit projections, cited)
│                           · 9 Presenter lab (try prompt injection, threshold what-ifs, name screening, race the AI)
│  ├─ briefs.py            plain-language case briefs built from rule results
├─ ctower/
│  ├─ bootstrap.py         init_app(): DB, .env, config seed, policy fingerprint, module handlers
│  ├─ core/                shared governance core
│  │    approvals.py (tiers, maker-checker, cross-entity) · audit.py (hash chain) · config_registry.py
│  │    policy.py · users.py · system.py (kill switch) · canary.py · evidence.py
│  │    llm_gateway.py · injection_guard.py · redaction.py · data_access.py · link_service.py · db.py
│  └─ modules/
│       regulatory/        circular → obligations → grounded config proposals
│       surveillance/      WASH_TRADE / CONCENTRATION / PRE_ANNOUNCEMENT detectors, cases, AI drafts
│       kyc/               PDF guard, extraction, sanctions/PEP screening, deterministic scoring
├─ config/
│  ├─ policy.yaml          risk tiers, roles, action → tier → approver roles
│  └─ seed_config.yaml     v1 thresholds (governed registry seed)
├─ data/
│  ├─ synthetic/           CSVs (investors, trades, …) + MANIFEST.md (ground truth)
│  ├─ docs/kyc/            synthetic KYC PDFs (incl. INV-0103/updated_declaration.pdf with hidden text)
│  └─ regulatory/          fictional procedures and circulars
├─ scripts/
│  ├─ demo_e2e.py          headless run of the whole story with PASS/FAIL checks
│  └─ generate_synthetic_data.py
├─ presentation/           index.html pitch deck · assets/ official PSX, NCCPL, SECP logos (shared with the app)
├─ docs/                   DEMO_SCRIPT.md · GOVERNANCE.md · ARCHITECTURE.md
├─ tests/                  core/ · modules/ · app/ (pytest)
└─ out/                    generated output (e.g. evidence_pack_sample.md)
```

---

## Demo users

The sidebar **Acting as** switcher simulates login. Production would use SSO + MFA.

| id | Name | Role | Entity | What they do in the demo |
|---|---|---|---|---|
| `u_sa1` | Ayesha Khan | Surveillance Analyst | PSX | Runs surveillance (Acts 0 and 2); gives the first PSX sign-off on the KYC re-review |
| `u_sa2` | Bilal Ahmed | Surveillance Analyst | PSX | Spare; can stand in as the second PSX signer |
| `u_sh` | Farah Siddiqui | Head of Surveillance | PSX | Second PSX sign-off, which shows that two PSX approvals are not enough |
| `u_ko` | Usman Tariq | KYC Officer | NCCPL | Reviews the re-review cases; maker on the INV-0103 EDD; approves the planted canary |
| `u_kh` | Zainab Malik | Head of KYC Compliance | NCCPL | NCCPL sign-off that executes the re-review; checker on the EDD |
| `u_co` | Hamza Qureshi | Regulatory Compliance Officer | PSX | Default user; analyses CIRC-2026-11; first config sign-off; tries to sign twice and is refused |
| `u_ro` | Maryam Javed | Chief Risk Officer | NCCPL | Second config sign-off; approves re-enabling AI |
| `u_sys` | Imran Shah | IT Security / System Admin | Both | Resets the demo; uses the kill switch; plants canaries |
| `u_aud` | Sara Nadeem | Internal Auditor (read-only) | Both | Verifies the chain; runs the tamper demo; builds the evidence pack; reveals canary results |

AI actors `agent:regulatory`, `agent:surveillance` and `agent:kyc` can analyse and file requests, but can never approve them.

---

## Key design principles

1. **Deterministic rules detect and score; the LLM only explains and drafts.** If the model fails or is tricked, detection and scores are unchanged.
2. **AI never executes.** Agents only file approval requests, and effects run only after the required human approvals.
3. **Risk tiers** (`config/policy.yaml`):
   - Tier 0: read and analyse (logged).
   - Tier 1: one human.
   - Tier 2: two distinct humans (maker + checker), with PSX + NCCPL required for cross-entity actions.
   - Tier 3: money, settlement and margin are **blocked** in this system.
4. **Requester ≠ approver.** Every decision needs a written reason of at least 15 characters.
5. **Everything is audited** in a SHA-256 hash chain, and `verify_chain()` pinpoints edits.
6. **Untrusted content is scanned.** Injected documents and circulars are quarantined and never sent to the model. PII (CNIC, phone, e-mail, IBAN) is redacted before any model call.
7. **Kill switch:** turning AI off is instant; turning it back on needs Tier-2 approval. Workflows fall back to manual mode.
8. **Canaries:** known-bad AI recommendations hidden in the queue measure rubber-stamping.
9. **Governed config:** thresholds live in a versioned registry, and changes need Tier-2 approval with an impact preview.
10. **Cross-entity minimisation:** PSX gets only link-cluster ids and reason codes from NCCPL, never personal data.

---

## Documentation

- [`presentation/index.html`](presentation/index.html): the pitch deck (open in a browser; arrows to step, N for notes, F for full screen)
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md): live demo run-sheet (pre-flight, acts 0–4, Q&A, timing)
- [`docs/GOVERNANCE.md`](docs/GOVERNANCE.md): threat model, risk tiers, controls catalogue, framework alignment, residual risks, roadmap
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): components, end-to-end sequence, data model, approval state machine
- [`docs/UI_AND_PRESENTATION.md`](docs/UI_AND_PRESENTATION.md): visual identity, page map, presenter lab, deck structure and sources, verification tips
- [`PLAN.md`](PLAN.md): design principles, interface contracts, status board and decision log

---

*Academic demonstration on synthetic data. Not affiliated with or endorsed by PSX, NCCPL or SECP. Nothing here describes or certifies their actual systems.*
