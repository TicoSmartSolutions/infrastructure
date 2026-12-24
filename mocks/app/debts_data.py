"""Sample debts returned by the debt providers (data from ``task.pdf``)."""

import json
import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

DATA_DIR_ENV = "MOCK_DATA_DIR"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEBTS_FILE_NAME = "debts.json"

# The plate that has no debts, to exercise the "nothing found" flow.
NO_DEBTS_PLATE = "ZZZ0000"


@dataclass(frozen=True)
class Debt:
    """A debt as the providers know it."""

    type: str
    amount: Decimal
    due_date: date


@lru_cache(maxsize=1)
def _load_sample_debts() -> tuple[Debt, ...]:
    """Read the sample debts file once."""

    data_dir = Path(os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)
    with (data_dir / DEBTS_FILE_NAME).open(encoding="utf-8") as debts_file:
        raw_debts = json.load(debts_file)["debts"]

    return tuple(
        Debt(
            type=raw["type"],
            amount=Decimal(raw["amount"]),
            due_date=date.fromisoformat(raw["due_date"]),
        )
        for raw in raw_debts
    )


def debts_for_plate(plate: str) -> tuple[Debt, ...]:
    """Return the debts of a plate.

    Args:
        plate (str): A valid, normalized plate.

    Returns:
        tuple[Debt, ...]: The sample debts, or an empty tuple for ``ZZZ0000``.
    """

    if plate == NO_DEBTS_PLATE:
        return ()

    return _load_sample_debts()
