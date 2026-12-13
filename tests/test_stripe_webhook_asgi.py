"""ASGI contract tests for the isolated Stripe webhook ingress."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from unittest.mock import patch

from stripe_webhook_asgi import stripe_webhook_asgi_app


def _request(body: bytes, signature: bytes, *, path="/webhooks/stripe", method="POST"):
    messages = [
        {"type": "http.request", "body": body, "more_body": False},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "path": path,
        "method": method,
        "headers": [(b"stripe-signature", signature)],
    }
    asyncio.run(stripe_webhook_asgi_app(scope, receive, send))
    start = next(message for message in sent if message["type"] == "http.response.start")
    response = next(message for message in sent if message["type"] == "http.response.body")
    return start["status"], json.loads(response["body"])


def _signed(event):
    timestamp = int(time.time())
    body = json.dumps(event, separators=(",", ":")).encode()
    signed = str(timestamp).encode() + b"." + body
    digest = hmac.new(b"whsec_test", signed, hashlib.sha256).hexdigest()
    return body, f"t={timestamp},v1={digest}".encode()


def test_asgi_ingress_accepts_verified_event_and_deduplicates(tmp_path):
    event = {"id": "evt_asgi_1", "type": "invoice.paid", "data": {"object": {"id": "in_1"}}}
    body, signature = _signed(event)
    with patch.dict("os.environ", {
        "STRIPE_WEBHOOK_SECRET": "whsec_test",
        "STRIPE_WEBHOOK_DATABASE": str(tmp_path / "inbox.sqlite3"),
    }):
        first = _request(body, signature)
        second = _request(body, signature)
    assert first == (200, {
        "accepted": True, "event_id": "evt_asgi_1", "duplicate": False, "status": "pending"
    })
    assert second[0] == 200
    assert second[1]["duplicate"] is True
    assert second[1]["status"] == "pending"


def test_asgi_ingress_rejects_invalid_signature(tmp_path):
    with patch.dict("os.environ", {
        "STRIPE_WEBHOOK_SECRET": "whsec_test",
        "STRIPE_WEBHOOK_DATABASE": str(tmp_path / "inbox.sqlite3"),
    }):
        status, payload = _request(b"not-json", b"t=1700000000,v1=" + b"0" * 64)
    assert status == 400
    assert payload["error"] == "invalid_webhook_signature"


def test_asgi_ingress_rejects_wrong_method_and_path():
    assert _request(b"", b"x", method="GET")[0] == 405
    assert _request(b"", b"x", path="/wrong")[0] == 404
