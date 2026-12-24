"""Error type and handlers shared by every mocked partner.

Errors follow the platform standard body: ``{"erro": {"codigo", "mensagem"}}``.
"""

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class MockError(Exception):
    """A deliberate HTTP error returned by a mocked partner."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        """Store the HTTP status and the error body fields.

        Args:
            status_code (int): HTTP status of the response.
            code (str): Stable, machine-readable error code.
            message (str): Human-readable description.
        """

        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    """Build the standard error body.

    Args:
        code (str): Stable, machine-readable error code.
        message (str): Human-readable description.

    Returns:
        dict[str, dict[str, str]]: The body to serialize as JSON.
    """

    return {"erro": {"codigo": code, "mensagem": message}}


async def _handle_mock_error(_request: Request, exc: MockError) -> JSONResponse:
    """Render a ``MockError`` with the standard error body."""

    return JSONResponse(status_code=exc.status_code, content=error_body(exc.code, exc.message))


async def _handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Render FastAPI validation failures with the standard error body."""

    first_error = exc.errors()[0]
    location = ".".join(str(part) for part in first_error["loc"])
    message = f"{location}: {first_error['msg']}"

    return JSONResponse(
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        content=error_body("invalid_request", message),
    )


def register_error_handlers(app: FastAPI) -> None:
    """Attach the shared error handlers to an application.

    Args:
        app (FastAPI): The application to configure.
    """

    app.add_exception_handler(MockError, _handle_mock_error)  # type: ignore[arg-type]
    app.add_exception_handler(
        RequestValidationError,
        _handle_validation_error,  # type: ignore[arg-type]
    )
