"""PIX gateways ``pix-a`` and ``pix-b``: charges and lookup by idempotency key.

Behavior comes from ``MOCK_PIX_{A,B}_*`` (see the README). A confirmed charge
calls the ``PAID`` webhook after ``CONFIRM_DELAY_MS``, like a real gateway.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.env_config import MS_PER_SECOND, parse_delay_ms, parse_enum
from app.errors import MockError
from app.idempotency import BoundedStore, IdempotencyKeyHeader, IdempotencyKeyPath
from app.partners import (
    Amount,
    ExternalReference,
    format_amount,
    format_timestamp,
    resolve_partner,
    utc_now,
    variant_key,
)
from app.webhooks import WebhookDispatcher, WebhookEvent, get_webhook_dispatcher

PIX_GATEWAYS = ("pix-a", "pix-b")
DEFAULT_CONFIRM_DELAY_MS = 3000
MAX_ID_LENGTH = 64
PIX_VALIDITY = timedelta(minutes=30)  # Same as the order expiry.

router = APIRouter(prefix="/pix-gateway", tags=["pix-gateway"])


class PixResult(StrEnum):
    """What a PIX gateway does with a charge."""

    CONFIRM = "confirm"
    NEVER_CONFIRM = "never_confirm"
    TECHNICAL_FAILURE = "technical_failure"


class PixStatus(StrEnum):
    """Status of a PIX charge."""

    PENDING = "PENDING"
    PAID = "PAID"


@dataclass(frozen=True)
class PixBehavior:
    """Behavior configured for one PIX gateway."""

    result: PixResult
    confirm_delay_ms: int


@dataclass(frozen=True)
class PixCharge:
    """A PIX charge as the gateway remembers it.

    ``confirms_at`` is when the payer "pays"; it is ``None`` when the gateway
    never confirms. The status is derived from it, so it needs no timer.
    """

    id: str
    amount: Decimal
    order_id: str
    pix_code: str
    expires_at: datetime
    confirms_at: datetime | None
    external_reference: str | None = None

    def status(self, now: datetime) -> PixStatus:
        """Return ``PAID`` once the confirmation time has passed."""

        if self.confirms_at is not None and now >= self.confirms_at:
            return PixStatus.PAID

        return PixStatus.PENDING


class PixChargeRequest(BaseModel):
    """Body of ``POST /pix-gateway/{gateway}/charges`` (unknown fields are ignored)."""

    order_id: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    amount: Amount
    external_reference: ExternalReference | None = None


class PixChargeResponse(BaseModel):
    """A PIX charge."""

    id: str
    status: PixStatus
    amount: str
    order_id: str
    pix_code: str
    expires_at: str


_charges: BoundedStore[PixCharge] = BoundedStore()
_Dispatcher = Annotated[WebhookDispatcher, Depends(get_webhook_dispatcher)]


def load_pix_behavior(gateway_id: str) -> PixBehavior:
    """Load the behavior of a PIX gateway from the environment.

    Args:
        gateway_id (str): ``pix-a`` or ``pix-b``.

    Returns:
        PixBehavior: The validated configuration.

    Raises:
        ValueError: If a variable has an invalid value.
    """

    prefix = f"MOCK_PIX_{variant_key(gateway_id)}"

    return PixBehavior(
        result=parse_enum(f"{prefix}_RESULT", PixResult, PixResult.CONFIRM),
        confirm_delay_ms=parse_delay_ms(f"{prefix}_CONFIRM_DELAY_MS", DEFAULT_CONFIRM_DELAY_MS),
    )


def validate_pix_behaviors() -> None:
    """Validate the configuration of every PIX gateway.

    Raises:
        ValueError: If any variable has an invalid value.
    """

    for gateway_id in PIX_GATEWAYS:
        load_pix_behavior(gateway_id)


def _resolve_behavior(gateway: str) -> tuple[str, PixBehavior]:
    """Validate the gateway in the path and apply a technical failure if configured.

    Raises:
        MockError: With HTTP 404 for an unknown gateway, or 503 when the gateway
            is configured with ``technical_failure`` (it applies to every route).
    """

    gateway_id = resolve_partner(gateway, PIX_GATEWAYS, "PIX gateway")
    behavior = load_pix_behavior(gateway_id)
    if behavior.result is PixResult.TECHNICAL_FAILURE:
        raise MockError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "gateway_unavailable",
            "PIX gateway is unavailable.",
        )

    return gateway_id, behavior


def _new_charge(request: PixChargeRequest, behavior: PixBehavior, now: datetime) -> PixCharge:
    """Build the PIX charge the gateway records for a request."""

    payment_id = f"pix_{uuid4().hex}"
    confirms_at = None
    if behavior.result is PixResult.CONFIRM:
        confirms_at = now + timedelta(milliseconds=behavior.confirm_delay_ms)

    return PixCharge(
        id=payment_id,
        amount=request.amount,
        order_id=request.order_id,
        # Opaque "copy and paste" string. It looks like a PIX payload but is fake.
        pix_code=f"00020126mockpix{payment_id}520400005303986540{request.amount:.2f}5802BR",
        expires_at=now + PIX_VALIDITY,
        confirms_at=confirms_at,
        external_reference=request.external_reference,
    )


def _to_response(charge: PixCharge) -> PixChargeResponse:
    """Translate a stored charge to the response body."""

    return PixChargeResponse(
        id=charge.id,
        status=charge.status(utc_now()),
        amount=format_amount(charge.amount),
        order_id=charge.order_id,
        pix_code=charge.pix_code,
        expires_at=format_timestamp(charge.expires_at),
    )


@router.post("/{gateway}/charges", response_model=PixChargeResponse)
async def create_charge(
    gateway: str,
    request: PixChargeRequest,
    idempotency_key: IdempotencyKeyHeader,
    dispatcher: _Dispatcher,
) -> PixChargeResponse:
    """Create a PIX charge (``PENDING``) and schedule the ``PAID`` webhook.

    The same ``Idempotency-Key`` always gets the first charge back and never
    schedules a second webhook. ``never_confirm`` leaves the charge ``PENDING``
    forever.
    """

    gateway_id, behavior = _resolve_behavior(gateway)

    stored = _charges.get((gateway_id, idempotency_key))
    if stored is not None:
        return _to_response(stored)

    charge = _new_charge(request, behavior, utc_now())
    _charges.put((gateway_id, idempotency_key), charge)

    if charge.confirms_at is not None:
        dispatcher.schedule(
            gateway_id,
            WebhookEvent.PAID,
            charge.id,
            charge.order_id,
            behavior.confirm_delay_ms / MS_PER_SECOND,
            charge.external_reference,
        )

    return _to_response(charge)


@router.get("/{gateway}/charges/{idempotency_key}", response_model=PixChargeResponse)
async def get_charge(gateway: str, idempotency_key: IdempotencyKeyPath) -> PixChargeResponse:
    """Return the PIX charge made with an idempotency key (``404`` when there is none)."""

    gateway_id, _behavior = _resolve_behavior(gateway)

    stored = _charges.get((gateway_id, idempotency_key))
    if stored is None:
        raise MockError(HTTPStatus.NOT_FOUND, "charge_not_found", "No charge for this key.")

    return _to_response(stored)
