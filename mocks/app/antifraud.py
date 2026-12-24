"""Antifraud engines ``primary`` and ``secondary``.

The decision comes from ``MOCK_ANTIFRAUD_{PRIMARY,SECONDARY}_RESULT``.
"""

from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.env_config import parse_enum
from app.partners import Amount, resolve_partner, variant_key

ANTIFRAUD_ENGINES = ("primary", "secondary")
MAX_ID_LENGTH = 64

router = APIRouter(prefix="/antifraud", tags=["antifraud"])


class AntifraudResult(StrEnum):
    """What an engine decides. The response ``decision`` is the upper-case name."""

    APPROVE = "approve"
    DENY = "deny"
    REVIEW = "review"


_REASONS: dict[AntifraudResult, str | None] = {
    AntifraudResult.APPROVE: None,
    AntifraudResult.DENY: "fraud_suspected",
    AntifraudResult.REVIEW: "manual_review_required",
}


@dataclass(frozen=True)
class AntifraudBehavior:
    """Behavior configured for one engine."""

    result: AntifraudResult


class AnalysisRequest(BaseModel):
    """Body of ``POST /antifraud/{engine}/analyses`` (unknown fields are ignored)."""

    order_id: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    amount: Amount
    method: str | None = Field(default=None, max_length=MAX_ID_LENGTH)


class AnalysisResponse(BaseModel):
    """The decision of an engine."""

    analysis_id: str
    decision: str
    reason: str | None


def load_antifraud_behavior(engine_id: str) -> AntifraudBehavior:
    """Load the behavior of an engine from the environment.

    Args:
        engine_id (str): ``primary`` or ``secondary``.

    Returns:
        AntifraudBehavior: The validated configuration.

    Raises:
        ValueError: If the variable has an invalid value.
    """

    name = f"MOCK_ANTIFRAUD_{variant_key(engine_id)}_RESULT"

    return AntifraudBehavior(result=parse_enum(name, AntifraudResult, AntifraudResult.APPROVE))


def validate_antifraud_behaviors() -> None:
    """Validate the configuration of every engine.

    Raises:
        ValueError: If any variable has an invalid value.
    """

    for engine_id in ANTIFRAUD_ENGINES:
        load_antifraud_behavior(engine_id)


@router.post("/{engine}/analyses", response_model=AnalysisResponse)
async def create_analysis(engine: str, _request: AnalysisRequest) -> AnalysisResponse:
    """Analyze an order and answer ``APPROVE``, ``DENY`` or ``REVIEW``."""

    engine_id = resolve_partner(engine, ANTIFRAUD_ENGINES, "antifraud engine")
    result = load_antifraud_behavior(engine_id).result

    return AnalysisResponse(
        analysis_id=f"af_{uuid4().hex}",
        decision=result.name,
        reason=_REASONS[result],
    )
