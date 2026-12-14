"""Configuration and safety tests for the one-shot Stripe worker entrypoint."""
from __future__ import annotations

import os
from unittest.mock import patch

import stripe_worker_service


def _environment(**overrides: str) -> dict[str, str]:
    values = {
        "STRIPE_WEBHOOK_DATABASE": "/var/lib/sylvan/stripe/inbox.sqlite3",
        "STRIPE_SECRET_KEY": "sk_test_example",
        "STRIPE_WORKER_ID": "worker-test-01",
    }
    values.update(overrides)
    return values


def test_configuration_requires_absolute_database_path():
    with patch.dict(os.environ, _environment(STRIPE_WEBHOOK_DATABASE="relative.sqlite3"), clear=True):
        try:
            stripe_worker_service._configuration()
        except ValueError as exc:
            assert "absolute path" in str(exc)
        else:
            raise AssertionError("relative database path was accepted")


def test_configuration_rejects_invalid_worker_identity_and_limits():
    for key, value in (
        ("STRIPE_WORKER_ID", "bad worker"),
        ("STRIPE_WORKER_BATCH_LIMIT", "0"),
        ("STRIPE_WORKER_LEASE_SECONDS", "4"),
        ("STRIPE_WORKER_MAX_ATTEMPTS", "101"),
    ):
        with patch.dict(os.environ, _environment(**{key: value}), clear=True):
            try:
                stripe_worker_service._configuration()
            except ValueError:
                pass
            else:
                raise AssertionError(f"invalid {key} was accepted")


def test_main_uses_read_only_client_and_emits_aggregate_counts():
    expected = {"claimed": 2, "processed": 1, "retry": 1, "failed": 0, "lease_lost": 0}
    with (
        patch.dict(os.environ, _environment(), clear=True),
        patch.object(stripe_worker_service, "StripeAPIClient") as client,
        patch.object(stripe_worker_service, "process_pending_stripe_events", return_value=expected) as process,
        patch("builtins.print") as output,
    ):
        assert stripe_worker_service.main() == 0
    client.assert_called_once_with("sk_test_example")
    process.assert_called_once()
    assert output.call_count == 1
    assert '"processed": 1' in output.call_args.args[0]


def test_main_redacts_exception_messages():
    with (
        patch.dict(os.environ, _environment(), clear=True),
        patch.object(stripe_worker_service, "StripeAPIClient", side_effect=RuntimeError("secret-value-must-not-leak")),
        patch("builtins.print") as output,
    ):
        assert stripe_worker_service.main() == 1
    assert "secret-value-must-not-leak" not in output.call_args.args[0]
