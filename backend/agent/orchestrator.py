"""Multi-turn OpsLedger orchestrator with Execution Trace, Cost/Latency Telemetry & Grounding Check."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

from backend.agent.grounding import (
    GroundingEvidence,
    GroundingResult,
    build_deterministic_fallback,
    extract_numbers_from_text,
    verify_grounding,
)
from backend.agent.llm_client import LLMClient
from backend.agent.metrics import (
    TokenUsage,
    TurnMetrics,
    compute_cost_usd,
    record_ticket_metric,
)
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
                    "description": "Number of policy sections to retrieve (default 3, max 3).",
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


class TraceStep(BaseModel):
    step: int
    kind: Literal["llm", "tool", "grounding", "execution"]
    name: str
    duration_ms: float
    arguments: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    retries: int = 0
    tokens: Optional[TokenUsage] = None


class AgentTurnResult(BaseModel):
    session_id: str
    reply: str
    active_order_id: Optional[str] = None
    chaos_mode: bool = False
    citations: list[str] = Field(default_factory=list)
    pending_approval: Optional[dict[str, Any]] = None
    escalation: Optional[dict[str, Any]] = None
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    execution_trace: list[TraceStep] = Field(default_factory=list)
    metrics: Optional[TurnMetrics] = None
    grounding: Optional[GroundingResult] = None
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
    """Explicit multi-turn tool-calling loop with persistent memory, trace, cost & grounding."""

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
        turn_start = time.perf_counter()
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
        execution_trace: list[TraceStep] = []
        pending_approval: Optional[dict[str, Any]] = None
        escalation: Optional[dict[str, Any]] = None
        steps_used = 0
        final_reply = ""
        step_cap_triggered = False

        # Accumulate deterministic grounding evidence & token usage across the turn
        evidence = GroundingEvidence()
        evidence.allowed_numbers.update(extract_numbers_from_text(user_message))
        saw_policy_above_threshold = False
        saw_policy_below_threshold = False
        total_prompt_tokens = 0
        total_completion_tokens = 0
        active_model = self.llm.model

        for step in range(1, MAX_AGENT_STEPS + 1):
            steps_used = step
            resp = self.llm.generate(SYSTEM_PROMPT, working_messages, TOOL_SPECS)
            active_model = resp.model
            total_prompt_tokens += resp.usage.prompt_tokens
            total_completion_tokens += resp.usage.completion_tokens

            execution_trace.append(
                TraceStep(
                    step=len(execution_trace) + 1,
                    kind="llm",
                    name=resp.model,
                    duration_ms=resp.duration_ms,
                    arguments={"messages_count": len(working_messages)},
                    output={
                        "tool_calls": [tc.name for tc in resp.tool_calls],
                        "has_content": bool(resp.content.strip()),
                    },
                    retries=resp.retries,
                    tokens=resp.usage,
                )
            )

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
                        "thought_signature": tc.thought_signature,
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
                t_tool = time.perf_counter()
                tool_result, trace_output, approval_obj, esc_obj, maybe_order = self._dispatch_tool(
                    session_id=session_id,
                    tool_name=tc.name,
                    args=tc.arguments,
                    active_order_id=active_order_id,
                )
                tool_dur_ms = round((time.perf_counter() - t_tool) * 1000.0, 2)

                if maybe_order:
                    active_order_id = maybe_order
                if approval_obj:
                    pending_approval = approval_obj
                if esc_obj:
                    escalation = esc_obj

                # Update grounding evidence from tool outputs
                if tc.name == "search_policy":
                    if tool_result.get("below_threshold"):
                        saw_policy_below_threshold = True
                    else:
                        saw_policy_above_threshold = True
                        for ch in tool_result.get("chunks", []):
                            if ch.get("citation"):
                                evidence.allowed_citations.append(ch["citation"])
                            evidence.allowed_numbers.update(extract_numbers_from_text(ch.get("text", "")))
                elif tc.name == "order_lookup" and tool_result.get("found"):
                    evidence.order_snapshot = tool_result
                    for k in (
                        "item_subtotal",
                        "shipping_cost",
                        "order_total",
                        "already_refunded",
                        "remaining_refundable_balance",
                        "days_without_scan",
                        "quantity",
                    ):
                        if k in tool_result and tool_result[k] is not None:
                            evidence.allowed_numbers.add(round(float(tool_result[k]), 2))
                elif tc.name == "eligibility_engine":
                    evidence.eligibility_snapshot = tool_result
                    for c in tool_result.get("policy_citations", []):
                        evidence.allowed_citations.append(c)
                    for k in ("max_refundable_amount", "calculated_refund_amount", "restocking_fee", "shipping_refund"):
                        if k in tool_result and tool_result[k] is not None:
                            evidence.allowed_numbers.add(round(float(tool_result[k]), 2))
                    if tool_result.get("restocking_fee_rate") is not None:
                        evidence.allowed_numbers.add(round(float(tool_result["restocking_fee_rate"]) * 100.0, 2))
                    for rule in tool_result.get("applied_rules", []):
                        evidence.allowed_numbers.update(extract_numbers_from_text(rule))
                elif tc.name == "refund_executor" and approval_obj:
                    for c in approval_obj.get("policy_citations", []):
                        evidence.allowed_citations.append(c)
                    for k in ("calculated_refund_amount", "restocking_fee", "shipping_refund", "order_total", "already_refunded"):
                        if k in approval_obj and approval_obj[k] is not None:
                            evidence.allowed_numbers.add(round(float(approval_obj[k]), 2))

                tool_trace.append(
                    ToolTraceItem(
                        step=step,
                        tool_name=tc.name,
                        arguments=tc.arguments,
                        summary=self._summarize_tool_result(tc.name, tool_result),
                    )
                )
                execution_trace.append(
                    TraceStep(
                        step=len(execution_trace) + 1,
                        kind="tool",
                        name=tc.name,
                        duration_ms=tool_dur_ms,
                        arguments=tc.arguments,
                        output=trace_output,
                        retries=0,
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
            step_cap_triggered = True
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

        evidence.below_threshold_only = saw_policy_below_threshold and not saw_policy_above_threshold
        evidence.allowed_citations = list(dict.fromkeys(evidence.allowed_citations))

        # Deterministic Grounding Check (zero extra LLM calls on clean passes)
        t_g = time.perf_counter()
        grounding_res = verify_grounding(final_reply, evidence)
        if not grounding_res.passed and not step_cap_triggered:
            original_violations = list(grounding_res.violations_caught)
            with transaction(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO audit_logs (session_id, order_id, event_type, actor, details_json, created_at)
                    VALUES (?, ?, 'GROUNDING_BLOCKED', 'grounding_verifier', ?, ?);
                    """,
                    (
                        session_id,
                        active_order_id,
                        json.dumps({"violations": original_violations, "draft_preview": final_reply[:250]}),
                        _now_iso(),
                    ),
                )

            correction_prompt = (
                "GROUNDING VERIFIER BLOCKED YOUR DRAFT RESPONSE. Fix all violations below using ONLY exact tool evidence:\n"
                + "\n".join(f"- {v}" for v in original_violations)
                + f"\nAllowed policy citations: {evidence.allowed_citations}\n"
                + f"Allowed numeric values: {sorted(evidence.allowed_numbers)}\n"
                "Rewrite your response accurately with zero ungrounded citations or numbers."
            )
            working_messages.append({"role": "user", "content": correction_prompt})
            regen_resp = self.llm.generate(SYSTEM_PROMPT, working_messages, [])
            active_model = regen_resp.model
            total_prompt_tokens += regen_resp.usage.prompt_tokens
            total_completion_tokens += regen_resp.usage.completion_tokens

            execution_trace.append(
                TraceStep(
                    step=len(execution_trace) + 1,
                    kind="llm",
                    name=f"{regen_resp.model} (grounding-repair)",
                    duration_ms=regen_resp.duration_ms,
                    arguments={"repair_violations": len(original_violations)},
                    output={"has_content": bool(regen_resp.content.strip())},
                    retries=regen_resp.retries,
                    tokens=regen_resp.usage,
                )
            )
            candidate_reply = regen_resp.content.replace("\u202f", " ").replace("\u00a0", " ").strip()
            recheck = verify_grounding(candidate_reply, evidence)
            if recheck.passed and candidate_reply:
                final_reply = candidate_reply
                grounding_res = GroundingResult(
                    status="REPAIRED",
                    passed=True,
                    checked_citations=recheck.checked_citations,
                    checked_numbers=recheck.checked_numbers,
                    violations_caught=original_violations,
                )
            else:
                final_reply = build_deterministic_fallback(
                    evidence=evidence,
                    pending_approval=pending_approval,
                    escalation=escalation,
                )
                grounding_res = GroundingResult(
                    status="BLOCKED_FALLBACK",
                    passed=False,
                    checked_citations=recheck.checked_citations,
                    checked_numbers=recheck.checked_numbers,
                    violations_caught=list(dict.fromkeys(original_violations + recheck.violations_caught)),
                )

        grounding_dur_ms = round((time.perf_counter() - t_g) * 1000.0, 2)
        execution_trace.append(
            TraceStep(
                step=len(execution_trace) + 1,
                kind="grounding",
                name="deterministic_grounding_check",
                duration_ms=grounding_dur_ms,
                arguments={
                    "allowed_citations": evidence.allowed_citations,
                    "below_threshold_only": evidence.below_threshold_only,
                },
                output=grounding_res.model_dump(),
                retries=1 if grounding_res.status in ("REPAIRED", "BLOCKED_FALLBACK") else 0,
            )
        )

        # Persist clean conversational history
        persisted_history = history + [{"role": "assistant", "content": final_reply}]
        self._save_session(session_id, persisted_history, active_order_id, effective_chaos)

        total_latency_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
        total_tokens = total_prompt_tokens + total_completion_tokens
        cost_usd = compute_cost_usd(active_model, total_prompt_tokens, total_completion_tokens)
        metrics = TurnMetrics(
            latency_ms=total_latency_ms,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            model=active_model,
        )
        record_ticket_metric(
            session_id=session_id,
            metrics=metrics,
            steps_used=steps_used,
            grounding_status=grounding_res.status,
            db_path=self.db_path,
        )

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
            execution_trace=execution_trace,
            metrics=metrics,
            grounding=grounding_res,
            steps_used=steps_used,
            provider=self.llm.provider,
            model=active_model,
        )

    def _dispatch_tool(
        self,
        session_id: str,
        tool_name: str,
        args: dict[str, Any],
        active_order_id: Optional[str],
    ) -> tuple[dict[str, Any], dict[str, Any], Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[str]]:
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
            trace_out = {
                "top_score": res.top_score,
                "below_threshold": res.below_threshold,
                "retrieved_chunks": [
                    {
                        "doc_title": c.doc_title,
                        "section_id": c.section_id,
                        "citation": c.citation,
                        "score": c.score,
                        "snippet": c.text[:220] + ("..." if len(c.text) > 220 else ""),
                    }
                    for c in res.chunks
                ],
            }
            return compact, trace_out, None, None, None

        if tool_name == "order_lookup":
            oid = str(args.get("order_id") or active_order_id or "").strip().upper()
            res = order_lookup(order_id=oid, session_id=session_id, db_path=self.db_path)
            d = res.model_dump(exclude_none=True)
            return d, d, None, None, (res.order_id if res.found else None)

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
            d = res.model_dump(exclude_none=True)
            return d, d, None, None, oid

        if tool_name == "refund_executor":
            oid = str(args.get("order_id") or active_order_id or "").strip().upper()
            action = args.get("action_type", "full_refund")
            reason = args.get("reason", "other")
            req_amt = args.get("amount")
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
            return res, res, approval_payload, esc_payload, oid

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
            return esc, esc, None, esc, None

        err = {"error": f"Unknown tool: {tool_name}"}
        return err, err, None, None, None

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
