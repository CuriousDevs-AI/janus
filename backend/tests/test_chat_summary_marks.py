"""A saved chat summary hides the deal's value and the customer's phone, however written."""

from decimal import Decimal

import pytest

from janus_api.crm.field_security import scrub_text
from janus_api.whatsapp.assist import recognisable

HIDDEN = frozenset({"amount", "phone", "email"})


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("Deal worth 4,75,000 rupees.", "Deal worth ₹4,75,000."),
        ("Deal value: 4,75,000", "Deal value: ₹4,75,000"),
        ("value 475000.00, stage new", "value ₹475000.00, stage new"),
        ("About 4.75 lakh.", "About ₹4.75 lakh."),
        ("About 4.8 lakhs, open", "About ₹4.8 lakh, open"),
        ("Rs. 4,75,000 and ₹4,75,000", "Rs. 4,75,000 and ₹4,75,000"),
        ("Call (98777) 77384 today", "Call +919877777384 today"),
        ("Call +91 98-77-77-73-84.", "Call +919877777384."),
        ("Call 98777\u201177384 or mail", "Call +919877777384 or mail"),
        ("Call 98777/77384", "Call +919877777384"),
        ("poore 4,75,000 ₹ ke order ke liye", "poore ₹4,75,000 ke order ke liye"),
        ("Deal value of 4 lakh 75 thousand", "Deal value of ₹4,75,000"),
        ("Deal value 4\u202f75\u202f000", "Deal value ₹4,75,000"),
        ("Order of 4 75 000", "Order of ₹4,75,000"),
        ("poora order 4,75,000 ka hoga", "poora order ₹4,75,000 ka hoga"),
        ("Rs. 4 75 000 final", "Rs. 4,75,000 final"),
        ("₹4 lakh 75 thousand", "₹4,75,000"),
        ("4L 75K, or 4 lakh 75,000", "₹4,75,000, or ₹4,75,000"),
        ("4.75 lakhon ka", "₹4.75 lakh ka"),
        ("Rs4,75,000 confirm.", "Rs4,75,000 confirm."),
        ("rs4,75,000 or rs 4.75 lakh", "rs4,75,000 or rs 4.75 lakh"),
        ("Between 3,00,000-4,75,000", "Between 3,00,000-₹4,75,000"),
        ("Total-4,75,000 or Order-4.75 lakh", "Total-₹4,75,000 or Order-₹4.75 lakh"),
        ("*4,75,000* and _4,75,000_", "*₹4,75,000* and _₹4,75,000_"),
        ("Call **98777** 77384 or 98777_77384", "Call **+919877777384 or +919877777384"),
        ("Call ९८७७७ ७७३८४", "Call +919877777384"),
    ],
)
def test_the_deals_value_and_the_phone_are_hidden_however_written(written: str, kept: str) -> None:
    marked = recognisable(written, Decimal("475000"), "+919877777384")
    assert marked == kept
    shown = scrub_text(marked, HIDDEN)
    assert "hidden)" in shown
    assert not any(part in shown for part in ("75", "4.8", "777"))


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Wants 500 chairs by 12 January 2027, order 4750001.", "475000"),
        ("Wants 500 chairs.", "500"),
        ("Budget not said; 2 lakh units a year.", "475000"),
        ("GST 18%, SKU A-475000, 10:30 am.", "475000"),
        ("Nothing about money.", None),
        ("4,75,000 pieces a year, or 5 lakh pieces", "475000"),
        ("Sells 4.8 lakh units to 475k followers", "475000"),
        ("PIN 475000, Order 475000 placed, Invoice no. 475000, SKU 475000A", "475000"),
        ("Price is for 500 pieces at 80", "500"),
        ("2 l water bottle, 4 lakh 75 thousand pieces", "200000"),
        ("4 lakh 75 thousand pieces, 4,75,000 sarees, 475.000 kg, 4-75-000", "475000"),
        (
            "Tracking 475000, Bill no. 475000, Pincode - 475000, A-475000, SKU_475000",
            "475000",
        ),
        ("MOQ 10 200 pieces, rack 25 500 deep, 4 lakh 80 thousand", "475000"),
    ],
)
def test_other_numbers_stay_as_written(text: str, amount: str | None) -> None:
    assert recognisable(text, Decimal(amount) if amount else None, None) == text


def test_two_numbers_side_by_side_are_never_joined() -> None:
    assert recognisable("MOQ 10 200 rupees", Decimal("475000"), None) == "MOQ 10 ₹200"
    assert recognisable("Rack 25 500 rupees each", None, None) == "Rack 25 ₹500 each"


@pytest.mark.parametrize(
    "text",
    [
        "Order 475000 placed",
        "4,75,000 sarees",
        "4,75,000 pieces",
        "PO 4,75,000 ka",
        "4-75-000 final",
        "4.75.000 final",
        "4.8 lakh units",
        "Total-4,75,000",
        "Total -4,75,000",
        "Rs-4,75,000 confirm",
        "Deal value-475000",
        "Order-4.75 lakh",
        "approx.4,75,000",
        "of,4,75,000",
        "x4,75,000 or 475000A",
        "Mrs 475000",
        "Total-4 lakh 75 thousand",
    ],
)
def test_for_someone_who_may_not_see_it_any_number_equal_to_the_value_is_hidden(text: str) -> None:
    shown = scrub_text(recognisable(text, Decimal("475000"), None, every=True), HIDDEN)
    assert "₹ (hidden)" in shown and not any(part in shown for part in ("75", "4.8"))


def test_a_small_value_is_marked_where_it_is_named_as_the_value() -> None:
    assert recognisable("Deal value is 500; 500 chairs.", Decimal("500"), None) == (
        "Deal value is ₹500; 500 chairs."
    )
