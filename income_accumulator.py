"""Local withdrawal-draft tracker.

This module does not call Binance, initiate P2P orders or send money. It records a
masked, operator-reviewable withdrawal draft only.
"""
import hashlib
import json
import math
import os
import re
from datetime import datetime, timezone

import yaml
from storage_paths import data_file

SWARM_DIR = os.path.dirname(os.path.abspath(__file__))
GOALS_FILE = os.path.join(SWARM_DIR, "targets", "goals.yaml")


def get_current_inr() -> float | None:
    """Convert the persisted USD balance using an explicitly configured FX rate."""
    try:
        usd_inr_rate = float(os.environ.get("SOVEREIGNSWARM_USD_INR_RATE", ""))
    except ValueError:
        return None
    if not math.isfinite(usd_inr_rate) or usd_inr_rate <= 0:
        return None
    current_state = data_file("state.json")
    legacy_state = data_file("state.duckdb")
    source = current_state if os.path.exists(current_state) else legacy_state
    if not os.path.exists(source):
        return 0.0
    try:
        with open(source, encoding="utf-8") as handle:
            state = json.load(handle)
        balance = float(state.get("master_wallet", {}).get("balance_usd", 0))
        return balance * usd_inr_rate if math.isfinite(balance) and balance > 0 else 0.0
    except (OSError, ValueError, TypeError):
        return 0.0


def get_target() -> dict:
    with open(GOALS_FILE, encoding="utf-8") as handle:
        target = yaml.safe_load(handle) or {}
    return target if isinstance(target, dict) else {}


def _mask_upi(upi_id: str) -> str:
    local, provider = upi_id.split("@", 1)
    return f"{local[:1]}***@{provider}"


def request_upi_withdrawal(amount_inr: float) -> dict:
    """Create a local draft; never submit a bank or P2P withdrawal."""
    upi_id = os.environ.get("UPI_ID", "").strip()
    if not isinstance(amount_inr, (int, float)) or isinstance(amount_inr, bool):
        return {"success": False, "error": "invalid_withdrawal_amount"}
    amount = float(amount_inr)
    if not math.isfinite(amount) or amount <= 0:
        return {"success": False, "error": "withdrawal_amount_must_be_finite_and_positive"}
    try:
        maximum = float(os.environ.get("SOVEREIGNSWARM_MAX_MANUAL_WITHDRAWAL_INR", "10000"))
    except ValueError:
        maximum = 10000.0
    if not math.isfinite(maximum) or maximum <= 0 or amount > maximum:
        return {"success": False, "error": "withdrawal_draft_exceeds_configured_limit"}
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}@[A-Za-z0-9.-]{2,64}", upi_id):
        return {"success": False, "error": "UPI_ID must be configured in the process environment"}

    record = {
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "amount_inr": round(amount, 2),
        "upi_id_masked": _mask_upi(upi_id),
        "upi_id_fingerprint": hashlib.sha256(upi_id.casefold().encode()).hexdigest(),
        "status": "draft_pending_manual_review",
        "payout_sent": False,
        "note": "Local draft only. No Binance order, bank transfer or UPI payout was sent.",
    }

    records_file = data_file("upi_withdrawals.json")
    records = []
    if os.path.exists(records_file):
        try:
            with open(records_file, encoding="utf-8") as handle:
                records = json.load(handle)
            if not isinstance(records, list):
                raise ValueError("Withdrawal history must be a JSON list")
        except (OSError, ValueError) as exc:
            return {"success": False, "error": f"existing withdrawal history is unreadable ({type(exc).__name__})"}
    records.append(record)
    temporary = records_file + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(records[-50:], handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, records_file)
    except OSError as exc:
        return {"success": False, "error": f"withdrawal draft could not be persisted ({type(exc).__name__})"}

    return {
        "success": True,
        "status": record["status"],
        "payout_sent": False,
        "message": "Withdrawal draft queued for manual review; no payout was sent.",
        "record": record,
    }


def run_accumulator():
    print("SovereignSwarm income accumulator — read-only status")
    target = get_target()
    target_inr = float(target.get("goal", {}).get("target_amount_inr", 0))
    if not math.isfinite(target_inr) or target_inr <= 0:
        print("Goal configuration is invalid; no withdrawal draft was created.")
        return

    current_inr = get_current_inr()
    if current_inr is None:
        print("SOVEREIGNSWARM_USD_INR_RATE is not configured; no stale FX rate will be assumed.")
        return
    progress = (current_inr / target_inr) * 100
    print(f"Current persisted balance estimate: INR {current_inr:,.2f}")
    print(f"Target: INR {target_inr:,.2f}")
    print(f"Progress: {progress:.4f}%")

    if current_inr >= target_inr:
        print("Goal reached. A manual-review draft may be prepared; no automatic payout occurs.")
        if os.environ.get("UPI_ID"):
            print(request_upi_withdrawal(current_inr))
        else:
            print("UPI_ID is not configured in the process environment; no draft was created.")
    else:
        print(f"Remaining: INR {target_inr - current_inr:,.2f}")
        print("No P2P order, transfer or withdrawal will be initiated automatically.")


if __name__ == "__main__":
    run_accumulator()
