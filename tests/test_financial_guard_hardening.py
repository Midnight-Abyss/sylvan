import pytest

from financial_guard import reserve_financial_action


def test_boolean_amount_is_not_accepted_as_currency(tmp_path):
    env = {
        "ENABLE_PAYOUTS": "true",
        "PAYOUT_APPROVAL": "one-time-test-token",
        "MAX_PAYOUT": "100",
    }
    with pytest.raises(ValueError, match="not a boolean"):
        reserve_financial_action(
            "test_payout", True, "one-time-test-token", "payout-request-0001",
            enable_var="ENABLE_PAYOUTS", token_var="PAYOUT_APPROVAL",
            max_var="MAX_PAYOUT", env=env,
            database_path=str(tmp_path / "approvals.sqlite3"),
        )
