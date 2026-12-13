import os
import tempfile
import unittest

from financial_guard import reserve_financial_action


class FinancialGuardHardeningTests(unittest.TestCase):
    def test_boolean_amount_is_not_accepted_as_currency(self):
        env = {
            "ENABLE_PAYOUTS": "true",
            "PAYOUT_APPROVAL": "one-time-test-token",
            "MAX_PAYOUT": "100",
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "not a boolean"):
                reserve_financial_action(
                    "test_payout", True, "one-time-test-token", "payout-request-0001",
                    enable_var="ENABLE_PAYOUTS", token_var="PAYOUT_APPROVAL",
                    max_var="MAX_PAYOUT", env=env,
                    database_path=os.path.join(directory, "approvals.sqlite3"),
                )


if __name__ == "__main__":
    unittest.main()
