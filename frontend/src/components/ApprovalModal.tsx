import React, { useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  X,
  XCircle,
} from 'lucide-react'
import type { PendingApproval, RefundExecutionResult } from '../types'

interface ApprovalModalProps {
  approval: PendingApproval
  chaosMode: boolean
  onConfirm: (approvalId: string) => Promise<RefundExecutionResult>
  onReject: (approvalId: string) => Promise<void>
  onClose: () => void
}

export const ApprovalModal: React.FC<ApprovalModalProps> = ({
  approval,
  chaosMode,
  onConfirm,
  onReject,
  onClose,
}) => {
  const [submitting, setSubmitting] = useState(false)
  const [execResult, setExecResult] = useState<RefundExecutionResult | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const handleConfirm = async () => {
    setSubmitting(true)
    setErrorMsg(null)
    try {
      const res = await onConfirm(approval.approval_id)
      setExecResult(res)
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Execution failed')
    } finally {
      setSubmitting(false)
    }
  }

  const handleReject = async () => {
    setSubmitting(true)
    setErrorMsg(null)
    try {
      await onReject(approval.approval_id)
      onClose()
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Rejection failed')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="w-full max-w-xl rounded-xl border border-slate-700 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 text-emerald-400" />
            <div>
              <h2 className="text-base font-semibold text-white">
                Human Approval Required
              </h2>
              <p className="text-xs text-slate-400">
                Deterministic backend math verified • Approval ID: {approval.approval_id}
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
            aria-label="Close modal"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="max-h-[75vh] space-y-4 overflow-y-auto px-5 py-4 text-sm">
          {chaosMode && (
            <div className="flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
              <span>
                <strong>Chaos Mode ON:</strong> Gateway fault injection active for{' '}
                <code className="font-mono">ORD-CHAOS-503</code> and{' '}
                <code className="font-mono">ORD-CHAOS-TIMEOUT</code>.
              </span>
            </div>
          )}

          {/* Order & Customer */}
          <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
            <div>
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Order ID</div>
              <div className="font-mono font-semibold text-cyan-300">{approval.order_id}</div>
            </div>
            <div>
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Action Type</div>
              <div className="font-mono text-xs font-semibold uppercase text-slate-100">
                {approval.action_type} ({approval.reason})
              </div>
            </div>
            <div>
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Customer</div>
              <div className="text-slate-100">{approval.customer_name}</div>
            </div>
            <div>
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Tier / Region</div>
              <div className="flex items-center gap-1.5">
                <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 text-xs font-medium text-indigo-300">
                  {approval.tier}
                </span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-slate-300">
                  {approval.region}
                </span>
              </div>
            </div>
          </div>

          {/* Financial Breakdown */}
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3.5">
            <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
              Backend Refund Breakdown
            </div>
            <div className="space-y-1.5 text-xs">
              <div className="flex justify-between text-slate-300">
                <span>Order Total</span>
                <span className="font-mono">${approval.order_total.toFixed(2)}</span>
              </div>
              <div className="flex justify-between text-slate-300">
                <span>Prior Refunds</span>
                <span className="font-mono text-slate-400">
                  -${approval.already_refunded.toFixed(2)}
                </span>
              </div>
              <div className="flex justify-between text-slate-300">
                <span>Restocking Fee</span>
                <span className="font-mono text-amber-300">
                  -${approval.restocking_fee.toFixed(2)}
                </span>
              </div>
              <div className="flex justify-between text-slate-300">
                <span>Shipping Refund Included</span>
                <span className="font-mono text-emerald-300">
                  ${approval.shipping_refund.toFixed(2)}
                </span>
              </div>
              <div className="mt-2 flex items-center justify-between border-t border-slate-800 pt-2 text-sm font-bold text-white">
                <span>Final Refund Amount</span>
                <span className="font-mono text-lg text-emerald-400">
                  ${approval.calculated_refund_amount.toFixed(2)}
                </span>
              </div>
            </div>
          </div>

          {/* Citations & Idempotency Key */}
          <div className="space-y-2">
            <div className="flex items-center gap-1.5 text-xs text-slate-400">
              <KeyRound className="h-3.5 w-3.5 text-cyan-400" />
              <span>Idempotency Key:</span>
              <code className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300">
                {approval.idempotency_key}
              </code>
            </div>
            {approval.policy_citations.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {approval.policy_citations.map((c) => (
                  <span
                    key={c}
                    className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-200"
                  >
                    [{c}]
                  </span>
                ))}
              </div>
            )}
            {approval.applied_rules.length > 0 && (
              <ul className="list-disc space-y-1 pl-4 text-xs text-slate-300">
                {approval.applied_rules.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}
          </div>

          {errorMsg && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {errorMsg}
            </div>
          )}

          {/* Execution Status Banner */}
          {execResult && (
            <div
              className={`rounded-lg border p-3 text-xs ${
                execResult.status === 'COMPLETED'
                  ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-100'
                  : execResult.status === 'IDEMPOTENT_REPLAY'
                    ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-100'
                    : 'border-amber-500/40 bg-amber-500/10 text-amber-100'
              }`}
            >
              <div className="flex items-center gap-2 font-semibold">
                {execResult.success ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                ) : (
                  <AlertTriangle className="h-4 w-4 text-amber-400" />
                )}
                <span>
                  Status: {execResult.status}
                  {execResult.idempotent_replay && ' (Duplicate Prevented)'}
                </span>
              </div>
              <p className="mt-1 leading-relaxed">{execResult.message}</p>
              {execResult.retry_log.length > 0 && (
                <div className="mt-2 space-y-0.5 rounded bg-slate-950/70 p-2 font-mono text-[11px] text-slate-300">
                  {execResult.retry_log.map((line, i) => (
                    <div key={i}>{line}</div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-end gap-2.5 border-t border-slate-800 px-5 py-3.5">
          {!execResult ? (
            <>
              <button
                onClick={handleReject}
                disabled={submitting}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
              >
                <XCircle className="h-3.5 w-3.5 text-rose-400" />
                Reject
              </button>
              <button
                onClick={handleConfirm}
                disabled={submitting}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                <CheckCircle2 className="h-3.5 w-3.5" />
                {submitting ? 'Executing...' : 'Confirm & Execute'}
              </button>
            </>
          ) : (
            <>
              {execResult.success && (
                <button
                  onClick={handleConfirm}
                  disabled={submitting}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3.5 py-2 text-xs font-medium text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${submitting ? 'animate-spin' : ''}`} />
                  Test Double-Click / Replay Same Key
                </button>
              )}
              <button
                onClick={onClose}
                className="rounded-lg bg-slate-700 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-600"
              >
                Done
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
