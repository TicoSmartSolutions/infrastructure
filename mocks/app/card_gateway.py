"""Card gateways ``card-a`` and ``card-b``: charges and lookup by idempotency key.

Behavior comes from ``MOCK_CARD_{A,B}_*`` (see the README). Tokenization is not
here: it is a separate app (``app.tokenization``) because the browser calls it.
"""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.card_tokens import CARD_GATEWAYS, card_tokens
from app.env_config import (
    DEFAULT_DELAY_MS,
    MS_PER_SECOND,
    parse_bool,
    parse_delay_ms,
    parse_enum,
)
from app.errors import MockError
from app.idempotency import BoundedStore, IdempotencyKeyHeader, IdempotencyKeyPath
from app.partners import Amount, ExternalReference, format_amount, resolve_partner, variant_key
from app.webhooks import WebhookDispatcher, WebhookEvent, get_webhook_dispatcher

MAX_INSTALLMENTS = 12
MAX_ID_LENGTH = 64
MAX_TOKEN_LENGTH = 128
DECLINE_REASON = "card_declined"
CHARGEBACK_DELAY_SECONDS = 3.0  # A chargeback shows up a little after the approval.

router = APIRouter(prefix="/card-gateway", tags=["card-gateway"])


class CardResult(StrEnum):
    """What a card gateway does with a charge."""

    APPROVE = "approve"
    DECLINE = "decline"
    TECHNICAL_FAILURE = "technical_failure"
    SLOW = "slow"


class ChargeStatus(StrEnum):
    """Status of a card charge."""

    APPROVED = "APPROVED"
    DECLINED = "DECLINED"


@dataclass(frozen=True)
class CardBehavior:
    """Behavior configured for one card gateway."""

    result: CardResult
    chargeback: bool
    delay_ms: int


@dataclass(frozen=True)
class CardCharge:
    """A charge as the gateway remembers it."""

    id: str
    status: ChargeStatus
    amount: Decimal
    installments: int
    order_id: str
    decline_reason: str | None
    external_reference: str | None = None


class CardChargeRequest(BaseModel):
    """Body of ``POST /card-gateway/{gateway}/charges`` (unknown fields are ignored)."""

    order_id: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    amount: Amount
    installments: int = Field(ge=1, le=MAX_INSTALLMENTS)
    token: str = Field(min_length=1, max_length=MAX_TOKEN_LENGTH, repr=False)
    external_reference: ExternalReference | None = None


class CardChargeResponse(BaseModel):
    """A card charge."""

    id: str
    status: ChargeStatus
    amount: str
    installments: int
    order_id: str
    decline_reason: str | None


_charges: BoundedStore[CardCharge] = BoundedStore()
_Dispatcher = Annotated[WebhookDispatcher, Depends(get_webhook_dispatcher)]


def load_card_behavior(gateway_id: str) -> CardBehavior:
    """Load the behavior of a card gateway from the environment.

    Args:
        gateway_id (str): ``card-a`` or ``card-b``.

    Returns:
        CardBehavior: The validated configuration.

    Raises:
        ValueError: If a variable has an invalid value.
    """

    prefix = f"MOCK_CARD_{variant_key(gateway_id)}"

    return CardBehavior(
        result=parse_enum(f"{prefix}_RESULT", CardResult, CardResult.APPROVE),
        chargeback=parse_bool(f"{prefix}_CHARGEBACK", default=False),
        delay_ms=parse_delay_ms(f"{prefix}_DELAY_MS", DEFAULT_DELAY_MS),
    )


def validate_card_behaviors() -> None:
    """Validate the configuration of every card gateway.

    Raises:
        ValueError: If any variable has an invalid value.
    """

    for gateway_id in CARD_GATEWAYS:
        load_card_behavior(gateway_id)


def _resolve_behavior(gateway: str) -> tuple[str, CardBehavior]:
    """Validate the gateway in the path and apply a technical failure if configured.

    Raises:
        MockError: With HTTP 404 for an unknown gateway, or 503 when the gateway
            is configured with ``technical_failure`` (it applies to every route).
    """

    gateway_id = resolve_partner(gateway, CARD_GATEWAYS, "card gateway")
    behavior = load_card_behavior(gateway_id)
    if behavior.result is CardResult.TECHNICAL_FAILURE:
        raise MockError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "gateway_unavailable",
            "Card gateway is unavailable.",
        )

    return gateway_id, behavior


def _decide_charge(request: CardChargeRequest, behavior: CardBehavior) -> CardCharge:
    """Build the charge the gateway records for a request."""

    declined = behavior.result is CardResult.DECLINE

    return CardCharge(
        id=f"ch_{uuid4().hex}",
        status=ChargeStatus.DECLINED if declined else ChargeStatus.APPROVED,
        amount=request.amount,
        installments=request.installments,
        order_id=request.order_id,
        decline_reason=DECLINE_REASON if declined else None,
        external_reference=request.external_reference,
    )


def _to_response(charge: CardCharge) -> CardChargeResponse:
    """Translate a stored charge to the response body."""

    return CardChargeResponse(
        id=charge.id,
        status=charge.status,
        amount=format_amount(charge.amount),
        installments=charge.installments,
        order_id=charge.order_id,
        decline_reason=charge.decline_reason,
    )


@router.post("/{gateway}/charges", response_model=CardChargeResponse)
async def create_charge(
    gateway: str,
    request: CardChargeRequest,
    idempotency_key: IdempotencyKeyHeader,
    dispatcher: _Dispatcher,
) -> CardChargeResponse:
    """Charge a tokenized card (``approve``, ``decline`` or ``slow``).

    The same ``Idempotency-Key`` always gets the first result back: it never
    charges again, and the chargeback webhook is scheduled only once. With
    ``slow`` the charge is recorded first and the answer is delayed, so a client
    that times out can find the charge by key.
    """

    gateway_id, behavior = _resolve_behavior(gateway)

    stored = _charges.get((gateway_id, idempotency_key))
    if stored is not None:
        return _to_response(stored)

    if not card_tokens.is_valid(request.token, gateway_id):
        raise MockError(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "invalid_token",
            "Token is unknown or was issued by another gateway.",
        )

    charge = _decide_charge(request, behavior)
    _charges.put((gateway_id, idempotency_key), charge)

    if charge.status is ChargeStatus.APPROVED and behavior.chargeback:
        dispatcher.schedule(
            gateway_id,
            WebhookEvent.CHARGEBACK,
            charge.id,
            charge.order_id,
            CHARGEBACK_DELAY_SECONDS,
            charge.external_reference,
        )

    if behavior.result is CardResult.SLOW:
        await asyncio.sleep(behavior.delay_ms / MS_PER_SECOND)

    return _to_response(charge)


@router.get("/{gateway}/charges/{idempotency_key}", response_model=CardChargeResponse)
async def get_charge(gateway: str, idempotency_key: IdempotencyKeyPath) -> CardChargeResponse:
    """Return the charge made with an idempotency key (``404`` when there is none)."""

    gateway_id, _behavior = _resolve_behavior(gateway)

    stored = _charges.get((gateway_id, idempotency_key))
    if stored is None:
        raise MockError(HTTPStatus.NOT_FOUND, "charge_not_found", "No charge for this key.")

    return _to_response(stored)
