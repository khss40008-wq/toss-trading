"""Administrator-confirmed first real order. Enabling the route does not send an order."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hmac import compare_digest, digest
import json
from secrets import token_bytes
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from toss_trading.adapters.toss.order_adapter import OrderBlocked, OrderUnconfirmed
from toss_trading.adapters.toss.probe import ProbeBlocked
from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.api.commands import CommandKey, idempotent_command
from toss_trading.application.manual_live import ManualLive, ManualTerms, STOP_EVENT, WINDOW_SECONDS, lock_live_control
from toss_trading.domain.risk.dry_run import DryRunBlocked
from toss_trading.domain.risk.submission import SubmissionBlocked

Admin = Annotated[tuple, Depends(require_admin_mutation)]
Won = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,11}$")]
Handover = Literal["실주문 전송"]


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(pattern=r"^[A-Z0-9]{6}$")
    side: Literal["BUY", "SELL"]
    quantity: int = Field(ge=1, le=1_000_000, strict=True)
    limit_price: Won
    order_cap: Won
    domestic_cap: Won
    loss_cap: Won
    fee_buffer: Won

    def intent_terms(self) -> ManualTerms:
        return ManualTerms(self.symbol, self.side, self.quantity, Decimal(self.limit_price),
                           Decimal(self.order_cap), Decimal(self.domestic_cap), Decimal(self.loss_cap),
                           Decimal(self.fee_buffer))


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    terms: Terms
    issued_at: AwareDatetime
    ticket: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation: Handover


def install_toss_manual_routes(router: APIRouter, service: ManualLive) -> None:
    signing_key = token_bytes(32)

    def sign(admin, account_seq: int, terms: Terms, issued_at: datetime) -> str:
        payload = [str(admin[0]), account_seq, terms.model_dump(mode="json"), issued_at.astimezone(timezone.utc).isoformat()]
        return digest(signing_key, json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(), "sha256").hex()

    def checked(action):
        try:
            return action()
        except OrderUnconfirmed:
            return "UNKNOWN"
        except (OrderBlocked, DryRunBlocked, ProbeBlocked) as error:
            raise HTTPException(423, str(error)) from None
        except SubmissionBlocked:
            raise HTTPException(423, "LIVE_SUBMISSION_BLOCKED") from None
        except BrokerError as error:
            raise HTTPException(429 if error.status == 429 else 503, "LIVE_BROKER_READ_FAILED") from None

    @router.get("/toss-manual", dependencies=[Depends(require_admin)])
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": service.enabled, "ready": service.allowed()}

    @router.post("/toss-manual/preview")
    def preview(terms: Terms, response: Response, admin: Admin):
        account, label = checked(service.account)
        issued_at = service.clock()
        preview_terms = terms.intent_terms()
        notional = preview_terms.limit_price * preview_terms.quantity
        if notional > preview_terms.order_cap:
            raise HTTPException(423, "ORDER_LIMIT")
        response.headers["Cache-Control"] = "no-store"
        return {"mode": "LIVE_MANUAL", "account_label": label, "terms": terms, "issued_at": issued_at,
                "expires_at": issued_at + timedelta(seconds=WINDOW_SECONDS), "notional": str(notional),
                "ticket": sign(admin, account, terms, issued_at)}

    @router.post("/toss-manual/submit")
    def submit(confirmation: Confirm, response: Response, admin: Admin):
        issued_at = confirmation.issued_at
        if not issued_at <= service.clock() < issued_at + timedelta(seconds=WINDOW_SECONDS):
            raise HTTPException(423, "LIVE_CONFIRMATION_EXPIRED")
        account, _ = checked(service.account)
        if not compare_digest(confirmation.ticket, sign(admin, account, confirmation.terms, issued_at)):
            raise HTTPException(423, "LIVE_CONFIRMATION_INVALID")
        result = checked(lambda: service.submit(account, confirmation.terms.intent_terms(), issued_at, admin_id=admin[0]))
        response.headers["Cache-Control"] = "no-store"
        return {"status": result}

    @router.post("/toss-manual/stop")
    def stop(key: CommandKey, admin: Admin):
        with service.engine.begin() as conn:
            if not lock_live_control(conn):
                raise HTTPException(409, "LIVE_MANUAL_BUSY")
            return idempotent_command(conn, operation=STOP_EVENT, username=admin[1], key=key, body={},
                                      mutate=lambda: (None, {"stopped": True}))
