"""Read-only replay snapshots for local Paper accounting."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID


@dataclass(frozen=True)
class AccountSnapshot:
    cash: Decimal
    reserved_cash: Decimal
    quantities: dict[UUID, Decimal]
    reserved_quantities: dict[UUID, Decimal]
