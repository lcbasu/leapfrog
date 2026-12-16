from decimal import Decimal

from tinyshop.store import export_order, item_fields, load_items, load_order

PAYLOAD = {"id": "o7", "items": [{"sku": "ABC-123", "price": "3.10", "qty": 3}]}


def test_load_order():
    order = load_order(PAYLOAD)
    assert order.items[0].qty == 3


def test_load_items():
    items = load_items(PAYLOAD["items"])
    assert items[0].price == Decimal("3.10")


def test_export_round_trip():
    order = load_order(PAYLOAD)
    assert export_order(order)["items"][0]["sku"] == "ABC-123"


def test_item_fields():
    assert item_fields() == ["sku", "price", "qty"]
