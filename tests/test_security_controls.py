import os
import tempfile
import unittest
from unittest.mock import patch

from secrets_manager import load_secret, save_secret
from storage_paths import data_dir, data_file


class SecurityControlsTests(unittest.TestCase):
    def test_runtime_data_uses_configured_external_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"SOVEREIGNSWARM_DATA_DIR": temp_dir}):
                self.assertEqual(data_dir().as_posix(), temp_dir)
                self.assertEqual(os.path.dirname(data_file("state.duckdb")), temp_dir)

    def test_runtime_filename_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            data_file("../outside.json")

    def test_secrets_are_read_from_environment(self):
        with patch.dict(os.environ, {"TEST_SERVICE_TOKEN": "test-value"}):
            self.assertEqual(load_secret("TEST_SERVICE_TOKEN"), "test-value")

    def test_plaintext_secret_persistence_fails_closed(self):
        with self.assertRaises(RuntimeError):
            save_secret("TEST_SERVICE_TOKEN", "never-write-this")

    def test_crypto_payout_rejects_non_finite_and_boolean_amounts(self):
        from crypto_payout import pay_to_owner

        with patch.dict(os.environ, {
            "SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS": "true",
            "SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN": "test-approval",
        }):
            for amount in (float("nan"), float("inf"), float("-inf"), 10**1000, True, 0, -1, 100.01):
                with self.subTest(amount=amount):
                    result = pay_to_owner(amount, "bnb", approval_token="test-approval")
                    self.assertFalse(result.success)
                    self.assertIn("finite positive", result.error)

    def test_crypto_payout_rejects_unknown_method(self):
        from crypto_payout import pay_to_owner

        with patch.dict(os.environ, {
            "SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS": "true",
            "SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN": "test-approval",
        }):
            result = pay_to_owner(10.0, "fallback", approval_token="test-approval")
            self.assertFalse(result.success)
            self.assertEqual(result.error, "unsupported_payout_method")

    def test_failed_usdt_transfer_never_falls_back_to_native_bnb(self):
        from unittest.mock import patch
        import crypto_payout

        with patch.dict(os.environ, {
            "SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS": "true",
            "SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN": "test-approval",
        }):
            with patch.object(crypto_payout, "BNB_RECEIVING_ADDRESS", "0x" + "1" * 40), \
                 patch.object(crypto_payout, "_estimate_gas_usd", return_value=0.1), \
                 patch.object(crypto_payout, "_sender_privkey", return_value="test-key"), \
                 patch.object(crypto_payout, "_usdt_transfer", return_value={"success": False, "error": "timeout", "outcome_unknown": True}), \
                 patch.object(crypto_payout, "_bnb_transfer") as native_transfer:
                result = crypto_payout.pay_to_owner(10.0, "bnb", approval_token="test-approval")
                self.assertFalse(result.success)
                self.assertEqual(result.error, "timeout")
                self.assertTrue(result.outcome_unknown)
                native_transfer.assert_not_called()

if __name__ == "__main__":
    unittest.main()
