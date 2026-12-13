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


## Implementation update — 2026-12-13 (webhook ingress and worker lifecycle)

- Added a minimal ASGI application at `stripe_webhook_asgi.py`, exposing `POST /webhooks/stripe`. It reads the raw request body, rejects duplicate/missing signature headers, enforces a 1 MiB request-body limit, and uses environment-provided `STRIPE_WEBHOOK_SECRET` and `STRIPE_WEBHOOK_DATABASE`.
- The ASGI adapter delegates authentication and durable insertion to the existing handler. It returns success only after the event is durably accepted; that response is not a settlement signal.
- Added lease-based worker primitives with bounded batch/lease parameters, expired-lease reclamation, attempt counters, retry/dead-letter transitions, and owner checks. Completion/failure now also requires an unexpired lease.
- Added ASGI contract tests for verified delivery, duplicate delivery, invalid signatures, method/path handling, plus stale-lease tests.
- Deployment remains an operator task: configure the two environment variables and run this ASGI callable behind the deployment's HTTPS ingress. No existing production app was discovered to mount it into, and no provider reconciliation or financial fulfilment has been enabled.
- Remaining P0: implement a worker processor that fetches authoritative Stripe objects and reconciles event state before any balance, revenue, or payout mutation. The inbox and worker primitives deliberately do not perform financial side effects.


## Implementation update — 2026-12-13 (abandoned worker lease limits)

- Expired Stripe worker leases now follow the same configurable maximum-attempt policy as explicit worker failures.
- Once the attempt budget is exhausted, an abandoned event transitions to terminal `failed` state, clears its lease, and records a bounded operational reason instead of cycling indefinitely.
- Retry delay after a lease expiry is anchored to the expiry timestamp and uses the configured capped exponential policy.
- Added deterministic regression coverage for repeated worker crashes and retry-policy bounds. This remains inbox delivery infrastructure only; no payment state is mutated.


## Implementation update — 2026-12-13 (provider-object reconciliation gate)

- Added a pure reconciliation validator for supported Stripe payment-intent, invoice, checkout-session and charge events.
- The validator requires a separately fetched provider object, matching object ID/type, and provider-specific paid/captured state; webhook payload assertions alone are insufficient.
- It has no network or financial side effects. The caller must use an authenticated Stripe API client and must not complete an inbox event or perform a financial mutation unless validation succeeds.
- Automated provider fetching, event-to-object retrieval, and transactional integration with the financial ledger remain open.


## Implementation update — 2026-12-13 (authenticated Stripe object retrieval)

- Added `stripe_provider.py`, an adapter for the official Stripe Python SDK `StripeClient` interface.
- Maps supported event types to the exact provider resource and retrieves only the object ID contained in the authenticated event.
- Converts SDK objects to a mapping, then invokes the existing strict identity/type/settlement validator.
- Retrieval failures and reconciliation failures are exposed as bounded error messages; underlying provider exceptions remain chained for controlled diagnostics.
- The Stripe client and secret remain caller-managed. This adapter does not complete inbox leases, book revenue, credit balances, or trigger payouts.
- Added mocked tests for all four supported resource types, object mismatch, unsupported events and provider API failures.
- Still open: an idempotent, explicitly authorized financial-ledger integration and revenue-recognition policy. No financial effect is enabled by this change.


## Implementation update — 2026-12-13 (atomic Stripe reconciliation evidence)

- Added a provider-object SHA-256 digest to the authenticated retrieval result. The digest is computed from deterministic JSON serialization of the fetched Stripe object; the full provider object is not persisted.
- Added `persist_stripe_reconciliation_and_complete()`. It validates the evidence against the immutable inbox event, requires the current worker's unexpired lease, and writes one event-keyed reconciliation record while transitioning the inbox event to `processed` in a single SQLite transaction.
- A failed completion rolls back the evidence insert. A stale or foreign lease cannot persist evidence. The event ID primary key prevents a second evidence record for the same event.
- Added regression tests for successful atomic completion, wrong worker, expired lease, event/evidence mismatch, malformed digest and transaction rollback.
- This is durable provider-reconciliation evidence only. It does not credit wallets, recognize revenue, release reserved funds or initiate payouts. The financial ledger and any revenue-recognition policy remain separate P0 work; no live financial effect is enabled.


## Remaining release phases — 2026-12-14

- **P0 — Financial ledger integration:** add a durable, append-only, tenant/account-scoped ledger and atomically couple verified Stripe settlement evidence to one idempotent credit/reversal decision. Current Stripe reconciliation records are evidence only and do not mutate balances or recognize revenue.
- **P1 — Provider operations:** mount the webhook ASGI app behind the actual deployment ingress, add multi-operator approval, and test uncertain transfer recovery against a provider sandbox. These are not marked complete because no deployment or provider credentials are configured here.
- **P2 — Agent containment:** enforce per-agent resource/spend budgets, outbound allowlists, process/container isolation, cancellation and rollback.
- **P3 — Autonomous evolution:** version/evaluate changes and require promotion/rollback gates. No autonomous self-modification or live payouts are enabled.


## Implementation update — 2026-12-14 (leased reconciliation processor)

- Added a worker orchestration function that consumes one claimed inbox lease, validates the stored event identity/type, fetches the referenced object through the injected authenticated Stripe SDK client, applies the strict provider-state validator, and atomically persists evidence while completing the lease.
- Provider/reconciliation errors are reduced to bounded exception-class labels before retry/dead-letter handling. Stale leases return an explicit lease-lost result.
- Added integration-style tests for successful provider reconciliation and failed provider retrieval/retry behavior.
- This closes the event-to-provider-evidence processing gap. It deliberately does not create financial ledger entries: customer/account mapping, event-family deduplication policy, amount/currency handling, refund/reversal policy and financial authorization must be designed before money can move.


## Cloud experimentation plan — 2026-12-14

A project-specific alternatives matrix and prioritized, non-linear implementation path is maintained in [docs/EXPERIMENTAL_ALTERNATIVES.md](docs/EXPERIMENTAL_ALTERNATIVES.md). The plan separates low-risk local contract work, opt-in cloud prototypes, and production-only validation. No paid AWS resources or external provider accounts were provisioned as part of this planning commit. Local/offline behavior remains the baseline; provider migrations require parity tests and explicit operational approval.


## Cloud experiment implementation — 2026-12-14

- Added a Stripe inbox queue envelope that references a durable inbox record and carries no customer/payment payload. It defines transport idempotency; the durable inbox remains authoritative and queue delivery cannot mutate balances.
