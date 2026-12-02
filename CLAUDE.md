# Project instructions

- Read `PLAN.md` first: it holds the design principles, interface contracts, status board, decision log and session log. §11 "How to resume" has the current state and open items.
- For anything in `app/`, `presentation/` or the look of the demo, also read `docs/UI_AND_PRESENTATION.md` (visual identity, page map, lab rules, verification gotchas).
- Follow the design principles in PLAN.md §2 for every change (AI never executes; deterministic detection; audit everything).
- Python venv lives at `%USERPROFILE%\.venvs\ctower` (outside OneDrive). Use `& "$env:USERPROFILE\.venvs\ctower\Scripts\python.exe"`.
- Runtime DB is outside OneDrive (`%LOCALAPPDATA%\ctower\ctower.db`); tests use a temp DB via the `CTOWER_DB` env var.
- All data is synthetic/fictional. Never add real tickers, real people or real regulator text. Cited public facts and studies in the deck/benefits page are the exception; keep their sources listed.
- UI rules: no emoji; use the helpers in `app/common.py` (`page_setup`, `section`, `panel`, `tabs`, `prov`/tags, `table`, `logo`); never render untrusted text as HTML; the Presenter lab stays read-only; PSX viewers never see NCCPL personal data.
- Projections (time saved etc.) must stay labelled as assumptions next to their cited measured effect. Don't invent PKR savings.
- Verify UI changes in the browser (`.claude/launch.json`: `control-tower` on 8502, `deck` on 8600) and run `python -m pytest -q` before finishing.
- After finishing work, update PLAN.md (Status board, Decision log, Session log) and any doc your change makes stale: README.md, docs/DEMO_SCRIPT.md (labels must match the UI), docs/UI_AND_PRESENTATION.md, docs/ARCHITECTURE.md, docs/GOVERNANCE.md.
