# Security notes

## Current safe defaults

- Local secret persistence is disabled. The previous `.secrets/secrets.enc` implementation wrote plaintext `key=value` records; it was not encryption.
- Credentials are read from process environment variables or an external secret manager.
- Live Stripe, crypto and Binance P2P actions are disabled by default. Financial mutations require an action-specific feature flag, a one-time approval token, a unique idempotency key and a configured amount ceiling.
- Payout reservations are persisted before external calls. Uncertain provider outcomes keep wallet funds reserved until manual reconciliation.
- API-key sales are disabled until a signed payment webhook can prove settlement. Creating a payment link is not revenue.
- Public API fetches do not create accounting income.
- Runtime state, logs, payout ledgers and API-key inventories are directed to `SOVEREIGNSWARM_DATA_DIR` or the user's data directory, outside the source checkout.

## Existing repository artifacts

The public repository contains tracked configuration and API-key inventory artifacts with non-placeholder credential material. Treat all credentials in those artifacts as potentially compromised and rotate them with their providers. Their values were not copied into this report. Adding ignore rules does **not** untrack existing files or erase Git history. Redaction/removal from the current branch and any history rewrite require a separately reviewed operation after preserving required business records.

## Required before production use

1. Move any credentials from old local files into a managed secret store and rotate them.
2. Apply a least-privilege runtime identity and restrict network egress.
3. Add a signed Stripe webhook with replay protection before recording revenue or issuing paid API keys.
4. Add explicit operator approval, idempotency, reconciliation and audit evidence for payouts.
5. Run the agent workload only against allowlisted targets and APIs with bounded budgets.


## Implemented financial-action controls

- `financial_guard.py` stores only a hash of each approval token, plus action metadata and provider reference. The token hash and idempotency key are unique and single-use.
- Stripe transfers and payment-link creation use separate enable flags, approval tokens and ceilings.
- Crypto BNB/USDT and PayPal transfers require a one-time approval and idempotency key at the final transfer boundary. TRON payout is disabled until a verified signer exists.
- Binance P2P order creation, payment confirmation and USDT release each require separate approval settings. Payment confirmation/release also require an explicit operator assertion and reference.
- Binance API credentials are read from environment variables only.
- Economy state begins at zero; negative/non-finite income and spend values are rejected. Payout funds are reserved before the provider call, and uncertain outcomes remain reserved.
- The UPI accumulator stores a masked identifier and fingerprint in an external runtime file; it creates drafts only and sends no payout.
- The old `config.yaml` and API-key inventory artifacts remain tracked pending explicit approval to redact them. Current code paths for economy and crypto payout no longer load secret values from `config.yaml`.
