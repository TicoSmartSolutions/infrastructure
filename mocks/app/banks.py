"""Settlement banks ``bank-a`` and ``bank-b``: status, payments and lookup by key.

Behavior comes from ``MOCK_BANK_{A,B}_*`` (see the README). The ``out_of_hours``
mode is a closing window: it starts at the first call and the bank reopens
``REOPEN_SECONDS`` later, so a rescheduled payment can succeed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from http import HTTPStatus
from uuid import uuid4

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.env_config import parse_enum, parse_int
from app.errors import MockError
from app.idempotency import BoundedStore, IdempotencyKeyHeader, IdempotencyKeyPath
from app.partners import (
    Amount,
    format_amount,
    format_timestamp,
    resolve_partner,
    utc_now,
    variant_key,
)

BANKS = ("bank-a", "bank-b")
DEFAULT_REOPEN_SECONDS = 60
MAX_REOPEN_SECONDS = 86_400
BARCODE_PATTERN = r"^[0-9]{44,48}$"

router = APIRouter(prefix="/banks", tags=["banks"])


class BankResult(StrEnum):
    """How a bank behaves."""

    PAY = "pay"
    OUT_OF_HOURS = "out_of_hours"
    NO_BALANCE = "no_balance"
    DISABLED = "disabled"
    DEFINITIVE_ERROR = "definitive_error"


@dataclass(frozen=True)
class BankBehavior:
    """Behavior configured for one bank."""

    result: BankResult
    reopen_seconds: int


@dataclass(frozen=True)
class BankState:
    """What ``GET /banks/{bank}/status`` reports."""

    open: bool
    next_open_at: datetime | None
    active: bool
    has_balance: bool


@dataclass(frozen=True)
class BankPayment:
    """A payment the bank accepted."""

    payment_id: str
    amount: Decimal
    barcode: str
    receipt: str
    paid_at: datetime


class BankStatusResponse(BaseModel):
    """Body of ``GET /banks/{bank}/status``."""

    open: bool
    next_open_at: str | None
    active: bool
    has_balance: bool


class BankPaymentRequest(BaseModel):
    """Body of ``POST /banks/{bank}/payments`` (unknown fields are ignored)."""

    amount: Amount
    barcode: str = Field(pattern=BARCODE_PATTERN)


class BankPaymentResponse(BaseModel):
    """A payment the bank accepted."""

    payment_id: str
    status: str
    receipt: str
    amount: str
    barcode: str
    paid_at: str


_PAID_STATUS = "PAID"
_payments: BoundedStore[BankPayment] = BoundedStore()
_closure_ends_at: dict[str, datetime] = {}


def load_bank_behavior(bank_id: str) -> BankBehavior:
    """Load the behavior of a bank from the environment.

    Args:
        bank_id (str): ``bank-a`` or ``bank-b``.

    Returns:
        BankBehavior: The validated configuration.

    Raises:
        ValueError: If a variable has an invalid value.
    """

    prefix = f"MOCK_BANK_{variant_key(bank_id)}"

    return BankBehavior(
        result=parse_enum(f"{prefix}_RESULT", BankResult, BankResult.PAY),
        reopen_seconds=parse_int(
            f"{prefix}_REOPEN_SECONDS", DEFAULT_REOPEN_SECONDS, 0, MAX_REOPEN_SECONDS
        ),
    )


def validate_bank_behaviors() -> None:
    """Validate the configuration of every bank.

    Raises:
        ValueError: If any variable has an invalid value.
    """

    for bank_id in BANKS:
        load_bank_behavior(bank_id)


def _closure_end(bank_id: str, behavior: BankBehavior, now: datetime) -> datetime | None:
    """Return when the closing window ends, or ``None`` when the bank is open.

    The window starts at the first call in ``out_of_hours`` mode. Once it has
    passed, the bank stays open until the mode changes and comes back.
    """

    if behavior.result is not BankResult.OUT_OF_HOURS:
        _closure_ends_at.pop(bank_id, None)
        return None

    ends_at = _closure_ends_at.setdefault(bank_id, now + timedelta(seconds=behavior.reopen_seconds))

    return ends_at if now < ends_at else None


def _current_state(bank_id: str, behavior: BankBehavior, now: datetime) -> BankState:
    """Compute the bank status at ``now``."""

    closure_end = _closure_end(bank_id, behavior, now)

    return BankState(
        open=closure_end is None,
        next_open_at=closure_end,
        active=behavior.result is not BankResult.DISABLED,
        has_balance=behavior.result is not BankResult.NO_BALANCE,
    )


def _raise_if_refused(state: BankState, behavior: BankBehavior) -> None:
    """Refuse a payment the bank cannot make.

    Raises:
        MockError: ``409`` (``bank_closed``, ``bank_disabled`` or
            ``insufficient_balance``, worth retrying later) or ``422``
            (``payment_rejected``, a definitive refusal).
    """

    if not state.open:
        raise MockError(HTTPStatus.CONFLICT, "bank_closed", "Bank is out of hours.")

    if not state.active:
        raise MockError(HTTPStatus.CONFLICT, "bank_disabled", "Bank is disabled.")

    if not state.has_balance:
        raise MockError(HTTPStatus.CONFLICT, "insufficient_balance", "Bank has no balance.")

    if behavior.result is BankResult.DEFINITIVE_ERROR:
        raise MockError(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "payment_rejected",
            "Bank rejected the payment definitively.",
        )


def _to_response(payment: BankPayment) -> BankPaymentResponse:
    """Translate a stored payment to the response body."""

    return BankPaymentResponse(
        payment_id=payment.payment_id,
        status=_PAID_STATUS,
        receipt=payment.receipt,
        amount=format_amount(payment.amount),
        barcode=payment.barcode,
        paid_at=format_timestamp(payment.paid_at),
    )


@router.get("/{bank}/status", response_model=BankStatusResponse)
async def get_status(bank: str) -> BankStatusResponse:
    """Report whether the bank is open, active and has balance."""

    bank_id = resolve_partner(bank, BANKS, "bank")
    state = _current_state(bank_id, load_bank_behavior(bank_id), utc_now())

    return BankStatusResponse(
        open=state.open,
        next_open_at=format_timestamp(state.next_open_at) if state.next_open_at else None,
        active=state.active,
        has_balance=state.has_balance,
    )


@router.post("/{bank}/payments", response_model=BankPaymentResponse)
async def create_payment(
    bank: str, request: BankPaymentRequest, idempotency_key: IdempotencyKeyHeader
) -> BankPaymentResponse:
    """Pay a bill.

    The same ``Idempotency-Key`` always gets the first payment back and never
    pays twice. A refused payment is not stored, so the key can be used again.
    """

    bank_id = resolve_partner(bank, BANKS, "bank")

    stored = _payments.get((bank_id, idempotency_key))
    if stored is not None:
        return _to_response(stored)

    now = utc_now()
    behavior = load_bank_behavior(bank_id)
    _raise_if_refused(_current_state(bank_id, behavior, now), behavior)

    payment = BankPayment(
        payment_id=f"pay_{uuid4().hex}",
        amount=request.amount,
        barcode=request.barcode,
        receipt=f"RCP-{variant_key(bank_id)}-{uuid4().hex[:12].upper()}",
        paid_at=now,
    )
    _payments.put((bank_id, idempotency_key), payment)

    return _to_response(payment)


@router.get("/{bank}/payments/{idempotency_key}", response_model=BankPaymentResponse)
async def get_payment(bank: str, idempotency_key: IdempotencyKeyPath) -> BankPaymentResponse:
    """Return the payment made with an idempotency key (``404`` when there is none)."""

    bank_id = resolve_partner(bank, BANKS, "bank")

    stored = _payments.get((bank_id, idempotency_key))
    if stored is None:
        raise MockError(HTTPStatus.NOT_FOUND, "payment_not_found", "No payment for this key.")

    return _to_response(stored)
