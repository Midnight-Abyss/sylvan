"""One-shot, read-only Stripe reconciliation worker entrypoint.

This process records provider evidence and advances the webhook inbox only.
It never credits balances, recognizes revenue, or initiates payouts.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from stripe_api_client import StripeAPIClient
from stripe_event_worker import process_pending_stripe_events


def _positive_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default))
    if not re.fullmatch(r"[0-9]{1,6}", raw):
        raise ValueError(f"{name} must be an integer")
    value = int(raw)
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _configuration() -> tuple[str, str, int, int, int]:
    database = os.environ.get("STRIPE_WEBHOOK_DATABASE", "").strip()
    if not database or not Path(database).is_absolute():
        raise ValueError("STRIPE_WEBHOOK_DATABASE must be an absolute path")
    if Path(database).is_symlink():
        raise ValueError("STRIPE_WEBHOOK_DATABASE must not be a symlink")
    secret = os.environ.get("STRIPE_SECRET_KEY", "")
    if not (secret.startswith("sk_test_") or secret.startswith("sk_live_")):
        raise ValueError("STRIPE_SECRET_KEY must contain a server-side Stripe API key")
    worker_id = os.environ.get("STRIPE_WORKER_ID", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", worker_id):
        raise ValueError("STRIPE_WORKER_ID must be a stable, valid worker identifier")
    return (
        database,
        secret,
        _positive_int("STRIPE_WORKER_BATCH_LIMIT", 10, 1, 100),
        _positive_int("STRIPE_WORKER_LEASE_SECONDS", 60, 5, 3600),
        _positive_int("STRIPE_WORKER_MAX_ATTEMPTS", 5, 1, 100),
    )


def main() -> int:
    try:
        database, secret, limit, lease_seconds, max_attempts = _configuration()
        client = StripeAPIClient(secret)
        result = process_pending_stripe_events(
            database,
            os.environ["STRIPE_WORKER_ID"].strip(),
            client.retrieve_object,
            limit=limit,
            lease_seconds=lease_seconds,
            max_attempts=max_attempts,
        )
    except Exception as exc:
        # Do not print exception text: configuration and provider errors may
        # contain sensitive material. The class name is sufficient for logs.
        print(json.dumps({"status": "error", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1
    print(json.dumps({"status": "ok", **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
