"""Internal API application factory."""

from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from toss_trading.adapters.persistence.models import admin_user
from toss_trading.adapters.toss.read_client import TossReadClient
from toss_trading.api.auth import install_auth_routes
from toss_trading.api.routes.backtests import install_backtest_routes
from toss_trading.api.routes.market import install_market_routes
from toss_trading.api.routes.operations import install_operations_routes
from toss_trading.api.routes.paper import install_paper_routes
from toss_trading.api.routes.strategies import install_strategy_routes
from toss_trading.api.routes.toss_accounts import install_toss_account_routes
from toss_trading.api.routes.toss_manual import install_toss_manual_routes
from toss_trading.api.routes.toss_paper import install_toss_paper_routes
from toss_trading.api.routes.toss_terminal import install_toss_terminal_routes
from toss_trading.application.settings import Settings, load_settings
from toss_trading.application.manual_live import ManualLive
from toss_trading.application.toss_paper import TossPaperPreview


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
        codes = {401: "AUTH_REQUIRED", 403: "FORBIDDEN", 404: "NOT_FOUND", 409: "CONFLICT",
                 422: "INVALID_REQUEST", 423: "SAFETY_BLOCKED", 429: "RATE_LIMITED",
                 503: "UNAVAILABLE"}
        return JSONResponse(status_code=error.status_code, headers=error.headers, content={
            "code": codes.get(error.status_code, "HTTP_ERROR"),
            "message": error.detail if isinstance(error.detail, str) else "Request rejected",
            "request_id": uuid4().hex, "details": {},
        })

    @app.exception_handler(SQLAlchemyError)
    async def database_error(_: Request, __: SQLAlchemyError) -> JSONResponse:
        return JSONResponse(status_code=503, content={
            "code": "UNAVAILABLE", "message": "Database confirmation unavailable",
            "request_id": uuid4().hex, "details": {},
        })

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={
            "code": "INVALID_REQUEST", "message": "Invalid request",
            "request_id": uuid4().hex, "details": {},
        })

    @app.get("/health/live")
    def health_live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/ready")
    def health_ready() -> dict[str, str]:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                conn.execute(select(admin_user.c.id).limit(1))
        except SQLAlchemyError:
            raise HTTPException(status_code=503, detail="unavailable") from None
        return {"status": "ready"}

    router = APIRouter(prefix="/api/v1")
    app.state.auth_guard, app.state.auth_reader = install_auth_routes(router, engine, settings)
    install_market_routes(router, engine)
    install_strategy_routes(router, engine)
    install_backtest_routes(router, engine)
    install_operations_routes(router, engine)
    install_paper_routes(router, engine)
    credentials = settings.toss_paper_credentials
    toss = TossReadClient(credentials) if credentials else None
    market = TossPaperPreview(toss) if toss else None
    install_toss_paper_routes(router, engine, market)
    install_toss_account_routes(router, toss)
    install_toss_terminal_routes(router, toss)
    install_toss_manual_routes(router, ManualLive(engine, toss, market, live_enabled=settings.toss_manual_live))
    app.include_router(router)
    return app
