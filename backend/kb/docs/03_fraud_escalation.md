# Fraud Escalation Policy
**Document ID:** `03_fraud_escalation`
**Effective Date:** `2025-03-01`

## §1.1 Velocity & Chargeback Flags
Accounts exhibiting high refund velocity (3 or more refund requests within 14 days) or flagged with `velocity_flag` must be placed on `FRAUD_HOLD` and escalated to the Trust & Safety queue prior to any payout.

## §2.1 Address & Billing Risk Verification
Orders with mismatched billing/shipping countries combined with expedited high-ticket electronics require manual Trust & Safety review before refund execution.

## §3.1 High-Value Refund Manager Approval Threshold
Under the original 2025 baseline rule, any single refund exceeding **$1,000** for non-Enterprise accounts required Manager Approval and escalation before execution.
*Superseding Amendment: Effective `2026-10-01`, [2026 Q4 Policy Addendum §2.1] lowers this Manager Approval threshold from **$1,000 to $500** for all non-Enterprise accounts (`Standard` and `Plus`).*

## §3.2 Enterprise High-Value Exemption
Enterprise tier accounts are exempt from the standard high-value escalation hold up to **$2,500**, provided there is no active chargeback dispute or velocity fraud flag on the account.
