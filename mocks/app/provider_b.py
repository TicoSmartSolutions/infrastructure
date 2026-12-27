"""Provider B: debts and bills in XML."""

from http import HTTPStatus
from typing import Annotated
from xml.etree import ElementTree

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree
from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError

from app.behavior import ProviderBehavior, provider_guard
from app.bills import BillOutcome, BillRequest, issue_bill
from app.debts_data import Debt, debts_for_plate
from app.errors import MockError
from app.plates import normalize_plate

PROVIDER_KEY = "B"
XML_MEDIA_TYPE = "application/xml"
MAX_BODY_BYTES = 16 * 1024
_XML_RESPONSES = {HTTPStatus.OK: {"content": {XML_MEDIA_TYPE: {}}}}

router = APIRouter(prefix="/provider-b", tags=["provider-b"])

_Behavior = Annotated[ProviderBehavior, Depends(provider_guard(PROVIDER_KEY))]


def _xml_response(root: ElementTree.Element) -> Response:
    """Serialize an element tree as an XML response."""

    ElementTree.indent(root)
    content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)

    return Response(content=content, media_type=XML_MEDIA_TYPE)


def _text_element(parent: ElementTree.Element, tag: str, text: str) -> None:
    """Append a child element with text to ``parent``."""

    ElementTree.SubElement(parent, tag).text = text


def _debt_element(debt: Debt) -> ElementTree.Element:
    """Build the ``<debt>`` element of a debt query response."""

    element = ElementTree.Element("debt")
    _text_element(element, "category", debt.type)
    _text_element(element, "value", f"{debt.amount:.2f}")
    _text_element(element, "expiration", debt.due_date.isoformat())

    return element


def _bill_element(outcome: BillOutcome) -> ElementTree.Element:
    """Build the ``<response>`` element of a bill response."""

    root = ElementTree.Element("response")
    _text_element(root, "plate", outcome.plate)
    _text_element(root, "status", outcome.status.value)
    if outcome.barcode is not None:
        _text_element(root, "barcode", outcome.barcode)
    _text_element(root, "value", f"{outcome.amount:.2f}")

    return root


def _parse_bill_request(body: bytes) -> BillRequest:
    """Parse and validate a ``<request>`` XML body into a bill request."""

    if len(body) > MAX_BODY_BYTES:
        raise MockError(
            HTTPStatus.CONTENT_TOO_LARGE,
            "payload_too_large",
            f"Body exceeds {MAX_BODY_BYTES} bytes.",
        )

    try:
        root = SafeElementTree.fromstring(body)
    except (ElementTree.ParseError, DefusedXmlException) as error:
        raise MockError(HTTPStatus.BAD_REQUEST, "invalid_xml", "Body is not valid XML.") from error

    if root.tag != "request":
        raise MockError(HTTPStatus.BAD_REQUEST, "invalid_xml", "Root element must be <request>.")

    debt = root.find("debt")
    raw_request = {
        "plate": root.findtext("plate"),
        "debt": {
            "type": debt.findtext("category") if debt is not None else None,
            "original_amount": debt.findtext("value") if debt is not None else None,
            "updated_amount": debt.findtext("updated_value") if debt is not None else None,
            "due_date": debt.findtext("expiration") if debt is not None else None,
        },
    }

    try:
        return BillRequest.model_validate(raw_request)
    except ValidationError as error:
        first_error = error.errors()[0]
        location = ".".join(str(part) for part in first_error["loc"])
        raise MockError(
            HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request", f"{location}: {first_error['msg']}"
        ) from error


@router.get("/debts/{plate}", response_class=Response, responses=_XML_RESPONSES)
async def get_debts(plate: str, _behavior: _Behavior) -> Response:
    """Return the debts of a plate in XML."""

    try:
        normalized_plate = normalize_plate(plate)
    except ValueError as error:
        raise MockError(HTTPStatus.BAD_REQUEST, "invalid_plate", str(error)) from error

    root = ElementTree.Element("response")
    _text_element(root, "plate", normalized_plate)
    debts = ElementTree.SubElement(root, "debts")
    debts.extend(_debt_element(debt) for debt in debts_for_plate(normalized_plate))

    return _xml_response(root)


@router.post("/bills", response_class=Response, responses=_XML_RESPONSES)
async def create_bill(request: Request, behavior: _Behavior) -> Response:
    """Issue a bill for a debt from an XML request and answer in XML."""

    bill_request = _parse_bill_request(await request.body())
    outcome = issue_bill(PROVIDER_KEY, bill_request, behavior.bill_result)

    return _xml_response(_bill_element(outcome))
