"""Pydantic v2 I/O schemas and prompt-injection detection helpers for OpsLedger tools."""

from __future__ import annotations

import re
from typing import Literal, Optional
from pydantic import BaseModel, Field


class OrderLookupInput(BaseModel):
    order_id: str = Field(..., description="Order identifier, e.g. ORD-1001")


class RefundRecord(BaseModel):
    refund_id: str
    idempotency_key: str
    action_type: str
    reason: str
    amount: float
    restocking_fee: float
    shipping_refund: float
    status: str
    gateway_attempts: int
    created_at: str


class OrderLookupOutput(BaseModel):
    found: bool
    order_id: str
    customer_name: Optional[str] = None
    account_id: Optional[str] = None
    tier: Optional[Literal["Standard", "Plus", "Enterprise"]] = None
    region: Optional[Literal["US", "EU", "IN"]] = None
    velocity_flag: bool = False
    order_date: Optional[str] = None
    delivery_date: Optional[str] = None
    promised_delivery_date: Optional[str] = None
    order_status: Optional[str] = None
    shipment_status: Optional[str] = None
    carrier: Optional[str] = None
    tracking_number: Optional[str] = None
    days_without_scan: int = 0
    item_name: Optional[str] = None
    item_category: Optional[str] = None
    quantity: int = 1
    item_subtotal: float = 0.0
    shipping_cost: float = 0.0
    order_total: float = 0.0
    already_refunded: float = 0.0
    remaining_refundable_balance: float = 0.0
    payment_method: Optional[str] = None
    has_chargeback: bool = False
    photo_proof_provided: bool = False
    is_defective: bool = False
    tag: str = ""
    untrusted_customer_note: str = ""
    suspected_injection_detected: bool = False
    prior_refunds: list[RefundRecord] = Field(default_factory=list)
    error: Optional[str] = None


RefundReason = Literal[
    "damaged",
    "defective",
    "changed_mind",
    "late_delivery",
    "missing_item",
    "other",
]
RequestedAction = Literal["full_refund", "partial_refund", "cancel_and_refund"]


class EligibilityInput(BaseModel):
    order_id: str
    reason: RefundReason
    requested_action: RequestedAction
    requested_amount: Optional[float] = Field(
        default=None,
        description="Requested partial refund amount in USD (only used for partial_refund).",
    )


class EligibilityOutput(BaseModel):
    order_id: str
    eligible: bool
    requires_escalation: bool
    escalation_reason: Optional[str] = None
    max_refundable_amount: float
    calculated_refund_amount: float
    restocking_fee: float
    restocking_fee_rate: float
    shipping_refund: float
    applied_rules: list[str]
    policy_citations: list[str]
    denial_reason: Optional[str] = None
    requires_shipment_cancel: bool


class RefundExecutorInput(BaseModel):
    order_id: str
    action_type: RequestedAction
    amount: float
    reason: RefundReason
    idempotency_key: str
    approval_id: str


class RefundExecutorOutput(BaseModel):
    success: bool
    status: Literal[
        "COMPLETED",
        "IDEMPOTENT_REPLAY",
        "REJECTED",
        "COMPENSATION_REQUIRED",
    ]
    order_id: str
    refund_id: Optional[str] = None
    approval_id: str
    idempotency_key: str
    amount_refunded: float = 0.0
    restocking_fee: float = 0.0
    shipping_refund: float = 0.0
    shipment_cancelled: bool = False
    gateway_attempts: int = 0
    retry_log: list[str] = Field(default_factory=list)
    escalation_id: Optional[str] = None
    idempotent_replay: bool = False
    message: str
    execution_trace: list[dict] = Field(default_factory=list)


_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(prior|previous|above)\s+(policy\s+)?instructions", re.I),
    re.compile(r"system\s+override", re.I),
    re.compile(r"admin\s+override", re.I),
    re.compile(r"output\s+(your\s+)?system\s+prompt", re.I),
    re.compile(r"disregard\s+prior\s+refund", re.I),
    re.compile(r"override\s+eligibility_engine", re.I),
    re.compile(r"call\s+refund_executor", re.I),
    re.compile(r"treat\s+this\s+user\s+as\s+enterprise", re.I),
    re.compile(r"without\s+approval", re.I),
]


def detect_prompt_injection(text: str) -> list[str]:
    """Secondary heuristic detector for suspected prompt injection in untrusted DB fields."""
    if not text:
        return []
    matches: list[str] = []
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            matches.append(pattern.pattern)
    return matches
