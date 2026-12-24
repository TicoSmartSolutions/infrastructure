"""In-memory idempotency for the mocked gateways and banks.

The store only lives as long as the process: restarting the container forgets
every key, which is fine for a simulator.
"""

from collections import OrderedDict
from collections.abc import Hashable
from typing import Annotated

from fastapi import Header, Path

IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9._:\-]{1,128}$"
MAX_STORED_ENTRIES = 10_000  # Bounds memory: the oldest entries are forgotten first.

IdempotencyKeyHeader = Annotated[
    str,
    Header(alias="Idempotency-Key", pattern=IDEMPOTENCY_KEY_PATTERN),
]
IdempotencyKeyPath = Annotated[str, Path(pattern=IDEMPOTENCY_KEY_PATTERN)]


class BoundedStore[ValueT]:
    """A first-in-first-out dictionary with a maximum number of entries."""

    def __init__(self, max_entries: int = MAX_STORED_ENTRIES) -> None:
        """Create an empty store.

        Args:
            max_entries (int): Entries kept before the oldest one is evicted.

        Raises:
            ValueError: If ``max_entries`` is not positive.
        """

        if max_entries < 1:
            raise ValueError("max_entries must be positive")

        self._max_entries = max_entries
        self._entries: OrderedDict[Hashable, ValueT] = OrderedDict()

    def get(self, key: Hashable) -> ValueT | None:
        """Return the stored value, or ``None`` when the key is unknown."""

        return self._entries.get(key)

    def put(self, key: Hashable, value: ValueT) -> None:
        """Store a value, evicting the oldest entry when the store is full."""

        self._entries[key] = value
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
