"""Isolated tests for private, crash-conscious local wallet snapshots."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import economy
from economy import Wallet


class EconomyPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.state_file = self.root / "state.json"
        self.lock_file = self.root / ".lock"
        self.payout_lock_file = self.root / "payout.lock"
        self.legacy_file = self.root / "state.duckdb"
        self.patches = (
            patch.object(economy, "STATE_FILE", str(self.state_file)),
            patch.object(economy, "LOCK_FILE", str(self.lock_file)),
            patch.object(economy, "PAYOUT_LOCK_FILE", str(self.payout_lock_file)),
            patch.object(economy, "LEGACY_STATE_FILE", str(self.legacy_file)),
        )
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def state(balance: float) -> dict:
        return {
            "master_wallet": Wallet(balance_usd=balance, total_earned=balance),
            "agents": {},
            "transactions": [],
            "pending_payouts": [],
        }

    def test_snapshot_round_trip_starts_without_fabricated_funds_and_is_private(self):
        state = self.state(0.0)
        self.assertTrue(economy.save_state(state))

        loaded = economy.load_state()
        self.assertEqual(loaded["master_wallet"].balance_usd, 0.0)
        self.assertEqual(loaded["master_wallet"].total_earned, 0.0)
        self.assertEqual(loaded["agents"], {})
        self.assertEqual(stat.S_IMODE(self.state_file.stat().st_mode), 0o600)

    def test_failed_atomic_replace_preserves_old_snapshot_and_removes_temp_file(self):
        self.state_file.write_text("previous-snapshot", encoding="utf-8")
        with patch.object(economy.os, "replace", side_effect=OSError("simulated rename failure")):
            with self.assertRaisesRegex(OSError, "rename failure"):
                economy.save_state(self.state(50.0))

        self.assertEqual(self.state_file.read_text(encoding="utf-8"), "previous-snapshot")
        self.assertEqual(list(self.root.glob(".state-*.tmp")), [])
        if os.name != "nt":
            self.assertTrue(self.lock_file.is_file())
            self.assertEqual(stat.S_IMODE(self.lock_file.stat().st_mode), 0o600)
        else:
            self.assertFalse(self.lock_file.exists())

    def test_concurrent_snapshot_writers_leave_one_complete_json_document(self):
        balances = list(range(1, 13))
        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(lambda value: economy.save_state(self.state(float(value))), balances))

        self.assertTrue(all(results))
        persisted = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertIn(persisted["master_wallet"]["balance_usd"], [float(value) for value in balances])
        if os.name != "nt":
            self.assertTrue(self.lock_file.is_file())
            self.assertEqual(stat.S_IMODE(self.lock_file.stat().st_mode), 0o600)
        else:
            self.assertFalse(self.lock_file.exists())


    @unittest.skipIf(os.name == "nt", "POSIX advisory lock behavior")
    def test_state_lock_inode_is_persistent_and_reusable_after_release(self):
        self.assertTrue(economy.save_state(self.state(1.0)))
        first_inode = self.lock_file.stat().st_ino
        self.assertTrue(economy.save_state(self.state(2.0)))
        self.assertEqual(self.lock_file.stat().st_ino, first_inode)
        self.assertEqual(economy.load_state()["master_wallet"].balance_usd, 2.0)

    @unittest.skipIf(os.name == "nt", "POSIX no-follow lock open")
    def test_state_lock_rejects_symlink_lock_path(self):
        target = self.root / "attacker-controlled"
        target.write_text("not a lock", encoding="utf-8")
        self.lock_file.symlink_to(target)
        with self.assertRaises(OSError):
            economy.save_state(self.state(3.0))
        self.assertEqual(target.read_text(encoding="utf-8"), "not a lock")


if __name__ == "__main__":
    unittest.main()


    @unittest.skipIf(os.name == "nt", "POSIX advisory payout lock behavior")
    def test_payout_lock_inode_survives_release_and_reacquisition(self):
        self.assertTrue(economy._acquire_payout_lock(timeout=1))
        first_inode = Path(economy.PAYOUT_LOCK_FILE).stat().st_ino
        self.assertEqual(
            stat.S_IMODE(Path(economy.PAYOUT_LOCK_FILE).stat().st_mode), 0o600
        )
        economy._release_payout_lock()
        self.assertTrue(economy._acquire_payout_lock(timeout=1))
        try:
            self.assertEqual(Path(economy.PAYOUT_LOCK_FILE).stat().st_ino, first_inode)
        finally:
            economy._release_payout_lock()

    @unittest.skipIf(os.name == "nt", "POSIX no-follow payout lock open")
    def test_payout_lock_rejects_symlink_without_touching_target(self):
        target = self.root / "payout-lock-target"
        target.write_text("untouched", encoding="utf-8")
        payout_lock = Path(economy.PAYOUT_LOCK_FILE)
        payout_lock.symlink_to(target)
        with self.assertRaises(OSError):
            economy._acquire_payout_lock(timeout=1)
        self.assertEqual(target.read_text(encoding="utf-8"), "untouched")



    @unittest.skipIf(os.name == "nt", "POSIX flock process exclusion")
    def test_payout_lock_excludes_a_second_process(self):
        self.assertTrue(economy._acquire_payout_lock(timeout=1))
        script = (
            "import economy, sys; "
            "economy.PAYOUT_LOCK_FILE = sys.argv[1]; "
            "print(economy._acquire_payout_lock(timeout=0.15))"
        )
        try:
            result = subprocess.run(
                [sys.executable, "-c", script, str(self.payout_lock_file)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "False")
        finally:
            economy._release_payout_lock()

    def test_payout_lock_rejects_invalid_timeout(self):
        with self.assertRaises(ValueError):
            economy._acquire_payout_lock(timeout=-1)
