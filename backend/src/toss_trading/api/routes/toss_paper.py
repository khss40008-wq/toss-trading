"""Administrator-only, non-persistent market preview."""

from decimal import Decimal
from datetime import datetime, timedelta, timezone
from hmac import compare_digest, digest
from hashlib import sha256
import json
from secrets import token_bytes
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.paper_repository import LedgerInvariantError, OrderConflict
from toss_trading.adapters.toss.probe import ProbeBlocked
from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.application.paper_commands import RiskBlocked
from toss_trading.application.toss_paper import TossPaperPreview
from toss_trading.application.toss_paper_orders import (
    COST_MODEL, check_toss_order, submit_toss_order, toss_order, toss_order_expired,
)
from toss_trading.domain.decimal_utils import canonical_decimal


Admin = Annotated[tuple, Depends(require_admin_mutation)]


class LimitTerms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(pattern=r"^[A-Z0-9]{6}$")
    side: Literal["BUY", "SELL"]
    limit_price: str = Field(pattern=r"^[1-9][0-9]{0,11}$")


class PreviewInput(LimitTerms):
    started_at: AwareDatetime | None = None
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class VirtualOrderInput(LimitTerms):
    quantity: int = Field(ge=1, le=1_000_000, strict=True)


def install_toss_paper_routes(router: APIRouter, engine: Engine, preview: TossPaperPreview | None) -> None:
    signing_key = token_bytes(32)

    def sign(session_id: object, body: PreviewInput, at: datetime) -> str:
        claims = [str(session_id), body.symbol, body.side, body.limit_price,
                  at.astimezone(timezone.utc).isoformat()]
        return digest(signing_key, json.dumps(claims).encode(), "sha256").hex()

    def read_market(read):
        try:
            return read()
        except BrokerError as error:
            if error.status == 429:
                raise HTTPException(429, "Market request temporarily limited") from None
            raise HTTPException(503, "Toss market data unavailable") from None
        except ProbeBlocked:
            raise HTTPException(423, "Toss market data could not be verified") from None

    def command(operation, admin, key, payload, mutate):
        with engine.begin() as conn:
            try:
                return idempotent_command(conn, operation=operation, username=admin[1], key=key,
                                          body=payload, mutate=lambda: mutate(conn))
            except RiskBlocked as error:
                status = 404 if error.code == "ORDER_NOT_FOUND" else 423
                raise HTTPException(status, error.code) from None
            except OrderConflict:
                raise HTTPException(409, "Paper order conflicts with an existing order") from None
            except LedgerInvariantError:
                # The repository writes PAUSED_RECOVERY before raising. Commit it.
                pass
        raise HTTPException(423, "Paper ledger requires recovery")

    @router.get("/toss-paper", dependencies=[Depends(require_admin)])
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": preview is not None}

    @router.post("/toss-paper/preview")
    def check(body: PreviewInput, response: Response,
              admin: Admin):
        if preview is None:
            raise HTTPException(503, "Toss Paper preview is disabled")
        if body.started_at is not None or body.preview_token is not None:
            now = datetime.now(timezone.utc)
            if (body.started_at is None or body.preview_token is None
                    or not now - timedelta(hours=1) <= body.started_at <= now
                    or not compare_digest(body.preview_token, sign(admin[0], body, body.started_at))):
                raise HTTPException(423, "Paper preview expired or conditions changed")
        result = read_market(lambda: preview.check(body.symbol, body.side, Decimal(body.limit_price), body.started_at))
        response.headers["Cache-Control"] = "no-store"
        return {
            "mode": "PAPER_PREVIEW", "source": "TOSS",
            "symbol": result.quote.symbol, "last_price": canonical_decimal(result.quote.price),
            "observed_at": result.quote.observed_at, "started_at": result.started_at,
            "preview_token": sign(admin[0], body, result.started_at) if result.started_at else None,
            "decision": result.decision.code,
            "simulated_price": (canonical_decimal(result.decision.simulated_price)
                                if result.decision.simulated_price is not None else None),
        }

    @router.post("/toss-paper/accounts/{account_id}/orders", status_code=201)
    def open_order(account_id: UUID, body: VirtualOrderInput, key: CommandKey, admin: Admin):
        if preview is None:
            raise HTTPException(503, "Toss Paper is disabled")

        def mutate(conn):
            sample = read_market(lambda: preview.observe(body.symbol))
            order_key = sha256(json.dumps([admin[1], key]).encode()).hexdigest()
            order_id = submit_toss_order(
                conn, account_id=account_id, client_order_key=order_key, side=body.side,
                quantity=Decimal(body.quantity), limit_price=Decimal(body.limit_price), sample=sample)
            return order_id, {"id": str(order_id), "status": "OPEN", "cost_model": COST_MODEL}

        return command(f"TOSS_PAPER_ORDER:{account_id}", admin, key, body.model_dump(mode="json"), mutate)

    @router.post("/toss-paper/orders/{order_id}/check")
    def check_order(order_id: UUID, key: CommandKey, admin: Admin):
        if preview is None:
            raise HTTPException(503, "Toss Paper is disabled")

        def mutate(conn):
            order = toss_order(conn, order_id)
            if order is None:
                raise RiskBlocked("ORDER_NOT_FOUND")
            if order.status not in {"OPEN", "PARTIALLY_FILLED"}:
                return order_id, {"id": str(order_id), "status": order.status}
            sample = None
            if not toss_order_expired(order.submitted_at, datetime.now(timezone.utc)):
                sample = read_market(lambda: preview.observe(order.symbol))
            result = check_toss_order(conn, order_id, sample)
            return order_id, {"id": str(order_id), "status": result.code,
                              "fill_id": str(result.fill_id) if result.fill_id is not None else None}

        return command(f"TOSS_PAPER_CHECK:{order_id}", admin, key, {}, mutate)
