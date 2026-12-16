"""Catalogue items and orders."""

from typing import List

from pydantic import BaseModel, Field, validator

from tinyshop.money import Money


class Item(BaseModel):
    sku: str = Field(..., regex=r"^[A-Z]{3}-\d{3}$")
    price: Money
    qty: int = 1

    class Config:
        allow_mutation = False

    @validator("qty")
    def qty_positive(cls, value):
        if value < 1:
            raise ValueError("qty must be at least 1")
        return value


class Order(BaseModel):
    id: str
    items: List[Item]

    def total(self) -> Money:
        return Money(sum(item.price * item.qty for item in self.items))
