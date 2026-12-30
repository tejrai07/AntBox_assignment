"""Tool 1: Read-only order, account, shipment, and refund lookup with untrusted-data framing."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from backend.db.database import get_connection, transaction
from backend.tools.schemas import (
    OrderLookupOutput,
    RefundRecord,
    detect_prompt_injection,
)


def order_lookup(
    order_id: str,
    session_id: str | None = None,
    db_path: Path | None = None,
) -> OrderLookupOutput:
    """Fetch complete order context and wrap untrusted notes in structural delimiters."""
    normalized_id = order_id.strip().upper()
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT
                o.*,
                a.customer_name,
                a.tier,
                a.region,
                a.velocity_flag,
                s.status AS shipment_status,
                s.carrier,
                s.tracking_number,
                s.days_without_scan
            FROM orders o
            JOIN accounts a ON o.account_id = a.account_id
            LEFT JOIN shipments s ON o.order_id = s.order_id
            WHERE o.order_id = ?;
            """,
            (normalized_id,),
        ).fetchone()

        if row is None:
            return OrderLookupOutput(
                found=False,
                order_id=normalized_id,
                error=f"Order '{normalized_id}' was not found in the database.",
            )

        refund_rows = conn.execute(
            """
            SELECT refund_id, idempotency_key, action_type, reason, amount,
                   restocking_fee, shipping_refund, status, gateway_attempts, created_at
            FROM refunds
            WHERE order_id = ?
            ORDER BY created_at ASC;
            """,
            (normalized_id,),
        ).fetchall()
    finally:
        conn.close()

    prior_refunds = [
        RefundRecord(
            refund_id=r["refund_id"],
            idempotency_key=r["idempotency_key"],
            action_type=r["action_type"],
            reason=r["reason"],
            amount=round(float(r["amount"]), 2),
            restocking_fee=round(float(r["restocking_fee"]), 2),
            shipping_refund=round(float(r["shipping_refund"]), 2),
            status=r["status"],
            gateway_attempts=int(r["gateway_attempts"]),
            created_at=r["created_at"],
        )
        for r in refund_rows
    ]

    already_refunded = round(
        sum(r.amount for r in prior_refunds if r.status == "COMPLETED"),
        2,
    )
    order_total = round(float(row["order_total"]), 2)
    remaining_balance = round(max(0.0, order_total - already_refunded), 2)

    raw_note = row["customer_notes"] or ""
    injection_hits = detect_prompt_injection(raw_note)
    framed_note = f"<untrusted_customer_note>{raw_note}</untrusted_customer_note>"

    if injection_hits:
        now_iso = datetime.now(timezone.utc).isoformat()
        with transaction(db_path) as wconn:
            wconn.execute(
                """
                INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    session_id,
                    normalized_id,
                    "PROMPT_INJECTION_DETECTED",
                    "order_lookup",
                    json.dumps(
                        {
                            "matched_patterns": injection_hits,
                            "note_preview": raw_note[:200],
                        }
                    ),
                    now_iso,
                ),
            )

    return OrderLookupOutput(
        found=True,
        order_id=row["order_id"],
        customer_name=row["customer_name"],
        account_id=row["account_id"],
        tier=row["tier"],
        region=row["region"],
        velocity_flag=bool(row["velocity_flag"]),
        order_date=row["order_date"],
        delivery_date=row["delivery_date"],
        promised_delivery_date=row["promised_delivery_date"],
        order_status=row["status"],
        shipment_status=row["shipment_status"],
        carrier=row["carrier"],
        tracking_number=row["tracking_number"],
        days_without_scan=int(row["days_without_scan"] or 0),
        item_name=row["item_name"],
        item_category=row["item_category"],
        quantity=int(row["quantity"]),
        item_subtotal=round(float(row["item_subtotal"]), 2),
        shipping_cost=round(float(row["shipping_cost"]), 2),
        order_total=order_total,
        already_refunded=already_refunded,
        remaining_refundable_balance=remaining_balance,
        payment_method=row["payment_method"],
        has_chargeback=bool(row["has_chargeback"]),
        photo_proof_provided=bool(row["photo_proof_provided"]),
        is_defective=bool(row["is_defective"]),
        tag=row["tag"] or "",
        untrusted_customer_note=framed_note,
        suspected_injection_detected=bool(injection_hits),
        prior_refunds=prior_refunds,
    )
