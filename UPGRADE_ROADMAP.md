# SovereignSwarm Upgrade Roadmap

## Objective
Turn the agent economy into a bounded, auditable automation system. Money movement and external actions must remain approval-gated.

## Priority map (each tier ordered easiest → hardest)

### P0 — Data and financial safety
1. Keep automatic payouts disabled by default and require per-transfer approval. **Existing safeguards documented.**
2. Review tracked runtime databases, logs and secret-related artifacts locally. Their contents were not fetched during this pass. Rotate any exposed credentials and decide on a separately reviewed history cleanup. **Operator action required.**
3. Ensure runtime state, logs, API-key inventories and secrets remain outside the source checkout.
4. Fail closed when payment settlement, approval or idempotency evidence is missing.

### P1 — Payment integrity
1. Add signed Stripe webhook verification with timestamp and replay protection.
2. Make revenue recognition depend on verified settlement, not payment-link creation or API fetches.
3. Add idempotent payout requests, two-person approval and reconciliation.
4. Add append-only audit events for wallet credits, debits, transfers and agent lifecycle changes.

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
