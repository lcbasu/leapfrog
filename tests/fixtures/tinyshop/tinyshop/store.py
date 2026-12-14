"""Load and export orders."""

from typing import List

from pydantic import parse_obj_as

from tinyshop.models import Item, Order


def load_order(payload: dict) -> Order:
    return Order.parse_obj(payload)


def load_items(rows: list) -> List[Item]:
    return parse_obj_as(List[Item], rows)


def export_order(order: Order) -> dict:
    return order.dict()


def item_fields() -> List[str]:
    return list(Item.__fields__)
