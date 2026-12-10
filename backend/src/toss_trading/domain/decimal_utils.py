"""Decimal serialization independent of the active arithmetic context."""

from decimal import Decimal


def canonical_decimal(value: Decimal) -> str:
    if not value.is_finite():
        raise ValueError("non-finite decimal")
    digits = value.as_tuple()
    if len(digits.digits) > 100 or abs(digits.exponent) > 100:
        raise ValueError("decimal outside supported serialization range")
    result = format(value, "f")
    if "." in result:
        result = result.rstrip("0").rstrip(".")
    return "0" if value == 0 else result
