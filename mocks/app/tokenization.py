"""Card tokenization app (port 8091): the only mock the browser calls directly.

It is a separate ASGI app so that only this route is published on the host. The
card number, the CVV and the holder are validated and then dropped: they are
never stored or logged, and validation errors never echo the input.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.card_tokens import CARD_GATEWAYS, card_tokens
from app.env_config import read_env
from app.errors import error_body, register_error_handlers
from app.partners import resolve_partner

DEFAULT_FRONTEND_ORIGIN = "http://localhost:5173"
MAX_BODY_BYTES = 16 * 1024
MIN_CARD_DIGITS = 13
MAX_CARD_DIGITS = 19
MAX_HOLDER_NAME_LENGTH = 100
MAX_EXPIRY_YEAR = 2100
_LUHN_DOUBLE_THRESHOLD = 9
_CORS_MAX_AGE_SECONDS = 600

router = APIRouter(prefix="/card-gateway", tags=["card-tokenization"])


def _passes_luhn(digits: str) -> bool:
    """Check the Luhn checksum that real card numbers satisfy."""

    total = 0
    for position, character in enumerate(reversed(digits)):
        digit = int(character)
        if position % 2 == 1:
            digit *= 2
            if digit > _LUHN_DOUBLE_THRESHOLD:
                digit -= _LUHN_DOUBLE_THRESHOLD
        total += digit

    return total % 10 == 0


class CardTokenRequest(BaseModel):
    """Card data sent by the browser (unknown fields are ignored).

    ``number`` and ``cvv`` are excluded from ``repr`` so they cannot leak into a log.
    """

    number: str = Field(repr=False)
    holder_name: str = Field(min_length=1, max_length=MAX_HOLDER_NAME_LENGTH)
    expiry_month: int = Field(ge=1, le=12)
    expiry_year: int = Field(ge=2000, le=MAX_EXPIRY_YEAR)
    cvv: str = Field(pattern=r"^[0-9]{3,4}$", repr=False)

    @field_validator("number")
    @classmethod
    def _validate_number(cls, number: str) -> str:
        """Accept 13 to 19 digits (spaces and hyphens allowed) that pass the Luhn check."""

        digits = number.replace(" ", "").replace("-", "")
        if not (digits.isascii() and digits.isdigit()):
            raise ValueError("must contain only digits")

        if not MIN_CARD_DIGITS <= len(digits) <= MAX_CARD_DIGITS or not _passes_luhn(digits):
            raise ValueError("is not a valid card number")

        return digits

    @field_validator("holder_name")
    @classmethod
    def _validate_holder_name(cls, holder_name: str) -> str:
        """Reject a blank holder name."""

        if not holder_name.strip():
            raise ValueError("must not be blank")

        return holder_name.strip()

    @field_validator("expiry_year")
    @classmethod
    def _validate_not_expired(cls, expiry_year: int, info: ValidationInfo) -> int:
        """Reject a card that expired before the current month."""

        expiry_month = info.data.get("expiry_month")
        if expiry_month is None:
            return expiry_year  # The month is already reported as invalid.

        now = datetime.now(UTC)
        if (expiry_year, expiry_month) < (now.year, now.month):
            raise ValueError("card is expired")

        return expiry_year


class CardTokenResponse(BaseModel):
    """The token issued for a card."""

    token: str


@router.post("/{gateway}/tokens", status_code=HTTPStatus.CREATED, response_model=CardTokenResponse)
async def create_token(
    gateway: str, _card: CardTokenRequest, response: Response
) -> CardTokenResponse:
    """Issue a token that is valid only on this gateway.

    The card data is validated by the request model and not used afterwards.
    """

    gateway_id = resolve_partner(gateway, CARD_GATEWAYS, "card gateway")
    response.headers["Cache-Control"] = "no-store"

    return CardTokenResponse(token=card_tokens.issue(gateway_id))


def load_frontend_origin() -> str:
    """Read ``FRONTEND_ORIGIN``, the only origin allowed by CORS.

    Returns:
        str: The origin, without a trailing slash.

    Raises:
        ValueError: If the value is a wildcard or not an ``http(s)://`` origin.
    """

    origin = read_env("FRONTEND_ORIGIN", DEFAULT_FRONTEND_ORIGIN).rstrip("/")
    if not origin.startswith(("http://", "https://")):
        raise ValueError("FRONTEND_ORIGIN must be an http:// or https:// origin, not a wildcard")

    return origin


async def _handle_invalid_card_data(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Answer 422 naming only the invalid field, never the value that was sent."""

    first_location = exc.errors()[0]["loc"]
    field = next((part for part in first_location if part in CardTokenRequest.model_fields), "body")

    return JSONResponse(
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        content=error_body("invalid_request", f"Invalid card data: {field}."),
    )


async def _limit_body_size(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Refuse a body larger than ``MAX_BODY_BYTES`` before it is read."""

    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError:
        content_length = MAX_BODY_BYTES + 1

    if content_length > MAX_BODY_BYTES:
        return JSONResponse(
            status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            content=error_body("payload_too_large", "Request body is too large."),
        )

    return await call_next(request)


def create_tokenization_app() -> FastAPI:
    """Build the tokenization-only application.

    Returns:
        FastAPI: An app with ``GET /health`` and the token routes, CORS enabled
        only for ``FRONTEND_ORIGIN`` and no interactive docs.

    Raises:
        ValueError: If ``FRONTEND_ORIGIN`` is invalid.
    """

    app = FastAPI(title="Mock card tokenization", docs_url=None, redoc_url=None, openapi_url=None)
    register_error_handlers(app)
    app.add_exception_handler(
        RequestValidationError,
        _handle_invalid_card_data,  # type: ignore[arg-type]
    )

    app.include_router(router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Report that the app is up."""

        return {"status": "ok"}

    # The last middleware added is the outermost, so CORS headers also reach 413 answers.
    app.middleware("http")(_limit_body_size)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[load_frontend_origin()],
        allow_methods=["POST"],
        allow_headers=["Content-Type"],
        max_age=_CORS_MAX_AGE_SECONDS,
    )

    return app
