# Security notes

## Current safe defaults

- Local secret persistence is disabled. The previous `.secrets/secrets.enc` implementation wrote plaintext `key=value` records; it was not encryption.
- Credentials are read from process environment variables or an external secret manager.
- Automatic crypto payouts are disabled by default. Every payout function requires the explicit feature flag and a per-transfer approval token.
- Stripe payouts have a configurable amount ceiling.
- API-key sales are disabled until a signed payment webhook can prove settlement. Creating a payment link is not revenue.
- Public API fetches do not create accounting income.
- Runtime state, logs, payout ledgers and API-key inventories are directed to `SOVEREIGNSWARM_DATA_DIR` or the user's data directory, outside the source checkout.

## Existing repository artifacts

The repository already contains tracked runtime-state and secret-related artifacts. Adding ignore rules does **not** untrack existing files or erase Git history. Do not assume those files are safe because they have an encrypted-looking filename. Review them locally, rotate any credentials they may contain, and remove them from the repository only after preserving any required business records. A history rewrite should be a separately reviewed operation.

## Required before production use

1. Move any credentials from old local files into a managed secret store and rotate them.
2. Apply a least-privilege runtime identity and restrict network egress.
3. Add a signed Stripe webhook with replay protection before recording revenue or issuing paid API keys.
4. Add explicit operator approval, idempotency, reconciliation and audit evidence for payouts.
5. Run the agent workload only against allowlisted targets and APIs with bounded budgets.
