"""Pieces shared by the payment-side mocks (gateways, antifraud and banks)."""

from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus
from typing import Annotated

from pydantic import Field

from app.bills import MAX_AMOUNT_DIGITS
from app.errors import MockError

# Positive, at most 2 decimal places. JSON numbers and strings are both accepted.
Amount = Annotated[Decimal, Field(gt=0, max_digits=MAX_AMOUNT_DIGITS, decimal_places=2)]

# Opaque correlation string the charge sends and the webhook echoes back
# (the platform uses "<protocol_id>:<trace_id>"). The gateway never parses it.
MAX_EXTERNAL_REFERENCE_LENGTH = 128
ExternalReference = Annotated[str, Field(min_length=1, max_length=MAX_EXTERNAL_REFERENCE_LENGTH)]


def format_amount(amount: Decimal) -> str:
    """Format money as a string with 2 decimal places (internal calls use strings)."""

    return f"{amount:.2f}"


def utc_now() -> datetime:
    """Return the current real time in UTC."""

    return datetime.now(UTC)


def format_timestamp(moment: datetime) -> str:
    """Format a UTC moment as ISO 8601 with a ``Z`` suffix and second precision."""

    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def resolve_partner(raw_id: str, allowed_ids: tuple[str, ...], kind: str) -> str:
    """Check that a path segment names a known partner.

    Args:
        raw_id (str): The path segment, e.g. ``card-a``.
        allowed_ids (tuple[str, ...]): The partner ids of this kind.
        kind (str): Human-readable kind, used in the error message.

    Returns:
        str: The same id, now known to be valid.

    Raises:
        MockError: With HTTP 404 when the id is unknown.
    """

    if raw_id not in allowed_ids:
        raise MockError(HTTPStatus.NOT_FOUND, "unknown_partner", f"Unknown {kind}.")

    return raw_id


def variant_key(partner_id: str) -> str:
    """Return the upper-case variant used in ``MOCK_*`` names (``card-a`` -> ``A``)."""

    return partner_id.rsplit("-", maxsplit=1)[-1].upper()
