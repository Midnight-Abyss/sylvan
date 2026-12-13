"""Tests for Stripe inbox worker leases and retry state transitions."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from stripe_event_ingress import store_verified_stripe_event
from stripe_event_processor import process_claimed_stripe_event
from stripe_event_worker import (
    claim_pending_stripe_events,
    complete_stripe_event,
    fail_stripe_event,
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
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-b", now=1006))
            self.assertTrue(complete_stripe_event(db, "evt_worker_1", "worker-a", now=1005))
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1001), [])

    def test_expired_lease_is_reclaimed_and_attempt_count_increments(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(first[0].lease_until, 1005)
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1009), [])
            second = claim_pending_stripe_events(db, "worker-b", now=1010, lease_seconds=10)
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(second[0].lease_owner, "worker-b")
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-a", now=1001))
            self.assertTrue(complete_stripe_event(db, "evt_worker_1", "worker-b", now=1011))

    def test_failure_requeues_then_dead_letters_after_attempt_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000)
            self.assertEqual(fail_stripe_event(db, first[0].event_id, "worker-a", "temporary", max_attempts=2, now=1001), "pending")
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1005), [])
            second = claim_pending_stripe_events(db, "worker-b", now=1006)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(fail_stripe_event(db, second[0].event_id, "worker-b", "terminal", max_attempts=2, now=1007), "failed")
            self.assertEqual(claim_pending_stripe_events(db, "worker-c", now=2000), [])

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
            self.assertFalse(complete_stripe_event(db, claimed[0].event_id, "worker-a", now=1005))
            self.assertIsNone(fail_stripe_event(
                db, claimed[0].event_id, "worker-a", "late failure", now=1005
            ))
            self.assertEqual(claim_pending_stripe_events(db, "worker-b", now=1009), [])
            reclaimed = claim_pending_stripe_events(db, "worker-b", now=1010)
            self.assertEqual(len(reclaimed), 1)
            self.assertTrue(complete_stripe_event(db, reclaimed[0].event_id, "worker-b", now=1011))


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
                db, claimed[0].event_id, "worker-a", "late failure", now=1004
            ))


def test_retry_backoff_is_exponential_and_capped():
    with tempfile.TemporaryDirectory() as directory:
        db = str(Path(directory) / "inbox.sqlite3")
        _ = None
        StripeEventWorkerTests()._insert(db)
        first = claim_pending_stripe_events(db, "worker-a", now=2000)
        assert fail_stripe_event(db, first[0].event_id, "worker-a", "temporary", now=2001) == "pending"
        assert claim_pending_stripe_events(db, "worker-b", now=2005) == []
        second = claim_pending_stripe_events(db, "worker-b", now=2006)
        assert len(second) == 1
        assert fail_stripe_event(db, second[0].event_id, "worker-b", "temporary", now=2007) == "pending"
        assert claim_pending_stripe_events(db, "worker-c", now=2016) == []
        third = claim_pending_stripe_events(db, "worker-c", now=2027)
        assert len(third) == 1
        assert fail_stripe_event(
            db, third[0].event_id, "worker-c", "temporary",
            retry_base_seconds=10, retry_max_seconds=20, now=2028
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


if __name__ == "__main__":
    unittest.main()


class StripeProviderObjectReconciliationTests(unittest.TestCase):
    def _insert(self, db: str, event_id: str = "evt_worker_1") -> None:
        timestamp = 1_700_000_000
        event = {"id": event_id, "type": "invoice.paid", "data": {"object": {"id": "in_1"}}}
        body = json.dumps(event, separators=(",", ":")).encode()
        signed = str(timestamp).encode() + b"." + body
        signature = hmac.new(b"whsec_test", signed, hashlib.sha256).hexdigest()
        store_verified_stripe_event(body, f"t={timestamp},v1={signature}", "whsec_test", db, now=timestamp)

    def _event(self, event_type, object_id):
        return {
            "id": "evt_test_123",
            "type": event_type,
            "data": {"object": {"id": object_id}},
        }

    def test_payment_intent_requires_matching_succeeded_object(self):
        from stripe_reconciliation import validate_stripe_event_object

        evidence = validate_stripe_event_object(
            self._event("payment_intent.succeeded", "pi_123"),
            {"id": "pi_123", "object": "payment_intent", "status": "succeeded"},
        )
        self.assertEqual(evidence["provider_object_id"], "pi_123")

    def test_invoice_requires_paid_flag_and_paid_status(self):
        from stripe_reconciliation import StripeReconciliationError, validate_stripe_event_object

        event = self._event("invoice.paid", "in_123")
        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                event, {"id": "in_123", "object": "invoice", "status": "open", "paid": False}
            )
        evidence = validate_stripe_event_object(
            event, {"id": "in_123", "object": "invoice", "status": "paid", "paid": True}
        )
        self.assertEqual(evidence["verified_state"], "paid")

    def test_checkout_requires_completed_and_paid_session(self):
        from stripe_reconciliation import StripeReconciliationError, validate_stripe_event_object

        event = self._event("checkout.session.completed", "cs_123")
        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                event, {"id": "cs_123", "object": "checkout.session", "status": "complete", "payment_status": "unpaid"}
            )
        validate_stripe_event_object(
            event, {"id": "cs_123", "object": "checkout.session", "status": "complete", "payment_status": "paid"}
        )

    def test_charge_requires_paid_captured_and_succeeded(self):
        from stripe_reconciliation import StripeReconciliationError, validate_stripe_event_object

        event = self._event("charge.succeeded", "ch_123")
        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                event, {"id": "ch_123", "object": "charge", "paid": True, "captured": False}
            )
        validate_stripe_event_object(
            event, {"id": "ch_123", "object": "charge", "paid": True, "captured": True}
        )

    def test_rejects_object_identity_type_and_event_mismatch(self):
        from stripe_reconciliation import StripeReconciliationError, validate_stripe_event_object

        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                self._event("payment_intent.succeeded", "pi_expected"),
                {"id": "pi_other", "object": "payment_intent", "status": "succeeded"},
            )
        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                self._event("payment_intent.succeeded", "pi_123"),
                {"id": "pi_123", "object": "invoice", "status": "succeeded"},
            )
        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                self._event("customer.created", "cus_1"), {"id": "cus_1"}
            )

    def test_event_envelope_alone_is_not_provider_evidence(self):
        from stripe_reconciliation import StripeReconciliationError, validate_stripe_event_object

        with self.assertRaises(StripeReconciliationError):
            validate_stripe_event_object(
                self._event("invoice.paid", "in_123"),
                {"id": "in_123", "object": "invoice", "status": "paid"},
            )


    def test_processor_fetches_provider_state_and_completes_with_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]
            resource = SimpleNamespace(
                retrieve=lambda object_id: {
                    "id": object_id, "object": "invoice",
                    "status": "paid", "paid": True,
                }
            )
            client = SimpleNamespace(v1=SimpleNamespace(invoices=resource))
            self.assertEqual(
                process_claimed_stripe_event(db, claimed, client, now=1001),
                "processed",
            )
            connection = sqlite3.connect(db)
            try:
                row = connection.execute(
                    "SELECT status FROM stripe_event_inbox WHERE event_id = ?",
                    (claimed.event_id,),
                ).fetchone()
                evidence = connection.execute(
                    "SELECT provider_object_sha256 FROM stripe_reconciliation_evidence WHERE event_id = ?",
                    (claimed.event_id,),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row[0], "processed")
            self.assertEqual(len(evidence[0]), 64)

    def test_processor_requeues_failed_provider_reconciliation_without_secret_details(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000)[0]

            class BrokenInvoices:
                def retrieve(self, object_id):
                    raise RuntimeError("private provider response detail")

            client = SimpleNamespace(v1=SimpleNamespace(invoices=BrokenInvoices()))
            self.assertEqual(
                process_claimed_stripe_event(db, claimed, client, now=1001),
                "pending",
            )
            connection = sqlite3.connect(db)
            try:
                row = connection.execute(
                    "SELECT status, last_error FROM stripe_event_inbox WHERE event_id = ?",
                    (claimed.event_id,),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row[0], "pending")
            self.assertEqual(row[1], "reconciliation_failed:StripeProviderRetrievalError")
            self.assertNotIn("private provider response detail", row[1])
