# GP-01 — Policy on the Use of Artificial Intelligence
- Document ID: GP-01
- Owner: Chief Risk Officer
- Version: 1.2 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This policy sets the conditions under which artificial intelligence (AI) tools may be used in regulated activities at the exchange and the clearing company. Its central principle is that AI may analyse information and draft proposals, but it never executes changes on its own. Every action with regulatory, operational or financial effect is taken by an accountable human.

## Scope
This policy applies to all AI tools, including language models, scoring models and automated agents, used at PSX and NCCPL in surveillance, KYC, risk, operations and compliance.

## Definitions
- **AI output:** Any analysis, summary, score, recommendation or draft produced by an AI tool.
- **Maker-checker:** A control in which one person prepares or approves an action and a second, different person independently approves it.
- **Kill switch:** A control that immediately suspends all AI tools within a defined scope.
- **Quarantine:** Isolation of an input document from AI processing pending human review.

## Procedure
1. **Analyse and draft only.** AI tools may read data, analyse it and draft proposals. They must not execute any change to production systems, configurations, customer records or market operations.
2. **Risk tiers.** Every proposed action is assigned a risk tier before approval:
   - **Tier 0:** Read-only access and analysis. No approval required.
   - **Tier 1:** Low-impact changes, such as report formats or non-governed settings. Approval by one authorised human.
   - **Tier 2:** Changes to governed configuration keys, such as surveillance thresholds or KYC parameters. Approval by two distinct authorised humans under maker-checker.
   - **Tier 3:** Any action involving money, settlement, margin or collateral. Prohibited for AI; such actions may only be initiated and completed by humans through existing controls.
3. **Mandatory reasons.** Every approval or rejection of an AI-drafted proposal must include a written reason from the human decision-maker.
4. **Audit log.** All AI inputs, outputs, proposals and human decisions are written to a tamper-evident audit log, in which each entry is cryptographically chained to the previous one.
5. **Retention.** AI outputs and related decisions are retained for five years.
6. **Kill switch.** The Chief Risk Officer, the Chief Information Security Officer or their delegates may activate the kill switch at any time. Activation is logged.
7. **Prompt-injection quarantine.** Documents received from outside the organisation are scanned before AI processing. Any document containing embedded text that appears designed to manipulate the behaviour of an AI tool is quarantined and reviewed by a human before further use.
8. **External models.** Only synthetic or redacted data may be sent to AI models hosted outside the organisation's controlled environment. Customer identifiers, account numbers and non-public market data must not be shared.
9. **Model inventory.** Each AI tool has a named accountable owner who maintains its documentation and validation records.

## Parameters
This policy does not define governed configuration keys. Tier assignments for governed configuration keys are maintained in the configuration registry.

## Escalation
- Any staff member to the Chief Risk Officer: suspected misuse of AI, unexpected AI behaviour, or a quarantined document.
- Chief Risk Officer to the Board Risk Committee: kill switch activations and material AI incidents.
- Chief Risk Officer to the Commission: where an AI incident affects regulated activities, in line with applicable requirements.

## Records
The audit log, AI outputs, approvals with reasons, kill switch activations and quarantine records are retained for five years and made available to Internal Audit and the Commission on request.
