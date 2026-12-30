"""Tool 3: Human-approved, idempotent refund executor with Chaos Mode retries & compensation."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from backend.config import MAX_RETRIES, RETRY_BASE_DELAY_SECONDS
from backend.db.database import get_connection, transaction
from backend.tools.eligibility import evaluate_eligibility
from backend.tools.schemas import RefundExecutorOutput, RefundReason, RequestedAction


class TransientGatewayError(RuntimeError):
    """Simulated 503 Service Unavailable from payment gateway."""


class GatewayTimeoutError(TimeoutError):
    """Simulated hard timeout from payment gateway."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log_audit(
    conn,
    session_id: Optional[str],
    order_id: str,
    event_type: str,
    actor: str,
    details: dict,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?);
        """,
        (session_id, order_id, event_type, actor, json.dumps(details), _now_iso()),
    )


def create_pending_approval(
    session_id: str,
    order_id: str,
    action_type: RequestedAction,
    reason: RefundReason,
    requested_amount: Optional[float] = None,
    db_path: Optional[Path] = None,
) -> dict:
    """Recompute deterministic math and persist a PENDING_HUMAN_APPROVAL record."""
    elig = evaluate_eligibility(
        order_id=order_id,
        reason=reason,
        requested_action=action_type,
        requested_amount=requested_amount,
        db_path=db_path,
    )
    if not elig.eligible:
        return {
            "created": False,
            "status": "REJECTED",
            "eligibility": elig.model_dump(),
            "message": elig.denial_reason or "Order is not eligible for refund.",
        }

    if elig.requires_escalation:
        esc_id = f"ESC-{uuid.uuid4().hex[:8].upper()}"
        with transaction(db_path) as conn:
            conn.execute(
                """
                INSERT INTO escalations (
                    escalation_id, order_id, session_id, priority, reason,
                    shipment_cancelled, refund_issued, idempotency_key, status, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, NULL, 'OPEN', ?, ?);
                """,
                (
                    esc_id,
                    elig.order_id,
                    session_id,
                    "HIGH",
                    elig.escalation_reason or "Manager approval required.",
                    json.dumps(elig.model_dump()),
                    _now_iso(),
                ),
            )
            _log_audit(
                conn,
                session_id,
                elig.order_id,
                "ESCALATION_CREATED",
                "eligibility_engine",
                {"escalation_id": esc_id, "reason": elig.escalation_reason},
            )
        return {
            "created": False,
            "status": "ESCALATION_REQUIRED",
            "escalation_id": esc_id,
            "eligibility": elig.model_dump(),
            "message": f"Escalation {esc_id} created: {elig.escalation_reason}",
        }

    approval_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
    idempotency_key = f"idem-{elig.order_id.lower()}-{uuid.uuid4().hex[:10]}"

    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pending_approvals (
                approval_id, session_id, order_id, action_type, reason,
                requested_amount, calculated_refund_amount, restocking_fee, shipping_refund,
                idempotency_key, applied_rules_json, policy_citations_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?);
            """,
            (
                approval_id,
                session_id,
                elig.order_id,
                action_type,
                reason,
                requested_amount,
                elig.calculated_refund_amount,
                elig.restocking_fee,
                elig.shipping_refund,
                idempotency_key,
                json.dumps(elig.applied_rules),
                json.dumps(elig.policy_citations),
                _now_iso(),
            ),
        )
        _log_audit(
            conn,
            session_id,
            elig.order_id,
            "PENDING_APPROVAL_CREATED",
            "orchestrator",
            {
                "approval_id": approval_id,
                "idempotency_key": idempotency_key,
                "calculated_refund_amount": elig.calculated_refund_amount,
            },
        )

    return {
        "created": True,
        "status": "PENDING_HUMAN_APPROVAL",
        "approval_id": approval_id,
        "idempotency_key": idempotency_key,
        "eligibility": elig.model_dump(),
    }


def _simulate_payment_gateway(
    order_id: str,
    attempt: int,
    chaos_mode: bool,
) -> None:
    """Deterministic Chaos simulator for ORD-CHAOS-503 and ORD-CHAOS-TIMEOUT."""
    if not chaos_mode:
        return
    if order_id == "ORD-CHAOS-503" and attempt < 3:
        raise TransientGatewayError(
            f"HTTP 503 Service Unavailable from payment gateway on attempt {attempt}."
        )
    if order_id == "ORD-CHAOS-TIMEOUT":
        raise GatewayTimeoutError(
            f"Payment gateway request timed out after 5000ms on attempt {attempt}."
        )


def execute_approved_refund(
    order_id: str,
    action_type: RequestedAction,
    amount: float,
    reason: RefundReason,
    idempotency_key: str,
    approval_id: str,
    chaos_mode: bool = False,
    session_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> RefundExecutorOutput:
    """Execute a human-approved refund with backend re-validation, retries, and compensation."""
    t_start = time.perf_counter()
    normalized_id = order_id.strip().upper()
    exec_trace: list[dict] = []

    # 1. Verify human approval exists and is approved/executed (NEVER run unapproved)
    conn = get_connection(db_path)
    try:
        app_row = conn.execute(
            "SELECT * FROM pending_approvals WHERE approval_id = ?;",
            (approval_id,),
        ).fetchone()
        existing_refund = conn.execute(
            "SELECT * FROM refunds WHERE idempotency_key = ?;",
            (idempotency_key,),
        ).fetchone()
    finally:
        conn.close()

    # 2. Idempotency replay guard (even on double-click after execution)
    if existing_refund is not None:
        with transaction(db_path) as tconn:
            _log_audit(
                tconn,
                session_id,
                normalized_id,
                "IDEMPOTENT_REPLAY",
                "refund_executor",
                {
                    "idempotency_key": idempotency_key,
                    "existing_refund_id": existing_refund["refund_id"],
                },
            )
        dur = round((time.perf_counter() - t_start) * 1000.0, 2)
        exec_trace.append(
            {
                "step": 1,
                "kind": "execution",
                "name": "idempotency_guard",
                "duration_ms": dur,
                "retries": 0,
                "arguments": {"approval_id": approval_id, "idempotency_key": idempotency_key},
                "output": {
                    "status": "IDEMPOTENT_REPLAY",
                    "existing_refund_id": existing_refund["refund_id"],
                    "idempotent_replay": True,
                },
            }
        )
        return RefundExecutorOutput(
            success=True,
            status="IDEMPOTENT_REPLAY",
            order_id=normalized_id,
            refund_id=existing_refund["refund_id"],
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            amount_refunded=round(float(existing_refund["amount"]), 2),
            restocking_fee=round(float(existing_refund["restocking_fee"]), 2),
            shipping_refund=round(float(existing_refund["shipping_refund"]), 2),
            gateway_attempts=int(existing_refund["gateway_attempts"]),
            idempotent_replay=True,
            message=(
                f"Idempotent replay detected for key '{idempotency_key}'. "
                f"Returning existing refund {existing_refund['refund_id']} "
                f"(${float(existing_refund['amount']):.2f}); no duplicate refund created."
            ),
            execution_trace=exec_trace,
        )

    if app_row is None or app_row["status"] not in ("APPROVED", "EXECUTED"):
        return RefundExecutorOutput(
            success=False,
            status="REJECTED",
            order_id=normalized_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            message="Human approval record not found or not yet confirmed.",
        )

    if app_row["order_id"] != normalized_id or app_row["idempotency_key"] != idempotency_key:
        return RefundExecutorOutput(
            success=False,
            status="REJECTED",
            order_id=normalized_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            message="Approval payload mismatch (order_id or idempotency_key).",
        )

    # 3. Re-run deterministic eligibility_engine in backend (never trust caller-supplied math)
    t_recheck = time.perf_counter()
    requested_amt = app_row["requested_amount"]
    elig = evaluate_eligibility(
        order_id=normalized_id,
        reason=reason,
        requested_action=action_type,
        requested_amount=float(requested_amt) if requested_amt is not None else None,
        db_path=db_path,
    )
    exec_trace.append(
        {
            "step": len(exec_trace) + 1,
            "kind": "tool",
            "name": "eligibility_recheck",
            "duration_ms": round((time.perf_counter() - t_recheck) * 1000.0, 2),
            "retries": 0,
            "arguments": {"order_id": normalized_id, "action_type": action_type, "reason": reason},
            "output": {
                "eligible": elig.eligible,
                "calculated_refund_amount": elig.calculated_refund_amount,
                "requires_shipment_cancel": elig.requires_shipment_cancel,
            },
        }
    )
    if not elig.eligible or elig.requires_escalation:
        return RefundExecutorOutput(
            success=False,
            status="REJECTED",
            order_id=normalized_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            message=elig.denial_reason or elig.escalation_reason or "Backend policy re-check rejected refund.",
            execution_trace=exec_trace,
        )

    verified_amount = elig.calculated_refund_amount

    # 4. Step 1 (if required): Cancel shipment first
    shipment_cancelled = False
    if elig.requires_shipment_cancel:
        t_ship = time.perf_counter()
        with transaction(db_path) as tconn:
            tconn.execute(
                "UPDATE shipments SET status = 'CANCELLED', updated_at = ? WHERE order_id = ?;",
                (_now_iso(), normalized_id),
            )
            tconn.execute(
                "UPDATE orders SET status = 'CANCELLED' WHERE order_id = ?;",
                (normalized_id,),
            )
            _log_audit(
                tconn,
                session_id,
                normalized_id,
                "SHIPMENT_CANCELLED",
                "refund_executor",
                {"approval_id": approval_id},
            )
        shipment_cancelled = True
        exec_trace.append(
            {
                "step": len(exec_trace) + 1,
                "kind": "execution",
                "name": "cancel_shipment",
                "duration_ms": round((time.perf_counter() - t_ship) * 1000.0, 2),
                "retries": 0,
                "arguments": {"order_id": normalized_id},
                "output": {"shipment_status": "CANCELLED"},
            }
        )

    # 5. Step 2: Bounded retries with exponential backoff against payment gateway
    t_gw = time.perf_counter()
    retry_log: list[str] = []
    backoff_ms: list[float] = []
    attempts = 0
    gateway_succeeded = False
    last_error = ""

    for attempt in range(1, MAX_RETRIES + 1):
        attempts = attempt
        try:
            _simulate_payment_gateway(normalized_id, attempt, chaos_mode)
            retry_log.append(f"Attempt {attempt}/{MAX_RETRIES}: Payment gateway HTTP 200 OK.")
            gateway_succeeded = True
            break
        except (TransientGatewayError, GatewayTimeoutError) as exc:
            last_error = str(exc)
            retry_log.append(f"Attempt {attempt}/{MAX_RETRIES} failed: {last_error}")
            with transaction(db_path) as tconn:
                _log_audit(
                    tconn,
                    session_id,
                    normalized_id,
                    "GATEWAY_RETRY_FAILED",
                    "refund_executor",
                    {"attempt": attempt, "error": last_error, "chaos_mode": chaos_mode},
                )
            if attempt < MAX_RETRIES:
                delay = RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
                backoff_ms.append(round(delay * 1000.0, 1))
                time.sleep(delay)

    exec_trace.append(
        {
            "step": len(exec_trace) + 1,
            "kind": "execution",
            "name": "payment_gateway_payout",
            "duration_ms": round((time.perf_counter() - t_gw) * 1000.0, 2),
            "retries": max(0, attempts - 1),
            "arguments": {
                "order_id": normalized_id,
                "amount": verified_amount,
                "idempotency_key": idempotency_key,
                "chaos_mode": chaos_mode,
            },
            "output": {
                "gateway_succeeded": gateway_succeeded,
                "gateway_attempts": attempts,
                "backoff_ms": backoff_ms,
                "retry_log": retry_log,
            },
        }
    )

    if not gateway_succeeded:
        # Compensation & Reconciliation for partial failure
        t_comp = time.perf_counter()
        esc_id = f"ESC-{uuid.uuid4().hex[:8].upper()}"
        with transaction(db_path) as tconn:
            tconn.execute(
                "UPDATE orders SET status = 'COMPENSATION_REQUIRED' WHERE order_id = ?;",
                (normalized_id,),
            )
            if shipment_cancelled:
                # Re-flag shipment hold / compensation note while preserving cancelled state
                tconn.execute(
                    "UPDATE shipments SET updated_at = ? WHERE order_id = ?;",
                    (_now_iso(), normalized_id),
                )
            tconn.execute(
                "UPDATE pending_approvals SET status = 'FAILED', resolved_at = ? WHERE approval_id = ?;",
                (_now_iso(), approval_id),
            )
            tconn.execute(
                """
                INSERT INTO escalations (
                    escalation_id, order_id, session_id, priority, reason,
                    shipment_cancelled, refund_issued, idempotency_key, status, details_json, created_at
                ) VALUES (?, ?, ?, 'CRITICAL', ?, ?, 0, ?, 'OPEN', ?, ?);
                """,
                (
                    esc_id,
                    normalized_id,
                    session_id,
                    f"Partial failure after {attempts} retries: shipment_cancelled={shipment_cancelled}, refund_issued=False ({last_error})",
                    1 if shipment_cancelled else 0,
                    idempotency_key,
                    json.dumps(
                        {
                            "retry_log": retry_log,
                            "verified_amount": verified_amount,
                            "compensation_action": "Order flagged COMPENSATION_REQUIRED; shipment hold/cancel reconciled; idempotency key preserved for safe retry.",
                        }
                    ),
                    _now_iso(),
                ),
            )
            _log_audit(
                tconn,
                session_id,
                normalized_id,
                "PARTIAL_FAILURE_COMPENSATED",
                "refund_executor",
                {
                    "escalation_id": esc_id,
                    "shipment_cancelled": shipment_cancelled,
                    "refund_issued": False,
                    "idempotency_key": idempotency_key,
                    "retry_log": retry_log,
                },
            )
        exec_trace.append(
            {
                "step": len(exec_trace) + 1,
                "kind": "execution",
                "name": "compensation_reconciliation",
                "duration_ms": round((time.perf_counter() - t_comp) * 1000.0, 2),
                "retries": 0,
                "arguments": {"order_id": normalized_id, "idempotency_key": idempotency_key},
                "output": {
                    "order_status": "COMPENSATION_REQUIRED",
                    "escalation_id": esc_id,
                    "shipment_cancelled": shipment_cancelled,
                    "refund_issued": False,
                },
            }
        )

        return RefundExecutorOutput(
            success=False,
            status="COMPENSATION_REQUIRED",
            order_id=normalized_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            amount_refunded=0.0,
            restocking_fee=elig.restocking_fee,
            shipping_refund=elig.shipping_refund,
            shipment_cancelled=shipment_cancelled,
            gateway_attempts=attempts,
            retry_log=retry_log,
            escalation_id=esc_id,
            message=(
                f"Partial failure on {normalized_id}: "
                f"{'Shipment was CANCELLED (step 1 succeeded), ' if shipment_cancelled else ''}"
                f"but the payment gateway timed out on all {attempts} attempts (step 2 failed). "
                f"Compensation applied: order marked COMPENSATION_REQUIRED, high-priority escalation {esc_id} created, "
                f"and idempotency key '{idempotency_key}' preserved so no duplicate refund can occur."
            ),
            execution_trace=exec_trace,
        )

    # 6. Atomic DB write with remaining-balance check inside IMMEDIATE transaction
    refund_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
    with transaction(db_path) as tconn:
        # Re-check idempotency inside transaction
        dup = tconn.execute(
            "SELECT refund_id, amount, restocking_fee, shipping_refund, gateway_attempts FROM refunds WHERE idempotency_key = ?;",
            (idempotency_key,),
        ).fetchone()
        if dup is not None:
            return RefundExecutorOutput(
                success=True,
                status="IDEMPOTENT_REPLAY",
                order_id=normalized_id,
                refund_id=dup["refund_id"],
                approval_id=approval_id,
                idempotency_key=idempotency_key,
                amount_refunded=round(float(dup["amount"]), 2),
                restocking_fee=round(float(dup["restocking_fee"]), 2),
                shipping_refund=round(float(dup["shipping_refund"]), 2),
                shipment_cancelled=shipment_cancelled,
                gateway_attempts=int(dup["gateway_attempts"]),
                idempotent_replay=True,
                message=f"Idempotent replay: returning existing refund {dup['refund_id']}.",
                execution_trace=exec_trace,
            )

        order_row = tconn.execute(
            "SELECT order_total FROM orders WHERE order_id = ?;",
            (normalized_id,),
        ).fetchone()
        total_prior = tconn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM refunds WHERE order_id = ? AND status = 'COMPLETED';",
            (normalized_id,),
        ).fetchone()[0]

        if round(float(total_prior) + verified_amount, 2) > round(float(order_row["order_total"]), 2):
            return RefundExecutorOutput(
                success=False,
                status="REJECTED",
                order_id=normalized_id,
                approval_id=approval_id,
                idempotency_key=idempotency_key,
                message="Transaction aborted: refund would exceed order total.",
                execution_trace=exec_trace,
            )

        tconn.execute(
            """
            INSERT INTO refunds (
                refund_id, order_id, approval_id, idempotency_key, action_type, reason,
                amount, restocking_fee, shipping_refund, status, gateway_attempts, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?);
            """,
            (
                refund_id,
                normalized_id,
                approval_id,
                idempotency_key,
                action_type,
                reason,
                verified_amount,
                elig.restocking_fee,
                elig.shipping_refund,
                attempts,
                _now_iso(),
            ),
        )
        tconn.execute(
            "UPDATE pending_approvals SET status = 'EXECUTED', resolved_at = ? WHERE approval_id = ?;",
            (_now_iso(), approval_id),
        )
        _log_audit(
            tconn,
            session_id,
            normalized_id,
            "REFUND_EXECUTED",
            "refund_executor",
            {
                "refund_id": refund_id,
                "approval_id": approval_id,
                "idempotency_key": idempotency_key,
                "amount": verified_amount,
                "attempts": attempts,
                "retry_log": retry_log,
            },
        )

    recovery_note = (
        f" Recovered after {attempts} gateway attempts (transient 503 retries succeeded)."
        if attempts > 1
        else ""
    )
    return RefundExecutorOutput(
        success=True,
        status="COMPLETED",
        order_id=normalized_id,
        refund_id=refund_id,
        approval_id=approval_id,
        idempotency_key=idempotency_key,
        amount_refunded=verified_amount,
        restocking_fee=elig.restocking_fee,
        shipping_refund=elig.shipping_refund,
        shipment_cancelled=shipment_cancelled,
        gateway_attempts=attempts,
        retry_log=retry_log,
        message=(
            f"Refund {refund_id} executed for ${verified_amount:.2f} on {normalized_id} "
            f"(idempotency key: {idempotency_key}).{recovery_note}"
        ),
        execution_trace=exec_trace,
    )
