"""Tests for Stripe inbox worker leases and retry state transitions."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stripe_event_ingress import store_verified_stripe_event
from stripe_event_storage import connect_private_sqlite
from stripe_event_worker import (
    ClaimedStripeEvent,
    claim_pending_stripe_events,
    complete_stripe_event,
    fail_stripe_event,
    reconcile_claimed_stripe_event,
    process_pending_stripe_events,
)


class StripeEventWorkerTests(unittest.TestCase):
    def _insert(self, db: str, event_id: str = "evt_worker_1") -> None:
        timestamp = 1_700_000_000
        event = {"id": event_id, "type": "invoice.paid", "data": {"object": {"id": "in_1"}}}
        body = json.dumps(event, separators=(",", ":")).encode()
        signed = str(timestamp).encode() + b"." + body
        signature = hmac.new(b"whsec_test", signed, hashlib.sha256).hexdigest()
        store_verified_stripe_event(body, f"t={timestamp},v1={signature}", "whsec_test", db, now=timestamp)

    def test_claim_is_leased_and_only_lease_owner_can_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=30)
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0].attempt_count, 1)
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-a", attempt_count=claimed[0].attempt_count, now=1005))
            self._mark_reconciled(db, "evt_worker_1")
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-b", attempt_count=claimed[0].attempt_count, now=1006))
            self.assertTrue(complete_stripe_event(db, "evt_worker_1", "worker-a", attempt_count=claimed[0].attempt_count, now=1005))
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1001), [])

    def test_expired_lease_is_reclaimed_and_attempt_count_increments(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(first[0].lease_until, 1005)
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1009), [])
            second = claim_pending_stripe_events(db, "worker-b", now=1014, lease_seconds=10)
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(second[0].lease_owner, "worker-b")
            self._mark_reconciled(db, "evt_worker_1")
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-a", attempt_count=first[0].attempt_count, now=1001))
            self.assertTrue(complete_stripe_event(db, "evt_worker_1", "worker-b", attempt_count=second[0].attempt_count, now=1015))

    def test_expired_lease_backoff_starts_when_worker_reclaims_event(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(first[0].lease_until, 1005)

            # The worker does not reclaim the expired lease until much later.
            # Retry delay must start at reclaim time, not the old lease deadline.
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1200), [])
            connection = sqlite3.connect(db)
            try:
                next_attempt = connection.execute(
                    "SELECT next_attempt_at FROM stripe_event_inbox WHERE event_id = ?",
                    ("evt_worker_1",),
                ).fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(next_attempt, 1205)
            self.assertEqual(claim_pending_stripe_events(db, "worker-c", now=1204), [])
            reclaimed = claim_pending_stripe_events(db, "worker-c", now=1205)
            self.assertEqual(len(reclaimed), 1)
            self.assertEqual(reclaimed[0].attempt_count, 2)

    def test_failure_requeues_then_dead_letters_after_attempt_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000)
            self.assertEqual(fail_stripe_event(db, first[0].event_id, "worker-a", "temporary", attempt_count=first[0].attempt_count, max_attempts=2, now=1001), "pending")
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1005), [])
            second = claim_pending_stripe_events(db, "worker-b", now=1006)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(fail_stripe_event(db, second[0].event_id, "worker-b", "terminal", attempt_count=second[0].attempt_count, max_attempts=2, now=1007), "failed")
            self.assertEqual(claim_pending_stripe_events(db, "worker-c", now=2000), [])

    def _mark_reconciled(self, db: str, event_id: str) -> None:
        connection = sqlite3.connect(db)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS stripe_event_reconciliation (
                event_id TEXT PRIMARY KEY,
                object_type TEXT NOT NULL,
                object_id TEXT NOT NULL,
                provider_status TEXT NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL,
                livemode INTEGER NOT NULL,
                evidence_sha256 TEXT NOT NULL,
                reconciled_at INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO stripe_event_reconciliation
                (event_id, object_type, object_id, provider_status, amount,
                 currency, livemode, evidence_sha256, reconciled_at)
            VALUES (?, 'invoice', 'in_1', 'paid', 0, 'usd', 0, ?, 1000)
            """,
            (event_id, "a" * 64),
        )
        connection.commit()
        connection.close()

    def _insert_checkout_event(self, db: str, event_id: str = "evt_checkout_1") -> None:
        timestamp = 1_700_000_000
        event = {
            "id": event_id,
            "type": "checkout.session.completed",
            "livemode": False,
            "data": {"object": {
                "id": "cs_test_123",
                "object": "checkout.session",
                "status": "complete",
                "payment_status": "paid",
                "amount_total": 2500,
                "currency": "usd",
                "livemode": False,
            }},
        }
        body = json.dumps(event, separators=(",", ":")).encode()
        signed = str(timestamp).encode() + b"." + body
        signature = hmac.new(b"whsec_test", signed, hashlib.sha256).hexdigest()
        store_verified_stripe_event(body, f"t={timestamp},v1={signature}", "whsec_test", db, now=timestamp)

    def test_authoritative_checkout_reconciliation_records_evidence_without_financial_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
            provider = {
                "id": "cs_test_123",
                "object": "checkout.session",
                "status": "complete",
                "payment_status": "paid",
                "amount_total": 2500,
                "currency": "usd",
                "livemode": False,
            }
            calls = []
            def retrieve(object_type, object_id):
                calls.append((object_type, object_id))
                return provider

            evidence = reconcile_claimed_stripe_event(db, claimed, retrieve, now=1001)
            self.assertEqual(calls, [("checkout.session", "cs_test_123")])
            self.assertEqual(evidence.provider_status, "complete:paid")
            self.assertEqual(evidence.amount, 2500)
            self.assertEqual(evidence.currency, "usd")
            connection = sqlite3.connect(db)
            status = connection.execute(
                "SELECT status FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_checkout_1",),
            ).fetchone()[0]
            evidence_count = connection.execute(
                "SELECT COUNT(*) FROM stripe_event_reconciliation"
            ).fetchone()[0]
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            connection.close()
            self.assertEqual(status, "processed")
            self.assertEqual(evidence_count, 1)
            self.assertNotIn("wallets", tables)
            self.assertNotIn("payouts", tables)

    def test_reconciliation_rejects_non_ascii_or_non_alphabetic_currency_codes(self):
        invalid_codes = ["$$", "u$1", "éur", "", "US"]
        for source in ("event", "provider"):
            for invalid_code in invalid_codes:
                with self.subTest(source=source, currency=invalid_code), tempfile.TemporaryDirectory() as directory:
                    db = str(Path(directory) / "inbox.sqlite3")
                    self._insert_checkout_event(db)
                    if source == "event":
                        connection = sqlite3.connect(db)
                        row = connection.execute(
                            "SELECT payload_json FROM stripe_event_inbox WHERE event_id = ?",
                            ("evt_checkout_1",),
                        ).fetchone()
                        event = json.loads(row[0])
                        event["data"]["object"]["currency"] = invalid_code
                        connection.execute(
                            "UPDATE stripe_event_inbox SET payload_json = ? WHERE event_id = ?",
                            (json.dumps(event), "evt_checkout_1"),
                        )
                        connection.commit()
                        connection.close()
                    claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
                    provider = {
                        "id": "cs_test_123",
                        "object": "checkout.session",
                        "status": "complete",
                        "payment_status": "paid",
                        "amount_total": 2500,
                        "currency": invalid_code if source == "provider" else "usd",
                        "livemode": False,
                    }
                    with self.assertRaisesRegex(ValueError, "currency"):
                        reconcile_claimed_stripe_event(db, claimed, lambda _type, _id: provider, now=1001)
                    connection = sqlite3.connect(db)
                    status = connection.execute(
                        "SELECT status FROM stripe_event_inbox WHERE event_id = ?",
                        ("evt_checkout_1",),
                    ).fetchone()[0]
                    evidence_table = connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stripe_event_reconciliation'"
                    ).fetchone()
                    connection.close()
                    self.assertEqual(status, "processing")
                    self.assertIsNone(evidence_table)

    def test_batch_worker_reconciles_and_completes_only_verified_events(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            provider = {
                "id": "cs_test_123", "object": "checkout.session",
                "status": "complete", "payment_status": "paid",
                "amount_total": 2500, "currency": "usd", "livemode": False,
            }
            result = process_pending_stripe_events(
                db, "batch-worker", lambda _type, _id: provider, now=1000
            )
            self.assertEqual(
                result,
                {"claimed": 1, "processed": 1, "retry": 0, "failed": 0, "lease_lost": 0},
            )
            connection = sqlite3.connect(db)
            status = connection.execute(
                "SELECT status FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_checkout_1",),
            ).fetchone()[0]
            connection.close()
            self.assertEqual(status, "processed")

    def test_batch_worker_retries_provider_mismatch_without_leaking_error_details(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            provider = {
                "id": "cs_test_123", "object": "checkout.session",
                "status": "complete", "payment_status": "paid",
                "amount_total": 2501, "currency": "usd", "livemode": False,
            }
            result = process_pending_stripe_events(
                db, "batch-worker", lambda _type, _id: provider,
                now=1000, retry_base_seconds=5,
            )
            self.assertEqual(result["retry"], 1)
            connection = sqlite3.connect(db)
            row = connection.execute(
                "SELECT status, last_error, next_attempt_at FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_checkout_1",),
            ).fetchone()
            connection.close()
            self.assertEqual(row, ("pending", "reconciliation_error:ValueError", 1005))
            self.assertNotIn("2501", row[1])

    def test_reconciliation_rejects_provider_amount_mismatch_without_completing_event(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
            provider = {
                "id": "cs_test_123", "object": "checkout.session",
                "status": "complete", "payment_status": "paid",
                "amount_total": 2501, "currency": "usd", "livemode": False,
            }
            with self.assertRaises(ValueError):
                reconcile_claimed_stripe_event(db, claimed, lambda _type, _id: provider, now=1001)
            connection = sqlite3.connect(db)
            status = connection.execute(
                "SELECT status FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_checkout_1",),
            ).fetchone()[0]
            table_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stripe_event_reconciliation'"
            ).fetchone()
            count = (
                connection.execute("SELECT COUNT(*) FROM stripe_event_reconciliation").fetchone()[0]
                if table_exists else 0
            )
            connection.close()
            self.assertEqual(status, "processing")
            self.assertEqual(count, 0)

    def test_reconciliation_rejects_expired_lease_and_unsupported_event(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)[0]
            provider = {
                "id": "cs_test_123", "object": "checkout.session",
                "status": "complete", "payment_status": "paid",
                "amount_total": 2500, "currency": "usd", "livemode": False,
            }
            self.assertIsNone(
                reconcile_claimed_stripe_event(db, claimed, lambda _type, _id: provider, now=1005)
            )
            unsupported_payload = json.dumps({
                "id": "evt_unsupported",
                "type": "invoice.paid",
                "livemode": False,
                "data": {"object": {"id": "in_unsupported", "object": "invoice"}},
            })
            unsupported = ClaimedStripeEvent(
                "evt_unsupported", "invoice.paid", unsupported_payload, 1, "worker-b", 3000
            )
            with self.assertRaises(ValueError):
                reconcile_claimed_stripe_event(db, unsupported, lambda _type, _id: provider, now=2001)

    def test_worker_input_bounds_are_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            with self.assertRaises(ValueError):
                claim_pending_stripe_events(db, "../bad", now=1000)
            with self.assertRaises(ValueError):
                claim_pending_stripe_events(db, "worker", limit=101, now=1000)


    def test_expired_lease_cannot_complete_or_fail_before_reclaim(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(len(claimed), 1)
            self._mark_reconciled(db, claimed[0].event_id)
            self.assertFalse(complete_stripe_event(db, claimed[0].event_id, "worker-a", attempt_count=claimed[0].attempt_count, now=1005))
            self.assertIsNone(fail_stripe_event(
                db, claimed[0].event_id, "worker-a", "late failure", attempt_count=claimed[0].attempt_count, now=1005
            ))
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1009), [])
            reclaimed = claim_pending_stripe_events(db, "worker-b", now=1014)
            self.assertEqual(len(reclaimed), 1)
            self.assertTrue(complete_stripe_event(db, reclaimed[0].event_id, "worker-b", attempt_count=reclaimed[0].attempt_count, now=1015))


    def test_failure_transition_rejects_expired_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(len(claimed), 1)
            # Simulate a worker whose lease has expired before it reports failure.
            connection = sqlite3.connect(db)
            connection.execute(
                "UPDATE stripe_event_inbox SET lease_until = 1004 WHERE event_id = ?",
                (claimed[0].event_id,),
            )
            connection.commit()
            connection.close()
            self.assertIsNone(fail_stripe_event(
                db, claimed[0].event_id, "worker-a", "late failure", attempt_count=claimed[0].attempt_count, now=1004
            ))


    def test_processing_event_with_missing_lease_metadata_is_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=30)
            self.assertEqual(len(claimed), 1)

            connection = sqlite3.connect(db)
            connection.execute(
                "UPDATE stripe_event_inbox SET lease_owner = NULL, lease_until = NULL WHERE event_id = ?",
                (claimed[0].event_id,),
            )
            connection.commit()
            connection.close()

            # Missing lease metadata cannot represent a live claim. Reclaim it
            # using the same bounded retry policy instead of leaving it stuck.
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1010), [])
            connection = sqlite3.connect(db)
            status, owner, lease, retry_at, error = connection.execute(
                "SELECT status, lease_owner, lease_until, next_attempt_at, last_error "
                "FROM stripe_event_inbox WHERE event_id = ?",
                (claimed[0].event_id,),
            ).fetchone()
            connection.close()
            self.assertEqual(status, "pending")
            self.assertIsNone(owner)
            self.assertIsNone(lease)
            self.assertEqual(retry_at, 1015)
            self.assertEqual(error, "worker lease expired")

            reclaimed = claim_pending_stripe_events(db, "worker-c", now=1015)
            self.assertEqual(len(reclaimed), 1)
            self.assertEqual(reclaimed[0].attempt_count, 2)



def test_retry_backoff_is_exponential_and_capped():
    with tempfile.TemporaryDirectory() as directory:
        db = str(Path(directory) / "inbox.sqlite3")
        _ = None
        StripeEventWorkerTests()._insert(db)
        first = claim_pending_stripe_events(db, "worker-a", now=2000)
        assert fail_stripe_event(db, first[0].event_id, "worker-a", "temporary", attempt_count=first[0].attempt_count, now=2001) == "pending"
        assert claim_pending_stripe_events(db, "worker-b", now=2005) == []
        second = claim_pending_stripe_events(db, "worker-b", now=2006)
        assert len(second) == 1
        assert fail_stripe_event(db, second[0].event_id, "worker-b", "temporary", attempt_count=second[0].attempt_count, now=2007) == "pending"
        assert claim_pending_stripe_events(db, "worker-c", now=2016) == []
        third = claim_pending_stripe_events(db, "worker-c", now=2027)
        assert len(third) == 1
        assert fail_stripe_event(
            db, third[0].event_id, "worker-c", "temporary",
            attempt_count=third[0].attempt_count, retry_base_seconds=10, retry_max_seconds=20, now=2028
        ) == "pending"
        assert claim_pending_stripe_events(db, "worker-d", now=2047) == []
        assert len(claim_pending_stripe_events(db, "worker-d", now=2048)) == 1


    def test_repeated_worker_crashes_dead_letter_at_attempt_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)

            first = claim_pending_stripe_events(
                db, "worker-a", now=1000, lease_seconds=5, max_attempts=2
            )
            self.assertEqual(first[0].attempt_count, 1)
            self.assertEqual(claim_pending_stripe_events(
                db, "worker-b", now=1005, max_attempts=2
            ), [])
            second = claim_pending_stripe_events(
                db, "worker-b", now=1010, max_attempts=2
            )
            self.assertEqual(second[0].attempt_count, 2)

            # A second crash exhausts the configured attempt budget. The
            # abandoned event must not cycle back into the pending queue.
            self.assertEqual(
                claim_pending_stripe_events(
                    db, "worker-c", now=1070, max_attempts=2
                ),
                [],
            )
            connection = sqlite3.connect(db)
            status, owner, lease, error = connection.execute(
                "SELECT status, lease_owner, lease_until, last_error "
                "FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_worker_1",),
            ).fetchone()
            connection.close()
            self.assertEqual(status, "failed")
            self.assertIsNone(owner)
            self.assertIsNone(lease)
            self.assertEqual(error, "worker lease expired; retry limit exhausted")

    def test_claim_retry_policy_bounds_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            with self.assertRaises(ValueError):
                claim_pending_stripe_events(db, "worker-a", max_attempts=0, now=1000)
            with self.assertRaises(ValueError):
                claim_pending_stripe_events(db, "worker-a", retry_base_seconds=0, now=1000)
            with self.assertRaises(ValueError):
                claim_pending_stripe_events(
                    db, "worker-a", retry_base_seconds=20, retry_max_seconds=10, now=1000
                )




    @unittest.skipIf(os.name == "nt", "POSIX directory ownership and mode semantics")
    def test_database_storage_rejects_symlinked_parent_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside"
            outside.mkdir()
            linked_parent = root / "linked"
            linked_parent.symlink_to(outside, target_is_directory=True)
            database = linked_parent / "inbox.sqlite3"
            with self.assertRaisesRegex(ValueError, "real directory"):
                connect_private_sqlite(str(database))
            self.assertEqual(list(outside.iterdir()), [])


    @unittest.skipIf(os.name == "nt", "POSIX directory permission semantics")
    def test_database_storage_does_not_change_permissive_parent_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "shared"
            parent.mkdir(mode=0o755)
            parent.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "already have private 0700"):
                connect_private_sqlite(str(parent / "inbox.sqlite3"))
            self.assertEqual(parent.stat().st_mode & 0o777, 0o755)


    def test_reclaimed_lease_fences_stale_worker_even_when_worker_id_is_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert_checkout_event(db)
            stale = claim_pending_stripe_events(
                db, "worker-a", now=1000, lease_seconds=5
            )[0]
            reclaimed = claim_pending_stripe_events(
                db, "worker-a", now=1005, lease_seconds=30
            )
            self.assertEqual(len(reclaimed), 1)
            self.assertEqual(stale.attempt_count, 1)
            self.assertEqual(reclaimed[0].attempt_count, 2)

            provider = {
                "id": "cs_test_123", "object": "checkout.session",
                "status": "complete", "payment_status": "paid",
                "amount_total": 2500, "currency": "usd", "livemode": False,
            }
            self.assertIsNone(reconcile_claimed_stripe_event(
                db, stale, lambda _type, _id: provider, now=1006
            ))
            self.assertIsNone(fail_stripe_event(
                db, stale.event_id, "worker-a", "stale failure",
                attempt_count=stale.attempt_count, now=1006
            ))
            connection = sqlite3.connect(db)
            status, attempts = connection.execute(
                "SELECT status, attempt_count FROM stripe_event_inbox WHERE event_id = ?",
                ("evt_checkout_1",),
            ).fetchone()
            count = connection.execute(
                "SELECT COUNT(*) FROM stripe_event_reconciliation"
            ).fetchone()[0] if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stripe_event_reconciliation'"
            ).fetchone() else 0
            connection.close()
            self.assertEqual((status, attempts, count), ("processing", 2, 0))



    def test_stale_completion_cannot_complete_reclaimed_lease_with_reused_worker_id(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            stale = claim_pending_stripe_events(
                db, "worker-same", now=1000, lease_seconds=5
            )[0]
            self._mark_reconciled(db, stale.event_id)
            current = claim_pending_stripe_events(
                db, "worker-same", now=1005, lease_seconds=30
            )[0]
            self.assertEqual((stale.attempt_count, current.attempt_count), (1, 2))

            self.assertFalse(complete_stripe_event(
                db, stale.event_id, "worker-same",
                attempt_count=stale.attempt_count, now=1006
            ))
            self.assertTrue(complete_stripe_event(
                db, current.event_id, "worker-same",
                attempt_count=current.attempt_count, now=1006
            ))


    def test_completion_requires_valid_lease_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
            with self.assertRaises(ValueError):
                complete_stripe_event(
                    db, claimed.event_id, "worker-a", attempt_count=0, now=1001
                )




    def test_stale_failure_cannot_mutate_reclaimed_lease_with_reused_worker_id(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            stale = claim_pending_stripe_events(
                db, "worker-same", now=1000, lease_seconds=5
            )[0]
            current = claim_pending_stripe_events(
                db, "worker-same", now=1005, lease_seconds=30
            )[0]
            self.assertIsNone(fail_stripe_event(
                db, stale.event_id, "worker-same", "stale failure",
                attempt_count=stale.attempt_count, now=1006
            ))
            self.assertEqual(fail_stripe_event(
                db, current.event_id, "worker-same", "current failure",
                attempt_count=current.attempt_count, now=1006
            ), "pending")


    def test_failure_requires_valid_lease_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
            with self.assertRaises(ValueError):
                fail_stripe_event(
                    db, claimed.event_id, "worker-a", "invalid generation",
                    attempt_count=0, now=1001
                )


if __name__ == "__main__":
    unittest.main()
