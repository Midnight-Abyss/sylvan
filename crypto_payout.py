"""
SovereignSwarm — Crypto Payout Engine
Supports BNB Smart Chain (BEP20), TRON (TRC20), Ethereum (ERC20).
Owner sets their wallet address in config.yaml. Private key goes in Zo Settings.
"""
import os, json, time, math, hashlib, requests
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

# ── Owner wallet address (from config.yaml) ───────────────────────────────────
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
    with open(LEDGER_FILE, "w") as f:
        json.dump(ledger, f, indent=2)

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
        print(f"  [gas-estimate] RPC unreachable ({rpc_url}) — assuming $0 fee: {e}")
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
        )
        price = r.json().get("binancecoin", {}).get("usd", 0)
        _get_token_price_usd._price_BNB = (now, price)
        return price
    except Exception:
        return 600.0  # fallback BNB price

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
        amount_bnb = Decimal(str(amount_usd)) / Decimal(str(bnb_price))
        amount_wei = int(amount_bnb * Decimal(10**18)) - gas_price * NETWORKS["bnb"]["gas_units"]
        if amount_wei <= 0:
            mark_financial_action(reservation_id, "failed")
            return {"success": False, "error": "amount_too_small_after_gas"}

        tx = {
            "to": Web3.to_checksum_address(to_address),
            "value": amount_wei,
            "gas": NETWORKS["bnb"]["gas_units"],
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
        return {"success": False, "error": f"transfer outcome requires reconciliation ({type(exc).__name__})"}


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
        usdt_contract = "0x55d398326f99059fF775485246999027B3197955"
        to_checksum = Web3.to_checksum_address(to_address)
        amount_wei = int(Decimal(str(amount_usd)) * Decimal(10**18))
        data = bytes.fromhex("a9059cbb") + bytes.fromhex(to_checksum[2:]) + amount_wei.to_bytes(32, "big")
        tx = {
            "to": usdt_contract,
            "value": 0,
            "data": data.hex(),
            "gas": 70000,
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
        return {"success": False, "error": f"transfer outcome requires reconciliation ({type(exc).__name__})"}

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

    def to_dict(self) -> dict:
        return {
            "success":      self.success,
            "amount_usd":   self.amount_usd,
            "method":       self.method,
            "tx_hash":      self.tx_hash or "",
            "explorer_url": self.explorer_url or "",
            "fee_usd":      self.fee_usd,
            "error":        self.error or "",
            "timestamp":    datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        }

# ── Main payout function ──────────────────────────────────────────────────
def pay_to_owner(amount_usd: float, method: str = "bnb", approval_token=None) -> PayoutResult:
    """
    Send `amount_usd` to owner's BNB wallet.

    Two modes:
    1. BNB_PRIVATE_KEY set → sends real BNB or USDT on BNB chain automatically
    2. No private key → marks as 'awaiting_funding'; owner can withdraw via
       manual transfer using their own wallet

    Receiving address: always BNB_RECEIVING_ADDRESS from config.yaml
    """
    expected_approval = os.environ.get("SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN", "")
    if (
        os.environ.get("SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS") != "true"
        or not expected_approval
        or not approval_token
        or not hmac.compare_digest(str(approval_token), expected_approval)
    ):
        return PayoutResult(
            False, amount_usd, method, "", "", 0,
            "live payout held: explicit per-payout approval is required"
        )

    if amount_usd <= 0:
        return PayoutResult(False, amount_usd, method, "", "", 0, "amount <= 0")

    # ── BNB / USDT ─────────────────────────────────────────────────────────
    if method == "bnb":
        if not BNB_RECEIVING_ADDRESS:
            return PayoutResult(False, amount_usd, "bnb", "", "", 0,
                                "bnb_receiving_address not set in config.yaml")

        net         = NETWORKS["bnb"]
        fee_usd     = _estimate_gas_usd("bnb", net["gas_units"])
        privkey     = _sender_privkey()

        if privkey:
            # Prefer USDT — stable, no price volatility
            result = _usdt_transfer(BNB_RECEIVING_ADDRESS, amount_usd, privkey)
            if result["success"]:
                _add_payout({**result, "amount_usd": amount_usd, "fee_usd": fee_usd, "method": "usdt_bnb"})
                return PayoutResult(True, amount_usd, "usdt_bnb",
                                    result["tx_hash"], result["explorer_url"], fee_usd, "")
            # Fall back to native BNB
            result = _bnb_transfer(BNB_RECEIVING_ADDRESS, amount_usd, privkey)
            if result["success"]:
                _add_payout({**result, "amount_usd": amount_usd, "fee_usd": fee_usd, "method": "bnb"})
                return PayoutResult(True, amount_usd, "bnb",
                                    result["tx_hash"], result["explorer_url"], fee_usd, "")
            return PayoutResult(False, amount_usd, "bnb", "", "", fee_usd, result.get("error", ""))

        # No private key — funds accumulate, owner must withdraw manually
        return PayoutResult(
            False, amount_usd, "bnb", "", "", fee_usd,
            f"awaiting_manual_transfer|add BNB_PRIVATE_KEY in Settings > Advanced "
            f"to auto-transfer.|Your BNB address: {BNB_RECEIVING_ADDRESS}"
        )

    # ── TRON ────────────────────────────────────────────────────────────
    if method == "tron" and os.environ.get("TRON_WALLET_ADDRESS"):
        tron_addr = os.environ["TRON_WALLET_ADDRESS"].strip()
        try:
            import requests
            payload  = {
                "owner_address": tron_addr,
                "to_address":    tron_addr,
                "amount":        int(amount_usd * 1_000_000),
                "visible":       True,
            }
            headers = {"accept": "application/json", "content-type": "application/json"}
            resp = requests.post(
                f"{NETWORKS['tron']['rpc_url']}/wallet/transfer",
                json=payload, headers=headers, timeout=15,
            )
            data = resp.json()
            if "txid" in data:
                _add_payout({**data, "amount_usd": amount_usd, "method": "tron"})
                return PayoutResult(True, amount_usd, "tron", data["txid"],
                                    f"https://tronscan.org/#/transaction/{data['txid']}",
                                    1.0, "")
        except Exception as e:
            return PayoutResult(False, amount_usd, "tron", "", "", 1.0, str(e))

    # ── PayPal ────────────────────────────────────────────────────────────
    if PAYPAL_EMAIL:
        fee = round(amount_usd * 0.02 + 0.25, 2)
        try:
            import requests
            client_id     = os.environ.get("PAYPAL_CLIENT_ID", "")
            client_secret = os.environ.get("PAYPAL_CLIENT_SECRET", "")
            if client_id and client_secret:
                token_resp = requests.post(
                    "https://api-m.paypal.com/v1/oauth2/token",
                    data={"grant_type": "client_credentials"},
                    auth=(client_id, client_secret),
                    headers={"accept": "application/json"}, timeout=10,
                )
                token = token_resp.json().get("access_token")
                if token:
                    payout = {
                        "sender_batch_header": {
                            "sender_batch_id": f"swarm_{int(time.time())}",
                            "email_subject":    "SovereignSwarm Earnings",
                        },
                        "items": [{
                            "recipient_type": "EMAIL",
                            "amount":         {"value": f"{amount_usd - fee:.2f}", "currency": "USD"},
                            "receiver":       PAYPAL_EMAIL,
                            "note":           "SovereignSwarm agent earnings",
                        }]
                    }
                    r = requests.post(
                        "https://api-m.paypal.com/v1/payments/payouts",
                        json=payout,
                        headers={"Authorization": f"Bearer {token}", "content-type": "application/json"},
                        timeout=15,
                    )
                    if r.status_code in (200, 201):
                        batch_id = r.json().get("batch_header", {}).get("payout_batch_id", "")
                        _add_payout({"batch_id": batch_id, "amount_usd": amount_usd, "fee_usd": fee, "method": "paypal"})
                        return PayoutResult(True, amount_usd, "paypal", batch_id, "", fee, "")
        except Exception as e:
            return PayoutResult(False, amount_usd, "paypal", "", "", fee, str(e))

    return PayoutResult(False, amount_usd, method, "", "", 0, "no_payout_method_configured")

# ── CLI ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    cfg = _load_config()
    print("═══ SovereignSwarm Crypto Payout Engine ═══")
    print(f"  BNB receiving address : {BNB_RECEIVING_ADDRESS or 'not set'}")
    print(f"  BNB private key       : {'✓ set' if _sender_privkey() else '✗ not set (add in Settings > Advanced)'}")
    print(f"  PayPal email          : {PAYPAL_EMAIL or 'not set'}")
    print()
    print("  To enable auto-payout: Settings > Advanced → Secrets → add BNB_PRIVATE_KEY")
    print("  Funds will be sent to your BNB address automatically when master ≥ $10")
    print()
    r = pay_to_owner(10.0, "bnb")
    print(f"Test payout result: {r.to_dict()}")
