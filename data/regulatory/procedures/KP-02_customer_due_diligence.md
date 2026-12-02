# KP-02 — Customer Due Diligence
- Document ID: KP-02
- Owner: Head of KYC Compliance (NCCPL)
- Version: 4.0 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure sets out the customer due diligence (CDD) steps applied when investor accounts are registered or updated in the central KYC organisation maintained by the clearing company. It ensures that customers are identified and verified, that their risk is assessed consistently, and that higher-risk customers are routed to enhanced due diligence.

## Scope
This procedure applies to all individual and corporate investor accounts submitted by brokers and other intermediaries for registration in the central KYC records, and to periodic reviews and material changes to existing records.

## Definitions
- **CDD:** The process of identifying a customer, verifying identity documents, understanding the nature of the relationship and assessing risk.
- **Risk score:** A score from 0 to 100 produced by the risk scoring model, where higher scores indicate higher risk.
- **PEP:** A politically exposed person, including close family members and known associates.
- **Name match score:** A similarity score between 0 and 1 comparing a customer's name with entries on sanctions and PEP lists.
- **EDD:** Enhanced due diligence, governed by KP-05.

## Procedure
1. The intermediary submits the customer's application, identity documents and declared information through the KYC portal.
2. The system validates identity numbers against the national identity database and checks mandatory fields.
3. The system screens the customer's name against sanctions and PEP lists. Any match at or above the name match threshold is flagged for manual review.
4. The system calculates a risk score using the following risk factors:
   - sanctions or PEP screening hits;
   - inconsistencies in data across documents (for example, differing dates of birth or addresses);
   - mismatch between declared income or net worth and expected trading turnover;
   - links, through shared contact details, to accounts under active surveillance review;
   - document integrity concerns, such as altered images or expired documents.
5. Customers with a risk score at or above the high-risk threshold are classified as high risk and routed to EDD under KP-05.
6. A KYC officer reviews every flagged case and records a decision (approve, request further information, or decline) with a mandatory written reason.
7. AI tools may be used to extract document data, compare documents and draft a review note. The KYC officer must verify extracted data against the source documents and remains accountable for the decision.
8. Approved accounts are reviewed periodically: high risk annually, others every three years, or sooner upon a trigger event.

## Parameters
The following governed configuration keys control this procedure:

| Config key | Current value | Meaning |
|---|---|---|
| `kyc.high_risk_score_threshold` | 60 | Risk score at or above which a customer is classified as high risk and routed to EDD. |
| `kyc.name_match_threshold` | 0.85 | Minimum name similarity score at which a sanctions or PEP screening result is treated as a potential match. |

Changes to these keys follow the change management process and the AI use policy (GP-01).

## Escalation
- KYC officer to KYC Manager: confirmed sanctions matches, PEP customers, or suspected forged documents.
- KYC Manager to Head of KYC Compliance: where a decline involves a large intermediary or a suspicious transaction report may be required.
- Head of KYC Compliance to the Money Laundering Reporting Officer: where there are grounds for suspicion.

## Records
Application data, screening results, risk scores, officer decisions with reasons, and AI-generated extractions and drafts are retained for at least five years after the account is closed.
