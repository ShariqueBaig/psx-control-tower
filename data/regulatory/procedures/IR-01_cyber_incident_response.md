# IR-01 — Cyber Incident Response
- Document ID: IR-01
- Owner: IT Security (PSX & NCCPL)
- Version: 2.0 (effective 2026-01-15)
- Status: ILLUSTRATIVE INTERNAL PROCEDURE — FICTIONAL, FOR ACADEMIC DEMONSTRATION

## Purpose
This procedure sets out how PSX and NCCPL detect, classify, contain, recover from and report cyber incidents. It aims to protect the availability and integrity of trading and clearing systems, limit harm to market participants, and meet reporting obligations to the Commission.

## Scope
This procedure applies to all information systems operated by or on behalf of PSX and NCCPL, including trading engines, clearing and settlement systems, the central KYC platform, member connectivity, corporate IT and AI tools. It covers employees, contractors and third-party service providers.

## Definitions
- **Cyber incident:** An event that actually or potentially compromises the confidentiality, integrity or availability of an information system or the data it holds.
- **Significant incident:** A cyber incident that disrupts trading, clearing or settlement; compromises customer or market data; affects multiple market participants; or is likely to attract public attention.
- **Incident Response Team (IRT):** The team led by IT Security that coordinates the response.
- **Classification time:** The time at which the Incident Commander formally classifies an incident as significant.

## Procedure
1. **Detection.** Incidents are detected through security monitoring tools, staff reports, member reports or third-party notifications. Any staff member who suspects an incident must report it to the IT Security hotline immediately.
2. **Triage.** The on-duty security analyst logs the incident, gathers initial evidence and assigns a provisional severity.
3. **Internal escalation.** Any incident with a provisional severity of medium or higher is escalated to the Incident Commander and the Chief Information Security Officer within 1 hour of detection.
4. **Classification.** The Incident Commander decides whether the incident is significant and records the classification time.
5. **Containment.** The IRT isolates affected systems, revokes compromised credentials and, where AI tools may be affected, requests activation of the kill switch under GP-01.
6. **Regulatory notification.** For significant incidents, the Chief Information Security Officer notifies the Commission within 24 hours of classification as significant, providing an initial description, an assessment of the impact and the containment measures taken. Follow-up reports are submitted as material information becomes available.
7. **Communication.** The Corporate Communications team, with approval of the Managing Director, informs market participants where they are affected.
8. **Recovery.** Systems are restored from verified backups, and integrity checks are completed before resumption of trading or clearing.
9. **Post-incident review.** Within 20 business days of closure, the IRT prepares a root-cause report with corrective actions, which is presented to the Board Risk Committee.

## Parameters
This procedure does not reference governed configuration keys. The time limits that apply are:
- internal escalation to the Incident Commander: within 1 hour of detection;
- notification to the Commission: within 24 hours of classification as significant;
- post-incident report: within 20 business days of closure.

## Escalation
- Security analyst to Incident Commander and CISO: within 1 hour for medium or higher severity.
- CISO to Managing Directors of PSX and NCCPL: all significant incidents.
- CISO to the Commission: significant incidents, within the notification time limit.
- Managing Directors to the Board Risk Committee: significant incidents and post-incident reports.

## Records
Incident logs, evidence, classification decisions, notifications to the Commission, communications and post-incident reports are retained for at least five years. Evidence is preserved in a manner that maintains chain of custody.
