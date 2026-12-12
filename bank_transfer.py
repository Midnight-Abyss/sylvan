"""Stripe collection and payout adapters with one-time approval and replay protection."""
import os
import math
import stripe

from financial_guard import mark_financial_action, reserve_financial_action


def get_stripe_config():
    return {
        "secret_key": os.environ.get("STRIPE_SECRET_KEY", ""),
        "master_acct": os.environ.get("STRIPE_MASTER_ACCT", ""),
    }


def check_stripe_ready():
    cfg = get_stripe_config()
    if not cfg["secret_key"]:
        return False, "STRIPE_SECRET_KEY not set"
    if not cfg["master_acct"]:
        return False, "STRIPE_MASTER_ACCT not set"
    return True, "Stripe ready"


def pay_to_bank(amount_usd: float, approval_token=None, idempotency_key=None) -> dict:
    """Transfer money only after a one-time approval and durable reservation."""
    if not isinstance(amount_usd, (int, float)) or isinstance(amount_usd, bool) or not math.isfinite(float(amount_usd)) or amount_usd <= 0:
        return {"success": False, "error": "Payout amount must be finite and positive"}
    cfg = get_stripe_config()
    ready, message = check_stripe_ready()
    if not ready:
        return {"success": False, "error": message}
    try:
        reservation_id = reserve_financial_action(
            "stripe_bank_payout",
            amount_usd,
            approval_token,
            idempotency_key,
            enable_var="SOVEREIGNSWARM_ENABLE_LIVE_PAYOUTS",
            token_var="SOVEREIGNSWARM_PAYOUT_APPROVAL_TOKEN",
            max_var="SOVEREIGNSWARM_MAX_PAYOUT_USD",
        )
    except (PermissionError, ValueError) as exc:
        return {"success": False, "error": str(exc)}

    try:
        stripe.api_key = cfg["secret_key"]
        transfer = stripe.Transfer.create(
            amount=int(round(float(amount_usd) * 100)),
            currency="usd",
            destination=cfg["master_acct"],
            metadata={"source": "SovereignSwarm", "agent": "system"},
            idempotency_key=idempotency_key,
        )
        mark_financial_action(reservation_id, "succeeded", transfer.id)
        return {
            "success": True,
            "transfer_id": transfer.id,
            "amount": float(amount_usd),
            "destination": cfg["master_acct"],
        }
    except stripe.error.StripeError as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "error": f"Stripe payout outcome requires reconciliation ({type(exc).__name__})"}
    except Exception as exc:
        mark_financial_action(reservation_id, "unknown")
        return {"success": False, "error": f"Payout outcome requires reconciliation ({type(exc).__name__})"}


def create_payment_link(
    amount_cents: int,
    product_name: str,
    agent_id: str,
    approval_token=None,
    idempotency_key=None,
) -> str:
    """Create a payment link only after an explicit, one-time operator approval."""
    cfg = get_stripe_config()
    if not cfg["secret_key"]:
        return ""
    if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents <= 0:
        return ""
    if not product_name or not agent_id or len(product_name) > 120 or len(agent_id) > 120:
        return ""

    try:
        reservation_id = reserve_financial_action(
            "stripe_payment_link",
            amount_cents,
            approval_token,
            idempotency_key,
            enable_var="SOVEREIGNSWARM_ENABLE_LIVE_PAYMENTS",
            token_var="SOVEREIGNSWARM_PAYMENT_APPROVAL_TOKEN",
            max_var="SOVEREIGNSWARM_MAX_PAYMENT_CENTS",
        )
    except (PermissionError, ValueError):
        return ""

    try:
        stripe.api_key = cfg["secret_key"]
        product = stripe.Product.create(
            name=f"SovereignSwarm — {product_name}",
            metadata={"agent_id": agent_id},
            idempotency_key=f"{idempotency_key}:product",
        )
        price = stripe.Price.create(
            product=product.id,
            unit_amount=amount_cents,
            currency="usd",
            idempotency_key=f"{idempotency_key}:price",
        )
        link = stripe.PaymentLink.create(
            line_items=[{"price": price.id, "quantity": 1}],
            metadata={"agent_id": agent_id},
            idempotency_key=f"{idempotency_key}:link",
        )
        mark_financial_action(reservation_id, "succeeded", link.id)
        return link.url
    except Exception:
        mark_financial_action(reservation_id, "unknown")
        return ""


def get_account_balance() -> dict:
    """Read-only Stripe account balance query."""
    cfg = get_stripe_config()
    if not cfg["secret_key"]:
        return {"available": 0, "pending": 0}
    stripe.api_key = cfg["secret_key"]
    try:
        balance = stripe.Balance.retrieve()
        return {
            "available": balance.available[0].amount / 100 if balance.available else 0,
            "pending": balance.pending[0].amount / 100 if balance.pending else 0,
        }
    except stripe.error.StripeError:
        return {"available": 0, "pending": 0}
