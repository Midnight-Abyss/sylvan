import os
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

from financial_guard import mark_financial_action, reserve_financial_action
from storage_paths import data_dir


class FinancialGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = os.path.join(self.temp_dir.name, "approvals.sqlite3")
        self.env = {
            "ENABLE_PAYOUTS": "true",
            "PAYOUT_APPROVAL": "one-time-test-token",
            "MAX_PAYOUT": "100",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def reserve(self, token="one-time-test-token", key="payout-request-0001", amount=25):
        return reserve_financial_action(
            "stripe_payout",
            amount,
            token,
            key,
            enable_var="ENABLE_PAYOUTS",
            token_var="PAYOUT_APPROVAL",
            max_var="MAX_PAYOUT",
            env=self.env,
            database_path=self.database_path,
        )

    def test_requires_feature_flag_and_exact_approval_token(self):
        with self.assertRaises(PermissionError):
            reserve_financial_action(
                "stripe_payout", 25, "one-time-test-token", "payout-request-0001",
                enable_var="MISSING_FLAG", token_var="PAYOUT_APPROVAL",
                max_var="MAX_PAYOUT", env=self.env, database_path=self.database_path,
            )
        with self.assertRaises(PermissionError):
            self.reserve(token="incorrect-token")

    def test_enforces_amount_ceiling_and_valid_idempotency_key(self):
        with self.assertRaises(ValueError):
            self.reserve(amount=101)
        with self.assertRaises(ValueError):
            self.reserve(key="short")

    def test_approval_token_and_idempotency_key_are_single_use(self):
        reservation_id = self.reserve()
        with self.assertRaises(PermissionError):
            self.reserve(key="payout-request-0002")
        with self.assertRaises(PermissionError):
            self.reserve(token="new-token", key="payout-request-0001")

        mark_financial_action(
            reservation_id, "succeeded", "provider-ref-123",
            env=self.env, database_path=self.database_path,
        )
        with self.assertRaises(ValueError):
            mark_financial_action(
                reservation_id, "succeeded", "provider-ref-456",
                env=self.env, database_path=self.database_path,
            )

        with sqlite3.connect(self.database_path) as connection:
            row = connection.execute(
                "SELECT approval_token_hash, status, provider_reference FROM financial_actions WHERE id = ?",
                (reservation_id,),
            ).fetchone()
        self.assertNotEqual(row[0], self.env["PAYOUT_APPROVAL"])
        self.assertEqual(row[1], "succeeded")
        self.assertEqual(row[2], "provider-ref-123")

    def test_same_approval_token_cannot_authorize_a_different_action(self):
        self.reserve()
        with self.assertRaises(PermissionError):
            reserve_financial_action(
                "crypto_bnb_transfer",
                25,
                "one-time-test-token",
                "crypto-request-0001",
                enable_var="ENABLE_PAYOUTS",
                token_var="PAYOUT_APPROVAL",
                max_var="MAX_PAYOUT",
                env=self.env,
                database_path=self.database_path,
            )

    def test_invalid_and_non_finite_amounts_fail_closed(self):
        for amount in (-1, float("nan"), float("inf")):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    self.reserve(key=f"payout-request-{str(amount).replace('.', '-')}", amount=amount)

    def test_action_name_and_provider_reference_are_bounded(self):
        with self.assertRaises(ValueError):
            reserve_financial_action(
                "x" * 129, 25, "one-time-test-token", "payout-request-0009",
                enable_var="ENABLE_PAYOUTS", token_var="PAYOUT_APPROVAL",
                max_var="MAX_PAYOUT", env=self.env, database_path=self.database_path,
            )
        reservation_id = self.reserve(key="payout-request-0010")
        with self.assertRaises(ValueError):
            mark_financial_action(
                reservation_id, "succeeded", "x" * 257,
                env=self.env, database_path=self.database_path,
            )

    @unittest.skipIf(os.name == "nt", "POSIX file mode assertions are not portable to Windows")
    def test_financial_database_and_directory_are_private(self):
        self.reserve()
        directory_mode = stat.S_IMODE(os.stat(self.temp_dir.name).st_mode)
        database_mode = stat.S_IMODE(os.stat(self.database_path).st_mode)
        self.assertEqual(directory_mode & 0o077, 0)
        self.assertEqual(database_mode, 0o600)

    @unittest.skipIf(not hasattr(os, "symlink"), "Symlinks are unavailable")
    def test_financial_database_symlink_is_rejected(self):
        target = os.path.join(self.temp_dir.name, "target.sqlite3")
        link = os.path.join(self.temp_dir.name, "linked.sqlite3")
        with open(target, "wb") as handle:
            handle.write(b"not a database")
        os.symlink(target, link)
        with self.assertRaises(ValueError):
            reserve_financial_action(
                "stripe_payout", 25, "one-time-test-token", "payout-request-0011",
                enable_var="ENABLE_PAYOUTS", token_var="PAYOUT_APPROVAL",
                max_var="MAX_PAYOUT", env=self.env, database_path=link,
            )


if __name__ == "__main__":
    unittest.main()


    @unittest.skipIf(os.name == "nt", "POSIX directory mode assertions are not portable to Windows")
    def test_permissive_configured_data_directory_is_rejected_without_chmod(self):
        shared = os.path.join(self.temp_dir.name, "shared")
        os.mkdir(shared, 0o755)
        os.chmod(shared, 0o755)
        with patch.dict(os.environ, {"SOVEREIGNSWARM_DATA_DIR": shared}):
            with self.assertRaisesRegex(PermissionError, "private 0700"):
                data_dir()
        self.assertEqual(stat.S_IMODE(os.stat(shared).st_mode), 0o755)
