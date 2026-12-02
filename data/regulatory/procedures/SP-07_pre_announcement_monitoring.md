# SP-07 — Pre-Announcement Trading Monitoring
- Document ID: SP-07
- Owner: Head of Surveillance (PSX)
- Version: 1.8 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure governs the review of unusual trading that takes place shortly before a listed company discloses price-sensitive information. Such trading may indicate misuse of inside information. The procedure ensures that suspicious pre-announcement activity is identified, reviewed by an analyst and escalated where appropriate.

## Scope
This procedure applies to all listed equity securities and to all price-sensitive announcements disseminated through the exchange's corporate announcement system, including financial results, dividend or bonus declarations, mergers, acquisitions, material contracts and changes in control.

## Definitions
- **Price-sensitive announcement:** A disclosure by a listed company that could reasonably be expected to have a material effect on the price of its securities.
- **Monitoring window:** The number of trading days immediately before the announcement over which trading is examined.
- **Price move:** The percentage change in closing price from the day before the monitoring window begins to the last trading day before the announcement.
- **Unusual position build-up:** Net purchases or sales by an account or linked accounts that are materially larger than that account's average activity in the security over the previous 60 trading days.

## Procedure
1. When a price-sensitive announcement is published, the surveillance system automatically opens a review record for the security.
2. The system examines trading during the monitoring window and calculates the price move.
3. Where the price move equals or exceeds the minimum price move parameter, in the same direction as the expected market reaction to the announcement, an alert is generated.
4. For each alert, the system lists accounts with unusual position build-up during the window, including accounts linked by common contact details.
5. The analyst reviews the alert within two business days. The review considers media reports, sector movements, and whether any listed accounts belong to insiders, their relatives or connected entities.
6. The analyst may request the company's insider list from the Listing Department.
7. The analyst records a disposition with a mandatory written reason: explained by public information, no concern, or refer for investigation.
8. AI tools may be used to summarise news coverage and draft an initial analysis. The analyst verifies the summary and remains accountable for the disposition.

## Parameters
The following governed configuration keys control this procedure:

| Config key | Current value | Meaning |
|---|---|---|
| `surveillance.pre_announcement_window_days` | 3 | Number of trading days before a price-sensitive announcement that are examined for unusual trading. |
| `surveillance.pre_announcement_min_price_move_pct` | 10 | Minimum percentage price move during the monitoring window required to generate an alert. |

Any change to these keys must follow the change management process and the AI use policy (GP-01).

## Escalation
- Analyst to Surveillance Manager: where accounts linked to insiders show unusual build-up, or where the price move exceeds 20%.
- Surveillance Manager to Head of Surveillance: where a formal inquiry is opened.
- Head of Surveillance to the Commission: where there are reasonable grounds to suspect insider trading.
- Surveillance to the Listing Department: where the timing of the company's disclosure appears delayed.

## Records
Review records, account lists, insider list requests, analyst notes, dispositions and AI-generated drafts are retained for at least five years in the case management system. Each disposition record must identify the responsible officer and state the reason.
