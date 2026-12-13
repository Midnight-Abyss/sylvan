"""Minimal ASGI ingress for Stripe events; no payment side effects.

Deploy this callable as an ASGI application at /webhooks/stripe. Secrets and
the durable inbox path are supplied only through the process environment.
"""
from __future__ import annotations

import json
import os

from stripe_webhook_handler import handle_stripe_webhook

_PATH = "/webhooks/stripe"
_MAX_BODY_BYTES = 1_048_576


async def stripe_webhook_asgi_app(scope, receive, send) -> None:
    if scope.get("type") != "http":
        return

    async def respond(status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    if scope.get("path") != _PATH:
        await respond(404, {"accepted": False, "error": "not_found"})
        return
    if scope.get("method") != "POST":
        await respond(405, {"accepted": False, "error": "method_not_allowed"})
        return

    headers: dict[bytes, list[bytes]] = {}
    for key, value in scope.get("headers", []):
        headers.setdefault(key.lower(), []).append(value)
    signatures = headers.get(b"stripe-signature", [])
    if len(signatures) != 1:
        await respond(400, {"accepted": False, "error": "invalid_webhook_signature"})
        return

    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            return
        if message.get("type") != "http.request":
            continue
        chunk = message.get("body", b"")
        total += len(chunk)
        if total > _MAX_BODY_BYTES:
            await respond(413, {"accepted": False, "error": "request_body_too_large"})
            return
        chunks.append(chunk)
        if not message.get("more_body", False):
            break

    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    database_path = os.environ.get("STRIPE_WEBHOOK_DATABASE", "")
    if not secret or not database_path:
        await respond(503, {"accepted": False, "error": "webhook_ingress_not_configured"})
        return

    status, payload = handle_stripe_webhook(
        b"".join(chunks),
        signatures[0].decode("latin-1"),
        secret,
        database_path,
    )
    await respond(status, payload)
