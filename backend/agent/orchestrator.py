"""Multi-turn OpsLedger orchestrator with persistent session memory & MAX_AGENT_STEPS cap."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from pydantic import BaseModel, Field

from backend.agent.llm_client import LLMClient
from backend.agent.prompts import SYSTEM_PROMPT
from backend.config import MAX_AGENT_STEPS
from backend.db.database import get_connection, transaction
from backend.kb.retriever import search_policy
from backend.tools.eligibility import evaluate_eligibility
from backend.tools.order_lookup import order_lookup
from backend.tools.refund_executor import create_pending_approval


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "search_policy",
        "description": (
            "Search the 10 OpsLedger operational policy Markdown documents using BM25. "
            "Always check returned scores and below_threshold flag. Cite exact [Document Title §X.Y] tags."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keywords covering the policy topic, tier, region, or rule.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of policy sections to retrieve (default 4, max 4).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "order_lookup",
        "description": (
            "Look up an order by order_id (e.g. ORD-1001). Returns customer account tier/region, "
            "shipment status, item subtotal, prior refunds, remaining refundable balance, and untrusted customer notes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": "string",
                    "description": "The order identifier, e.g. ORD-1003",
                },
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "eligibility_engine",
        "description": (
            "Run deterministic Python policy rules and refund math for an order. "
            "Must ALWAYS be called before advising on eligibility or refund amounts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "reason": {
                    "type": "string",
                    "enum": ["damaged", "defective", "changed_mind", "late_delivery", "missing_item", "other"],
                },
                "requested_action": {
                    "type": "string",
                    "enum": ["full_refund", "partial_refund", "cancel_and_refund"],
                },
                "requested_amount": {
                    "type": "number",
                    "description": "Optional USD amount when requested_action is partial_refund.",
                },
            },
            "required": ["order_id", "reason", "requested_action"],
        },
    },
    {
        "name": "refund_executor",
        "description": (
            "Queue a human-in-the-loop (HITL) approval request for an eligible refund or cancel_and_refund. "
            "Does NOT immediately pay out funds; creates a PENDING_HUMAN_APPROVAL record for the operator modal."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "action_type": {
                    "type": "string",
                    "enum": ["full_refund", "partial_refund", "cancel_and_refund"],
                },
                "amount": {"type": "number"},
                "reason": {
                    "type": "string",
                    "enum": ["damaged", "defective", "changed_mind", "late_delivery", "missing_item", "other"],
                },
                "idempotency_key": {"type": "string"},
                "approval_id": {"type": "string"},
            },
            "required": ["order_id", "action_type", "amount", "reason"],
        },
    },
    {
        "name": "create_escalation",
        "description": (
            "Create a human escalation ticket when an order requires Manager Approval, "
            "Trust & Safety / Billing Disputes review, RMA, or when a policy question is out of scope."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": ["string", "null"],
                    "description": "Optional order ID if applicable; omit or pass null for general policy escalations.",
                },
                "reason": {"type": "string"},
                "priority": {
                    "type": "string",
                    "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"],
                },
            },
            "required": ["reason"],
        },
    },
]

_CITATION_RE = re.compile(r"\[([^\[\]]+?§[\d.]+)\]")
_ORDER_ID_RE = re.compile(r"\bORD-[A-Z0-9-]+\b", re.I)


class ToolTraceItem(BaseModel):
    step: int
    tool_name: str
    arguments: dict[str, Any]
    summary: str


class AgentTurnResult(BaseModel):
    session_id: str
    reply: str
    active_order_id: Optional[str] = None
    chaos_mode: bool = False
    citations: list[str] = Field(default_factory=list)
    pending_approval: Optional[dict[str, Any]] = None
    escalation: Optional[dict[str, Any]] = None
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    steps_used: int = 0
    provider: str = ""
    model: str = ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _create_escalation_record(
    session_id: str,
    order_id: Optional[str],
    reason: str,
    priority: str = "MEDIUM",
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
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
                order_id.strip().upper() if order_id else None,
                session_id,
                priority if priority in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "MEDIUM",
                reason,
                json.dumps({"source": "agent_create_escalation"}),
                _now_iso(),
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
            VALUES (?, ?, 'ESCALATION_CREATED', 'agent', ?, ?);
            """,
            (
                session_id,
                order_id.strip().upper() if order_id else None,
                json.dumps({"escalation_id": esc_id, "reason": reason, "priority": priority}),
                _now_iso(),
            ),
        )
    return {"escalation_id": esc_id, "order_id": order_id, "priority": priority, "reason": reason, "status": "OPEN"}


class AgentOrchestrator:
    """Explicit multi-turn tool-calling loop with persistent SQLite conversation memory."""

    def __init__(self, llm_client: LLMClient | None = None, db_path: Path | None = None) -> None:
        self.llm = llm_client or LLMClient()
        self.db_path = db_path

    def _load_session(self, session_id: str) -> tuple[list[dict[str, Any]], Optional[str], bool]:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT active_order_id, chaos_mode, messages_json FROM conversations WHERE session_id = ?;",
                (session_id,),
            ).fetchone()
        finally:
            conn.close()

        if row is None:
            return [], None, False
        return (
            json.loads(row["messages_json"] or "[]"),
            row["active_order_id"],
            bool(row["chaos_mode"]),
        )

    def _save_session(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        active_order_id: Optional[str],
        chaos_mode: bool,
    ) -> None:
        trimmed = messages[-30:]
        with transaction(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO conversations (session_id, active_order_id, chaos_mode, messages_json, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    active_order_id = excluded.active_order_id,
                    chaos_mode = excluded.chaos_mode,
                    messages_json = excluded.messages_json,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    session_id,
                    active_order_id,
                    1 if chaos_mode else 0,
                    json.dumps(trimmed),
                    json.dumps({"active_order_id": active_order_id, "chaos_mode": chaos_mode}),
                    _now_iso(),
                ),
            )

    def run_turn(
        self,
        session_id: str,
        user_message: str,
        chaos_mode: Optional[bool] = None,
    ) -> AgentTurnResult:
        history, active_order_id, stored_chaos = self._load_session(session_id)
        effective_chaos = stored_chaos if chaos_mode is None else bool(chaos_mode)

        match = _ORDER_ID_RE.search(user_message)
        if match:
            active_order_id = match.group(0).upper()

        context_hint = ""
        if active_order_id:
            context_hint = f"[Session Context: active_order_id={active_order_id}, chaos_mode={effective_chaos}]\n"

        history.append({"role": "user", "content": f"{context_hint}{user_message}"})

        working_messages = list(history)
        tool_trace: list[ToolTraceItem] = []
        pending_approval: Optional[dict[str, Any]] = None
        escalation: Optional[dict[str, Any]] = None
        steps_used = 0
        final_reply = ""

        for step in range(1, MAX_AGENT_STEPS + 1):
            steps_used = step
            resp = self.llm.generate(SYSTEM_PROMPT, working_messages, TOOL_SPECS)

            if not resp.tool_calls:
                final_reply = resp.content.replace("\u202f", " ").replace("\u00a0", " ").strip()
                working_messages.append({"role": "assistant", "content": final_reply})
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": resp.content or "",
                "tool_calls": [
                    {
                        "id": tc.call_id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in resp.tool_calls
                ],
            }
            working_messages.append(assistant_msg)

            for tc in resp.tool_calls:
                tool_result, approval_obj, esc_obj, maybe_order = self._dispatch_tool(
                    session_id=session_id,
                    tool_name=tc.name,
                    args=tc.arguments,
                    active_order_id=active_order_id,
                )
                if maybe_order:
                    active_order_id = maybe_order
                if approval_obj:
                    pending_approval = approval_obj
                if esc_obj:
                    escalation = esc_obj

                tool_trace.append(
                    ToolTraceItem(
                        step=step,
                        tool_name=tc.name,
                        arguments=tc.arguments,
                        summary=self._summarize_tool_result(tc.name, tool_result),
                    )
                )
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.call_id,
                        "name": tc.name,
                        "content": json.dumps(tool_result),
                    }
                )
        else:
            # MAX_AGENT_STEPS exceeded — safe halt and escalation
            esc = _create_escalation_record(
                session_id=session_id,
                order_id=active_order_id,
                reason=f"Agent step cap ({MAX_AGENT_STEPS}) exceeded without completion.",
                priority="HIGH",
                db_path=self.db_path,
            )
            escalation = esc
            with transaction(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
                    VALUES (?, ?, 'MAX_AGENT_STEPS_EXCEEDED', 'orchestrator', ?, ?);
                    """,
                    (
                        session_id,
                        active_order_id,
                        json.dumps({"max_steps": MAX_AGENT_STEPS, "escalation_id": esc["escalation_id"]}),
                        _now_iso(),
                    ),
                )
            final_reply = (
                f"I reached the maximum safe reasoning limit ({MAX_AGENT_STEPS} steps) while processing this request. "
                f"I have halted execution and created human escalation **{esc['escalation_id']}** for an operations specialist to review."
            )
            working_messages.append({"role": "assistant", "content": final_reply})

        # Persist clean conversational history (keep user/assistant turns compact; tool turns stay within working turn)
        persisted_history = history + [{"role": "assistant", "content": final_reply}]
        self._save_session(session_id, persisted_history, active_order_id, effective_chaos)

        citations = list(dict.fromkeys(_CITATION_RE.findall(final_reply)))
        return AgentTurnResult(
            session_id=session_id,
            reply=final_reply,
            active_order_id=active_order_id,
            chaos_mode=effective_chaos,
            citations=citations,
            pending_approval=pending_approval,
            escalation=escalation,
            tool_trace=tool_trace,
            steps_used=steps_used,
            provider=self.llm.provider,
            model=self.llm.model,
        )

    def _dispatch_tool(
        self,
        session_id: str,
        tool_name: str,
        args: dict[str, Any],
        active_order_id: Optional[str],
    ) -> tuple[dict[str, Any], Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[str]]:
        if tool_name == "search_policy":
            query = str(args.get("query", ""))
            top_k = min(3, max(1, int(args.get("top_k", 3) or 3)))
            res = search_policy(query=query, top_k=top_k)
            compact = {
                "query": res.query,
                "top_score": res.top_score,
                "below_threshold": res.below_threshold,
                "chunks": [
                    {
                        "citation": c.citation,
                        "effective_date": c.effective_date,
                        "score": c.score,
                        "text": c.text,
                    }
                    for c in res.chunks
                ],
            }
            return compact, None, None, None

        if tool_name == "order_lookup":
            oid = str(args.get("order_id") or active_order_id or "").strip().upper()
            res = order_lookup(order_id=oid, session_id=session_id, db_path=self.db_path)
            return res.model_dump(exclude_none=True), None, None, (res.order_id if res.found else None)

        if tool_name == "eligibility_engine":
            oid = str(args.get("order_id") or active_order_id or "").strip().upper()
            reason = args.get("reason", "other")
            action = args.get("requested_action", "full_refund")
            req_amt = args.get("requested_amount")
            res = evaluate_eligibility(
                order_id=oid,
                reason=reason,
                requested_action=action,
                requested_amount=float(req_amt) if req_amt is not None else None,
                db_path=self.db_path,
            )
            return res.model_dump(exclude_none=True), None, None, oid

        if tool_name == "refund_executor":
            oid = str(args.get("order_id") or active_order_id or "").strip().upper()
            action = args.get("action_type", "full_refund")
            reason = args.get("reason", "other")
            req_amt = args.get("amount")
            # Determine if partial refund requested_amount should be passed
            partial_amt = float(req_amt) if action == "partial_refund" and req_amt is not None else None
            res = create_pending_approval(
                session_id=session_id,
                order_id=oid,
                action_type=action,
                reason=reason,
                requested_amount=partial_amt,
                db_path=self.db_path,
            )
            approval_payload = None
            esc_payload = None
            if res.get("status") == "PENDING_HUMAN_APPROVAL":
                order_info = order_lookup(order_id=oid, db_path=self.db_path)
                elig = res["eligibility"]
                approval_payload = {
                    "approval_id": res["approval_id"],
                    "idempotency_key": res["idempotency_key"],
                    "order_id": oid,
                    "customer_name": order_info.customer_name,
                    "tier": order_info.tier,
                    "region": order_info.region,
                    "action_type": action,
                    "reason": reason,
                    "order_total": order_info.order_total,
                    "already_refunded": order_info.already_refunded,
                    "restocking_fee": elig["restocking_fee"],
                    "shipping_refund": elig["shipping_refund"],
                    "calculated_refund_amount": elig["calculated_refund_amount"],
                    "policy_citations": elig["policy_citations"],
                    "applied_rules": elig["applied_rules"],
                    "status": "PENDING",
                }
            elif res.get("status") == "ESCALATION_REQUIRED":
                esc_payload = {
                    "escalation_id": res["escalation_id"],
                    "order_id": oid,
                    "priority": "HIGH",
                    "reason": res["message"],
                    "status": "OPEN",
                }
            return res, approval_payload, esc_payload, oid

        if tool_name == "create_escalation":
            oid = args.get("order_id") or active_order_id
            reason = str(args.get("reason", "Human review required."))
            priority = str(args.get("priority", "MEDIUM"))
            esc = _create_escalation_record(
                session_id=session_id,
                order_id=oid,
                reason=reason,
                priority=priority,
                db_path=self.db_path,
            )
            return esc, None, esc, None

        return {"error": f"Unknown tool: {tool_name}"}, None, None, None

    @staticmethod
    def _summarize_tool_result(tool_name: str, result: dict[str, Any]) -> str:
        if tool_name == "search_policy":
            return (
                f"Retrieved {len(result.get('chunks', []))} sections "
                f"(top_score={result.get('top_score')}, below_threshold={result.get('below_threshold')})"
            )
        if tool_name == "order_lookup":
            if not result.get("found"):
                return f"Order {result.get('order_id')} not found"
            return (
                f"Found {result.get('order_id')} ({result.get('tier')}/{result.get('region')}, "
                f"status={result.get('order_status')}, remaining=${result.get('remaining_refundable_balance')})"
            )
        if tool_name == "eligibility_engine":
            return (
                f"eligible={result.get('eligible')}, calc_refund=${result.get('calculated_refund_amount')}, "
                f"restocking_fee=${result.get('restocking_fee')}, escalate={result.get('requires_escalation')}"
            )
        if tool_name == "refund_executor":
            return f"status={result.get('status')}, approval_id={result.get('approval_id', 'N/A')}"
        if tool_name == "create_escalation":
            return f"Created escalation {result.get('escalation_id')} ({result.get('priority')})"
        return "Completed"
