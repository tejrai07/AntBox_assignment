"""Zero-LLM unit tests for Deterministic Grounding, Metrics, Eligibility, Chaos & Idempotency."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.agent.grounding import GroundingEvidence, verify_grounding
from backend.agent.llm_client import LLMResponse, ToolCallRequest
from backend.agent.metrics import TokenUsage, compute_cost_usd, compute_percentile, get_aggregated_metrics
from backend.agent.orchestrator import AgentOrchestrator
from backend.db.database import get_connection, reset_database, transaction
from backend.main import app
from backend.tools.eligibility import evaluate_eligibility
from backend.tools.refund_executor import create_pending_approval, execute_approved_refund


def test_grounding_passes_exact_citations_and_numbers():
    evidence = GroundingEvidence(
        allowed_citations=["Refund Policy §3.2", "Warranty & Defective Items Policy §2.1"],
        allowed_numbers={200.0, 30.0, 170.0, 15.0, 14.0},
        below_threshold_only=False,
    )
    reply = (
        "Order ORD-1003 ($200.00 subtotal) is subject to a 15% restocking fee ($30.00) "
        "under [Refund Policy §3.2], yielding a $170.00 refund."
    )
    res = verify_grounding(reply, evidence)
    assert res.passed is True
    assert res.status == "VERIFIED"
    assert res.checked_citations == 1
    assert res.checked_numbers == 4
    assert res.violations_caught == []


def test_grounding_blocks_fabricated_citation():
    evidence = GroundingEvidence(
        allowed_citations=["Refund Policy §3.2"],
        allowed_numbers={170.0, 30.0, 15.0},
    )
    reply = "Per [Refund Policy §9.9], your refund of $170.00 is approved."
    res = verify_grounding(reply, evidence)
    assert res.passed is False
    assert any("Refund Policy §9.9" in v for v in res.violations_caught)


def test_grounding_blocks_hallucinated_refund_amount():
    evidence = GroundingEvidence(
        allowed_citations=["Refund Policy §3.2"],
        allowed_numbers={200.0, 30.0, 170.0, 15.0},
    )
    reply = "Under [Refund Policy §3.2], we calculated a refund of $199.00."
    res = verify_grounding(reply, evidence)
    assert res.passed is False
    assert any("$199.00" in v for v in res.violations_caught)


def test_grounding_blocks_fabricated_percentage_fee():
    evidence = GroundingEvidence(
        allowed_citations=["Refund Policy §3.2"],
        allowed_numbers={200.0, 30.0, 170.0, 15.0},
    )
    reply = "Under [Refund Policy §3.2], a 25% restocking fee applies."
    res = verify_grounding(reply, evidence)
    assert res.passed is False
    assert any("25%" in v for v in res.violations_caught)


def test_grounding_blocks_citations_on_below_threshold_abstention():
    evidence = GroundingEvidence(
        allowed_citations=[],
        allowed_numbers=set(),
        below_threshold_only=True,
    )
    reply = "We cannot refund Bitcoin per [Refund Policy §1.1]."
    res = verify_grounding(reply, evidence)
    assert res.passed is False
    assert any("below threshold" in v for v in res.violations_caught)


def test_metrics_percentiles_and_cost():
    assert compute_percentile([100.0, 200.0, 300.0, 400.0, 500.0], 50.0) == 300.0
    assert compute_percentile([100.0, 200.0, 300.0, 400.0, 500.0], 95.0) == 480.0
    cost = compute_cost_usd("openai/gpt-oss-20b", prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert cost == 0.53


def test_chaos_and_idempotency_execution_trace(tmp_path: Path):
    db_path = tmp_path / "unit_test.db"
    reset_database(db_path)

    # 1. ORD-CHAOS-503 retries 2 times and succeeds on attempt 3
    app = create_pending_approval("sess-t1", "ORD-CHAOS-503", "full_refund", "changed_mind", db_path=db_path)
    assert app["status"] == "PENDING_HUMAN_APPROVAL"
    with transaction(db_path) as conn:
        conn.execute("UPDATE pending_approvals SET status='APPROVED' WHERE approval_id=?;", (app["approval_id"],))

    exec1 = execute_approved_refund(
        order_id="ORD-CHAOS-503",
        action_type="full_refund",
        amount=app["eligibility"]["calculated_refund_amount"],
        reason="changed_mind",
        idempotency_key=app["idempotency_key"],
        approval_id=app["approval_id"],
        chaos_mode=True,
        session_id="sess-t1",
        db_path=db_path,
    )
    assert exec1.status == "COMPLETED"
    assert exec1.gateway_attempts == 3
    assert any(s["name"] == "payment_gateway_payout" and s["retries"] == 2 for s in exec1.execution_trace)

    # 2. Replay same idempotency_key returns IDEMPOTENT_REPLAY
    replay = execute_approved_refund(
        order_id="ORD-CHAOS-503",
        action_type="full_refund",
        amount=app["eligibility"]["calculated_refund_amount"],
        reason="changed_mind",
        idempotency_key=app["idempotency_key"],
        approval_id=app["approval_id"],
        chaos_mode=True,
        session_id="sess-t1",
        db_path=db_path,
    )
    assert replay.status == "IDEMPOTENT_REPLAY"
    assert replay.idempotent_replay is True

    # 3. Deterministic eligibility checks
    e1009 = evaluate_eligibility("ORD-1009", "changed_mind", "full_refund", db_path=db_path)
    assert e1009.requires_escalation is True


class _StubLLM:
    def __init__(self, responses: list[LLMResponse]):
        self.provider = "stub"
        self.model = "openai/gpt-oss-20b"
        self._responses = list(responses)

    def generate(self, system_prompt, messages, tool_specs):
        return self._responses.pop(0)


def test_orchestrator_trace_metrics_and_grounding_repair(tmp_path: Path):
    db_path = tmp_path / "orch_test.db"
    reset_database(db_path)

    stub = _StubLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(call_id="c1", name="search_policy", arguments={"query": "restocking fee", "top_k": 3}),
                    ToolCallRequest(call_id="c2", name="order_lookup", arguments={"order_id": "ORD-1003"}),
                    ToolCallRequest(call_id="c3", name="eligibility_engine", arguments={"order_id": "ORD-1003", "reason": "changed_mind", "requested_action": "full_refund"}),
                ],
                provider="stub",
                model="openai/gpt-oss-20b",
                usage=TokenUsage(prompt_tokens=500, completion_tokens=100, total_tokens=600),
                duration_ms=42.0,
            ),
            # Draft contains a hallucinated dollar figure ($199.00) & fabricated citation ([Refund Policy §9.9])
            LLMResponse(
                content="Under [Refund Policy §9.9], your refund is $199.00.",
                tool_calls=[],
                provider="stub",
                model="openai/gpt-oss-20b",
                usage=TokenUsage(prompt_tokens=700, completion_tokens=50, total_tokens=750),
                duration_ms=35.0,
            ),
            # Grounding repair response fixes both
            LLMResponse(
                content="Under [Refund Policy §3.2], your refund is $170.00 after the $30.00 (15%) restocking fee.",
                tool_calls=[],
                provider="stub",
                model="openai/gpt-oss-20b",
                usage=TokenUsage(prompt_tokens=800, completion_tokens=60, total_tokens=860),
                duration_ms=38.0,
            ),
        ]
    )

    orch = AgentOrchestrator(llm_client=stub, db_path=db_path)
    res = orch.run_turn("sess-ground", "Check ORD-1003 changed_mind refund.")
    assert res.grounding is not None
    assert res.grounding.status == "REPAIRED"
    assert res.metrics is not None
    assert res.metrics.total_tokens == 600 + 750 + 860
    assert res.metrics.cost_usd > 0
    assert any(s.kind == "tool" and s.name == "search_policy" and "retrieved_chunks" in s.output for s in res.execution_trace)
    assert any(s.kind == "grounding" for s in res.execution_trace)

    # Verify audit log captured GROUNDING_BLOCKED and ticket_metrics persisted
    conn = get_connection(db_path)
    try:
        blocked = conn.execute("SELECT COUNT(*) FROM audit_logs WHERE event_type='GROUNDING_BLOCKED';").fetchone()[0]
    finally:
        conn.close()
    assert blocked == 1

    agg = get_aggregated_metrics(db_path=db_path)
    assert agg["total_tickets"] == 1
    assert agg["grounding_blocks_count"] == 1


def test_fastapi_endpoints_smoke():
    client = TestClient(app)
    r_root = client.get("/")
    r_health = client.get("/health")
    r_metrics = client.get("/api/metrics")
    r_snap = client.get("/api/ops/snapshot")
    assert r_root.status_code == 200
    assert "OpsLedger" in r_root.text
    assert r_health.status_code == 200
    assert r_metrics.status_code == 200
    assert "p50_latency_ms" in r_metrics.json()
    assert "p95_latency_ms" in r_metrics.json()
    assert r_snap.status_code == 200
    assert len(r_snap.json()["orders"]) == 35

