"""Card tokens issued by the tokenization app and checked by the card charges.

Only the token and the gateway that issued it are kept. The card number, the
CVV and the holder never reach this module.
"""

import secrets

from app.idempotency import BoundedStore

CARD_GATEWAYS = ("card-a", "card-b")
_TOKEN_RANDOM_BYTES = 16


class CardTokenRegistry:
    """Remembers which gateway issued each token."""

    def __init__(self) -> None:
        """Create an empty registry."""

        self._issuer_by_token: BoundedStore[str] = BoundedStore()

    def issue(self, gateway_id: str) -> str:
        """Issue a token that is valid only on ``gateway_id``.

        Args:
            gateway_id (str): The issuing gateway, e.g. ``card-a``.

        Returns:
            str: A token with the format ``tok_<gateway>_<random>``.

        Raises:
            ValueError: If the gateway is unknown.
        """

        if gateway_id not in CARD_GATEWAYS:
            raise ValueError(f"unknown card gateway {gateway_id!r}")

        token = f"tok_{gateway_id}_{secrets.token_urlsafe(_TOKEN_RANDOM_BYTES)}"
        self._issuer_by_token.put(token, gateway_id)

        return token

    def is_valid(self, token: str, gateway_id: str) -> bool:
        """Tell whether ``token`` was issued by ``gateway_id``."""

        return self._issuer_by_token.get(token) == gateway_id


card_tokens = CardTokenRegistry()
