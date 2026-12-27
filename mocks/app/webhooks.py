"""Signed webhooks sent by the mocked card and PIX gateways.

The target is ``{WEBHOOK_BASE_URL}/webhooks/{gateway}`` and the body is JSON::

    {"event": "PAID" | "CHARGEBACK", "payment_id": "...", "order_id": "...",
     "external_reference": "...", "occurred_at": "..."}

``external_reference`` is the opaque string the charge sent; it is left out when the
charge did not send one. It is part of the body, so the signature covers it.

Headers: ``X-Timestamp`` (Unix epoch seconds) and ``X-Signature``, the lowercase hex
HMAC-SHA256 of ``"<timestamp>." + raw body bytes`` with the secret
``WEBHOOK_SECRET_{CARD,PIX}_{A,B}`` of the gateway. Delivery is retried when the
target is down, and every attempt is signed again with a fresh timestamp.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Coroutine
from enum import StrEnum
from typing import Any

import httpx

from app.env_config import read_env
from app.partners import format_timestamp, utc_now

logger = logging.getLogger(__name__)

WEBHOOK_BASE_URL_ENV = "WEBHOOK_BASE_URL"
WEBHOOK_SECRET_PREFIX = "WEBHOOK_SECRET_"
TIMESTAMP_HEADER = "X-Timestamp"
SIGNATURE_HEADER = "X-Signature"

MAX_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)  # Waits between attempts 1-2, 2-3, ...
REQUEST_TIMEOUT_SECONDS = 5.0
_RETRYABLE_CLIENT_ERRORS = frozenset({408, 429})
_SERVER_ERROR_MIN_STATUS = 500
_SUCCESS_MIN_STATUS = 200
_SUCCESS_MAX_STATUS = 299


class WebhookEvent(StrEnum):
    """Events a mocked gateway reports."""

    PAID = "PAID"
    CHARGEBACK = "CHARGEBACK"


class _Delivery(StrEnum):
    """Result of one delivery attempt."""

    DELIVERED = "delivered"
    RETRY = "retry"
    REJECTED = "rejected"


def sign_webhook(secret: str, timestamp: str, body: bytes) -> str:
    """Sign a webhook.

    Args:
        secret (str): The gateway secret.
        timestamp (str): Unix epoch seconds, as sent in ``X-Timestamp``.
        body (bytes): The raw body, exactly as sent.

    Returns:
        str: Lowercase hex HMAC-SHA256 of ``"<timestamp>." + body``.
    """

    message = timestamp.encode("ascii") + b"." + body

    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def validate_webhook_settings() -> None:
    """Check ``WEBHOOK_BASE_URL`` when it is set.

    Raises:
        ValueError: If the URL is not an ``http://`` or ``https://`` address.
    """

    base_url = read_env(WEBHOOK_BASE_URL_ENV, "")
    if base_url and not base_url.startswith(("http://", "https://")):
        raise ValueError(f"{WEBHOOK_BASE_URL_ENV} must start with http:// or https://")


def _classify(status_code: int) -> _Delivery:
    """Decide what an HTTP status means for the delivery."""

    if _SUCCESS_MIN_STATUS <= status_code <= _SUCCESS_MAX_STATUS:
        return _Delivery.DELIVERED

    if status_code >= _SERVER_ERROR_MIN_STATUS or status_code in _RETRYABLE_CLIENT_ERRORS:
        return _Delivery.RETRY

    return _Delivery.REJECTED


class WebhookDispatcher:
    """Schedules webhook deliveries in the background and retries them."""

    def __init__(self) -> None:
        """Create a dispatcher with no pending delivery."""

        self._tasks: set[asyncio.Task[None]] = set()

    def schedule(
        self,
        gateway_id: str,
        event: WebhookEvent,
        payment_id: str,
        order_id: str,
        delay_seconds: float,
        external_reference: str | None = None,
    ) -> None:
        """Send a webhook after a delay, without blocking the caller.

        Args:
            gateway_id (str): The sending gateway, e.g. ``pix-a``. It is the
                ``{gateway}`` of the target path and selects the secret.
            event (WebhookEvent): The reported event.
            payment_id (str): The id of the payment at the gateway.
            order_id (str): The id of the order the charge belongs to.
            delay_seconds (float): Wait before the first attempt.
            external_reference (str | None): The reference sent in the charge,
                echoed in the body. ``None`` omits the field.
        """

        payload = {
            "event": event.value,
            "payment_id": payment_id,
            "order_id": order_id,
            "occurred_at": format_timestamp(utc_now()),
        }
        if external_reference is not None:
            payload["external_reference"] = external_reference

        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        self._spawn(self._deliver_after(gateway_id, event, body, delay_seconds))

    async def aclose(self) -> None:
        """Cancel every pending delivery (used when the app shuts down)."""

        pending = list(self._tasks)
        for task in pending:
            task.cancel()

        await asyncio.gather(*pending, return_exceptions=True)

    def _spawn(self, coroutine: Coroutine[Any, Any, None]) -> None:
        """Run a coroutine in the background, keeping a reference until it ends."""

        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver_after(
        self, gateway_id: str, event: WebhookEvent, body: bytes, delay_seconds: float
    ) -> None:
        """Wait, then deliver. Never raises: a background task has no caller to tell."""

        try:
            await asyncio.sleep(delay_seconds)
            await self._deliver(gateway_id, event, body)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("webhook delivery crashed", extra={"gateway": gateway_id})

    async def _deliver(self, gateway_id: str, event: WebhookEvent, body: bytes) -> None:
        """Try to deliver a webhook up to ``MAX_ATTEMPTS`` times."""

        base_url = read_env(WEBHOOK_BASE_URL_ENV, "").rstrip("/")
        secret = read_env(f"{WEBHOOK_SECRET_PREFIX}{gateway_id.upper().replace('-', '_')}", "")
        if not base_url or not secret:
            logger.warning(
                "webhook skipped: WEBHOOK_BASE_URL or the gateway secret is not set",
                extra={"gateway": gateway_id, "event": event.value},
            )
            return

        url = f"{base_url}/webhooks/{gateway_id}"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            outcome = await self._post_once(url, secret, body, gateway_id, event, attempt)
            if outcome is not _Delivery.RETRY:
                return

            if attempt < MAX_ATTEMPTS:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])

        logger.error(
            "webhook given up after %d attempts",
            MAX_ATTEMPTS,
            extra={"gateway": gateway_id, "event": event.value},
        )

    async def _post_once(
        self,
        url: str,
        secret: str,
        body: bytes,
        gateway_id: str,
        event: WebhookEvent,
        attempt: int,
    ) -> _Delivery:
        """Send one signed request and classify the answer."""

        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            TIMESTAMP_HEADER: timestamp,
            SIGNATURE_HEADER: sign_webhook(secret, timestamp, body),
        }
        log_context = {"gateway": gateway_id, "event": event.value, "attempt": attempt}

        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                response = await client.post(url, content=body, headers=headers)
        except httpx.HTTPError as error:
            logger.warning("webhook attempt failed: %s", type(error).__name__, extra=log_context)
            return _Delivery.RETRY

        outcome = _classify(response.status_code)
        logger.info(
            "webhook attempt answered with status %d", response.status_code, extra=log_context
        )

        return outcome


webhook_dispatcher = WebhookDispatcher()


def get_webhook_dispatcher() -> WebhookDispatcher:
    """FastAPI dependency that returns the dispatcher (override it in tests)."""

    return webhook_dispatcher
