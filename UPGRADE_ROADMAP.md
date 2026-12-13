# SovereignSwarm Upgrade Roadmap

## Objective
Turn the agent economy into a bounded, auditable automation system. Money movement and external actions must remain approval-gated.

## Priority map (each tier ordered easiest → hardest)

### P0 — Data and financial safety
1. Keep live payouts disabled by default and require one-time approval, idempotency keys and amount ceilings. **Implemented for Stripe, crypto and Binance P2P mutations; approval-token consumption is now unique across all actions sharing the same token variable.**
2. Treat tracked configuration and API-key inventory material as potentially compromised. Rotate affected provider credentials; redact tracked artifacts and review history cleanup only after explicit approval. **Credential rotation and artifact redaction remain operator actions.**
3. Move runtime state, logs, API-key inventories and secrets outside the source checkout. **External data paths, ignore rules and environment-only crypto/economy secret loading implemented; legacy tracked artifacts remain.**
4. Fail closed when payment settlement, approval or idempotency evidence is missing. **One-time approval ledger, replay rejection and reserved-on-unknown payout handling implemented.**
5. Prevent fabricated balances, negative-value wallet mutations and automatic withdrawal claims. **Implemented: zero-balance initialization, amount validation and local-only UPI drafts.**
6. Add verified payment settlement and reconciliation before revenue recognition or any live release. **Remaining P0/P1 integration work.**

### P1 — Payment integrity
1. Add signed Stripe webhook verification with timestamp and replay protection.
2. Make revenue recognition depend on verified settlement, not payment-link creation or API fetches.
3. Add two-person approval, provider-side reconciliation and recovery for uncertain transfers. **One-time idempotency reservations implemented; multi-operator approval and provider reconciliation remain.**
4. Add append-only audit events for wallet credits, debits, transfers and agent lifecycle changes. **Local financial-action reservation ledger added; full audit unification remains.**

### P2 — Agent containment
1. Define per-agent CPU, memory, request, spend and time budgets.
2. Enforce outbound network allowlists and per-integration credentials.
3. Run worker code in isolated processes/containers with read-only source mounts.
4. Add a global stop control, cancellation propagation and rollback of uncommitted work.

### P3 — Autonomous evolution
1. Add reproducible evaluation and promotion gates for agent changes.
2. Add strategy/version provenance and rollback.
3. Permit autonomous spawning or self-modification only within explicit policy budgets.

## Non-linear implementation workflow
Prioritize security and payment controls, but continue independent test, audit and portability work when external provider integration is blocked. Never perform a live payout in development or CI.

## Exit criteria
No credentials or runtime state in source, verified settlement before revenue, approval and reconciliation before payouts, and bounded agents with a working stop control.


## Implementation update — 2026-12-13

### Financial action metadata validation
- Bound action names and provider references to printable, length-limited values before persisting them. Existing one-time approval and idempotency gates remain intact.

### Provider webhook authentication foundation
- Added raw-body Stripe HMAC-SHA256 signature verification with timestamp tolerance, secret-rotation signature support, and strict malformed-header rejection.
- Added a durable SQLite unique-event claim to prevent duplicate processing across retries and concurrent deliveries.
- This is an authentication/replay-control primitive only. It does not credit balances, confirm settlement, or authorize payouts; provider-object reconciliation and integration into the payment lifecycle remain open.

This slice is committed to `main`. CI and regression-test status are tracked in the implementation batch report; unresolved higher-priority roadmap items remain open.


## Provider webhook ingestion hardening (implemented)

- Added `stripe_event_ingress.py` as a framework-independent ingress boundary.
- The exact raw request bytes are signature-verified before UTF-8/JSON parsing.
- Authenticated event envelopes are persisted to a SQLite inbox with a unique event ID and a `pending` status; duplicate deliveries are idempotent.
- Inbox persistence is intentionally separate from payment fulfilment. A worker must claim/process pending records with transactional state transitions and reconcile the provider object before recording any financial effect.
- Remaining integration: mount this function in the deployed provider HTTP endpoint, add worker lease/retry/dead-letter handling, and reconcile event outcomes against provider API state. Do not treat webhook receipt as settlement.
