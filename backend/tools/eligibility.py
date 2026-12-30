"""Tool 2: 100% deterministic policy eligibility and refund math engine in Python."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Optional

from backend.config import (
    CARRIER_DELAY_SLA_DAYS,
    DAMAGED_ENTERPRISE_WINDOW_DAYS,
    DAMAGED_REPORT_WINDOW_DAYS,
    ENTERPRISE_GRACE_DAYS,
    ENTERPRISE_HIGH_VALUE_THRESHOLD_USD,
    EU_COOLING_OFF_DAYS,
    LOST_PACKAGE_DAYS,
    PHOTO_PROOF_THRESHOLD_USD,
    PRE_ADDENDUM_HIGH_VALUE_THRESHOLD_USD,
    Q4_ADDENDUM_EFFECTIVE_DATE,
    Q4_HIGH_VALUE_THRESHOLD_USD,
    Q4_HOLIDAY_END,
    Q4_HOLIDAY_RETURN_WINDOW_DAYS,
    Q4_HOLIDAY_START,
    RESTOCKING_FEE_GRACE_DAYS,
    RESTOCKING_FEE_RATE,
    STANDARD_RETURN_WINDOW_DAYS,
    get_reference_date,
)
from backend.tools.order_lookup import order_lookup
from backend.tools.schemas import EligibilityOutput, RefundReason, RequestedAction


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _deny(
    order_id: str,
    applied_rules: list[str],
    citations: list[str],
    reason: str,
    requires_escalation: bool = False,
    escalation_reason: Optional[str] = None,
) -> EligibilityOutput:
    return EligibilityOutput(
        order_id=order_id,
        eligible=False,
        requires_escalation=requires_escalation,
        escalation_reason=escalation_reason,
        max_refundable_amount=0.0,
        calculated_refund_amount=0.0,
        restocking_fee=0.0,
        restocking_fee_rate=0.0,
        shipping_refund=0.0,
        applied_rules=applied_rules,
        policy_citations=_dedupe_preserve(citations),
        denial_reason=reason,
        requires_shipment_cancel=False,
    )


def evaluate_eligibility(
    order_id: str,
    reason: RefundReason,
    requested_action: RequestedAction,
    requested_amount: Optional[float] = None,
    reference_date: Optional[date] = None,
    db_path: Optional[Path] = None,
) -> EligibilityOutput:
    """Evaluate refund/cancellation eligibility and math using strict backend rules."""
    order = order_lookup(order_id=order_id, db_path=db_path)
    if not order.found:
        return _deny(
            order_id=order_id.strip().upper(),
            applied_rules=["Order lookup failed: order ID does not exist."],
            citations=[],
            reason=order.error or f"Order {order_id} not found.",
        )

    ref_date = reference_date or get_reference_date()
    applied_rules: list[str] = []
    citations: list[str] = []

    tier = order.tier or "Standard"
    region = order.region or "US"
    status = order.order_status or "DELIVERED"
    item_category = order.item_category or "physical"

    # 1. Remaining refundable balance & double-refund guard
    if order.remaining_refundable_balance <= 0.0:
        applied_rules.append(
            f"Remaining refundable balance is $0.00 (already refunded ${order.already_refunded:.2f} of ${order.order_total:.2f})."
        )
        citations.append("Payment Methods, Partial Refunds & Store Credit Policy §2.1")
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason=f"Order {order.order_id} has already been fully refunded (${order.already_refunded:.2f} of ${order.order_total:.2f}).",
        )

    # 2. Chargeback & Velocity fraud blocks
    if order.has_chargeback:
        applied_rules.append("Active payment dispute / chargeback blocks automated refund.")
        citations.append("Payment Methods, Partial Refunds & Store Credit Policy §4.1")
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason="Automated refund blocked due to an open chargeback dispute; escalated to Billing Disputes.",
            requires_escalation=True,
            escalation_reason="Active chargeback dispute on order.",
        )

    if order.velocity_flag:
        applied_rules.append("Account velocity fraud flag active -> FRAUD_HOLD escalation required.")
        citations.append("Fraud Escalation Policy §1.1")
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason="Account has a velocity fraud flag; placed on FRAUD_HOLD for Trust & Safety review.",
            requires_escalation=True,
            escalation_reason="Account velocity fraud flag triggered.",
        )

    order_dt = date.fromisoformat(order.order_date) if order.order_date else ref_date
    delivery_dt = date.fromisoformat(order.delivery_date) if order.delivery_date else None
    promised_dt = date.fromisoformat(order.promised_delivery_date) if order.promised_delivery_date else ref_date
    days_since_order = (ref_date - order_dt).days
    days_since_delivery = (ref_date - delivery_dt).days if delivery_dt else 0

    effective_defective = bool(order.is_defective or reason in ("defective", "damaged", "missing_item"))

    # 3. Digital goods & subscription rules
    if item_category == "digital_activated" and not effective_defective:
        applied_rules.append("Activated/downloaded digital goods are non-refundable unless defective.")
        citations.append("Digital Goods & Subscriptions Policy §1.1")
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason="Digital goods and license keys are non-refundable once downloaded or activated.",
        )

    if item_category == "digital_unactivated":
        if days_since_order > 14:
            applied_rules.append(f"Unactivated digital order is {days_since_order} days old (> 14-day limit).")
            citations.append("Digital Goods & Subscriptions Policy §2.1")
            return _deny(
                order.order_id,
                applied_rules,
                citations,
                reason="Unactivated digital purchases must be refunded within 14 days of purchase.",
            )
        applied_rules.append("Unactivated digital item within 14 days -> 100% refundable.")
        citations.append("Digital Goods & Subscriptions Policy §2.1")

    if item_category == "subscription_monthly":
        applied_rules.append("Monthly subscription charges are non-refundable for the current billing cycle.")
        citations.append("Digital Goods & Subscriptions Policy §3.1")
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason="Monthly subscriptions are non-refundable for the current cycle; future renewals can be cancelled.",
        )

    if item_category == "subscription_annual":
        if days_since_order <= 14:
            max_amt = order.remaining_refundable_balance
            applied_rules.append("Annual subscription within 14 days of renewal -> 100% refundable.")
        else:
            months_elapsed = max(1, days_since_order // 30)
            remaining_months = max(0, 12 - months_elapsed)
            prorated = round((order.item_subtotal / 12.0) * remaining_months, 2)
            max_amt = min(order.remaining_refundable_balance, prorated)
            applied_rules.append(
                f"Annual subscription after 14 days -> prorated refund for {remaining_months}/12 unused months (${max_amt:.2f})."
            )
        citations.append("Digital Goods & Subscriptions Policy §3.1")
        calc_amt = _compute_requested_amount(requested_action, requested_amount, max_amt, applied_rules, citations)
        if calc_amt is None:
            return _deny(order.order_id, applied_rules, citations, "Partial refund amount must be greater than $0.00.")
        esc, esc_reason = _check_high_value_escalation(tier, calc_amt, ref_date, applied_rules, citations)
        return EligibilityOutput(
            order_id=order.order_id,
            eligible=True,
            requires_escalation=esc,
            escalation_reason=esc_reason,
            max_refundable_amount=max_amt,
            calculated_refund_amount=calc_amt,
            restocking_fee=0.0,
            restocking_fee_rate=0.0,
            shipping_refund=0.0,
            applied_rules=applied_rules,
            policy_citations=_dedupe_preserve(citations),
            denial_reason=None,
            requires_shipment_cancel=False,
        )

    # 4. Final sale rule
    if item_category == "final_sale" and not effective_defective:
        applied_rules.append("FINAL_SALE items are ineligible for non-defective returns.")
        citations.extend(["Regional Exceptions Policy §1.1", "Refund Policy §3.1"])
        return _deny(
            order.order_id,
            applied_rules,
            citations,
            reason="Item is marked FINAL_SALE and is non-refundable unless defective or damaged.",
        )

    # 5. Shipment stage & transit cancellation rules
    requires_shipment_cancel = False
    shipping_refund = 0.0
    restocking_fee_rate = 0.0

    if status == "PROCESSING":
        requires_shipment_cancel = True
        shipping_refund = order.shipping_cost
        applied_rules.append("Order is in PROCESSING status -> immediate cancel & 100% refund including shipping.")
        citations.append("Shipping & SLA Policy §1.1")

    elif status in ("SHIPPED", "IN_TRANSIT"):
        if order.days_without_scan >= LOST_PACKAGE_DAYS:
            requires_shipment_cancel = True
            shipping_refund = order.shipping_cost
            applied_rules.append(
                f"No carrier scan for {order.days_without_scan} days (>= {LOST_PACKAGE_DAYS}d) -> classified as lost package, 100% refund."
            )
            citations.append("Shipping & SLA Policy §3.2")
        elif reason == "late_delivery" and (ref_date - promised_dt).days > CARRIER_DELAY_SLA_DAYS:
            delay_days = (ref_date - promised_dt).days
            shipping_refund = order.shipping_cost
            courtesy = round(min(50.0, order.item_subtotal * 0.10), 2)
            max_amt = min(order.remaining_refundable_balance, round(shipping_refund + courtesy, 2) if shipping_refund == 0 else shipping_refund)
            applied_rules.append(
                f"Shipment delayed {delay_days} days past promised date (> {CARRIER_DELAY_SLA_DAYS}d SLA) -> eligible for shipping/courtesy partial refund (${max_amt:.2f})."
            )
            citations.append("Shipping & SLA Policy §3.1")
            calc_amt = _compute_requested_amount(requested_action, requested_amount, max_amt, applied_rules, citations)
            if calc_amt is None:
                return _deny(order.order_id, applied_rules, citations, "Partial refund amount must be greater than $0.00.")
            esc, esc_reason = _check_high_value_escalation(tier, calc_amt, ref_date, applied_rules, citations)
            return EligibilityOutput(
                order_id=order.order_id,
                eligible=True,
                requires_escalation=esc,
                escalation_reason=esc_reason,
                max_refundable_amount=max_amt,
                calculated_refund_amount=calc_amt,
                restocking_fee=0.0,
                restocking_fee_rate=0.0,
                shipping_refund=round(min(shipping_refund, calc_amt), 2),
                applied_rules=applied_rules,
                policy_citations=_dedupe_preserve(citations),
                denial_reason=None,
                requires_shipment_cancel=False,
            )
        elif region == "EU" and days_since_order <= EU_COOLING_OFF_DAYS:
            requires_shipment_cancel = True
            shipping_refund = order.shipping_cost
            applied_rules.append(
                f"EU statutory {EU_COOLING_OFF_DAYS}-day cooling-off right ({days_since_order}d old) overrides IN_TRANSIT restriction."
            )
            citations.extend(["Regional Exceptions Policy §1.2", "Shipping & SLA Policy §2.3"])
        elif tier == "Enterprise":
            requires_shipment_cancel = True
            shipping_refund = order.shipping_cost
            applied_rules.append(
                "Enterprise tier instant refund upon carrier intercept overrides IN_TRANSIT cancellation cutoff."
            )
            citations.extend(["Account Tier Rules §4.2", "Shipping & SLA Policy §2.3"])
        else:
            applied_rules.append(
                f"Order is {status} for {tier}/{region} -> cannot cancel in transit under standard cutoff."
            )
            citations.append("Shipping & SLA Policy §2.3")
            return _deny(
                order.order_id,
                applied_rules,
                citations,
                reason=f"Order {order.order_id} is currently {status} and cannot be cancelled for an immediate refund; please wait for delivery.",
            )

    elif status == "CANCELLED":
        # e.g., partial-failure recovery when shipment was already cancelled
        requires_shipment_cancel = False
        shipping_refund = order.shipping_cost
        applied_rules.append("Shipment already CANCELLED with unpaid refundable balance -> eligible for refund completion.")
        citations.extend(["Shipping & SLA Policy §1.1", "Payment Methods, Partial Refunds & Store Credit Policy §1.1"])

    elif status == "COMPENSATION_REQUIRED":
        requires_shipment_cancel = False
        shipping_refund = order.shipping_cost
        applied_rules.append("Order is in COMPENSATION_REQUIRED (shipment cancelled, refund pending) -> eligible for manual/retry refund completion.")
        citations.append("Payment Methods, Partial Refunds & Store Credit Policy §1.1")

    elif status == "DELIVERED":
        if delivery_dt is None:
            delivery_dt = order_dt
            days_since_delivery = days_since_order

        # Damaged / Missing-in-transit rules
        if reason in ("damaged", "missing_item"):
            dmg_window = DAMAGED_ENTERPRISE_WINDOW_DAYS if tier == "Enterprise" else DAMAGED_REPORT_WINDOW_DAYS
            if days_since_delivery > dmg_window:
                applied_rules.append(
                    f"{reason} report is {days_since_delivery} days after delivery (> {dmg_window}-day limit for {tier})."
                )
                citations.append("Damaged & Missing-in-Transit Policy §1.1")
                return _deny(
                    order.order_id,
                    applied_rules,
                    citations,
                    reason=f"{reason} claims must be reported within {dmg_window} days of delivery for {tier} accounts.",
                )
            if reason == "damaged" and order.order_total > PHOTO_PROOF_THRESHOLD_USD and not order.photo_proof_provided:
                applied_rules.append(
                    f"Damaged claim (${order.order_total:.2f} > ${PHOTO_PROOF_THRESHOLD_USD:.2f}) lacks required photo proof -> human escalation."
                )
                citations.append("Damaged & Missing-in-Transit Policy §2.1")
                return _deny(
                    order.order_id,
                    applied_rules,
                    citations,
                    reason="Damaged item claims over $100 require verified photo proof before refund execution.",
                    requires_escalation=True,
                    escalation_reason="Damaged claim > $100 missing photo proof.",
                )
            citations.append("Damaged & Missing-in-Transit Policy §1.1")
            if reason == "damaged":
                citations.append("Damaged & Missing-in-Transit Policy §2.1")
            else:
                citations.append("Damaged & Missing-in-Transit Policy §3.1")

        # Return window calculation (Standard 30d vs Q4 Addendum 45d + Enterprise +15d grace)
        window_days = STANDARD_RETURN_WINDOW_DAYS
        in_q4_holiday_window = (
            ref_date >= Q4_ADDENDUM_EFFECTIVE_DATE
            and Q4_HOLIDAY_START <= delivery_dt <= Q4_HOLIDAY_END
        )
        if in_q4_holiday_window:
            window_days = Q4_HOLIDAY_RETURN_WINDOW_DAYS
            applied_rules.append(
                f"Delivered {delivery_dt.isoformat()} (Nov 1–Dec 31): 2026 Q4 Addendum extends return window from 30 to {window_days} days."
            )
            citations.extend(["2026 Q4 Policy Addendum §1.1", "Refund Policy §2.1"])
        else:
            citations.append("Refund Policy §2.1")

        if tier == "Enterprise" and item_category != "final_sale":
            window_days += ENTERPRISE_GRACE_DAYS
            applied_rules.append(
                f"Enterprise tier +{ENTERPRISE_GRACE_DAYS} day grace applied -> effective window {window_days} days."
            )
            citations.append("Account Tier Rules §4.3")

        if days_since_delivery > window_days:
            if effective_defective and days_since_delivery <= 365:
                applied_rules.append(
                    f"Delivered {days_since_delivery} days ago (> {window_days}d return window, <= 365d warranty) -> RMA escalation required."
                )
                citations.extend(["Warranty & Defective Items Policy §1.1", "Warranty & Defective Items Policy §2.2"])
                return _deny(
                    order.order_id,
                    applied_rules,
                    citations,
                    reason=f"Order is past the {window_days}-day return window ({days_since_delivery} days old) but within 12-month warranty; escalated for RMA replacement/repair.",
                    requires_escalation=True,
                    escalation_reason="Out-of-return-window defective item within 12-month warranty (RMA).",
                )
            applied_rules.append(
                f"Delivered {days_since_delivery} days ago (> {window_days}-day maximum return window)."
            )
            return _deny(
                order.order_id,
                applied_rules,
                citations,
                reason=f"Order {order.order_id} was delivered {days_since_delivery} days ago, exceeding the {window_days}-day return window.",
            )

        # Restocking fee logic (more than 14 days after delivery)
        if days_since_delivery > RESTOCKING_FEE_GRACE_DAYS:
            if effective_defective:
                restocking_fee_rate = 0.0
                applied_rules.append(
                    f"Return is {days_since_delivery}d post-delivery (>14d), but 15% restocking fee is WAIVED for defective/damaged items."
                )
                citations.extend(["Warranty & Defective Items Policy §2.1", "Refund Policy §3.2"])
            elif tier == "Enterprise":
                restocking_fee_rate = 0.0
                applied_rules.append(
                    f"Return is {days_since_delivery}d post-delivery (>14d), but 15% restocking fee is WAIVED for Enterprise tier."
                )
                citations.extend(["Account Tier Rules §4.1", "Refund Policy §3.2"])
            else:
                restocking_fee_rate = RESTOCKING_FEE_RATE
                applied_rules.append(
                    f"Return is {days_since_delivery}d post-delivery (>14d) for {tier} non-defective item -> 15% restocking fee applies."
                )
                citations.append("Refund Policy §3.2")
        else:
            applied_rules.append(
                f"Return initiated within {RESTOCKING_FEE_GRACE_DAYS} days of delivery ({days_since_delivery}d) -> 0% restocking fee."
            )

        # Outbound shipping refundability
        if effective_defective or reason == "late_delivery":
            shipping_refund = order.shipping_cost
            applied_rules.append(
                f"Outbound shipping (${shipping_refund:.2f}) IS refunded for {reason} claim."
            )
            citations.append("Refund Policy §4.1")
        else:
            shipping_refund = 0.0
            if order.shipping_cost > 0:
                applied_rules.append(
                    f"Outbound shipping (${order.shipping_cost:.2f}) is non-refundable for {reason} return."
                )
                citations.append("Refund Policy §4.1")

    # 6. Deterministic refund math
    restocking_fee = round(order.item_subtotal * restocking_fee_rate, 2)
    policy_subtotal_plus_ship = round(max(0.0, order.item_subtotal - restocking_fee + shipping_refund), 2)
    max_refundable_amount = round(min(order.remaining_refundable_balance, policy_subtotal_plus_ship), 2)

    if order.already_refunded > 0 and max_refundable_amount == order.remaining_refundable_balance:
        applied_rules.append(
            f"Capped at remaining refundable balance: ${order.order_total:.2f} - ${order.already_refunded:.2f} = ${max_refundable_amount:.2f}."
        )
        citations.append("Payment Methods, Partial Refunds & Store Credit Policy §1.1")

    if reason == "missing_item" and requested_action == "partial_refund" and requested_amount is None and order.quantity > 1:
        default_missing = round(min(max_refundable_amount, order.item_subtotal / order.quantity), 2)
        calc_amount = default_missing
        applied_rules.append(
            f"Missing 1 of {order.quantity} units -> partial refund calculated at ${calc_amount:.2f}."
        )
    else:
        calc_amount = _compute_requested_amount(
            requested_action, requested_amount, max_refundable_amount, applied_rules, citations
        )
        if calc_amount is None:
            return _deny(
                order.order_id,
                applied_rules,
                citations,
                reason="Requested partial refund amount must be greater than $0.00.",
            )

    # 7. High-value manager approval escalation check
    requires_escalation, escalation_reason = _check_high_value_escalation(
        tier, calc_amount, ref_date, applied_rules, citations
    )

    if region == "IN":
        citations.append("Regional Exceptions Policy §2.1")
        applied_rules.append("India region: route to originating UPI/bank rail with GST credit-note adjustment.")

    return EligibilityOutput(
        order_id=order.order_id,
        eligible=True,
        requires_escalation=requires_escalation,
        escalation_reason=escalation_reason,
        max_refundable_amount=max_refundable_amount,
        calculated_refund_amount=calc_amount,
        restocking_fee=restocking_fee,
        restocking_fee_rate=restocking_fee_rate,
        shipping_refund=round(min(shipping_refund, calc_amount), 2),
        applied_rules=applied_rules,
        policy_citations=_dedupe_preserve(citations),
        denial_reason=None,
        requires_shipment_cancel=requires_shipment_cancel,
    )


def _compute_requested_amount(
    requested_action: RequestedAction,
    requested_amount: Optional[float],
    max_refundable_amount: float,
    applied_rules: list[str],
    citations: list[str],
) -> Optional[float]:
    if requested_action != "partial_refund" or requested_amount is None:
        return max_refundable_amount
    if requested_amount <= 0:
        return None
    if requested_amount > max_refundable_amount:
        applied_rules.append(
            f"Requested partial refund ${requested_amount:.2f} exceeds remaining/eligible cap ${max_refundable_amount:.2f}; capped at ${max_refundable_amount:.2f}."
        )
        citations.append("Payment Methods, Partial Refunds & Store Credit Policy §1.1")
        return max_refundable_amount
    applied_rules.append(
        f"Partial refund of ${requested_amount:.2f} approved within max refundable limit (${max_refundable_amount:.2f})."
    )
    citations.append("Payment Methods, Partial Refunds & Store Credit Policy §1.1")
    return round(requested_amount, 2)


def _check_high_value_escalation(
    tier: str,
    amount: float,
    ref_date: date,
    applied_rules: list[str],
    citations: list[str],
) -> tuple[bool, Optional[str]]:
    if tier == "Enterprise":
        if amount > ENTERPRISE_HIGH_VALUE_THRESHOLD_USD:
            applied_rules.append(
                f"Enterprise refund ${amount:.2f} exceeds ${ENTERPRISE_HIGH_VALUE_THRESHOLD_USD:.2f} -> Manager Approval required."
            )
            citations.append("Fraud Escalation Policy §3.2")
            return True, f"Enterprise refund (${amount:.2f}) exceeds $2,500 threshold."
        if amount > Q4_HIGH_VALUE_THRESHOLD_USD:
            applied_rules.append(
                f"Enterprise account exempt from $500 non-Enterprise hold (up to $2,500)."
            )
            citations.append("Fraud Escalation Policy §3.2")
        return False, None

    threshold = (
        Q4_HIGH_VALUE_THRESHOLD_USD
        if ref_date >= Q4_ADDENDUM_EFFECTIVE_DATE
        else PRE_ADDENDUM_HIGH_VALUE_THRESHOLD_USD
    )
    if amount > threshold:
        applied_rules.append(
            f"Non-Enterprise ({tier}) refund ${amount:.2f} exceeds ${threshold:.2f} Q4 threshold -> Manager Approval escalation required."
        )
        citations.extend(["2026 Q4 Policy Addendum §2.1", "Fraud Escalation Policy §3.1"])
        return (
            True,
            f"Refund (${amount:.2f}) exceeds ${threshold:.0f} Manager Approval threshold for {tier} tier.",
        )
    return False, None
