"""
SovereignSwarm — Crypto Payout Engine
Supports BNB Smart Chain (BEP20), TRON (TRC20), Ethereum (ERC20).
Destination and signing credentials are loaded from environment variables only.
"""
import os, json, time, math, hashlib, re, requests
from datetime import datetime
from dataclasses import dataclass
from storage_paths import data_file
from financial_guard import reserve_financial_action, mark_financial_action

# ── Paths ──────────────────────────────────────────────────────────────────────
_SWARM_DIR = os.path.dirname(os.path.abspath(__file__))
LEDGER_FILE = data_file("payout_ledger.json")
# ── Network definitions ────────────────────────────────────────────────────────
NETWORKS = {
    "bnb": {
        "name":     "BNB Smart Chain",
        "token":    "BNB",
        "rpc_url":   os.environ.get("BNB_RPC_URL", "https://bsc-dataseed.binance.org/"),
        "chain_id": 56,
        "explorer": "https://bscscan.com",
        "min_payout_usd": 5.0,
        "gas_units": 21000,
    },
    "tron": {
        "name":     "TRON",
        "token":    "TRX",
        "rpc_url":   "https://api.trongrid.io",
        "chain_id":  728126421,
        "explorer": "https://tronscan.org",
        "min_payout_usd": 10.0,
        "gas_units": 0,
    },
    "eth": {
        "name":     "Ethereum",
        "token":    "ETH",
        "rpc_url":   os.environ.get("ETH_RPC_URL", "https://rpc.ankr.com/eth"),
        "chain_id":  1,
        "explorer":  "https://etherscan.io",
        "min_payout_usd": 10.0,
        "gas_units": 21000,
    },
}

PAYPAL_EMAIL = os.environ.get("PAYPAL_EMAIL", "")
WISE_API_KEY = os.environ.get("WISE_API_KEY", "")

# ── Owner wallet address (environment only) ─────────────────────────────────
BNB_RECEIVING_ADDRESS = os.environ.get("BNB_RECEIVING_ADDRESS", "").strip()

# ── BNB Chain Config ────────────────────────────────────────────────────────
# ── Sender private key (from Zo Settings secrets — never hardcoded) ──────────
def _sender_privkey() -> str:
    """Read the signing key from the process environment only."""
    return os.environ.get("BNB_PRIVATE_KEY", "").strip()

# ── Ledger ──────────────────────────────────────────────────────────────────
def _load_ledger() -> dict:
    if os.path.exists(LEDGER_FILE):
        with open(LEDGER_FILE) as f:
            return json.load(f)
    return {"payouts": [], "pending": [], "failed": []}

def _save_ledger(ledger: dict):
    temporary = LEDGER_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, LEDGER_FILE)

def _add_payout(entry: dict):
    ledger = _load_ledger()
    ledger["payouts"].append(entry)
    _save_ledger(ledger)

# ── Gas estimator ──────────────────────────────────────────────────────────
def _estimate_gas_usd(network: str, gas_units: int, sender_address: str | None = None) -> float:
    """
    Estimate the USD cost of a BNB gas fee. Returns 0 if RPC is unreachable.
    Caches the Web3 instance to avoid reconnecting every call.
    """
    from web3 import Web3 as W3
    rpc_url = NETWORKS[network]["rpc_url"]
    try:
        w3 = W3(W3.HTTPProvider(rpc_url))
        gas_price = w3.eth.gas_price
        fee_bnb = gas_price * gas_units / 1e18
        fee_usd = fee_bnb * _get_token_price_usd("BNB")
        if sender_address:
            balance_bnb = float(w3.from_wei(w3.eth.get_balance(sender_address), "ether"))
            if balance_bnb < fee_bnb:
                return 0.0
        return fee_usd
    except Exception as e:
        print(f"  [gas-estimate] RPC unavailable ({type(e).__name__}); estimate omitted")
        return 0.0

def _get_token_price_usd(token: str) -> float:
    """Get token price in USD from CoinGecko (free API, no key)."""
    key = f"_price_{token}"
    cached = getattr(_get_token_price_usd, key, None)
    now = time.time()
    if cached and now - cached[0] < 120:
        return cached[1]
    try:
        import requests
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "binancecoin", "vs_currencies": "usd"},
            timeout=5,
            allow_redirects=False,
        )
        if r.status_code != 200:
            return 0.0
        price = float(r.json().get("binancecoin", {}).get("usd", 0))
        if not math.isfinite(price) or price <= 0:
            return 0.0
        _get_token_price_usd._price_BNB = (now, price)
        return price
    except Exception:
        return 0.0

# ── BNB Smart Chain transfer ────────────────────────────────────────────────
def _bnb_transfer(
    to_address: str,
    amount_usd: float,
    privkey: str,
    approval_token=None,
    idempotency_key=None,
) -> dict:
    """Send native BNB only after consuming a one-time payout approval."""
    if not isinstance(to_address, str) or not re.fullmatch(r"0x[a-fA-F0-9]{40}", to_address):
        return {"success": False, "error": "invalid_destination_address"}
    if not isinstance(amount_usd, (int, float)) or isinstance(amount_usd, bool) or not math.isfinite(float(amount_usd)) or amount_usd <= 0:
        return {"success": False, "error": "invalid_transfer_amount"}
    if not isinstance(privkey, str) or not privkey.strip():
        return {"success": False, "error": "signing_key_unavailable"}
    try:
        reservation_id = reserve_financial_action(
            "crypto_bnb_transfer", amount_usd, approval_token, idempotency_key,
            enable_var="SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS",
            token_var="SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN",
            max_var="SOVEREIGNSWARM_MAX_PAYOUT_USD",
        )
    except (PermissionError, ValueError) as exc:
        return {"success": False, "error": str(exc)}

    try:
        from decimal import Decimal
        from web3 import Web3
        w3 = Web3(Web3.HTTPProvider(NETWORKS["bnb"]["rpc_url"], request_kwargs={"timeout": 10}))
        if not w3.is_connected():
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "bnb_rpc_unreachable"}

        account = w3.eth.account.from_key(privkey)
        nonce = w3.eth.get_transaction_count(account.address)
        gas_price = w3.eth.gas_price
        bnb_price = _get_token_price_usd("BNB")
        if not bnb_price:
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "reliable_bnb_price_unavailable"}
        amount_bnb = Decimal(str(amount_usd)) / Decimal(str(bnb_price))
        amount_wei = int(amount_bnb * Decimal(10**18))
        gas_units = NETWORKS["bnb"]["gas_units"]
        gas_cost_wei = gas_price * gas_units
        balance_wei = w3.eth.get_balance(account.address)
        if amount_wei <= 0 or balance_wei < amount_wei + gas_cost_wei:
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "insufficient_bnb_for_amount_and_gas"}

        tx = {
            "to": Web3.to_checksum_address(to_address),
            "value": amount_wei,
            "gas": gas_units,
            "gasPrice": gas_price,
            "nonce": nonce,
            "chainId": 56,
        }
        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        tx_id = tx_hash.hex()
        mark_financial_action(reservation_id, "succeeded", tx_id)
        return {"success": True, "tx_hash": tx_id, "explorer_url": f"https://bscscan.com/tx/{tx_id}"}
    except Exception as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "outcome_unknown": True, "error": f"transfer outcome requires reconciliation ({type(exc).__name__})"}


def _usdt_transfer(
    to_address: str,
    amount_usd: float,
    privkey: str,
    approval_token=None,
    idempotency_key=None,
) -> dict:
    """Send BEP20 USDT only after consuming a one-time payout approval."""
    if not isinstance(to_address, str) or not re.fullmatch(r"0x[a-fA-F0-9]{40}", to_address):
        return {"success": False, "error": "invalid_destination_address"}
    if not isinstance(amount_usd, (int, float)) or isinstance(amount_usd, bool) or not math.isfinite(float(amount_usd)) or amount_usd <= 0:
        return {"success": False, "error": "invalid_transfer_amount"}
    if not isinstance(privkey, str) or not privkey.strip():
        return {"success": False, "error": "signing_key_unavailable"}
    try:
        reservation_id = reserve_financial_action(
            "crypto_usdt_bep20_transfer", amount_usd, approval_token, idempotency_key,
            enable_var="SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS",
            token_var="SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN",
            max_var="SOVEREIGNSWARM_MAX_PAYOUT_USD",
        )
    except (PermissionError, ValueError) as exc:
        return {"success": False, "error": str(exc)}

    try:
        from decimal import Decimal
        from web3 import Web3
        w3 = Web3(Web3.HTTPProvider(NETWORKS["bnb"]["rpc_url"], request_kwargs={"timeout": 10}))
        if not w3.is_connected():
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "bnb_rpc_unreachable"}

        account = w3.eth.account.from_key(privkey)
        nonce = w3.eth.get_transaction_count(account.address)
        gas_price = w3.eth.gas_price
        usdt_contract = Web3.to_checksum_address("0x55d398326f99059fF775485246999027B3197955")
        to_checksum = Web3.to_checksum_address(to_address)
        decimals_data = w3.eth.call({"to": usdt_contract, "data": "0x313ce567"})
        decimals = int.from_bytes(decimals_data, "big")
        if decimals < 0 or decimals > 36:
            raise ValueError("Unsupported USDT token decimals")
        amount_wei = int(Decimal(str(amount_usd)) * (Decimal(10) ** decimals))
        balance_call = "0x70a08231" + account.address[2:].lower().rjust(64, "0")
        token_balance_data = w3.eth.call({"to": usdt_contract, "data": balance_call})
        token_balance = int.from_bytes(token_balance_data, "big")
        if amount_wei <= 0 or token_balance < amount_wei:
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "insufficient_usdt_balance"}
        data = bytes.fromhex("a9059cbb") + bytes.fromhex(to_checksum[2:]) + amount_wei.to_bytes(32, "big")
        tx_base = {"from": account.address, "to": usdt_contract, "value": 0, "data": data.hex()}
        gas_units = w3.eth.estimate_gas(tx_base)
        gas_cost_wei = gas_price * gas_units
        if w3.eth.get_balance(account.address) < gas_cost_wei:
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "insufficient_bnb_for_token_transfer_gas"}
        tx = {
            **tx_base,
            "gas": gas_units,
            "gasPrice": gas_price,
            "nonce": nonce,
            "chainId": 56,
        }
        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        tx_id = tx_hash.hex()
        mark_financial_action(reservation_id, "succeeded", tx_id)
        return {"success": True, "tx_hash": tx_id, "explorer_url": f"https://bscscan.com/tx/{tx_id}"}
    except Exception as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "outcome_unknown": True, "error": f"transfer outcome requires reconciliation ({type(exc).__name__})"}

# ── Payout Result ──────────────────────────────────────────────────────────
@dataclass
class PayoutResult:
    success:      bool
    amount_usd:   float
    method:       str
    tx_hash:      str
    explorer_url: str
    fee_usd:      float
    error:        str
    outcome_unknown: bool = False

    def to_dict(self) -> dict:
        return {
            "success":      self.success,
            "amount_usd":   self.amount_usd,
            "method":       self.method,
            "tx_hash":      self.tx_hash or "",
            "explorer_url": self.explorer_url or "",
            "fee_usd":      self.fee_usd,
            "error":        self.error or "",
            "outcome_unknown": self.outcome_unknown,
            "timestamp":    datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        }

# ── Main payout function ──────────────────────────────────────────────────
def pay_to_owner(
    amount_usd: float,
    method: str = "bnb",
    approval_token=None,
    idempotency_key=None,
) -> PayoutResult:
    """Prepare or execute a bounded payout; every live transfer consumes one approval."""
    if not isinstance(amount_usd, (int, float)) or isinstance(amount_usd, bool):
        return PayoutResult(False, 0, method, "", "", 0, "amount must be finite and positive")
    try:
        amount_value = float(amount_usd)
    except (OverflowError, TypeError, ValueError):
        return PayoutResult(False, 0, method, "", "", 0, "amount must be finite and positive")
    if not math.isfinite(amount_value) or amount_value <= 0:
        return PayoutResult(False, amount_value, method, "", "", 0, "amount must be finite and positive")

    if method in {"bnb", "bnb_native"}:
        if not BNB_RECEIVING_ADDRESS:
            return PayoutResult(False, amount_usd, method, "", "", 0, "BNB_RECEIVING_ADDRESS is not configured in the environment")
        privkey = _sender_privkey()
        if not privkey:
            return PayoutResult(
                False, amount_usd, method, "", "", 0,
                "awaiting_manual_transfer; no on-chain transaction was sent"
            )

        fee_usd = 0.0  # Actual network fees are checked at the signed-transaction boundary.
        if method == "bnb":
            result = _usdt_transfer(BNB_RECEIVING_ADDRESS, amount_usd, privkey, approval_token, idempotency_key)
            payout_method = "usdt_bep20"
        else:
            result = _bnb_transfer(BNB_RECEIVING_ADDRESS, amount_usd, privkey, approval_token, idempotency_key)
            payout_method = "bnb_native"

        if result.get("success"):
            ledger_warning = ""
            try:
                _add_payout({
                    **result,
                    "amount_usd": float(amount_usd),
                    "fee_usd": fee_usd,
                    "method": payout_method,
                    "idempotency_key": idempotency_key,
                })
            except Exception:
                ledger_warning = "payout confirmed; secondary JSON ledger write failed; reconcile using approval database"
            return PayoutResult(
                True, float(amount_usd), payout_method, result["tx_hash"],
                result["explorer_url"], fee_usd, ledger_warning
            )
        return PayoutResult(
            False, float(amount_usd), payout_method, "", "", fee_usd,
            result.get("error", "transfer_failed"),
            bool(result.get("outcome_unknown")),
        )

    if method == "tron":
        return PayoutResult(
            False, float(amount_usd), method, "", "", 0,
            "TRON payouts are disabled until a verified signing adapter and reconciliation flow are implemented"
        )

    if method == "paypal":
        if not PAYPAL_EMAIL:
            return PayoutResult(False, float(amount_usd), method, "", "", 0, "PAYPAL_EMAIL is not configured")
        client_id = os.environ.get("PAYPAL_CLIENT_ID", "")
        client_secret = os.environ.get("PAYPAL_CLIENT_SECRET", "")
        if not client_id or not client_secret:
            return PayoutResult(False, float(amount_usd), method, "", "", 0, "PayPal server credentials are not configured")
        try:
            reservation_id = reserve_financial_action(
                "paypal_payout", amount_usd, approval_token, idempotency_key,
                enable_var="SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS",
                token_var="SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN",
                max_var="SOVEREIGNSWARM_MAX_PAYOUT_USD",
            )
        except (PermissionError, ValueError) as exc:
            return PayoutResult(False, float(amount_usd), method, "", "", 0, str(exc))

        fee = 0.0  # Provider fees are not deducted from the recipient amount here.
        try:
            token_resp = requests.post(
                "https://api-m.paypal.com/v1/oauth2/token",
                data={"grant_type": "client_credentials"},
                auth=(client_id, client_secret),
                headers={"accept": "application/json"},
                timeout=10,
                allow_redirects=False,
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token")
            if not access_token:
                mark_financial_action(reservation_id, "failed")
                return PayoutResult(False, float(amount_usd), method, "", "", fee, "paypal_authentication_failed")

            batch_id = "swarm_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]
            payout = {
                "sender_batch_header": {
                    "sender_batch_id": batch_id,
                    "email_subject": "SovereignSwarm Earnings",
                },
                "items": [{
                    "recipient_type": "EMAIL",
                    "amount": {"value": f"{amount_usd:.2f}", "currency": "USD"},
                    "receiver": PAYPAL_EMAIL,
                    "note": "SovereignSwarm agent earnings",
                }],
            }
            response = requests.post(
                "https://api-m.paypal.com/v1/payments/payouts",
                json=payout,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "content-type": "application/json",
                    "PayPal-Request-Id": batch_id,
                },
                timeout=15,
                allow_redirects=False,
            )
            if response.status_code in (200, 201):
                provider_id = response.json().get("batch_header", {}).get("payout_batch_id", batch_id)
                mark_financial_action(reservation_id, "succeeded", provider_id)
                ledger_warning = ""
                try:
                    _add_payout({
                        "batch_id": provider_id,
                        "amount_usd": float(amount_usd),
                        "fee_usd": fee,
                        "method": "paypal",
                        "idempotency_key": idempotency_key,
                    })
                except Exception:
                    ledger_warning = "payout confirmed; secondary JSON ledger write failed; reconcile using approval database"
                return PayoutResult(True, float(amount_usd), "paypal", provider_id, "", fee, ledger_warning)
            mark_financial_action(reservation_id, "unknown")
            return PayoutResult(False, float(amount_usd), method, "", "", fee, "paypal payout outcome requires reconciliation", True)
        except Exception as exc:
            mark_financial_action(reservation_id, "unknown")
            return PayoutResult(False, float(amount_usd), method, "", "", fee, f"payout outcome requires reconciliation ({type(exc).__name__})", True)

    return PayoutResult(False, float(amount_usd), method, "", "", 0, "unsupported_payout_method")


# ── CLI ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("SovereignSwarm payout adapter status")
    print(f"  BNB destination configured: {'yes' if BNB_RECEIVING_ADDRESS else 'no'}")
    print(f"  BNB signing key configured: {'yes' if _sender_privkey() else 'no'}")
    print(f"  Live payouts enabled: {'yes' if os.environ.get('SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS') == 'true' else 'no'}")
    print("  No payout is initiated by this status command.")
    print("  Every live transfer requires a one-time approval token and idempotency key.")
