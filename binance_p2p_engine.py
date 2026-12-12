"""Binance P2P adapter with explicit, one-time approval for every financial mutation.

API credentials are read from the process environment only. Public market discovery
and account reads are separate from order creation, payment confirmation and release.
"""
import hashlib
import hmac
import json
import math
import os
import time
import urllib.parse
import requests
from dataclasses import asdict, dataclass
from storage_paths import data_file
from financial_guard import mark_financial_action, reserve_financial_action

BINANCE_API = "https://api.binance.com"
BINANCE_P2P = f"{BINANCE_API}/sapi/v1/c2c/"
P2P_ORDERS_FILE = data_file("p2p_orders.json")


@dataclass
class P2POrder:
    order_id: str
    side: str
    amount_usdt: float
    price_inr: float
    total_inr: float
    payment_method: str
    status: str
    created_at: str
    idempotency_key: str


def _credentials():
    api_key = os.environ.get("BINANCE_API_KEY", "").strip()
    api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        raise PermissionError("Binance credentials must be configured as server-side environment variables")
    return api_key, api_secret


def _sign(params: dict, secret: str) -> str:
    query = urllib.parse.urlencode(params)
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def _signed_params(params: dict, api_secret: str) -> dict:
    signed = dict(params)
    signed["signature"] = _sign(signed, api_secret)
    return signed


def _reserve(action, amount, approval_token, idempotency_key, enable_var, token_var):
    return reserve_financial_action(
        action,
        amount,
        approval_token,
        idempotency_key,
        enable_var=enable_var,
        token_var=token_var,
        max_var="SOVEREIGNSWARM_MAX_P2P_ORDER_INR",
    )


def get_p2p_ads(side: str = "SELL", asset: str = "USDT", fiat: str = "INR", payment: str = "UPI") -> list:
    """Read public P2P market ads. This function never creates or modifies an order."""
    if side.upper() not in {"BUY", "SELL"} or asset != "USDT" or fiat != "INR":
        return []
    params = {
        "tradeType": side.upper(),
        "asset": asset,
        "fiat": fiat,
        "paymentMethod": payment,
        "page": 1,
        "rows": 20,
    }
    try:
        response = requests.get(
            f"{BINANCE_P2P}orderMatchListByPage",
            params=params,
            timeout=10,
            allow_redirects=False,
        )
        if response.status_code != 200:
            return []
        data = response.json()
        return data.get("data", []) if isinstance(data, dict) else []
    except (requests.RequestException, ValueError):
        return []


def get_sell_ads() -> list:
    """Get public buyer ads for USDT/INR."""
    return get_p2p_ads(side="SELL")


def _save_order(order: P2POrder) -> None:
    orders = []
    if os.path.exists(P2P_ORDERS_FILE):
        try:
            with open(P2P_ORDERS_FILE, encoding="utf-8") as handle:
                orders = json.load(handle)
        except (OSError, ValueError):
            raise RuntimeError("P2P order history is unreadable; refusing to overwrite it")
    orders.append(asdict(order))
    temporary = P2P_ORDERS_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(orders[-100:], handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, P2P_ORDERS_FILE)


def place_sell_order(
    quantity_usdt: float,
    price_inr: float,
    approval_token=None,
    idempotency_key=None,
) -> dict:
    """Place a live SELL order only after one-time approval and amount validation."""
    try:
        api_key, api_secret = _credentials()
        quantity = float(quantity_usdt)
        price = float(price_inr)
        if not math.isfinite(quantity) or not math.isfinite(price) or quantity <= 0 or price <= 0:
            raise ValueError("Quantity and price must be finite and positive")
        max_quantity = float(os.environ.get("SOVEREIGNSWARM_MAX_P2P_USDT", "100"))
        if not math.isfinite(max_quantity) or max_quantity <= 0 or quantity > max_quantity:
            raise ValueError("USDT quantity exceeds the configured P2P cap")
        total_inr = round(quantity * price, 2)
        reservation_id = _reserve(
            "binance_p2p_place_sell",
            total_inr,
            approval_token,
            idempotency_key,
            "SOVEREIGNSWARM_ENABLE_LIVE_P2P",
            "SOVEREIGNSWARM_P2P_APPROVAL_TOKEN",
        )
    except (PermissionError, ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}

    params = {
        "asset": "USDT",
        "fiat": "INR",
        "tradeType": "SELL",
        "priceType": 1,
        "price": str(price),
        "amount": str(quantity),
        "totalAmount": str(total_inr),
        "paymentMethod": "UPI",
        "source": "P2P_PC",
        "recvWindow": 5000,
        "timestamp": int(time.time() * 1000),
    }
    try:
        response = requests.post(
            f"{BINANCE_P2P}placeOrder",
            headers={"X-MBX-APIKEY": api_key},
            data=_signed_params(params, api_secret),
            timeout=15,
            allow_redirects=False,
        )
        result = response.json() if response.content else {}
        order_id = result.get("orderId") if isinstance(result, dict) else None
        if response.status_code in (200, 201) and order_id:
            mark_financial_action(reservation_id, "succeeded", str(order_id))
            _save_order(P2POrder(
                order_id=str(order_id),
                side="SELL",
                amount_usdt=quantity,
                price_inr=price,
                total_inr=total_inr,
                payment_method="UPI",
                status="OPEN",
                created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                idempotency_key=idempotency_key,
            ))
            return {"success": True, "order_id": str(order_id), "total_inr": total_inr}
        status = "failed" if 400 <= response.status_code < 500 else "unknown"
        mark_financial_action(reservation_id, status)
        return {"success": False, "error": f"Binance P2P order response requires review (HTTP {response.status_code})"}
    except Exception as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "error": f"Order outcome requires reconciliation ({type(exc).__name__})"}


def _mutate_order(
    endpoint: str,
    action: str,
    order_id: str,
    approval_token,
    idempotency_key,
    enable_var: str,
    token_var: str,
    payment_confirmed: bool,
    payment_reference: str,
) -> dict:
    if not isinstance(order_id, str) or not order_id.strip() or len(order_id) > 128:
        return {"success": False, "error": "invalid_order_id"}
    if payment_confirmed is not True or not isinstance(payment_reference, str) or len(payment_reference.strip()) < 6:
        return {"success": False, "error": "verified_payment_confirmation_and_reference_required"}
    try:
        api_key, api_secret = _credentials()
        reservation_id = _reserve(
            action, 0, approval_token, idempotency_key, enable_var, token_var
        )
    except (PermissionError, ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}

    params = {
        "orderId": order_id,
        "recvWindow": 5000,
        "timestamp": int(time.time() * 1000),
    }
    try:
        response = requests.post(
            f"{BINANCE_P2P}{endpoint}",
            headers={"X-MBX-APIKEY": api_key},
            data=_signed_params(params, api_secret),
            timeout=15,
            allow_redirects=False,
        )
        result = response.json() if response.content else {}
        if response.status_code in (200, 201) and isinstance(result, dict) and result.get("success") is True:
            mark_financial_action(reservation_id, "succeeded", order_id)
            return {"success": True, "order_id": order_id}
        status = "failed" if 400 <= response.status_code < 500 else "unknown"
        mark_financial_action(reservation_id, status)
        return {"success": False, "error": f"Order mutation requires review (HTTP {response.status_code})"}
    except Exception as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "error": f"Order mutation outcome requires reconciliation ({type(exc).__name__})"}


def confirm_order(
    order_id: str,
    approval_token=None,
    idempotency_key=None,
    payment_confirmed: bool = False,
    payment_reference: str = "",
) -> dict:
    """Confirm payment only after an operator supplies explicit payment evidence."""
    return _mutate_order(
        "matchOrder",
        "binance_p2p_confirm_paid",
        order_id,
        approval_token,
        idempotency_key,
        "SOVEREIGNSWARM_ENABLE_LIVE_P2P_CONFIRM",
        "SOVEREIGNSWARM_P2P_CONFIRM_APPROVAL_TOKEN",
        payment_confirmed,
        payment_reference,
    )


def release_usdt(
    order_id: str,
    approval_token=None,
    idempotency_key=None,
    payment_confirmed: bool = False,
    payment_reference: str = "",
) -> dict:
    """Release crypto only after explicit operator confirmation of fiat receipt."""
    return _mutate_order(
        "releaseCoin",
        "binance_p2p_release_usdt",
        order_id,
        approval_token,
        idempotency_key,
        "SOVEREIGNSWARM_ENABLE_LIVE_P2P_RELEASE",
        "SOVEREIGNSWARM_P2P_RELEASE_APPROVAL_TOKEN",
        payment_confirmed,
        payment_reference,
    )


def get_order_status(order_id: str) -> dict:
    """Read-only order status query."""
    try:
        api_key, api_secret = _credentials()
        params = {
            "orderId": order_id,
            "recvWindow": 5000,
            "timestamp": int(time.time() * 1000),
        }
        response = requests.post(
            f"{BINANCE_P2P}getOrderDetail",
            headers={"X-MBX-APIKEY": api_key},
            data=_signed_params(params, api_secret),
            timeout=10,
            allow_redirects=False,
        )
        return response.json() if response.status_code == 200 else {"error": "status_query_failed"}
    except Exception as exc:
        return {"error": f"status_query_failed ({type(exc).__name__})"}


def get_usdt_balance() -> float:
    """Read-only USDT spot balance query."""
    try:
        api_key, api_secret = _credentials()
        params = _signed_params({
            "recvWindow": 5000,
            "timestamp": int(time.time() * 1000),
        }, api_secret)
        response = requests.get(
            f"{BINANCE_API}/api/v3/account",
            headers={"X-MBX-APIKEY": api_key},
            params=params,
            timeout=10,
            allow_redirects=False,
        )
        if response.status_code != 200:
            return 0.0
        data = response.json()
        return next((float(item["free"]) for item in data.get("balances", []) if item.get("asset") == "USDT"), 0.0)
    except Exception:
        return 0.0


def get_competitive_sell_price() -> float:
    """Return the best visible public price; this is not an execution quote."""
    ads = get_sell_ads()
    prices = [float(ad.get("price", 0)) for ad in ads if float(ad.get("price", 0)) > 0]
    return max(prices) if prices else 0.0


def check_p2p_status() -> dict:
    """Read-only P2P readiness check."""
    ads = get_sell_ads()
    return {
        "p2p_ads_available": len(ads),
        "usdt_balance": get_usdt_balance(),
    }


def notify_telegram(message: str):
    """Optional notification only; never performs a financial action."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": str(message)[:3500]},
            timeout=5,
            allow_redirects=False,
        )
    except requests.RequestException:
        return


if __name__ == "__main__":
    print("SovereignSwarm Binance P2P — read-only status")
    ads = get_sell_ads()
    print(f"Public USDT/INR ads available: {len(ads)}")
    if os.environ.get("BINANCE_API_KEY") and os.environ.get("BINANCE_API_SECRET"):
        print(f"USDT spot balance: {get_usdt_balance():.4f}")
    else:
        print("Binance credentials are not configured in the process environment.")
    print("No order, confirmation or release is initiated by this command.")
