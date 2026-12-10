"""Immutable strategy version and canonical parameter fingerprint."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping
from uuid import UUID

from toss_trading.domain.decimal_utils import canonical_decimal

ParameterValue = int | str | bool | Decimal


@dataclass(frozen=True)
class StrategyVersion:
    strategy_id: UUID
    version: int
    implementation_id: str
    code_hash: str
    schema_version: str
    market: str
    interval: str
    parameters: tuple[tuple[str, ParameterValue], ...]
    fingerprint: str

    def parameter(self, key: str) -> ParameterValue:
        return dict(self.parameters)[key]


def _encoded_parameter(value: ParameterValue) -> dict[str, str]:
    if isinstance(value, bool):
        return {"type": "bool", "value": "true" if value else "false"}
    if isinstance(value, int):
        return {"type": "int", "value": str(value)}
    if isinstance(value, str):
        return {"type": "str", "value": value}
    if isinstance(value, Decimal) and value.is_finite():
        return {"type": "decimal", "value": canonical_decimal(value)}
    raise ValueError("unsupported strategy parameter")


def create_strategy_version(*, strategy_id: UUID, version: int,
                            implementation_id: str, code_hash: str,
                            schema_version: str, market: str, interval: str,
                            parameters: Mapping[str, ParameterValue]) -> StrategyVersion:
    if (not isinstance(strategy_id, UUID) or isinstance(version, bool)
            or not isinstance(version, int) or version < 1 or not implementation_id
            or len(code_hash) != 64 or any(char not in "0123456789abcdef" for char in code_hash.lower())
            or not schema_version or not market or not interval
            or not isinstance(parameters, Mapping)
            or any(not isinstance(key, str) or not key or len(key) > 64 for key in parameters)):
        raise ValueError("invalid strategy version")
    ordered = tuple(sorted(parameters.items()))
    encoded = {key: _encoded_parameter(value) for key, value in ordered}
    payload = {
        "strategy_id": str(strategy_id), "version": version,
        "implementation_id": implementation_id, "code_hash": code_hash.lower(),
        "schema_version": schema_version, "market": market,
        "interval": interval, "parameters": encoded,
    }
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    return StrategyVersion(
        strategy_id=strategy_id, version=version,
        implementation_id=implementation_id, code_hash=code_hash.lower(),
        schema_version=schema_version, market=market, interval=interval,
        parameters=ordered, fingerprint=fingerprint,
    )
