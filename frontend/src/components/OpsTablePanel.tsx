import React, { useMemo, useState } from 'react'
import { AlertOctagon, BarChart3, Database, FileText, Package, Receipt, Search } from 'lucide-react'
import type { AggregatedMetrics, OpsSnapshot } from '../types'

interface OpsTablePanelProps {
  snapshot: OpsSnapshot | null
  metrics: AggregatedMetrics | null
  onSelectOrder: (orderId: string) => void
}

type TabKey = 'orders' | 'refunds' | 'escalations' | 'metrics' | 'audit'

export const OpsTablePanel: React.FC<OpsTablePanelProps> = ({ snapshot, metrics, onSelectOrder }) => {
  const [tab, setTab] = useState<TabKey>('orders')
  const [query, setQuery] = useState('')

  const filteredOrders = useMemo(() => {
    if (!snapshot) return []
    const q = query.trim().toLowerCase()
    if (!q) return snapshot.orders
    return snapshot.orders.filter(
      (o) =>
        o.order_id.toLowerCase().includes(q) ||
        o.customer_name.toLowerCase().includes(q) ||
        o.tier.toLowerCase().includes(q) ||
        o.status.toLowerCase().includes(q) ||
        o.tag.toLowerCase().includes(q)
    )
  }, [snapshot, query])

  const statusBadge = (status: string) => {
    const map: Record<string, string> = {
      DELIVERED: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
      PROCESSING: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
      IN_TRANSIT: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30',
      SHIPPED: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30',
      CANCELLED: 'bg-slate-600/30 text-slate-300 border-slate-500/40',
      COMPENSATION_REQUIRED: 'bg-rose-500/20 text-rose-300 border-rose-500/40',
      COMPLETED: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
      OPEN: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    }
    return map[status] || 'bg-slate-800 text-slate-300 border-slate-700'
  }

  const tagBadge = (tag: string) => {
    if (tag.startsWith('CHAOS')) {
      return (
        <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
          {tag}
        </span>
      )
    }
    if (tag === 'INJECTION') {
      return (
        <span className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
          INJECTION
        </span>
      )
    }
    if (tag.includes('Q4')) {
      return (
        <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-cyan-300">
          Q4
        </span>
      )
    }
    return null
  }

  return (
    <div className="flex h-full flex-col rounded-xl border border-slate-800 bg-slate-900/70">
      {/* Tabs Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3.5 py-2.5">
        <div className="flex items-center gap-1">
          <button
            onClick={() => setTab('orders')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              tab === 'orders'
                ? 'bg-slate-800 text-white'
                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
            }`}
          >
            <Package className="h-3.5 w-3.5 text-cyan-400" />
            Orders ({snapshot?.orders.length ?? 0})
          </button>
          <button
            onClick={() => setTab('refunds')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              tab === 'refunds'
                ? 'bg-slate-800 text-white'
                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
            }`}
          >
            <Receipt className="h-3.5 w-3.5 text-emerald-400" />
            Refunds ({snapshot?.refunds.length ?? 0})
          </button>
          <button
            onClick={() => setTab('escalations')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              tab === 'escalations'
                ? 'bg-slate-800 text-white'
                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
            }`}
          >
            <AlertOctagon className="h-3.5 w-3.5 text-amber-400" />
            Escalations ({snapshot?.escalations.length ?? 0})
          </button>
          <button
            onClick={() => setTab('metrics')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              tab === 'metrics'
                ? 'bg-slate-800 text-white'
                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
            }`}
          >
            <BarChart3 className="h-3.5 w-3.5 text-emerald-400" />
            Metrics ({metrics?.total_tickets ?? 0})
          </button>
          <button
            onClick={() => setTab('audit')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
              tab === 'audit'
                ? 'bg-slate-800 text-white'
                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
            }`}
          >
            <FileText className="h-3.5 w-3.5 text-indigo-400" />
            Audit ({snapshot?.audit_logs.length ?? 0})
          </button>
        </div>

        {tab === 'orders' && (
          <div className="relative w-48">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter orders, tags..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1 pl-8 pr-2.5 text-xs text-slate-200 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
            />
          </div>
        )}
      </div>

      {/* Table Content */}
      <div className="flex-1 overflow-y-auto overflow-x-auto p-3">
        {!snapshot ? (
          <div className="flex h-40 items-center justify-center gap-2 text-xs text-slate-400">
            <Database className="h-4 w-4 animate-pulse" />
            Loading live operations ledger...
          </div>
        ) : tab === 'orders' ? (
          <div className="w-full overflow-x-auto">
            <table className="min-w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-400">
                  <th className="pb-2 pr-1.5">Order</th>
                  <th className="pb-2 pr-1.5">Customer / Tier</th>
                  <th className="pb-2 pr-1.5">Order / Ship</th>
                  <th className="pb-2 pr-1.5 text-right whitespace-nowrap">Total</th>
                  <th className="pb-2 pl-1 text-right whitespace-nowrap">Rem. Bal</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filteredOrders.map((o) => (
                  <tr
                    key={o.order_id}
                    onClick={() => onSelectOrder(o.order_id)}
                    className="cursor-pointer transition hover:bg-slate-800/40"
                    title="Click to insert Order ID into chat"
                  >
                    <td className="py-2 pr-1.5 align-top">
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="font-mono font-semibold text-cyan-300 whitespace-nowrap">
                          {o.order_id}
                        </span>
                        {tagBadge(o.tag)}
                      </div>
                      <div className="mt-0.5 max-w-[135px] truncate text-[11px] text-slate-400">
                        {o.item_name}
                      </div>
                    </td>
                    <td className="py-2 pr-1.5 align-top">
                      <div className="max-w-[115px] truncate text-slate-200">{o.customer_name}</div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px]">
                        <span className="rounded bg-indigo-500/20 px-1 py-0.5 text-indigo-300">
                          {o.tier}
                        </span>
                        <span className="rounded bg-slate-800 px-1 py-0.5 text-slate-300">
                          {o.region}
                        </span>
                        {o.is_defective === 1 && (
                          <span className="rounded bg-amber-500/20 px-1 py-0.5 text-amber-300">
                            DEFECT
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="py-2 pr-1.5 align-top">
                      <span
                        className={`inline-block rounded border px-1 py-0.5 text-[10px] font-medium whitespace-nowrap ${statusBadge(
                          o.status
                        )}`}
                      >
                        {o.status}
                      </span>
                      <div className="mt-0.5 text-[10px] text-slate-400 whitespace-nowrap">
                        Ship: {o.shipment_status}
                      </div>
                    </td>
                    <td className="py-2 pr-1.5 text-right align-top font-mono text-slate-300 whitespace-nowrap">
                      ${o.order_total.toFixed(2)}
                    </td>
                    <td className="py-2 pl-1 text-right align-top font-mono whitespace-nowrap">
                      <span
                        className={
                          o.remaining_refundable_balance === 0
                            ? 'text-slate-500'
                            : 'font-semibold text-emerald-300'
                        }
                      >
                        ${o.remaining_refundable_balance.toFixed(2)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : tab === 'refunds' ? (
          snapshot.refunds.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400">
              No refunds executed yet.
            </div>
          ) : (
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                  <th className="pb-2 pr-2">Refund / Order</th>
                  <th className="pb-2 pr-2">Idempotency Key</th>
                  <th className="pb-2 pr-2">Attempts</th>
                  <th className="pb-2 text-right">Amount</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {snapshot.refunds.map((r) => (
                  <tr key={r.refund_id}>
                    <td className="py-2 pr-2 align-top">
                      <div className="font-mono font-semibold text-emerald-300">
                        {r.refund_id}
                      </div>
                      <div className="font-mono text-[11px] text-cyan-300">
                        {r.order_id} • {r.action_type}
                      </div>
                    </td>
                    <td className="py-2 pr-2 align-top">
                      <code className="rounded bg-slate-950 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                        {r.idempotency_key}
                      </code>
                      <div className="mt-0.5 text-[10px] text-slate-400">
                        Fee: ${r.restocking_fee.toFixed(2)} • Ship: ${r.shipping_refund.toFixed(2)}
                      </div>
                    </td>
                    <td className="py-2 pr-2 align-top font-mono text-slate-300">
                      {r.gateway_attempts}x
                    </td>
                    <td className="py-2 text-right align-top font-mono font-semibold text-white">
                      ${r.amount.toFixed(2)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        ) : tab === 'escalations' ? (
          snapshot.escalations.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400">
              No open escalations. Trigger Manager Approval, Out-of-Scope abstention, or{' '}
              <code className="font-mono">ORD-CHAOS-TIMEOUT</code> to inspect escalations.
            </div>
          ) : (
            <div className="space-y-2.5">
              {snapshot.escalations.map((e) => (
                <div
                  key={e.escalation_id}
                  className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-semibold text-amber-300">
                        {e.escalation_id}
                      </span>
                      {e.order_id && (
                        <span className="font-mono text-cyan-300">{e.order_id}</span>
                      )}
                      <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
                        {e.priority}
                      </span>
                    </div>
                    <span className="rounded border border-amber-500/30 px-1.5 py-0.5 text-[10px] text-amber-200">
                      {e.status}
                    </span>
                  </div>
                  <p className="mt-1.5 text-slate-200">{e.reason}</p>
                  {e.idempotency_key && (
                    <div className="mt-1.5 text-[11px] text-slate-400">
                      Preserved Key:{' '}
                      <code className="font-mono text-cyan-300">{e.idempotency_key}</code> •
                      Shipment Cancelled: {e.shipment_cancelled ? 'YES' : 'NO'} • Refund Issued:{' '}
                      {e.refund_issued ? 'YES' : 'NO'}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )
        ) : tab === 'metrics' ? (
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2.5">
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">
                  p50 Latency
                </div>
                <div className="mt-1 font-mono text-lg font-bold text-cyan-300">
                  {metrics ? `${(metrics.p50_latency_ms / 1000).toFixed(2)}s` : '—'}
                </div>
                <div className="text-[10px] text-slate-500">
                  {metrics ? `${metrics.p50_latency_ms.toFixed(0)} ms` : '0 ms'}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">
                  p95 Latency
                </div>
                <div className="mt-1 font-mono text-lg font-bold text-indigo-300">
                  {metrics ? `${(metrics.p95_latency_ms / 1000).toFixed(2)}s` : '—'}
                </div>
                <div className="text-[10px] text-slate-500">
                  {metrics ? `${metrics.p95_latency_ms.toFixed(0)} ms` : '0 ms'}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">
                  Avg Tokens / Ticket
                </div>
                <div className="mt-1 font-mono text-lg font-bold text-slate-100">
                  {metrics ? Math.round(metrics.avg_tokens_per_ticket).toLocaleString() : '0'}
                </div>
                <div className="text-[10px] text-slate-500">
                  Total: {metrics ? metrics.total_tokens.toLocaleString() : '0'} tok
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">
                  Avg Cost / Ticket
                </div>
                <div className="mt-1 font-mono text-lg font-bold text-emerald-300">
                  {metrics ? `$${metrics.avg_cost_usd_per_ticket.toFixed(5)}` : '$0.00000'}
                </div>
                <div className="text-[10px] text-slate-500">
                  Total: {metrics ? `$${metrics.total_cost_usd.toFixed(5)}` : '$0.00000'}
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
              <div className="flex items-center justify-between">
                <span className="text-slate-300">Tickets Processed</span>
                <span className="font-mono font-semibold text-white">
                  {metrics?.total_tickets ?? 0}
                </span>
              </div>
              <div className="mt-1.5 flex items-center justify-between">
                <span className="text-slate-300">Avg Latency</span>
                <span className="font-mono text-slate-200">
                  {metrics ? `${(metrics.avg_latency_ms / 1000).toFixed(2)}s` : '0.00s'}
                </span>
              </div>
              <div className="mt-1.5 flex items-center justify-between">
                <span className="text-slate-300">Grounding Clean Pass Rate</span>
                <span className="font-mono font-semibold text-emerald-300">
                  {metrics ? `${metrics.grounding_pass_rate.toFixed(1)}%` : '100.0%'}
                </span>
              </div>
              <div className="mt-1.5 flex items-center justify-between">
                <span className="text-slate-300">Grounding Repairs / Blocks</span>
                <span className="font-mono text-amber-300">
                  {metrics?.grounding_blocks_count ?? 0}
                </span>
              </div>
            </div>
          </div>
        ) : (
          <div className="space-y-1.5">
            {snapshot.audit_logs.map((log) => (
              <div
                key={log.log_id}
                className="rounded border border-slate-800 bg-slate-950/60 px-2.5 py-2 text-[11px]"
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono font-semibold text-indigo-300">
                    {log.event_type}
                  </span>
                  <span className="font-mono text-slate-400">
                    {log.order_id || 'SYSTEM'} • {log.actor}
                  </span>
                </div>
                <div className="mt-1 truncate font-mono text-[10px] text-slate-400">
                  {log.details_json}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
