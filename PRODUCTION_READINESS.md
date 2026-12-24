# Production Readiness Assessment

**Status: NOT TIER 4 QUALIFIED — FINANCIAL OPERATIONS GATED**  
**Assessment scope:** public repository, default branch `master`.

## What is established
- Financial approval records use private owner-only SQLite storage; POSIX directory/file permission and symlink regression tests are present.
- Configured runtime data directories with group/world permissions are rejected rather than silently chmodded; a regression test verifies rejection leaves existing permissions unchanged.
- Local wallet snapshots now use a unique owner-only temporary file, file fsync, atomic replacement and parent-directory fsync on POSIX. Failed replacement preserves the previous snapshot, removes the temporary file and releases the lock.
- Regression tests validate zero-balance initialization, private snapshot permissions, failed-rename recovery and concurrent snapshot writers. POSIX state and payout reservation locks now use persistent owner-checked no-follow lock inodes with kernel `flock`; tests cover inode reuse, symlink rejection, private permissions, invalid timeout handling and subprocess contention proving a second process cannot acquire an active payout reservation. Exact-head CI run `49740337983` passed.
- Stripe webhook ingress verifies signed raw events and persists them to a lease-based inbox before reconciliation.
- The worker records authoritative provider-object evidence and deliberately does not perform wallet credits or payouts.
- Exact-head CI run `49650326903` passed all 53 Python security-control tests and module compilation.
- Assessed source revision: `d46891efd367eaa34f6320628d358271018729ae`.

## Remaining Tier 4 gates
1. Validate all payment and payout flows in provider sandbox environments, including duplicate delivery, out-of-order events, partial failure and ambiguous provider outcomes. Provider-backed financial operations remain disabled/gated.
2. Keep live money movement disabled unless one-time approvals, idempotency, durable reservations, reconciliation and operator monitoring are independently verified.
3. **Credential incident gate:** a historical `.secrets/secrets.enc` file was found to contain a Base64-encoded plaintext BNB private-key assignment. The file has been removed from the current branch, but history cleanup and wallet rotation remain outstanding. The associated key must never be reused. See [SECURITY.md](SECURITY.md).
4. Add formal ledger invariants, accounting reconciliation, dispute/refund/chargeback handling and disaster-recovery tests.
5. Add key rotation, dependency/SBOM controls, deployment hardening, audit retention and an incident-response runbook.

## Release boundary
Webhook acceptance means durable receipt, not settlement or fulfillment. A recorded provider event must not trigger a financial effect without authoritative provider reconciliation and an idempotent ledger transition. Local snapshot durability does not qualify payment or payout execution. Sylvan must not be declared production-ready while the credential incident remains open.
