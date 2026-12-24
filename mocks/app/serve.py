"""Container entrypoint: runs both mock apps in one process.

- ``8090``: every partner (providers, gateways, antifraud, banks), internal network only.
- ``8091``: card tokenization only, published on ``127.0.0.1`` for the browser.

One process keeps the card tokens in memory, shared by both apps. Run it with
``python -m app.serve``.
"""

import asyncio
import logging
import signal
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn

from app.main import app as partners_app
from app.tokenization import create_tokenization_app

HOST = "0.0.0.0"  # Inside a container; the compose file decides what is published.
PARTNERS_PORT = 8090
TOKENIZATION_PORT = 8091
_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)


class _EmbeddedServer(uvicorn.Server):
    """A uvicorn server that leaves signal handling to the launcher.

    Two servers cannot both own the process signals, so ``main`` installs one
    handler that asks both of them to stop.
    """

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Skip uvicorn's own signal handling."""

        yield


def _build_server(app: object, port: int) -> _EmbeddedServer:
    """Create a server for an ASGI app."""

    return _EmbeddedServer(uvicorn.Config(app, host=HOST, port=port, log_level="info"))


async def _serve() -> None:
    """Run both servers until a stop signal arrives or one of them fails."""

    servers = [
        _build_server(partners_app, PARTNERS_PORT),
        _build_server(create_tokenization_app(), TOKENIZATION_PORT),
    ]

    def _request_stop() -> None:
        for server in servers:
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for stop_signal in _STOP_SIGNALS:
        loop.add_signal_handler(stop_signal, _request_stop)

    async with asyncio.TaskGroup() as group:
        for server in servers:
            group.create_task(server.serve())


def main() -> None:
    """Configure logging and run both apps."""

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
