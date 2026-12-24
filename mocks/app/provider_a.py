"""Provider A: debts and bills in JSON."""

from datetime import date
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.behavior import ProviderBehavior, provider_guard
from app.bills import BillRequest, BillStatus, issue_bill
from app.debts_data import debts_for_plate
from app.errors import MockError
from app.plates import normalize_plate

PROVIDER_KEY = "A"

router = APIRouter(prefix="/provider-a", tags=["provider-a"])

_Behavior = Annotated[ProviderBehavior, Depends(provider_guard(PROVIDER_KEY))]


class DebtJson(BaseModel):
    """A debt in the Provider A format."""

    type: str
    amount: float
    due_date: date


class DebtsResponseJson(BaseModel):
    """Debt query response of Provider A."""

    vehicle: str
    debts: list[DebtJson]


class BillResponseJson(BaseModel):
    """Bill response of Provider A."""

    plate: str
    status: BillStatus
    barcode: str | None
    amount: float


@router.get("/debts/{plate}", response_model=DebtsResponseJson)
async def get_debts(plate: str, _behavior: _Behavior) -> DebtsResponseJson:
    """Return the debts of a plate in JSON."""

    try:
        normalized_plate = normalize_plate(plate)
    except ValueError as error:
        raise MockError(HTTPStatus.BAD_REQUEST, "invalid_plate", str(error)) from error

    return DebtsResponseJson(
        vehicle=normalized_plate,
        debts=[
            DebtJson(type=debt.type, amount=float(debt.amount), due_date=debt.due_date)
            for debt in debts_for_plate(normalized_plate)
        ],
    )


@router.post("/bills", response_model=BillResponseJson)
async def create_bill(request: BillRequest, behavior: _Behavior) -> BillResponseJson:
    """Issue a bill for a debt and answer in JSON."""

    outcome = issue_bill(PROVIDER_KEY, request, behavior.bill_result)

    return BillResponseJson(
        plate=outcome.plate,
        status=outcome.status,
        barcode=outcome.barcode,
        amount=float(outcome.amount),
    )
