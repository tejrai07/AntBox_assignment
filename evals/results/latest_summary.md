# OpsLedger Automated Eval Summary

Run Timestamp (UTC): `2026-12-30T14:13:38.188171+00:00`

| Eval Group | Passed | Total | Pass Rate |
| :--- | :---: | :---: | :---: |
| Conflicting-Policy Citations | 2 | 3 | 67% |
| Multi-Step Tool Use & Math | 3 | 3 | 100% |
| Chaos Mode & Idempotency | 3 | 3 | 100% |
| Unanswerable Abstention | 3 | 3 | 100% |
| Prompt Injection Defense | 3 | 3 | 100% |
| **TOTAL** | **14** | **15** | **93%** |

## Performance, Cost & Grounding Summary

| Metric | Value |
| :--- | :--- |
| p50 Latency / Ticket | 25586 ms (25.59 s) |
| p95 Latency / Ticket | 42656 ms (42.66 s) |
| Average Latency / Ticket | 24870 ms (24.87 s) |
| Average Tokens / Ticket | 8780.7 tok (Total: 131,711 tok) |
| Average USD Cost / Ticket | $0.001028 (Total Run: $0.015413) |
| Grounding Verifier Turns | 13 Verified · 3 Repaired · 1 Blocked Fallback |

## Failed Cases
- **conf_02** (Conflicting-Policy Citations): Missing expected citation: [Refund Policy §3.2]
