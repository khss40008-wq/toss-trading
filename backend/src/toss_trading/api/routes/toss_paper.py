"""Administrator-only, non-persistent market preview."""

from decimal import Decimal
from datetime import datetime, timedelta, timezone
from hmac import compare_digest, digest
import json
from secrets import token_bytes
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from toss_trading.adapters.toss.probe import ProbeBlocked
from toss_trading.adapters.toss.read_client import BrokerError
from toss_trading.api.auth import require_admin, require_admin_mutation
from toss_trading.application.toss_paper import TossPaperPreview
from toss_trading.domain.decimal_utils import canonical_decimal


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(pattern=r"^[A-Z0-9]{6}$")
    side: Literal["BUY", "SELL"]
    limit_price: str = Field(pattern=r"^[1-9][0-9]{0,11}$")
    started_at: AwareDatetime | None = None
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def install_toss_paper_routes(router: APIRouter, preview: TossPaperPreview | None) -> None:
    signing_key = token_bytes(32)

    def sign(session_id: object, body: PreviewInput, at: datetime) -> str:
        claims = [str(session_id), body.symbol, body.side, body.limit_price,
                  at.astimezone(timezone.utc).isoformat()]
        return digest(signing_key, json.dumps(claims).encode(), "sha256").hex()

    @router.get("/toss-paper", dependencies=[Depends(require_admin)])
    def status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"enabled": preview is not None}

    @router.post("/toss-paper/preview")
    def check(body: PreviewInput, response: Response,
              admin: Annotated[tuple, Depends(require_admin_mutation)]):
        if preview is None:
            raise HTTPException(503, "Toss Paper preview is disabled")
        if body.started_at is not None or body.preview_token is not None:
            now = datetime.now(timezone.utc)
            if (body.started_at is None or body.preview_token is None
                    or not now - timedelta(hours=1) <= body.started_at <= now
                    or not compare_digest(body.preview_token, sign(admin[0], body, body.started_at))):
                raise HTTPException(423, "Paper preview expired or conditions changed")
        try:
            result = preview.check(body.symbol, body.side, Decimal(body.limit_price), body.started_at)
        except BrokerError as error:
            if error.status == 429:
                raise HTTPException(429, "Market preview temporarily limited") from None
            raise HTTPException(503, "Toss market data unavailable") from None
        except ProbeBlocked:
            raise HTTPException(423, "Toss market data could not be verified") from None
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
