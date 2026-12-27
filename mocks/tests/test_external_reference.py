"""``external_reference`` goes from the charge to the signed webhook body."""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import webhooks
from app.card_tokens import card_tokens
from app.main import create_app
from app.webhooks import WebhookDispatcher, WebhookEvent, get_webhook_dispatcher, sign_webhook

PROTOCOL_ID = "8e46416c-12fb-43e5-9e88-cf723cd3bda8"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
EXTERNAL_REFERENCE = f"{PROTOCOL_ID}:{TRACE_ID}"
SECRET = "test-secret"


@dataclass
class _ScheduledWebhook:
    """The arguments of one ``schedule`` call."""

    event: WebhookEvent
    payment_id: str
    order_id: str
    external_reference: str | None


@dataclass
class _FakeDispatcher:
    """Records the webhooks the gateways schedule."""

    scheduled: list[_ScheduledWebhook] = field(default_factory=list)

    def schedule(
        self,
        gateway_id: str,  # noqa: ARG002
        event: WebhookEvent,
        payment_id: str,
        order_id: str,
        delay_seconds: float,  # noqa: ARG002
        external_reference: str | None = None,
    ) -> None:
        """Record the call instead of sending a webhook."""

        self.scheduled.append(_ScheduledWebhook(event, payment_id, order_id, external_reference))


@pytest.fixture
def dispatcher() -> _FakeDispatcher:
    """Return the fake dispatcher the app uses."""

    return _FakeDispatcher()


@pytest.fixture
def client(dispatcher: _FakeDispatcher, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Return a client whose gateways always confirm or charge back, with no delay."""

    monkeypatch.setenv("MOCK_PIX_A_CONFIRM_DELAY_MS", "0")
    monkeypatch.setenv("MOCK_CARD_A_CHARGEBACK", "true")
    app = create_app()
    app.dependency_overrides[get_webhook_dispatcher] = lambda: dispatcher

    return TestClient(app)


def _pix_charge(**extra: Any) -> dict[str, Any]:
    """Build a PIX charge body."""

    return {"order_id": "order-1", "amount": "95.00", **extra}


def _card_charge(**extra: Any) -> dict[str, Any]:
    """Build a card charge body with a valid token."""

    token = card_tokens.issue("card-a")

    return {"order_id": "order-1", "amount": "95.00", "installments": 1, "token": token, **extra}


def test_pix_charge_sends_the_external_reference_to_the_webhook(
    client: TestClient, dispatcher: _FakeDispatcher
) -> None:
    # Arrange
    body = _pix_charge(external_reference=EXTERNAL_REFERENCE)

    # Act
    response = client.post(
        "/pix-gateway/pix-a/charges", json=body, headers={"Idempotency-Key": "k1"}
    )

    # Assert
    assert response.status_code == 200
    assert [item.external_reference for item in dispatcher.scheduled] == [EXTERNAL_REFERENCE]


def test_pix_charge_without_external_reference_still_works(
    client: TestClient, dispatcher: _FakeDispatcher
) -> None:
    # Arrange
    body = _pix_charge()

    # Act
    response = client.post(
        "/pix-gateway/pix-a/charges", json=body, headers={"Idempotency-Key": "k2"}
    )

    # Assert
    assert response.status_code == 200
    assert [item.external_reference for item in dispatcher.scheduled] == [None]


def test_pix_charge_rejects_an_oversized_external_reference(client: TestClient) -> None:
    # Arrange
    body = _pix_charge(external_reference="x" * 129)

    # Act
    response = client.post(
        "/pix-gateway/pix-a/charges", json=body, headers={"Idempotency-Key": "k3"}
    )

    # Assert
    assert response.status_code == 422


def test_card_charge_sends_the_external_reference_to_the_chargeback_webhook(
    client: TestClient, dispatcher: _FakeDispatcher
) -> None:
    # Arrange
    body = _card_charge(external_reference=EXTERNAL_REFERENCE)

    # Act
    response = client.post(
        "/card-gateway/card-a/charges", json=body, headers={"Idempotency-Key": "k4"}
    )

    # Assert
    assert response.status_code == 200
    assert [item.event for item in dispatcher.scheduled] == [WebhookEvent.CHARGEBACK]
    assert [item.external_reference for item in dispatcher.scheduled] == [EXTERNAL_REFERENCE]


def test_card_charge_without_external_reference_still_works(
    client: TestClient, dispatcher: _FakeDispatcher
) -> None:
    # Arrange
    body = _card_charge()

    # Act
    response = client.post(
        "/card-gateway/card-a/charges", json=body, headers={"Idempotency-Key": "k5"}
    )

    # Assert
    assert response.status_code == 200
    assert [item.external_reference for item in dispatcher.scheduled] == [None]


def _capture_webhook(
    monkeypatch: pytest.MonkeyPatch, external_reference: str | None
) -> tuple[bytes, str]:
    """Schedule a webhook with the real dispatcher and return its body and signature."""

    monkeypatch.setenv("WEBHOOK_BASE_URL", "http://checkout")
    monkeypatch.setenv("WEBHOOK_SECRET_PIX_A", SECRET)
    sent: list[tuple[bytes, str]] = []

    async def _post_once(
        self: WebhookDispatcher, url: str, secret: str, body: bytes, *_args: Any
    ) -> Any:
        sent.append((body, sign_webhook(secret, "1", body)))
        return webhooks._Delivery.DELIVERED

    monkeypatch.setattr(WebhookDispatcher, "_post_once", _post_once)

    async def _run() -> None:
        real_dispatcher = WebhookDispatcher()
        real_dispatcher.schedule(
            "pix-a", WebhookEvent.PAID, "pix_1", "order-1", 0, external_reference
        )
        await asyncio.gather(*real_dispatcher._tasks)

    asyncio.run(_run())

    return sent[0]


def test_webhook_body_carries_the_external_reference_covered_by_the_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange / Act
    body, signature = _capture_webhook(monkeypatch, EXTERNAL_REFERENCE)

    # Assert
    payload = json.loads(body)
    assert payload["external_reference"] == EXTERNAL_REFERENCE
    assert signature == sign_webhook(SECRET, "1", body)


def test_webhook_body_omits_the_external_reference_when_the_charge_had_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange / Act
    body, _signature = _capture_webhook(monkeypatch, None)

    # Assert
    assert "external_reference" not in json.loads(body)
