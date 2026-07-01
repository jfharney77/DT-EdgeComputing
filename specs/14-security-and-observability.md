# Spec 14 — Security & Observability

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §1.5, plus §1.4
> versioning / group D). Least-privilege dashboard, real TLS, traceable operations.

## Purpose
The dashboard binds `0.0.0.0` with no auth and can **rewrite device configs** and (in MQTT
mode) **publish control / inject faults** — a foothold on a shared network. The "secure"
compose overlay ships `MQTT_TLS_INSECURE=1` (no hostname verification). Observability is
`print()` to stderr with no levels, no correlation of `msg_id` across the
escalation→diagnosis→control chain, and model-fallback failures are swallowed
(`except Exception: pass`). This spec hardens the control plane and makes runs traceable.

## Requirements

### R1 — authenticated, least-privilege dashboard
Bind to `localhost` by default (opt-in `0.0.0.0`). Gate the **privileged** operations —
config writes (`/api/device/*`, `/api/active`), fault inject/clear, and twin start/stop —
behind a token or session; read-only views may stay open. Add basic CSRF protection for the
mutating endpoints.

### R2 — TLS that actually verifies
The secure profile (spec 06 overlay) defaults to **verified** TLS: a trusted CA path and
server-hostname checking on. `MQTT_TLS_INSECURE=1` remains available but is **opt-in only**,
never the shipped default. Document generating a CA the clients trust.

### R3 — structured logging with correlation
Replace `print(...)` with a leveled, structured logger. Thread the escalation `msg_id`
through the chain (escalation → central `ack_of`/diagnosis → control) so a single run is
traceable end-to-end by one id. Log levels: normal state at INFO, fallbacks/retries at
WARNING.

### R4 — surfaced metrics
Expose the metrics the operator actually needs, including the **model-fallback rate**
(SLM/LLM → rules), per-call **latency**, and the existing escalation rate. Add them to the
twin scorecard/`metrics` and a `/metrics` endpoint (Prometheus text format) on the dashboard.

### R5 — message schema versioning
Every MQTT payload (telemetry, status, escalation, control, diagnosis) carries a
`schema_version`. Consumers reject/flag unknown **major** versions instead of mis-parsing
silently. (Pairs with the single schema definitions in spec 12.)

### R6 — no silent failures
Model/export failures increment a counter and log at WARNING rather than
`except Exception: pass`. The fallback path stays (rules remain the safety net) but is now
**observable**.

## Acceptance criteria
- Unauthenticated calls to a privileged endpoint are rejected; read-only views still work.
- An integration test performs a **verified** TLS handshake against the secure broker
  (hostname check on) and fails if the cert doesn't match.
- Logs for one demo run can be filtered by a single `msg_id` to show the full chain.
- `/metrics` reports fallback rate, latency, and escalation rate; a forced model failure
  increments the fallback counter.
