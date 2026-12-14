"""A money amount with two decimal places, validated the Pydantic v1 way."""

from decimal import ROUND_HALF_UP, Decimal


class Money(Decimal):
    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def validate(cls, value):
        amount = Decimal(str(value))
        if amount < 0:
            raise ValueError("money cannot be negative")
        return cls(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
