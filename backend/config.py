"""Centralized configuration and deterministic operational constants for OpsLedger."""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Server & Runtime
PORT: int = int(os.getenv("PORT", "8000"))
DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    f"sqlite:///{(BASE_DIR / 'backend' / 'db' / 'opsledger.db').as_posix()}",
)

# Deterministic Agent & Retry Limits (Rules in Code)
MAX_AGENT_STEPS: int = int(os.getenv("MAX_AGENT_STEPS", "6"))
MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
RETRY_BASE_DELAY_SECONDS: float = float(os.getenv("RETRY_BASE_DELAY_SECONDS", "0.2"))

# Deterministic Reference Date (anchored to 2026-12-30 for Q4 Addendum & reproducible evals)
def get_reference_date() -> date:
    raw = os.getenv("OPSLEDGER_REFERENCE_DATE", "2026-12-30").strip()
    if raw.lower() == "today":
        return datetime.utcnow().date()
    return date.fromisoformat(raw)

# Policy Constants (mirrored in KB docs, enforced strictly in Python)
STANDARD_RETURN_WINDOW_DAYS: int = 30
Q4_HOLIDAY_RETURN_WINDOW_DAYS: int = 45
Q4_ADDENDUM_EFFECTIVE_DATE: date = date(2026, 10, 1)
Q4_HOLIDAY_START: date = date(2026, 11, 1)
Q4_HOLIDAY_END: date = date(2026, 12, 31)
ENTERPRISE_GRACE_DAYS: int = 15

RESTOCKING_FEE_GRACE_DAYS: int = 14
RESTOCKING_FEE_RATE: float = 0.15

EU_COOLING_OFF_DAYS: int = 14
DAMAGED_REPORT_WINDOW_DAYS: int = 14
DAMAGED_ENTERPRISE_WINDOW_DAYS: int = 30
PHOTO_PROOF_THRESHOLD_USD: float = 100.0

PRE_ADDENDUM_HIGH_VALUE_THRESHOLD_USD: float = 1000.0
Q4_HIGH_VALUE_THRESHOLD_USD: float = 500.0
ENTERPRISE_HIGH_VALUE_THRESHOLD_USD: float = 2500.0

CARRIER_DELAY_SLA_DAYS: int = 7
LOST_PACKAGE_DAYS: int = 10

# KB Retrieval Calibration
KB_DOCS_DIR: Path = BASE_DIR / "backend" / "kb" / "docs"
KB_MIN_RELEVANCE_SCORE: float = 2.2

# LLM Configuration
LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "auto").lower()
LLM_MODEL: str = os.getenv("LLM_MODEL", "").strip()
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "").strip()
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "").strip()

# Published LLM Token Pricing (USD per 1,000,000 tokens)
MODEL_PRICING_USD_PER_1M: dict[str, dict[str, float]] = {
    "openai/gpt-oss-20b": {"input": 0.17, "output": 0.36},
    "openai/gpt-oss-120b": {"input": 0.33, "output": 0.71},
    "qwen/qwen3.8-27b": {"input": 0.80, "output": 4.00},
    "gemini-3.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-3.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-3.1-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-3-flash-preview": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
}
DEFAULT_MODEL_PRICING_USD_PER_1M: dict[str, float] = {"input": 0.30, "output": 0.60}
