"""Failure simulation for the debt providers, configured by environment variables.

Variables (``X`` is the provider key, ``A`` or ``B``)::

    MOCK_PROVIDER_X_FAILURE      none | slow | unavailable   (default: none)
    MOCK_PROVIDER_X_DELAY_MS     delay used by ``slow``       (default: 5000)
    MOCK_PROVIDER_X_BILL_RESULT  ok | amount_changed | already_paid (default: ok)

The variables are read on every request, so a test can change them without a
restart. ``validate_provider_behaviors`` makes the app fail fast on bad values.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus

from app.env_config import DEFAULT_DELAY_MS, MS_PER_SECOND, parse_delay_ms, parse_enum
from app.errors import MockError

PROVIDER_KEYS = ("A", "B")


class FailureMode(StrEnum):
    """How a provider misbehaves on every route."""

    NONE = "none"
    SLOW = "slow"
    UNAVAILABLE = "unavailable"


class BillResult(StrEnum):
    """What a provider reports when a bill is requested."""

    OK = "ok"
    AMOUNT_CHANGED = "amount_changed"
    ALREADY_PAID = "already_paid"


@dataclass(frozen=True)
class ProviderBehavior:
    """Behavior configured for one provider."""

    failure: FailureMode
    delay_ms: int
    bill_result: BillResult


def load_provider_behavior(provider_key: str) -> ProviderBehavior:
    """Load the behavior of a provider from the environment.

    Args:
        provider_key (str): Provider key, ``A`` or ``B``.

    Returns:
        ProviderBehavior: The validated configuration.

    Raises:
        ValueError: If the key is unknown or a variable has an invalid value.
    """

    if provider_key not in PROVIDER_KEYS:
        raise ValueError(f"unknown provider key {provider_key!r}")

    prefix = f"MOCK_PROVIDER_{provider_key}"

    return ProviderBehavior(
        failure=parse_enum(f"{prefix}_FAILURE", FailureMode, FailureMode.NONE),
        delay_ms=parse_delay_ms(f"{prefix}_DELAY_MS", DEFAULT_DELAY_MS),
        bill_result=parse_enum(f"{prefix}_BILL_RESULT", BillResult, BillResult.OK),
    )


def validate_provider_behaviors() -> None:
    """Validate the configuration of every provider.

    Raises:
        ValueError: If any variable has an invalid value.
    """

    for provider_key in PROVIDER_KEYS:
        load_provider_behavior(provider_key)


def provider_guard(provider_key: str) -> Callable[[], Awaitable[ProviderBehavior]]:
    """Create a FastAPI dependency that applies a provider's failure mode.

    Args:
        provider_key (str): Provider key, ``A`` or ``B``.

    Returns:
        Callable[[], Awaitable[ProviderBehavior]]: A dependency that applies the
        failure (delay or 503) and returns the provider behavior to the route.
    """

    async def _guard() -> ProviderBehavior:
        behavior = load_provider_behavior(provider_key)
        await apply_failure(behavior)

        return behavior

    return _guard


async def apply_failure(behavior: ProviderBehavior) -> None:
    """Apply the configured failure before the provider answers.

    Args:
        behavior (ProviderBehavior): Behavior of the provider being called.

    Raises:
        MockError: With HTTP 503 when the provider is configured as unavailable.
    """

    if behavior.failure is FailureMode.UNAVAILABLE:
        raise MockError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "provider_unavailable",
            "Provider is unavailable.",
        )

    if behavior.failure is FailureMode.SLOW:
        await asyncio.sleep(behavior.delay_ms / MS_PER_SECOND)
