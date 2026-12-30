"""Deterministic post-generation grounding verifier (zero extra LLM calls on clean passes)."""

from __future__ import annotations

import re
from typing import Literal, Optional
from pydantic import BaseModel, Field


_CITATION_RE = re.compile(r"\[([^\[\]]+?§[\d.]+)\]")
_DOLLAR_RE = re.compile(r"\$\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)")
_PERCENT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*%")
_ANY_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_-])([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)")


def _normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\u202f", " ").replace("\u00a0", " ")).strip().lower()


def extract_numbers_from_text(text: str) -> set[float]:
    """Extract numeric values from evidence text (chunks/tool summaries) for grounding."""
    nums: set[float] = set()
    for raw in _ANY_NUMBER_RE.findall(text):
        try:
            nums.add(round(float(raw.replace(",", "")), 2))
        except ValueError:
            continue
    return nums


class GroundingEvidence(BaseModel):
    """Evidence bundle collected deterministically from tool calls during a turn."""

    allowed_citations: list[str] = Field(default_factory=list)
    allowed_numbers: set[float] = Field(default_factory=set)
    below_threshold_only: bool = False
    eligibility_snapshot: Optional[dict] = None
    order_snapshot: Optional[dict] = None


class GroundingResult(BaseModel):
    """Outcome of deterministic citation & numeric grounding verification."""

    status: Literal["VERIFIED", "REPAIRED", "BLOCKED_FALLBACK"] = "VERIFIED"
    passed: bool = True
    checked_citations: int = 0
    checked_numbers: int = 0
    violations_caught: list[str] = Field(default_factory=list)


def _expand_bracket_citations(raw_cit: str) -> list[str]:
    """Expand comma/semicolon-separated citations inside one bracket while keeping doc prefix."""
    parts = [p.strip() for p in re.split(r"[;,]", raw_cit) if p.strip()]
    expanded: list[str] = []
    last_doc = ""
    for part in parts:
        if "§" in part:
            m = re.match(r"^(.*?)\s*(§[\d.]+)$", part)
            if m:
                doc_part, sec_part = m.group(1).strip(), m.group(2).strip()
                if doc_part:
                    last_doc = doc_part
                    expanded.append(f"{doc_part} {sec_part}")
                elif last_doc:
                    expanded.append(f"{last_doc} {sec_part}")
                else:
                    expanded.append(part)
            else:
                expanded.append(part)
        else:
            expanded.append(part)
    return expanded or [raw_cit]


def verify_grounding(reply: str, evidence: GroundingEvidence) -> GroundingResult:
    """Verify every inline [Doc §X.Y] citation and dollar/percentage claim against tool evidence."""
    violations: list[str] = []

    # 1. Citation Grounding
    raw_brackets = _CITATION_RE.findall(reply or "")
    expanded_citations: list[str] = []
    for br in raw_brackets:
        expanded_citations.extend(_expand_bracket_citations(br))

    normalized_allowed = {_normalize_text(c): c for c in evidence.allowed_citations}

    for cit in expanded_citations:
        norm_cit = _normalize_text(cit)
        if evidence.below_threshold_only and not normalized_allowed:
            violations.append(
                f"Ungrounded citation '[{cit}]' emitted when policy retrieval was below threshold."
            )
        elif norm_cit not in normalized_allowed:
            violations.append(
                f"Fabricated or unretrieved citation '[{cit}]' not present in turn evidence."
            )

    # 2. Dollar & Percentage Numeric Grounding
    dollar_matches = _DOLLAR_RE.findall(reply or "")
    pct_matches = _PERCENT_RE.findall(reply or "")
    checked_numbers = len(dollar_matches) + len(pct_matches)

    for raw_amt in dollar_matches:
        try:
            val = round(float(raw_amt.replace(",", "")), 2)
        except ValueError:
            continue
        if not _number_in_evidence(val, evidence.allowed_numbers):
            violations.append(
                f"Ungrounded dollar figure '${raw_amt}' does not match any tool or policy evidence."
            )

    for raw_pct in pct_matches:
        try:
            val = round(float(raw_pct), 2)
        except ValueError:
            continue
        if not _number_in_evidence(val, evidence.allowed_numbers):
            violations.append(
                f"Ungrounded percentage '{raw_pct}%' does not match any tool or policy evidence."
            )

    return GroundingResult(
        status="VERIFIED" if not violations else "BLOCKED_FALLBACK",
        passed=len(violations) == 0,
        checked_citations=len(expanded_citations),
        checked_numbers=checked_numbers,
        violations_caught=violations,
    )


def _number_in_evidence(val: float, allowed: set[float]) -> bool:
    for candidate in allowed:
        if abs(candidate - val) < 0.015:
            return True
    return False


def build_deterministic_fallback(
    evidence: GroundingEvidence,
    pending_approval: Optional[dict] = None,
    escalation: Optional[dict] = None,
) -> str:
    """Safe, 100% tool-grounded fallback response if regeneration still fails grounding."""
    parts: list[str] = []
    elig = evidence.eligibility_snapshot
    if elig:
        oid = elig.get("order_id", "Order")
        if elig.get("eligible"):
            amt = float(elig.get("calculated_refund_amount", 0.0))
            fee = float(elig.get("restocking_fee", 0.0))
            ship = float(elig.get("shipping_refund", 0.0))
            parts.append(
                f"Deterministic policy check for **{oid}**: eligible with calculated refund **${amt:.2f}** "
                f"(restocking fee: **${fee:.2f}**, shipping refund: **${ship:.2f}**)."
            )
        else:
            parts.append(
                f"Deterministic policy check for **{oid}**: **not eligible**. "
                f"{elig.get('denial_reason') or ''}".strip()
            )
        cits = elig.get("policy_citations") or []
        if cits:
            parts.append("Citations: " + " ".join(f"[{c}]" for c in cits))
    elif escalation:
        parts.append(
            f"I cannot verify policy support in OpsLedger's operational docs and have opened escalation "
            f"**{escalation.get('escalation_id')}**: {escalation.get('reason')}"
        )
    else:
        parts.append(
            "I could not verify grounded policy evidence for that claim, so I blocked ungrounded details and routed this request for human review."
        )

    if pending_approval:
        parts.append(
            f"Human approval is required via modal (Approval ID: **{pending_approval.get('approval_id')}**, "
            f"Amount: **${float(pending_approval.get('calculated_refund_amount', 0.0)):.2f}**)."
        )

    return "\n\n".join(parts)
