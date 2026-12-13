# Sylvan

Sylvan is an experimental agent-orchestration and wallet-accounting prototype. Its local economy ledger, payout adapters and P2P workflows are not evidence of real revenue or production-ready financial infrastructure.

## Current safety model

- Local wallet balances start at **zero**. No fabricated seed capital is created.
- Runtime state is stored outside the source checkout through `SOVEREIGNSWARM_DATA_DIR`.
- Live Stripe, crypto and Binance P2P actions are disabled by default.
- Every live financial mutation requires an explicit feature flag, a one-time approval token, a unique idempotency key and a configured amount ceiling.
- P2P order creation, payment confirmation and crypto release use separate approval settings.
- An uncertain provider response leaves funds reserved for reconciliation; it is not automatically retried.
- The income accumulator creates a local, masked withdrawal draft only. It does not submit a bank, UPI or Binance withdrawal.
- The CLI status commands do not initiate transfers.

## Setup

Use Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install requests PyYAML stripe web3
cp .env.example .env
```

Keep `.env` outside Git and do not put credentials in `config.yaml`. The checked-in `.env.example` contains empty credential fields and leaves all live actions disabled.

Run the local regression suite:

```bash
python -m unittest discover -s tests -v
```

## Stripe webhook reconciliation

The authenticated webhook inbox is not proof of settlement. A worker claims an event with `claim_pending_stripe_events()`, constructs the official Stripe SDK client with its secret from a secret manager, and calls `fetch_and_validate_stripe_event_object(event, stripe_client)`. The adapter retrieves the referenced provider object, checks its current paid/captured state, and returns a SHA-256 digest of the canonical provider object. The worker then calls `persist_stripe_reconciliation_and_complete(database_path, event_id, worker_id, evidence)`. That operation validates the evidence against the stored event and atomically inserts one reconciliation record and marks the inbox event processed, provided the worker still owns an unexpired lease. A crash before commit leaves neither change; a successful commit leaves both. This is reconciliation evidence only: it does not credit a wallet, recognize revenue, or initiate a payout. A separate, explicitly authorized transactional ledger integration remains required.

## Financial controls

For each live action, configure only the corresponding environment flag and approval token after reviewing the amount, destination and provider behavior. Approval tokens are single-use; rotate the token for every operation. Reuse of an idempotency key or approval token is rejected.

A payout with an uncertain provider outcome remains reserved and requires manual reconciliation. Do not issue a new approval or retry until the original provider transaction is reconciled.

No real payments or transfers are performed by CI.

## Main modules

- `super_agent.py` — orchestration entrypoint.
- `economy.py` — local wallet state, bounded spending and payout reservation.
- `financial_guard.py` — one-time approvals and replay-resistant financial-action ledger.
- `crypto_payout.py` — environment-only crypto/PayPal payout adapter.
- `bank_transfer.py` — Stripe collection and payout adapter.
- `binance_p2p_engine.py` — approval-gated P2P actions and read-only market queries.
- `income_accumulator.py` — local withdrawal-draft tracker.
- `storage_paths.py` — external runtime-data directory resolver.
- `secrets_manager.py` — environment-backed secret access; plaintext secret persistence is disabled.

## Important credential notice

This public repository contains tracked configuration and API-key inventory artifacts with non-placeholder credential material. Treat those credentials as potentially compromised and rotate them with their providers. Ignore rules do not remove already tracked files or erase Git history. See [SECURITY.md](SECURITY.md) before using any provider integration.

## Engineering roadmap

See [UPGRADE_ROADMAP.md](UPGRADE_ROADMAP.md) for prioritized gaps, implementation order and release gates.


## Reconciliation worker

`stripe_event_processor.process_claimed_stripe_event()` processes one claimed inbox event using an injected authenticated Stripe SDK client. It validates the provider object and atomically stores reconciliation evidence with inbox completion. Failures are retried or dead-lettered under the existing lease policy; error records contain bounded exception-class labels, not provider response details. This worker does not credit balances, recognize revenue or initiate payouts. Financial ledger integration remains disabled pending explicit account mapping and accounting policy.
