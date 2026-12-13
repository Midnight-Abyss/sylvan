# Cloud experiment map

## P0 — Ledger and event integrity
- Easy: specify append-only journal and double-entry invariants before choosing storage.
- Easy: test idempotency, ordering, duplicate delivery and retry behavior locally.
- Medium: compare PostgreSQL (Neon/Supabase) with Aurora PostgreSQL; transactional inbox/outbox.
- Hard: account mapping, reversal/refund policy, reconciliation and audited ledger posting.

## P1 — Event delivery
- Easy: provider-neutral event envelope and dead-letter contract.
- Medium: SQS FIFO + Lambda or EventBridge; durable inbox remains source of truth.
- Hard: multi-region replay, operational reconciliation and recovery drills.

## P2 — Alternatives
Stripe vs Razorpay/Cashfree (different settlement/compliance semantics); SQS/EventBridge vs Cloudflare Queues; Aurora/RDS vs Neon/Supabase.

## Non-absolute path
Finish accounting semantics and local append-only ledger before queue wiring. Queue delivery must never directly credit balances. Provider sandbox requires approved test credentials.

## Acceptance
Balanced journal, immutable evidence, idempotent posting, explicit reversals, provider object retrieval, no payout automation.