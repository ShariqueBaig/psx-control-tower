# KP-05 — Enhanced Due Diligence
- Document ID: KP-05
- Owner: Head of KYC Compliance (NCCPL)
- Version: 2.2 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure sets out the enhanced due diligence (EDD) measures applied to customers that present a higher risk of money laundering, terrorist financing or market abuse. EDD goes beyond standard customer due diligence (KP-02) to obtain additional assurance about the customer's identity, source of funds and intended activity.

## Scope
This procedure applies to customers in the central KYC records that are:
- classified as high risk under KP-02;
- identified as politically exposed persons;
- resident in or connected to higher-risk jurisdictions; or
- referred by the Surveillance Department or the KYC Manager.

## Definitions
- **EDD:** Additional verification and review measures applied to higher-risk customers.
- **Source of funds:** The origin of the money used to fund the account and trading activity.
- **Linked account:** An account sharing contact details (mobile number, email address or postal address) with another account in the central KYC records.
- **Account under surveillance review:** An account that is the subject of an open surveillance alert referred for investigation or an active inquiry.

## Procedure
1. When a customer enters EDD, the system opens an EDD case and assigns it to a KYC officer.
2. The officer requests, through the intermediary, evidence of source of funds and source of wealth, such as salary certificates, tax returns, business financial statements or property sale documents.
3. The officer obtains a description of the customer's expected trading activity and compares it with declared income.
4. For PEPs, the officer obtains senior management approval from the KYC Manager before the account is activated or retained.
5. The officer reviews any links to other accounts. Where the customer shares contact details with an account under surveillance review, the officer considers whether to apply EDD to the linked account. Under the current configuration, EDD for linked accounts is at the officer's discretion and is not applied automatically.
6. The officer records a decision with a mandatory written reason: approve with ongoing monitoring, approve with restrictions, or decline.
7. Approved EDD customers are subject to annual review and to transaction monitoring with lower alert thresholds.
8. AI tools may be used to analyse documents and draft a source-of-funds assessment. The officer verifies the analysis and remains accountable for the decision.

## Parameters
The following governed configuration key controls this procedure:

| Config key | Current value | Meaning |
|---|---|---|
| `kyc.edd_required_for_linked_accounts` | false | When false, EDD for accounts linked by shared contact details to an account under surveillance review is applied at the officer's discretion. When true, EDD is mandatory for such linked accounts. |

Changes to this key follow the change management process and the AI use policy (GP-01).

## Escalation
- KYC officer to KYC Manager: PEP approvals, unexplained source of funds, or refusal by the customer to provide information.
- KYC Manager to Head of KYC Compliance: declines involving significant balances or cases linked to surveillance inquiries.
- Head of KYC Compliance to the Money Laundering Reporting Officer: where a suspicious transaction report may be needed.
- KYC Compliance to PSX Surveillance: where EDD findings are relevant to an open surveillance case.

## Records
EDD case files, supporting documents, approvals, officer decisions with reasons, and AI-generated analyses are retained for at least five years after the business relationship ends.
