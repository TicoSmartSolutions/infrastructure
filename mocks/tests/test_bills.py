"""Bills are issued at the updated amount (Provider A in JSON, Provider B in XML)."""

import re
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

PLATE = "ABC1D23"
ORIGINAL_AMOUNT = "1500.00"
UPDATED_AMOUNT = "1800.00"
CHANGED_AMOUNT = "1980.00"  # Updated amount x 1.10.
BARCODE_PATTERN = re.compile(r"^\d{44}$")

BILL_XML = """<request>
  <plate>{plate}</plate>
  <debt>
    <category>IPVA</category>
    <value>{original}</value>
    {updated}
    <expiration>2024-01-10</expiration>
  </debt>
</request>"""


@pytest.fixture
def client() -> TestClient:
    """Return a client for the mock app (no lifespan: no environment is needed)."""

    return TestClient(create_app())


def _json_body(updated_amount: str | None = UPDATED_AMOUNT) -> dict:
    """Build a Provider A bill request."""

    debt = {"type": "IPVA", "original_amount": ORIGINAL_AMOUNT, "due_date": "2024-01-10"}
    if updated_amount is not None:
        debt["updated_amount"] = updated_amount

    return {"plate": PLATE, "debt": debt}


def _xml_body(updated_value: str | None = UPDATED_AMOUNT) -> str:
    """Build a Provider B bill request."""

    updated = "" if updated_value is None else f"<updated_value>{updated_value}</updated_value>"

    return BILL_XML.format(plate=PLATE, original=ORIGINAL_AMOUNT, updated=updated)


def _xml_fields(content: bytes) -> dict[str, str | None]:
    """Read the children of the ``<response>`` element."""

    return {child.tag: child.text for child in ElementTree.fromstring(content)}


def test_provider_a_issues_the_bill_at_the_updated_amount(client: TestClient) -> None:
    # Arrange
    body = _json_body()

    # Act
    response = client.post("/provider-a/bills", json=body)

    # Assert
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ISSUED"
    assert payload["amount"] == float(UPDATED_AMOUNT)
    assert BARCODE_PATTERN.match(payload["barcode"])


def test_provider_a_barcode_follows_the_updated_amount(client: TestClient) -> None:
    # Arrange
    first = _json_body("1800.00")
    second = _json_body("1900.00")

    # Act
    first_barcode = client.post("/provider-a/bills", json=first).json()["barcode"]
    second_barcode = client.post("/provider-a/bills", json=second).json()["barcode"]
    repeated_barcode = client.post("/provider-a/bills", json=first).json()["barcode"]

    # Assert
    assert first_barcode != second_barcode
    assert first_barcode == repeated_barcode


def test_provider_a_requires_the_updated_amount(client: TestClient) -> None:
    # Arrange
    body = _json_body(updated_amount=None)

    # Act
    response = client.post("/provider-a/bills", json=body)

    # Assert
    assert response.status_code == 422


def test_provider_a_rejects_a_non_positive_updated_amount(client: TestClient) -> None:
    # Arrange
    body = _json_body(updated_amount="0")

    # Act
    response = client.post("/provider-a/bills", json=body)

    # Assert
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("bill_result", "status", "expected_amount", "has_barcode"),
    [
        ("ok", "ISSUED", float(UPDATED_AMOUNT), True),
        ("already_paid", "ALREADY_PAID", float(UPDATED_AMOUNT), False),
        ("amount_changed", "AMOUNT_CHANGED", float(CHANGED_AMOUNT), False),
    ],
)
def test_provider_a_results_use_the_updated_amount(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    bill_result: str,
    status: str,
    expected_amount: float,
    has_barcode: bool,
) -> None:
    # Arrange
    monkeypatch.setenv("MOCK_PROVIDER_A_BILL_RESULT", bill_result)

    # Act
    payload = client.post("/provider-a/bills", json=_json_body()).json()

    # Assert
    assert payload["status"] == status
    assert payload["amount"] == expected_amount
    assert (payload["barcode"] is not None) is has_barcode


def test_provider_b_issues_the_bill_at_the_updated_value(client: TestClient) -> None:
    # Arrange
    body = _xml_body()

    # Act
    response = client.post("/provider-b/bills", content=body)

    # Assert
    assert response.status_code == 200
    fields = _xml_fields(response.content)
    assert fields["status"] == "ISSUED"
    assert fields["value"] == UPDATED_AMOUNT
    assert BARCODE_PATTERN.match(fields["barcode"] or "")


def test_provider_b_requires_the_updated_value(client: TestClient) -> None:
    # Arrange
    body = _xml_body(updated_value=None)

    # Act
    response = client.post("/provider-b/bills", content=body)

    # Assert
    assert response.status_code == 422
    assert "updated_amount" in response.json()["erro"]["mensagem"]


@pytest.mark.parametrize(
    ("bill_result", "status", "expected_value", "has_barcode"),
    [
        ("ok", "ISSUED", UPDATED_AMOUNT, True),
        ("already_paid", "ALREADY_PAID", UPDATED_AMOUNT, False),
        ("amount_changed", "AMOUNT_CHANGED", CHANGED_AMOUNT, False),
    ],
)
def test_provider_b_results_use_the_updated_value(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    bill_result: str,
    status: str,
    expected_value: str,
    has_barcode: bool,
) -> None:
    # Arrange
    monkeypatch.setenv("MOCK_PROVIDER_B_BILL_RESULT", bill_result)

    # Act
    fields = _xml_fields(client.post("/provider-b/bills", content=_xml_body()).content)

    # Assert
    assert fields["status"] == status
    assert fields["value"] == expected_value
    assert ("barcode" in fields) is has_barcode
