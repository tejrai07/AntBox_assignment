# Payment Methods, Partial Refunds & Store Credit Policy
**Document ID:** `09_payment_and_disputes`
**Effective Date:** `2025-03-20`

## §1.1 Partial Refunds & Remaining Refundable Balance
Partial refunds are strictly bounded by the order's remaining refundable balance (`order_total - already_refunded`). Multiple partial refunds may be issued over time only while `remaining_refundable_balance > 0`.

## §2.1 Double-Refund Prevention & Idempotency
Every refund execution must supply a unique `idempotency_key` enforced at the database layer. Orders that have already been fully refunded (`remaining_refundable_balance == 0`) are strictly ineligible for any additional refund.

## §3.1 Store Credit Option
For `changed_mind` returns, customers may choose Store Credit instead of an original-payment refund to receive a **10% bonus credit** (capped at $50) with restocking fees waived, subject to remaining balance limits.

## §4.1 Active Chargeback Disputes
If an order is associated with an open payment dispute or chargeback (`has_chargeback = true`), automated refund execution is strictly **blocked** and the ticket must be escalated to the Billing Disputes team to prevent double recovery.
