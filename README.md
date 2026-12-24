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

## Security incident notice

A prior public revision contained a Base64-encoded value assigned to `BNB_PRIVATE_KEY`. Base64 is encoding, not encryption. The exposed wallet key must be treated as compromised and must never be reused. Removing the file from current branches does not invalidate historical Git objects, old clones, forks or cached copies. Create a fresh wallet, independently verify its address, move any remaining assets, and retire the exposed address. See [SECURITY.md](SECURITY.md).

## Engineering roadmap

See [UPGRADE_ROADMAP.md](UPGRADE_ROADMAP.md) for prioritized gaps, implementation order and release gates.
