"""Entrypoint of the mock partners app (port 8090, internal network only).

To add a partner, create its router module and include it in ``create_app``.
Card tokenization is a separate app (``app.tokenization``, port 8091).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import antifraud, banks, card_gateway, pix_gateway, provider_a, provider_b
from app.antifraud import validate_antifraud_behaviors
from app.banks import validate_bank_behaviors
from app.behavior import validate_provider_behaviors
from app.card_gateway import validate_card_behaviors
from app.errors import register_error_handlers
from app.pix_gateway import validate_pix_behaviors
from app.webhooks import validate_webhook_settings, webhook_dispatcher


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Fail fast when a ``MOCK_*`` variable has an invalid value; stop webhooks on exit."""

    validate_provider_behaviors()
    validate_card_behaviors()
    validate_pix_behaviors()
    validate_antifraud_behaviors()
    validate_bank_behaviors()
    validate_webhook_settings()
    try:
        yield
    finally:
        await webhook_dispatcher.aclose()


def create_app() -> FastAPI:
    """Build the mock partners application.

    Returns:
        FastAPI: The configured application.
    """

    app = FastAPI(title="Mock providers", lifespan=_lifespan)
    register_error_handlers(app)

    app.include_router(provider_a.router)
    app.include_router(provider_b.router)
    app.include_router(card_gateway.router)
    app.include_router(pix_gateway.router)
    app.include_router(antifraud.router)
    app.include_router(banks.router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Report that the app is up."""

        return {"status": "ok"}

    return app


app = create_app()
