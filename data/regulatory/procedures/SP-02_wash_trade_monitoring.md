# SP-02 — Wash Trade Monitoring
- Document ID: SP-02
- Owner: Head of Surveillance (PSX)
- Version: 2.4 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure sets out how the Surveillance Department detects, reviews and escalates possible wash trades, meaning trades in which there is no genuine change in beneficial ownership. Wash trades create a false impression of liquidity and undermine market confidence. Every alert must receive a documented human disposition.

## Scope
This procedure applies to all equity securities and exchange-traded funds listed on the exchange, across the regular, odd-lot and negotiated deal markets. It covers trades executed through all trading rights entitlement certificate holders (brokers) and their clients. Debt securities and derivatives are covered by separate procedures.

## Definitions
- **Wash trade:** A pair or series of trades in which the buyer and seller are the same beneficial owner, or are accounts acting in concert, so that no real transfer of economic risk takes place.
- **Linked accounts:** Accounts sharing a beneficial owner, a common UIN, or common contact details such as mobile number, email address or postal address.
- **Matching window:** The period within which an offsetting buy and sell are treated as potentially related.
- **Alert:** A system-generated flag requiring analyst review.

## Procedure
1. The surveillance system scans executed trades in near real time and at end of day.
2. For each security, the system identifies buy and sell executions where the counterparties are the same account or linked accounts.
3. Where offsetting executions fall within the matching window and are of comparable quantity (within 10% of each other), an alert is generated.
4. The assigned analyst reviews the alert within one business day, examining order entry times, the brokers involved, the price impact and the account history.
5. The analyst records a disposition: closed as no concern, closed with a broker advisory, or referred for investigation. A written reason is mandatory for each disposition.
6. Where the same account set generates three or more alerts in a calendar month, the analyst refers the matter to the Surveillance Manager regardless of individual dispositions.
7. Referred cases are reviewed by the Surveillance Manager, who decides whether to open a formal inquiry and whether to request information from the broker.
8. AI-assisted tools may be used to summarise trade sequences and propose a draft disposition. The analyst remains responsible for the final disposition and must not rely on an AI summary without checking the underlying trade data.

## Parameters
The following governed configuration keys control this procedure. Changes require approval under the change management process and the AI use policy (GP-01).

| Config key | Current value | Meaning |
|---|---|---|
| `surveillance.wash_trade_window_minutes` | 5 | Maximum time, in minutes, between offsetting buy and sell executions for them to be matched as a potential wash trade. |
## Escalation
- Analyst to Surveillance Manager: for repeat patterns, trades with a price impact above 5%, or where a broker is unresponsive.
- Surveillance Manager to Head of Surveillance: where a formal inquiry is opened or where linked accounts span more than one broker.
- Head of Surveillance to the Commission: where the matter is assessed as possible market manipulation, in line with the exchange's reporting obligations.

## Records
All alerts, analyst notes, dispositions, supporting data extracts and any AI-generated summaries are retained in the surveillance case management system for a minimum of five years. Records must show who made each disposition, when, and why. Records are available to Internal Audit and, on request, to the Commission.
