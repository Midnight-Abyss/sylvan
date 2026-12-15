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


## Implementation update — 2026-12-14 (private webhook database boundary)

- Added a shared SQLite opener for Stripe ingress and worker state. It creates new database files with owner-only mode (0600), creates missing parent directories with restrictive mode (0700), and rejects symlink/special-file database targets.
- Existing database file permissions are tightened to 0600 when opened. Parent-directory ownership, ACLs, backup permissions and host filesystem encryption remain deployment responsibilities.
- Added regression tests for file mode and symlink rejection. This protects local SQLite storage only; production multi-replica deployments should use a managed database with encrypted storage, restricted network access and tested backup/restore.


## Implementation update — 2026-12-14 (symlink regression discovery)

- Moved the SQLite symlink-target regression test into the `StripeEventInboxTests` test class so standard unittest/pytest discovery executes it.
- Validation: `security-controls` CI passed on commit `ed0b102dd7a8dd39e8bab8e52b1209d9456401c0`.
- This closes a test-discovery gap only. The storage opener still performs pathname validation before SQLite opens the path; race-resistant file-handle-based database opening and multi-process deployment validation remain open. Do not treat the existing symlink test as proof that the TOCTOU window is closed.


## Implementation update — 2026-12-14 (provider-object reconciliation boundary)

- Added a read-only Stripe reconciliation contract for completed Checkout Sessions, succeeded PaymentIntents and succeeded Charges.
- A worker must retrieve the authoritative provider object through an injected authenticated API callback. The processor validates object identity, event/object type, live-vs-test mode, settlement status, amount and currency.
- Reconciliation evidence is persisted with a SHA-256 digest and the inbox lease is completed atomically. Conflicting evidence, mismatched provider state, unsupported event types and expired leases fail closed.
- This is an evidence-only boundary: it does not credit wallets, recognize revenue, submit payouts or enable live financial fulfilment. A deployment must still supply and validate the real authenticated Stripe retrieval adapter, mount the webhook endpoint, and separately review any ledger mutation workflow.


## Reconciliation completion enforcement — 2026-12-14

- The low-level worker completion helper now refuses to mark an event processed unless a durable provider-reconciliation evidence row already exists.
- The evidence check and lease-owner/expiry transition run inside one SQLite write transaction.
- The reconciliation processor writes evidence and completes the lease atomically; callers cannot use the generic completion helper to bypass provider verification.
- This remains an evidence-only workflow and does not perform wallet, revenue or payout mutations.


## Implementation update — 2026-12-14 (read-only Stripe API adapter)

- Added a concrete Stripe REST retrieval adapter for Checkout Sessions, PaymentIntents and Charges.
- The adapter uses a fixed `api.stripe.com` HTTPS origin, the platform certificate trust store, GET-only requests, redirect rejection, a bounded response size and sanitized errors.
- It validates returned object identity and ensures the configured `sk_test_` / `sk_live_` key mode matches the provider object's `livemode` value.
- The adapter can be passed directly as the reconciliation callback. It does not submit charges, create refunds, credit balances or initiate payouts.
- Live deployment still requires secret-manager integration, an authenticated operational worker, retry/backoff policy and provider sandbox validation. No API key or provider request was used in this change.


## Implementation update — 2026-12-14 (bounded reconciliation batch runner)

- Added a bounded batch runner that claims leases, retrieves authoritative Stripe objects through the supplied read-only adapter, persists reconciliation evidence and completes events atomically.
- Provider or validation failures release the lease into the existing bounded exponential retry policy; exhausted events move to terminal failed state.
- Inbox error records contain only an exception class, not provider response bodies, authorization headers or raw exception text.
- Batch processing is still evidence-only. It does not credit a wallet, update an accounting ledger, recognize revenue or initiate payouts. A supervised service process, secrets integration, observability and operational replay controls remain required.


## Implementation update — 2026-12-14 (worker process entrypoint and supervisor template)

- Added a one-shot worker entrypoint that validates an absolute database path, server-side Stripe key prefix, stable worker identity and bounded batch/lease/attempt settings before processing.
- Added tests for invalid configuration, aggregate-only output and exception-message redaction.
- Added a hardened systemd oneshot unit and timer template. It runs as a dedicated unprivileged account, uses a root-owned environment file, applies filesystem/kernel hardening, and limits writable state to the webhook database directory.
- This is deployable configuration scaffolding, not a deployment. Operators must provision the service account, install the project and virtual environment, create the database directory with restrictive ownership, inject the Stripe key through an approved secret mechanism, and validate the unit on the target host.
- The worker remains read-only with respect to Stripe and only records reconciliation evidence. It does not credit wallets, recognize revenue, or initiate payouts. The SQLite opener's pathname race and single-host durability limitations remain; do not run multiple hosts against a shared SQLite file.


## Implementation update — 2026-12-14 (private webhook database directory)

- The SQLite inbox storage boundary now validates the database parent as a real, service-user-owned directory and enforces POSIX mode 0700 before opening the database.
- Symlinked parent directories and group/world-accessible directories fail closed; a regression test confirms that a symlink target is not modified.
- This reduces cross-user path substitution risk. Same-UID hostile processes remain inside the trust boundary, and SQLite remains a single-host local-storage choice rather than a multi-host durable queue.


### Webhook database directory permission safety refinement

- Storage no longer chmods an existing database parent. Newly created dedicated directories use mode 0700; an existing POSIX directory must already be service-user-owned and private or storage fails closed.
- This prevents changing shared/system directory permissions (for example, an incorrectly configured /tmp database path). Operators must provision the dedicated inbox directory with mode 0700.

## Implementation update — 2026-12-14 (expired webhook lease backoff)

- Corrected expired-lease recovery so retry backoff is anchored to the time a worker actually reclaims the expired lease, not the old lease deadline. A worker that is unavailable for an extended period can no longer cause the event to become immediately eligible for another attempt when recovery finally runs.
- Added regression coverage for delayed reclaim and the exact next-attempt boundary. This improves retry scheduling but does not turn the local SQLite inbox into a multi-host queue.


## Implementation update — 2026-12-15 (webhook storage regression discovery)

- Moved two POSIX SQLite parent-directory security regression methods above the module's `unittest.main()` guard and into the test class body.
- The methods were indented beneath the main guard, so normal pytest/unittest module imports did not discover them. They are now class members and are discoverable in CI.
- This corrects test coverage visibility; it does not close the SQLite pathname TOCTOU window or change the single-host SQLite deployment constraint.


## Implementation update — 2026-12-15 (worker lease fencing)

- Reused the monotonically increasing claim attempt count as a fencing generation. Reconciliation now verifies the exact claimed generation both before evidence persistence and at the final state transition.
- Worker failure transitions accept the claimed attempt count, and the batch processor supplies it. A delayed worker can no longer mutate a reclaimed lease merely because its worker ID was reused.
- Added a regression covering lease expiry, reclaim by the same worker ID, stale reconciliation rejection and stale failure rejection.
- This protects the single-host SQLite lease state machine from stale-worker races; it does not make SQLite a multi-host queue or authorize financial side effects.


## Implementation update — 2026-12-15 (completion lease-generation fencing)

- The standalone event completion transition now requires the attempt-count generation returned by the claim operation and includes it in the conditional database update.
- This closes a stale-worker edge case: if a worker ID is reused after lease expiry/reclaim, an older execution can no longer complete the newer lease merely by presenting the same worker ID and an existing reconciliation row.
- Added regression coverage for same-worker-ID reclaim and invalid generation values. The batch reconciliation path already fences both evidence persistence and completion by the claimed generation.
- Callers of complete_stripe_event must now pass attempt_count from the corresponding ClaimedStripeEvent. This remains an evidence-only queue; no financial side effects are introduced.


### CI correction — completion lease-generation tests

- The first test run caught a test-fixture variable mismatch in the expired-lease reclaim case: the original claim is named first, not claimed.
- Corrected the assertion to use the first claim's generation. The implementation guard itself compiled and the new stale-worker completion regression passed; full CI rerun is required.


## Implementation update — 2026-12-15 (failure-transition lease-generation fencing)

- Applied the same mandatory claim-generation check to fail_stripe_event. Both the initial lease read and conditional state update now require the exact attempt_count.
- Removed the compatibility path that allowed callers to omit the generation. All callers must pass the generation from their ClaimedStripeEvent.
- Added regressions proving a stale failure from a reused worker ID cannot release or alter a reclaimed lease, and invalid generations are rejected.
- This closes the same-ID stale-worker state-transition gap for both completion and failure APIs; the SQLite queue remains single-host and evidence-only.

## Implementation update — 2026-12-15 (Stripe currency syntax validation)

- Reconciliation now requires both the signed event snapshot and authoritative provider object to carry a three-letter ASCII alphabetic currency code before comparing them case-insensitively.
- Added regression coverage for punctuation, mixed alphanumeric, non-ASCII, empty and short currency values on both the event and provider sides. Invalid evidence leaves the event unprocessed and does not create a reconciliation record.
- This is syntax validation only; it does not independently establish ISO 4217 membership, settlement eligibility or any financial side effect.

## Implementation update — 2026-12-15 (malformed worker lease recovery)

- Found a queue liveness edge case: a row left in `processing` with a NULL `lease_until` was excluded from expired-lease reclamation forever, leaving it permanently stuck.
- Claim now treats a missing lease deadline as an invalid/expired lease and routes the event through the same bounded retry/dead-letter policy. The exponential shift calculation is clamped for malformed zero-attempt rows.
- Added a regression that clears lease metadata, verifies the event is rescheduled with backoff, and confirms it can be reclaimed under a new generation. No financial side effects are introduced.
