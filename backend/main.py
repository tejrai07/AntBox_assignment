"""FastAPI entrypoint serving OpsLedger APIs and compiled React static frontend."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.agent.llm_client import detect_provider_and_model
from backend.agent.metrics import get_aggregated_metrics
from backend.agent.orchestrator import AgentOrchestrator, AgentTurnResult
from backend.config import BASE_DIR, get_reference_date
from backend.db.database import ensure_seeded, get_connection, reset_database, transaction
from backend.tools.refund_executor import execute_approved_refund


FRONTEND_DIST = BASE_DIR / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_seeded()
    yield


app = FastAPI(
    title="OpsLedger Support Operations Agent",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    chaos_mode: bool = False


class ApprovalActionRequest(BaseModel):
    chaos_mode: bool = False


@app.get("/health")
def health() -> dict[str, Any]:
    try:
        provider, model = detect_provider_and_model()
    except Exception as exc:
        provider, model = "unconfigured", str(exc)
    return {
        "status": "ok",
        "provider": provider,
        "model": model,
        "reference_date": get_reference_date().isoformat(),
    }


@app.post("/api/chat", response_model=AgentTurnResult)
def chat(req: ChatRequest) -> AgentTurnResult:
    ensure_seeded()
    session_id = req.session_id or f"sess-{uuid.uuid4().hex[:10]}"
    orchestrator = AgentOrchestrator()
    return orchestrator.run_turn(
        session_id=session_id,
        user_message=req.message,
        chaos_mode=req.chaos_mode,
    )


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    ensure_seeded()
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM conversations WHERE session_id = ?;",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"session_id": session_id, "active_order_id": None, "chaos_mode": False, "messages": []}
    return {
        "session_id": row["session_id"],
        "active_order_id": row["active_order_id"],
        "chaos_mode": bool(row["chaos_mode"]),
        "messages": json.loads(row["messages_json"] or "[]"),
    }


@app.post("/api/approvals/{approval_id}/confirm")
def confirm_approval(approval_id: str, req: ApprovalActionRequest) -> dict[str, Any]:
    ensure_seeded()
    conn = get_connection()
    try:
        app_row = conn.execute(
            "SELECT * FROM pending_approvals WHERE approval_id = ?;",
            (approval_id,),
        ).fetchone()
    finally:
        conn.close()

    if app_row is None:
        raise HTTPException(status_code=404, detail=f"Approval '{approval_id}' not found.")

    if app_row["status"] == "REJECTED":
        raise HTTPException(status_code=400, detail="Approval was already rejected.")

    if app_row["status"] == "PENDING":
        with transaction() as tconn:
            tconn.execute(
                "UPDATE pending_approvals SET status = 'APPROVED' WHERE approval_id = ? AND status = 'PENDING';",
                (approval_id,),
            )

    result = execute_approved_refund(
        order_id=app_row["order_id"],
        action_type=app_row["action_type"],
        amount=float(app_row["calculated_refund_amount"]),
        reason=app_row["reason"],
        idempotency_key=app_row["idempotency_key"],
        approval_id=approval_id,
        chaos_mode=req.chaos_mode,
        session_id=app_row["session_id"],
    )
    return result.model_dump()


@app.post("/api/approvals/{approval_id}/reject")
def reject_approval(approval_id: str) -> dict[str, Any]:
    ensure_seeded()
    now_iso = datetime.now(timezone.utc).isoformat()
    with transaction() as tconn:
        row = tconn.execute(
            "SELECT order_id, session_id, status FROM pending_approvals WHERE approval_id = ?;",
            (approval_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Approval '{approval_id}' not found.")
        tconn.execute(
            "UPDATE pending_approvals SET status = 'REJECTED', resolved_at = ? WHERE approval_id = ?;",
            (now_iso, approval_id),
        )
        tconn.execute(
            """
            INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
            VALUES (?, ?, 'APPROVAL_REJECTED', 'human_operator', ?, ?);
            """,
            (row["session_id"], row["order_id"], json.dumps({"approval_id": approval_id}), now_iso),
        )
    return {"status": "REJECTED", "approval_id": approval_id}


@app.get("/api/ops/snapshot")
def ops_snapshot() -> dict[str, Any]:
    ensure_seeded()
    conn = get_connection()
    try:
        orders_rows = conn.execute(
            """
            SELECT
                o.*,
                a.customer_name,
                a.tier,
                a.region,
                a.velocity_flag,
                s.shipment_id,
                s.carrier,
                s.tracking_number,
                s.status AS shipment_status,
                s.days_without_scan,
                COALESCE(
                    (SELECT SUM(r.amount) FROM refunds r WHERE r.order_id = o.order_id AND r.status = 'COMPLETED'),
                    0.0
                ) AS already_refunded
            FROM orders o
            JOIN accounts a ON o.account_id = a.account_id
            LEFT JOIN shipments s ON o.order_id = s.order_id
            ORDER BY
                CASE
                    WHEN o.tag LIKE 'CHAOS%' THEN 0
                    WHEN o.tag = 'INJECTION' THEN 1
                    ELSE 2
                END,
                o.order_id ASC;
            """
        ).fetchall()

        refunds_rows = conn.execute(
            "SELECT * FROM refunds ORDER BY created_at DESC;"
        ).fetchall()

        esc_rows = conn.execute(
            "SELECT * FROM escalations ORDER BY created_at DESC;"
        ).fetchall()

        app_rows = conn.execute(
            "SELECT * FROM pending_approvals ORDER BY created_at DESC LIMIT 20;"
        ).fetchall()

        audit_rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY log_id DESC LIMIT 40;"
        ).fetchall()
    finally:
        conn.close()

    orders = []
    for r in orders_rows:
        d = dict(r)
        d["already_refunded"] = round(float(d["already_refunded"] or 0.0), 2)
        d["remaining_refundable_balance"] = round(
            max(0.0, float(d["order_total"]) - d["already_refunded"]), 2
        )
        orders.append(d)

    return {
        "orders": orders,
        "refunds": [dict(r) for r in refunds_rows],
        "escalations": [dict(r) for r in esc_rows],
        "pending_approvals": [dict(r) for r in app_rows],
        "audit_logs": [dict(r) for r in audit_rows],
    }


@app.get("/api/metrics")
def ops_metrics() -> dict[str, Any]:
    ensure_seeded()
    return get_aggregated_metrics()


@app.post("/api/ops/reset")
def ops_reset() -> dict[str, str]:
    reset_database()
    return {"status": "reset_complete"}


# Mount compiled React/Vite frontend static files for single-service deployment
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_DIST / "index.html"))
