-- OpsLedger SQLite Schema (strictly constrained for idempotency & auditability)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    email TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('Standard', 'Plus', 'Enterprise')),
    region TEXT NOT NULL CHECK (region IN ('US', 'EU', 'IN')),
    velocity_flag INTEGER NOT NULL DEFAULT 0 CHECK (velocity_flag IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    order_date TEXT NOT NULL,
    delivery_date TEXT,
    promised_delivery_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'PROCESSING',
            'SHIPPED',
            'IN_TRANSIT',
            'DELIVERED',
            'CANCELLED',
            'COMPENSATION_REQUIRED'
        )
    ),
    item_name TEXT NOT NULL,
    item_category TEXT NOT NULL CHECK (
        item_category IN (
            'physical',
            'electronics',
            'digital_activated',
            'digital_unactivated',
            'subscription_annual',
            'subscription_monthly',
            'final_sale'
        )
    ),
    quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
    item_subtotal REAL NOT NULL CHECK (item_subtotal >= 0),
    shipping_cost REAL NOT NULL DEFAULT 0 CHECK (shipping_cost >= 0),
    order_total REAL NOT NULL CHECK (order_total >= 0),
    payment_method TEXT NOT NULL,
    has_chargeback INTEGER NOT NULL DEFAULT 0 CHECK (has_chargeback IN (0, 1)),
    photo_proof_provided INTEGER NOT NULL DEFAULT 0 CHECK (photo_proof_provided IN (0, 1)),
    is_defective INTEGER NOT NULL DEFAULT 0 CHECK (is_defective IN (0, 1)),
    customer_notes TEXT NOT NULL DEFAULT '',
    tag TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL UNIQUE REFERENCES orders(order_id),
    carrier TEXT NOT NULL,
    tracking_number TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'PROCESSING',
            'SHIPPED',
            'IN_TRANSIT',
            'DELIVERED',
            'CANCELLED',
            'HOLD_COMPENSATION'
        )
    ),
    last_scan_date TEXT NOT NULL,
    days_without_scan INTEGER NOT NULL DEFAULT 0 CHECK (days_without_scan >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS refunds (
    refund_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    approval_id TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    action_type TEXT NOT NULL,
    reason TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    restocking_fee REAL NOT NULL DEFAULT 0 CHECK (restocking_fee >= 0),
    shipping_refund REAL NOT NULL DEFAULT 0 CHECK (shipping_refund >= 0),
    status TEXT NOT NULL CHECK (status IN ('COMPLETED', 'FAILED', 'COMPENSATION_REQUIRED')),
    gateway_attempts INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id TEXT PRIMARY KEY,
    order_id TEXT,
    session_id TEXT,
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    reason TEXT NOT NULL,
    shipment_cancelled INTEGER NOT NULL DEFAULT 0 CHECK (shipment_cancelled IN (0, 1)),
    refund_issued INTEGER NOT NULL DEFAULT 0 CHECK (refund_issued IN (0, 1)),
    idempotency_key TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'IN_REVIEW', 'RESOLVED')),
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_approvals (
    approval_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    action_type TEXT NOT NULL,
    reason TEXT NOT NULL,
    requested_amount REAL,
    calculated_refund_amount REAL NOT NULL,
    restocking_fee REAL NOT NULL DEFAULT 0,
    shipping_refund REAL NOT NULL DEFAULT 0,
    idempotency_key TEXT NOT NULL UNIQUE,
    applied_rules_json TEXT NOT NULL DEFAULT '[]',
    policy_citations_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'APPROVED', 'REJECTED', 'FAILED', 'EXECUTED')
    ),
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    order_id TEXT,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    session_id TEXT PRIMARY KEY,
    active_order_id TEXT,
    chaos_mode INTEGER NOT NULL DEFAULT 0 CHECK (chaos_mode IN (0, 1)),
    messages_json TEXT NOT NULL DEFAULT '[]',
    state_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_metrics (
    metric_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    model TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    steps_used INTEGER NOT NULL DEFAULT 0,
    grounding_status TEXT NOT NULL DEFAULT 'VERIFIED',
    created_at TEXT NOT NULL
);
