export interface ToolTraceItem {
  step: number
  tool_name: string
  arguments: Record<string, unknown>
  summary: string
}

export interface PendingApproval {
  approval_id: string
  idempotency_key: string
  order_id: string
  customer_name: string
  tier: string
  region: string
  action_type: string
  reason: string
  order_total: number
  already_refunded: number
  restocking_fee: number
  shipping_refund: number
  calculated_refund_amount: number
  policy_citations: string[]
  applied_rules: string[]
  status: string
}

export interface EscalationRecord {
  escalation_id: string
  order_id: string | null
  session_id?: string | null
  priority: string
  reason: string
  shipment_cancelled?: number
  refund_issued?: number
  idempotency_key?: string | null
  status: string
  created_at?: string
}

export interface RefundExecutionResult {
  success: boolean
  status: 'COMPLETED' | 'IDEMPOTENT_REPLAY' | 'REJECTED' | 'COMPENSATION_REQUIRED'
  order_id: string
  refund_id: string | null
  approval_id: string
  idempotency_key: string
  amount_refunded: number
  restocking_fee: number
  shipping_refund: number
  shipment_cancelled: boolean
  gateway_attempts: number
  retry_log: string[]
  escalation_id: string | null
  idempotent_replay: boolean
  message: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  citations?: string[]
  tool_trace?: ToolTraceItem[]
  escalation?: EscalationRecord | null
  execution?: RefundExecutionResult | null
  pending_approval?: PendingApproval | null
}

export interface OrderRow {
  order_id: string
  customer_name: string
  tier: 'Standard' | 'Plus' | 'Enterprise'
  region: 'US' | 'EU' | 'IN'
  status: string
  shipment_status: string
  carrier: string
  tracking_number: string
  item_name: string
  item_category: string
  order_total: number
  already_refunded: number
  remaining_refundable_balance: number
  delivery_date: string | null
  has_chargeback: number
  velocity_flag: number
  is_defective: number
  tag: string
}

export interface RefundRow {
  refund_id: string
  order_id: string
  approval_id: string | null
  idempotency_key: string
  action_type: string
  reason: string
  amount: number
  restocking_fee: number
  shipping_refund: number
  status: string
  gateway_attempts: number
  created_at: string
}

export interface AuditLogRow {
  log_id: number
  session_id: string | null
  order_id: string | null
  event_type: string
  actor: string
  details_json: string
  created_at: string
}

export interface OpsSnapshot {
  orders: OrderRow[]
  refunds: RefundRow[]
  escalations: EscalationRecord[]
  pending_approvals: Record<string, unknown>[]
  audit_logs: AuditLogRow[]
}

export interface HealthStatus {
  status: string
  provider: string
  model: string
  reference_date: string
}
