"""Helpers to read and validate the ``MOCK_*`` environment variables.

Every partner module (providers, gateways, antifraud, banks) reads its behavior
from the environment on each request, so a test can change it without a restart.
An empty variable counts as unset; an invalid value raises ``ValueError``, which
the app lifespan turns into a failure on startup.
"""

import os
from enum import StrEnum

DEFAULT_DELAY_MS = 5000  # Above the client timeouts, so the client gives up first.
MAX_DELAY_MS = 300_000  # Upper bound so a typo cannot hang a worker for hours.
MS_PER_SECOND = 1000


def read_env(name: str, default: str) -> str:
    """Read an environment variable, treating an empty value as unset.

    Args:
        name (str): Variable name.
        default (str): Value used when the variable is missing or empty.

    Returns:
        str: The trimmed value, or ``default``.
    """

    value = os.environ.get(name, "").strip()

    return value or default


def parse_int(name: str, default: int, minimum: int, maximum: int) -> int:
    """Read an integer variable and check its range.

    Args:
        name (str): Variable name.
        default (int): Value used when the variable is missing or empty.
        minimum (int): Smallest accepted value.
        maximum (int): Largest accepted value.

    Returns:
        int: The validated value.

    Raises:
        ValueError: If the value is not an integer or is out of range.
    """

    raw_value = read_env(name, str(default))
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer, got {raw_value!r}") from error

    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")

    return value


def parse_delay_ms(name: str, default: int = DEFAULT_DELAY_MS) -> int:
    """Read a delay variable in milliseconds.

    Args:
        name (str): Variable name.
        default (int): Value used when the variable is missing or empty.

    Returns:
        int: The delay, from ``0`` to ``MAX_DELAY_MS``.

    Raises:
        ValueError: If the value is not an integer or is out of range.
    """

    return parse_int(name, default, 0, MAX_DELAY_MS)


def parse_enum[EnumT: StrEnum](name: str, enum_type: type[EnumT], default: EnumT) -> EnumT:
    """Read an enum variable (case-insensitive).

    Args:
        name (str): Variable name.
        enum_type (type[EnumT]): The ``StrEnum`` with the accepted values.
        default (EnumT): Value used when the variable is missing or empty.

    Returns:
        EnumT: The matching member.

    Raises:
        ValueError: If the value is not one of the enum values.
    """

    raw_value = read_env(name, default.value).lower()
    try:
        return enum_type(raw_value)
    except ValueError as error:
        allowed = "|".join(member.value for member in enum_type)
        raise ValueError(f"{name} must be one of {allowed}, got {raw_value!r}") from error


def parse_bool(name: str, default: bool) -> bool:
    """Read a ``true`` / ``false`` variable (case-insensitive).

    Args:
        name (str): Variable name.
        default (bool): Value used when the variable is missing or empty.

    Returns:
        bool: The parsed value.

    Raises:
        ValueError: If the value is neither ``true`` nor ``false``.
    """

    raw_value = read_env(name, str(default).lower()).lower()
    if raw_value not in ("true", "false"):
        raise ValueError(f"{name} must be one of true|false, got {raw_value!r}")

    return raw_value == "true"
