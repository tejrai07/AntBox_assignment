import React, { useState } from 'react'
import { Activity, ChevronDown, ChevronRight, Clock, Cpu, Database, ShieldCheck } from 'lucide-react'
import type { TraceStep } from '../types'

interface ExecutionTraceProps {
  trace: TraceStep[]
}

interface RetrievedChunkItem {
  doc_title: string
  section_id: string
  citation: string
  score: number
  snippet: string
}

export const ExecutionTrace: React.FC<ExecutionTraceProps> = ({ trace }) => {
  const [open, setOpen] = useState(false)
  if (!trace || trace.length === 0) return null

  const totalMs = trace.reduce((acc, s) => acc + (s.duration_ms || 0), 0)
  const totalRetries = trace.reduce((acc, s) => acc + (s.retries || 0), 0)

  const kindBadge = (kind: TraceStep['kind']) => {
    const map: Record<TraceStep['kind'], string> = {
      llm: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-300',
      tool: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300',
      grounding: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
      execution: 'border-amber-500/40 bg-amber-500/15 text-amber-300',
    }
    return map[kind] || 'border-slate-700 bg-slate-800 text-slate-300'
  }

  return (
    <div className="mt-2.5 rounded-lg border border-slate-800 bg-slate-900/90 text-[11px]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between px-2.5 py-1.5 text-left font-medium text-slate-300 hover:bg-slate-800/60"
      >
        <span className="flex items-center gap-1.5">
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-cyan-400" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-cyan-400" />
          )}
          <Activity className="h-3.5 w-3.5 text-cyan-400" />
          <span>
            Execution Trace ({trace.length} steps · {Math.round(totalMs)}ms)
          </span>
        </span>
        {totalRetries > 0 && (
          <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
            {totalRetries} {totalRetries === 1 ? 'retry' : 'retries'}
          </span>
        )}
      </button>

      {open && (
        <div className="space-y-2 border-t border-slate-800 p-2.5">
          {trace.map((step) => {
            const retrievedChunks = Array.isArray(step.output?.retrieved_chunks)
              ? (step.output.retrieved_chunks as RetrievedChunkItem[])
              : null
            const retryLog = Array.isArray(step.output?.retry_log)
              ? (step.output.retry_log as string[])
              : null

            return (
              <div
                key={step.step}
                className="rounded-lg border border-slate-800 bg-slate-950/70 p-2"
              >
                {/* Step Timeline Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono text-[10px] text-slate-500">#{step.step}</span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase ${kindBadge(
                        step.kind
                      )}`}
                    >
                      {step.kind}
                    </span>
                    <span className="font-mono font-semibold text-slate-200">{step.name}</span>
                    {step.retries > 0 && (
                      <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                        {step.retries} {step.retries === 1 ? 'retry' : 'retries'}
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2 font-mono text-[10px] text-slate-400">
                    {step.tokens && step.tokens.total_tokens > 0 && (
                      <span className="inline-flex items-center gap-1 text-indigo-300">
                        <Cpu className="h-3 w-3" />
                        {step.tokens.total_tokens} tok
                      </span>
                    )}
                    <span className="inline-flex items-center gap-1 text-slate-300">
                      <Clock className="h-3 w-3 text-slate-400" />
                      {step.duration_ms.toFixed(1)}ms
                    </span>
                  </div>
                </div>

                {/* Retrieved Chunks with BM25 Scores */}
                {retrievedChunks && (
                  <div className="mt-2 space-y-1.5 border-t border-slate-800/80 pt-2">
                    <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400">
                      <span className="flex items-center gap-1">
                        <Database className="h-3 w-3 text-cyan-400" />
                        Retrieved KB Chunks ({retrievedChunks.length})
                      </span>
                      <span
                        className={
                          step.output?.below_threshold ? 'text-amber-300' : 'text-emerald-300'
                        }
                      >
                        below_threshold: {String(Boolean(step.output?.below_threshold))}
                      </span>
                    </div>
                    {retrievedChunks.map((ch, idx) => (
                      <details
                        key={idx}
                        className="rounded border border-slate-800 bg-slate-900/70 px-2 py-1"
                      >
                        <summary className="flex cursor-pointer items-center justify-between text-[11px] text-slate-200">
                          <span className="font-mono text-cyan-300">
                            {ch.doc_title} {ch.section_id}
                          </span>
                          <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200">
                            BM25: {ch.score.toFixed(2)}
                          </span>
                        </summary>
                        <p className="mt-1 whitespace-pre-wrap text-[10px] leading-relaxed text-slate-400">
                          {ch.snippet}
                        </p>
                      </details>
                    ))}
                  </div>
                )}

                {/* Gateway Retry Log if present */}
                {retryLog && retryLog.length > 0 && (
                  <div className="mt-2 space-y-0.5 rounded bg-slate-900 p-1.5 font-mono text-[10px] text-amber-200">
                    {retryLog.map((line, i) => (
                      <div key={i}>{line}</div>
                    ))}
                  </div>
                )}

                {/* Grounding Summary if grounding step */}
                {step.kind === 'grounding' && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10px] text-slate-300">
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                    <span>Status: {String(step.output?.status)}</span>
                    <span>• Citations checked: {String(step.output?.checked_citations ?? 0)}</span>
                    <span>• Numbers checked: {String(step.output?.checked_numbers ?? 0)}</span>
                  </div>
                )}

                {/* Collapsible Raw Arguments & Output JSON */}
                <div className="mt-1.5 flex flex-wrap gap-2">
                  <details className="flex-1 min-w-[160px]">
                    <summary className="cursor-pointer font-mono text-[10px] text-slate-400 hover:text-slate-200">
                      Arguments JSON
                    </summary>
                    <pre className="mt-1 max-h-36 overflow-auto rounded bg-slate-900 p-1.5 font-mono text-[10px] text-slate-300">
                      {JSON.stringify(step.arguments, null, 2)}
                    </pre>
                  </details>
                  <details className="flex-1 min-w-[160px]">
                    <summary className="cursor-pointer font-mono text-[10px] text-slate-400 hover:text-slate-200">
                      Output JSON
                    </summary>
                    <pre className="mt-1 max-h-36 overflow-auto rounded bg-slate-900 p-1.5 font-mono text-[10px] text-slate-300">
                      {JSON.stringify(step.output, null, 2)}
                    </pre>
                  </details>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
