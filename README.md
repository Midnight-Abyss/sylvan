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

Keep real credentials out of Git. The checked-in `.env.example` contains empty credential fields and leaves all live actions disabled. Inject secrets through a protected process environment or an external secret manager; do not create a tracked `config.yaml` or local secret file.

Run the local regression suite:

```bash
python -m unittest discover -s tests -v
```

## Financial controls

For each live action, configure only the corresponding environment flag and approval token after reviewing the amount, destination and provider behavior. Approval tokens are single-use; rotate the token for every operation. Reuse of an idempotency key or approval token is rejected.

A payout with an uncertain provider outcome remains reserved and requires manual reconciliation. Do not issue a new approval or retry until the original provider transaction is reconciled.

No real payments or transfers are performed by CI.

## Security incident status

A historical public revision exposed a BNB wallet private key as Base64-encoded plaintext. On 2026-12-24, the `main` and `master` branch histories and available tags were rewritten, 38 unique historical secret values were redacted, and full-history Gitleaks verification passed. The exposed wallet key remains compromised and must be rotated. GitHub still serves a cached view addressed by the former commit SHA; a GitHub Support purge and wallet rotation remain operator actions. See [SECURITY.md](SECURITY.md).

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

## Engineering roadmap

See [UPGRADE_ROADMAP.md](UPGRADE_ROADMAP.md) for prioritized gaps, implementation order and release gates.
