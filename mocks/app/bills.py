"""Bill issuing shared by Provider A and Provider B.

Both providers answer the same question in different formats, so the decision
(issued, amount changed or already paid) lives here and the routers only
translate it to JSON or XML.
"""

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from app.behavior import BillResult
from app.plates import normalize_plate

CENTS = Decimal("0.01")
AMOUNT_CHANGE_FACTOR = Decimal("1.10")  # The provider reports a debt 10% higher.
BARCODE_LENGTH = 44
MAX_DEBT_TYPE_LENGTH = 30
MAX_AMOUNT_DIGITS = 12


class BillStatus(StrEnum):
    """Outcome of a bill request, identical for both providers."""

    ISSUED = "ISSUED"
    AMOUNT_CHANGED = "AMOUNT_CHANGED"
    ALREADY_PAID = "ALREADY_PAID"


class BillDebt(BaseModel):
    """The debt a bill is requested for."""

    type: str = Field(min_length=1, max_length=MAX_DEBT_TYPE_LENGTH)
    original_amount: Decimal = Field(gt=0, max_digits=MAX_AMOUNT_DIGITS, decimal_places=2)
    updated_amount: Decimal = Field(gt=0, max_digits=MAX_AMOUNT_DIGITS, decimal_places=2)
    due_date: date


class BillRequest(BaseModel):
    """A bill request, already normalized from JSON or XML."""

    plate: str
    debt: BillDebt

    @field_validator("plate")
    @classmethod
    def _normalize_plate(cls, plate: str) -> str:
        """Validate and upper-case the plate."""

        return normalize_plate(plate)


@dataclass(frozen=True)
class BillOutcome:
    """What the provider answers for a bill request."""

    plate: str
    status: BillStatus
    amount: Decimal
    barcode: str | None


def _build_barcode(provider_code: str, request: BillRequest) -> str:
    """Build a deterministic fake barcode: the same debt always gets the same one."""

    debt = request.debt
    seed = f"{provider_code}|{request.plate}|{debt.type}|{debt.updated_amount}|{debt.due_date}"
    digits = str(int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16))

    return digits.zfill(BARCODE_LENGTH)[:BARCODE_LENGTH]


def _current_provider_amount(updated_amount: Decimal) -> Decimal:
    """Return the value the provider holds when it disagrees with the request."""

    return (updated_amount * AMOUNT_CHANGE_FACTOR).quantize(CENTS, rounding=ROUND_HALF_UP)


def issue_bill(provider_code: str, request: BillRequest, result: BillResult) -> BillOutcome:
    """Decide the outcome of a bill request.

    Args:
        provider_code (str): Provider key (``A`` or ``B``), used to seed the barcode.
        request (BillRequest): The normalized bill request.
        result (BillResult): The result configured for the provider.

    Returns:
        BillOutcome: ``ISSUED`` with a barcode and the requested (updated) amount;
        ``AMOUNT_CHANGED`` with the provider's current amount (updated amount
        plus 10%) and no barcode; or ``ALREADY_PAID`` with the requested
        (updated) amount and no barcode.
    """

    # Bills are issued at the updated amount (with interest), not the original one.
    requested_amount = request.debt.updated_amount

    if result is BillResult.AMOUNT_CHANGED:
        return BillOutcome(
            plate=request.plate,
            status=BillStatus.AMOUNT_CHANGED,
            amount=_current_provider_amount(requested_amount),
            barcode=None,
        )

    if result is BillResult.ALREADY_PAID:
        return BillOutcome(
            plate=request.plate,
            status=BillStatus.ALREADY_PAID,
            amount=requested_amount,
            barcode=None,
        )

    return BillOutcome(
        plate=request.plate,
        status=BillStatus.ISSUED,
        amount=requested_amount,
        barcode=_build_barcode(provider_code, request),
    )
