# SP-04 — Concentration Monitoring in Thinly Traded Securities
- Document ID: SP-04
- Owner: Head of Surveillance (PSX)
- Version: 3.1 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure describes how the Surveillance Department monitors trading concentration in thinly traded securities. Securities with a small free float are more vulnerable to manipulation, because a single participant or a coordinated group can dominate daily volume and move the price.

## Scope
This procedure applies to all listed equity securities whose free float falls below the low free float threshold set out in the Parameters section, for activity in the regular market.

## Definitions
- **Free float:** The percentage of a company's issued shares available for trading by the public, excluding shares held by sponsors, directors, associated companies and strategic holders.
- **Thinly traded security:** A security whose free float is below the low free float threshold.
- **Concentration:** The share of a security's daily traded volume (buy side or sell side) attributable to one account or one cluster of linked accounts.
- **Account cluster:** A group of accounts linked by common contact details, such as a shared mobile number, email address or postal address, as recorded in the central KYC records.

## Procedure
1. Each morning, the surveillance system refreshes the list of thinly traded securities using the latest free float data.
2. At end of day, for each thinly traded security, the system calculates buy-side and sell-side concentration per account and per account cluster.
3. Where any account or cluster exceeds the concentration threshold, an alert is generated and assigned to an analyst.
4. The analyst reviews the alert within one business day, considering price movement, the time profile of orders, any corporate announcements, and the account's past activity.
5. The analyst checks whether any account in the cluster is already under surveillance review or subject to enhanced due diligence.
6. The analyst records a disposition with a written reason: no concern, monitor for ten trading days, or refer for investigation.
7. Where an account cluster triggers alerts on three or more trading days within a rolling month, the case is automatically referred to the Surveillance Manager.
8. AI tools may assist by assembling cluster information and drafting a case summary. The analyst remains accountable for the disposition.

## Parameters
The following governed configuration keys control this procedure:

| Config key | Current value | Meaning |
|---|---|---|
| `surveillance.concentration_threshold_pct` | 20 | Alert threshold, as a percent of daily traded volume, measured per account or per cluster of accounts linked by common contact details. |
| `surveillance.low_free_float_pct` | 25 | Securities with free float below this percentage are treated as thinly traded and fall within this procedure. |

Changes to these keys require approval through the change management process and in line with the AI use policy (GP-01).

## Escalation
- Analyst to Surveillance Manager: repeat alerts, price movement above 10% in the alert day, or clusters spanning multiple brokers.
- Surveillance Manager to Head of Surveillance: when a formal inquiry is opened or a broker is asked for client information.
- Head of Surveillance to the Commission: when there are reasonable grounds to suspect manipulation.
- Surveillance to NCCPL KYC Compliance: where an account cluster under review may require enhanced due diligence under KP-05.

## Records
Alerts, cluster compositions, analyst notes, dispositions and any AI-generated drafts are retained in the case management system for at least five years. Each record must identify the officer responsible for the disposition and the reason given.
