"""Token cost calculation, p50/p95 latency percentiles, and ticket metrics persistence."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from pydantic import BaseModel

from backend.config import DEFAULT_MODEL_PRICING_USD_PER_1M, MODEL_PRICING_USD_PER_1M
from backend.db.database import get_connection, transaction


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class TurnMetrics(BaseModel):
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    model: str


def compute_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Compute USD cost from published per-1M token pricing."""
    rates = MODEL_PRICING_USD_PER_1M.get(model, DEFAULT_MODEL_PRICING_USD_PER_1M)
    input_cost = (max(0, prompt_tokens) / 1_000_000.0) * rates["input"]
    output_cost = (max(0, completion_tokens) / 1_000_000.0) * rates["output"]
    return round(input_cost + output_cost, 8)


def compute_percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile (e.g., pct=50 or pct=95) over numeric values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(float(ordered[0]), 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(float(ordered[low]), 2)
    weight = rank - low
    val = ordered[low] * (1.0 - weight) + ordered[high] * weight
    return round(float(val), 2)


def record_ticket_metric(
    session_id: str,
    metrics: TurnMetrics,
    steps_used: int,
    grounding_status: str,
    db_path: Optional[Path] = None,
) -> None:
    """Persist a single ticket/turn telemetry record to SQLite."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ticket_metrics (
                session_id, model, latency_ms, prompt_tokens, completion_tokens,
                total_tokens, cost_usd, steps_used, grounding_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                session_id,
                metrics.model,
                round(metrics.latency_ms, 2),
                metrics.prompt_tokens,
                metrics.completion_tokens,
                metrics.total_tokens,
                metrics.cost_usd,
                steps_used,
                grounding_status,
                now_iso,
            ),
        )


def get_aggregated_metrics(db_path: Optional[Path] = None) -> dict:
    """Return live p50/p95 latency, avg tokens, USD cost, and grounding stats."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT latency_ms, total_tokens, cost_usd, grounding_status FROM ticket_metrics ORDER BY metric_id ASC;"
        ).fetchall()
    finally:
        conn.close()

    total_tickets = len(rows)
    if total_tickets == 0:
        return {
            "total_tickets": 0,
            "p50_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "avg_latency_ms": 0.0,
            "avg_tokens_per_ticket": 0.0,
            "total_tokens": 0,
            "avg_cost_usd_per_ticket": 0.0,
            "total_cost_usd": 0.0,
            "grounding_pass_rate": 100.0,
            "grounding_blocks_count": 0,
        }

    latencies = [float(r["latency_ms"]) for r in rows]
    tokens = [int(r["total_tokens"]) for r in rows]
    costs = [float(r["cost_usd"]) for r in rows]
    verified_count = sum(1 for r in rows if r["grounding_status"] == "VERIFIED")
    blocks_count = sum(
        1 for r in rows if r["grounding_status"] in ("REPAIRED", "BLOCKED_FALLBACK")
    )

    return {
        "total_tickets": total_tickets,
        "p50_latency_ms": compute_percentile(latencies, 50.0),
        "p95_latency_ms": compute_percentile(latencies, 95.0),
        "avg_latency_ms": round(sum(latencies) / total_tickets, 2),
        "avg_tokens_per_ticket": round(sum(tokens) / total_tickets, 1),
        "total_tokens": sum(tokens),
        "avg_cost_usd_per_ticket": round(sum(costs) / total_tickets, 6),
        "total_cost_usd": round(sum(costs), 6),
        "grounding_pass_rate": round((verified_count / total_tickets) * 100.0, 1),
        "grounding_blocks_count": blocks_count,
    }
