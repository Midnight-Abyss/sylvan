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

## AWS emerging capability to evaluate

- **Aurora DSQL (Mumbai):** a serverless distributed SQL experiment for high availability, not an automatic substitute for the current transactional ledger design. AWS announced PL/pgSQL support and point-in-time recovery in December 2026. Test schema/migration and transaction behavior against the exact ledger invariants before any adoption; no payment side effect is part of this experiment. See https://aws.amazon.com/about-aws/whats-new/2026/11/aurora-dsql-plpgsql-support/ and https://aws.amazon.com/about-aws/whats-new/2026/12/aurora-dsql-point-in-time-recovery/.


- **Lambda Durable Functions** are available in ap-south-1 and may coordinate provider retrieval/retry steps. The Stripe inbox and eventual ledger remain authoritative; a durable workflow must not itself post balances or initiate payouts. https://aws.amazon.com/about-aws/whats-new/2025/12/lambda-durable-functions-14-additional-regions/.
