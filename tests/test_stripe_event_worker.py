"""Tests for Stripe inbox worker leases and retry state transitions."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stripe_event_ingress import store_verified_stripe_event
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
            second = claim_pending_stripe_events(db, "worker-b", now=1005, lease_seconds=10)
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(second[0].lease_owner, "worker-b")
            self.assertFalse(complete_stripe_event(db, "evt_worker_1", "worker-a", now=1001))
            self.assertTrue(complete_stripe_event(db, "evt_worker_1", "worker-b", now=1001))

    def test_failure_requeues_then_dead_letters_after_attempt_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            first = claim_pending_stripe_events(db, "worker-a", now=1000)
            self.assertEqual(fail_stripe_event(db, first[0].event_id, "worker-a", "temporary", max_attempts=2, now=1001), "pending")
            second = claim_pending_stripe_events(db, "worker-b", now=1001)
            self.assertEqual(second[0].attempt_count, 2)
            self.assertEqual(fail_stripe_event(db, second[0].event_id, "worker-b", "terminal", max_attempts=2, now=1002), "failed")
            self.assertEqual(claim_pending_stripe_events(db, "worker-c", now=1002), [])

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
            reclaimed = claim_pending_stripe_events(db, "worker-b", now=1005)
            self.assertEqual(len(reclaimed), 1)
            self.assertTrue(complete_stripe_event(db, reclaimed[0].event_id, "worker-b", now=1006))


    def test_failure_transition_rechecks_lease_at_update(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            self._insert(db)
            claimed = claim_pending_stripe_events(db, "worker-a", now=1000, lease_seconds=5)
            self.assertEqual(len(claimed), 1)
            # The lease is still valid at selection time but expires before the update.
            # The SQL update must independently enforce the deadline.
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

if __name__ == "__main__":
    unittest.main()
