"""Vehicle plate validation shared by the mocked partners."""

import re

# Old format (ABC1234) and Mercosul format (ABC1D23).
_PLATE_PATTERN = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$")


def normalize_plate(raw_plate: str) -> str:
    """Normalize and validate a plate.

    Args:
        raw_plate (str): Plate as received, in any case and with optional spaces.

    Returns:
        str: The upper-case plate.

    Raises:
        ValueError: If the plate is not in the old or Mercosul format.
    """

    plate = raw_plate.strip().upper()
    if not _PLATE_PATTERN.match(plate):
        raise ValueError("plate must have the format ABC1234 or ABC1D23")

    return plate
