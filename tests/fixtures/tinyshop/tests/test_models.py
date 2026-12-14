from decimal import Decimal

import pytest
from pydantic import ValidationError

from tinyshop.models import Item, Order


def test_item_rounds_price():
    item = Item(sku="ABC-123", price="1.005")
    assert item.price == Decimal("1.01")


def test_item_rejects_bad_sku():
    with pytest.raises(ValidationError):
        Item(sku="abc", price=1)


def test_item_rejects_negative_price():
    with pytest.raises(ValidationError):
        Item(sku="ABC-123", price=-1)


def test_item_rejects_zero_qty():
    with pytest.raises(ValidationError):
        Item(sku="ABC-123", price=1, qty=0)


def test_item_is_frozen():
    item = Item(sku="ABC-123", price=1)
    with pytest.raises((TypeError, ValidationError)):
        item.qty = 5


def test_order_total():
    order = Order(id="o1", items=[Item(sku="ABC-123", price="2.50", qty=2), Item(sku="XYZ-999", price=1)])
    assert order.total() == Decimal("6.00")
