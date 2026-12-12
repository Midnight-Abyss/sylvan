# SovereignSwarm — Agent Economy Prototype

## Current status

SovereignSwarm is an experimental orchestration and local wallet-accounting prototype. Agent roles, income streams and payout adapters are not evidence that the system generates real revenue or is production-ready.

The local wallet ledger starts at zero. No seed capital is fabricated. External financial operations are disabled by default and must never be triggered autonomously by an agent.

## Architecture

- `super_agent.py`: orchestration entrypoint.
- `economy.py`: local wallet accounting, amount validation, state persistence and payout reservations.
- `financial_guard.py`: one-time approval-token consumption, idempotency enforcement and financial-action outcomes.
- `bank_transfer.py`: Stripe collection and payout adapter.
- `crypto_payout.py`: BNB/USDT and PayPal payout adapter; TRON is disabled pending a verified signer.
- `binance_p2p_engine.py`: public market reads and separately approval-gated order/confirm/release operations.
- `income_accumulator.py`: local, masked withdrawal-draft tracker only.
- `storage_paths.py`: external runtime-data directory resolver.
- `secrets_manager.py`: environment-backed secret access; plaintext secret persistence is disabled.

## Financial-action invariants

1. No live payout, payment-link creation, P2P order, payment confirmation or crypto release unless its specific enable flag is set.
2. Each financial mutation requires an action-specific one-time approval token and a unique idempotency key.
3. Each operation must stay below its configured amount ceiling.
4. P2P payment confirmation and crypto release require explicit operator confirmation and a payment reference.
5. Provider timeouts or uncertain responses remain reserved for reconciliation. Never retry with a new token until the original provider outcome is checked.
6. CI uses mocks and local tests only. It must never submit payments or transfer assets.
7. Agent code must not receive raw provider credentials or payment identifiers in prompts, logs or client-visible responses.

## Configuration

Use environment variables from `.env.example` as a template. Keep real credentials in a secret manager or protected process environment. Do not add credentials, wallet signing keys, API-key inventories, bank details or UPI identifiers to Git.

The existing tracked `config.yaml` and API-key inventory contain non-placeholder credential material. Treat those credentials as compromised and rotate them. Their redaction and any Git-history rewrite require a separately reviewed operation; do not print their values.

## Runtime state

Set `SOVEREIGNSWARM_DATA_DIR` to a private, writable directory. Wallet state, payout reservations, P2P order records, audit logs and withdrawal drafts must remain outside the source checkout.

## Development workflow

- Add deterministic tests for all financial state transitions.
- Mock every provider call in CI.
- Test replay, concurrency, malformed amounts, missing approvals and uncertain provider outcomes.
- Preserve an auditable record for every reserved, succeeded, failed or unknown financial action.
- Never describe a local draft or simulated ledger entry as a completed payment or earned revenue.
