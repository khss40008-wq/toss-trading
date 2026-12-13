"""SQLAlchemy Core models with isolated synthetic and broker data."""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, JSON, MetaData, Numeric, String, Table, UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

metadata = MetaData()
AMOUNT = Numeric(28, 8)
RATIO = Numeric(20, 10)


def uid(primary: bool = False):
    return Column("id", UUID(as_uuid=True), primary_key=primary, nullable=False)


def ref(name: str, table: str, nullable: bool = False):
    return Column(name, UUID(as_uuid=True), ForeignKey(f"{table}.id", ondelete="RESTRICT"), nullable=nullable)


def string(name: str, length: int = 128, nullable: bool = False):
    return Column(name, String(length), nullable=nullable)


def money(name: str, nullable: bool = False):
    return Column(name, AMOUNT, nullable=nullable)


def time(name: str, nullable: bool = False):
    return Column(name, DateTime(timezone=True), nullable=nullable)


def document(name: str, nullable: bool = False):
    return Column(name, JSON, nullable=nullable)


toss_daily_snapshot = Table(
    "toss_daily_snapshot", metadata, uid(True), string("capture_hash", 64),
    string("content_hash", 64), string("symbol", 32), string("rights_version"),
    time("collected_at"), time("retention_until"), document("candles_json"),
    UniqueConstraint("capture_hash", name="uq_toss_daily_capture"),
    CheckConstraint("retention_until > collected_at", name="toss_daily_retention"),
)

toss_submission = Table(
    "toss_submission", metadata,
    Column("account_seq", BigInteger, primary_key=True),
    Column("client_order_id", String(36), primary_key=True),
    string("request_hash", 64), string("state", 16), string("broker_order_id", 256, True),
    CheckConstraint("account_seq > 0 AND client_order_id ~ '^[A-Za-z0-9_-]{1,36}$' "
                    "AND request_hash ~ '^[a-f0-9]{64}$'", name="toss_submission_identity"),
    CheckConstraint("(state IN ('PREPARED', 'SENDING', 'UNKNOWN', 'NOT_SENT') AND broker_order_id IS NULL) "
                    "OR (state = 'ACKNOWLEDGED' AND broker_order_id IS NOT NULL "
                    "AND broker_order_id ~ '^[A-Za-z0-9_-]+$')", name="toss_submission_state"),
)
Index("uq_toss_submission_active_account", toss_submission.c.account_seq, unique=True,
      postgresql_where=text("state IN ('SENDING', 'UNKNOWN')"))

data_source = Table(
    "data_source", metadata, uid(True), string("kind", 32), string("name"),
    string("rights_status", 32), string("rights_version"), time("valid_until", True),
    Column("display_allowed", Boolean, nullable=False),
    CheckConstraint("kind IN ('SYNTHETIC','APPROVED_SAMPLE','TOSS_PAPER')", name="source_kind"),
    UniqueConstraint("name", "rights_version", name="uq_source_name_version"),
)

instrument = Table(
    "instrument", metadata, uid(True), string("market", 16), string("symbol", 32),
    string("name"), string("currency", 3), Column("listed_from", Date, nullable=False),
    Column("listed_to", Date), ref("source_id", "data_source"),
    UniqueConstraint("market", "symbol", "source_id", "listed_from", name="uq_instrument_identity"),
    CheckConstraint("listed_to IS NULL OR listed_to >= listed_from", name="listed_dates"),
)
Index("ix_instrument_lookup", instrument.c.market, instrument.c.symbol, instrument.c.source_id)

exchange = Table(
    "exchange", metadata, uid(True), string("market", 16), string("name"),
    string("time_zone", 64), string("calendar_version"),
    UniqueConstraint("market", name="uq_exchange_market"),
)
market_session = Table(
    "market_session", metadata, uid(True), ref("exchange_id", "exchange"),
    Column("session_date", Date, nullable=False), time("opens_at", True),
    time("closes_at", True), string("status", 32), ref("source_id", "data_source"),
    UniqueConstraint("exchange_id", "session_date", "status", name="uq_market_session"),
    CheckConstraint("opens_at IS NULL OR closes_at IS NULL OR opens_at < closes_at", name="session_time_order"),
)
dataset_version = Table(
    "dataset_version", metadata, uid(True), ref("source_id", "data_source"),
    string("generator_version"), Column("seed", Integer, nullable=False),
    string("content_hash", 64), string("calendar_version"), document("rights_snapshot"),
    time("created_at"), UniqueConstraint("content_hash", name="uq_dataset_hash"),
)
candle = Table(
    "candle", metadata, uid(True), ref("dataset_version_id", "dataset_version"),
    ref("instrument_id", "instrument"), string("interval", 8),
    time("bar_start_at"), time("bar_end_at"), time("available_at"),
    money("open"), money("high"), money("low"), money("close"),
    money("volume"), string("quality_status", 32),
    UniqueConstraint("dataset_version_id", "instrument_id", "interval", "bar_start_at", name="uq_candle_identity"),
    CheckConstraint("interval = '1d'", name="candle_interval_mvp"),
    CheckConstraint("open > 0 AND high > 0 AND low > 0 AND close > 0 AND volume >= 0", name="candle_positive"),
    CheckConstraint("high >= open AND high >= close AND low <= open AND low <= close AND high >= low", name="candle_ohlc"),
    CheckConstraint("bar_start_at < bar_end_at AND available_at >= bar_end_at", name="candle_time_order"),
)
Index("ix_candle_range", candle.c.instrument_id, candle.c.interval, candle.c.bar_start_at)

strategy_definition = Table(
    "strategy_definition", metadata, uid(True), string("slug", 64),
    string("display_name"), string("kind", 32), string("status", 32),
    UniqueConstraint("slug", name="uq_strategy_slug"),
)
strategy_version = Table(
    "strategy_version", metadata, uid(True), ref("strategy_id", "strategy_definition"),
    Column("version", Integer, nullable=False), string("implementation_id"),
    string("code_hash", 64), document("parameters_json"), string("schema_version"),
    string("market", 16), string("interval", 8), time("created_at"),
    UniqueConstraint("strategy_id", "version", name="uq_strategy_version"),
    CheckConstraint("version > 0", name="strategy_version_positive"),
)
backtest_run = Table(
    "backtest_run", metadata, uid(True), ref("strategy_version_id", "strategy_version"),
    ref("dataset_version_id", "dataset_version"), document("config_json"),
    string("config_hash", 64), string("engine_version"),
    Column("seed", Integer, nullable=False), time("started_at"),
    time("finished_at", True), string("status", 32), string("failure_reason", 512, True),
    CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="backtest_time_order"),
)
backtest_result = Table(
    "backtest_result", metadata, Column("run_id", UUID(as_uuid=True), ForeignKey("backtest_run.id", ondelete="RESTRICT"), primary_key=True),
    document("summary_json"), string("equity_curve_ref", 256, True),
    document("warnings_json"), string("calculation_version"),
)
backtest_trade = Table(
    "backtest_trade", metadata, uid(True), ref("run_id", "backtest_run"),
    Column("sequence", Integer, nullable=False), ref("instrument_id", "instrument"),
    time("signal_at"), time("fill_at"), string("side", 8), money("quantity"),
    money("price"), money("fee"), money("tax"), money("slippage"), string("reason", 256),
    UniqueConstraint("run_id", "sequence", name="uq_backtest_trade_sequence"),
    CheckConstraint("quantity > 0 AND price > 0 AND fee >= 0 AND tax >= 0 AND slippage >= 0", name="backtest_trade_amounts"),
    CheckConstraint("fill_at > signal_at", name="backtest_trade_time_order"),
)

paper_account = Table(
    "paper_account", metadata, uid(True), ref("strategy_id", "strategy_definition"),
    string("currency", 3), money("initial_cash"), string("status", 32),
    string("recovery_state", 32), time("created_at", True),
    Column("mode", String(16), nullable=False, server_default="SYNTHETIC"),
    CheckConstraint("mode IN ('SYNTHETIC','TOSS_PAPER')", name="paper_account_mode"),
    CheckConstraint("initial_cash >= 0", name="paper_initial_cash"),
)
strategy_run = Table(
    "strategy_run", metadata, uid(True), ref("strategy_version_id", "strategy_version"),
    ref("account_id", "paper_account"), ref("dataset_version_id", "dataset_version"),
    string("state", 32), time("started_at"), time("stopped_at", True),
    time("last_evaluated_at", True), document("checkpoint_json"),
    CheckConstraint("stopped_at IS NULL OR stopped_at >= started_at", name="strategy_run_time_order"),
    UniqueConstraint("id", "account_id", name="uq_strategy_run_account"),
)
Index("uq_strategy_run_active_account", strategy_run.c.account_id, unique=True,
      postgresql_where=text("state IN ('RUNNING','PAUSED','PAUSED_RECOVERY')"))
paper_order = Table(
    "paper_order", metadata, uid(True), ref("account_id", "paper_account"),
    string("client_order_key"), ref("strategy_run_id", "strategy_run", True),
    ref("instrument_id", "instrument"), string("side", 8), string("type", 16),
    money("quantity"), money("limit_price", True), money("filled_quantity"),
    string("status", 32), time("submitted_at"), Column("version", Integer, nullable=False),
    UniqueConstraint("account_id", "client_order_key", name="uq_paper_order_key"),
    CheckConstraint("quantity > 0 AND filled_quantity >= 0 AND filled_quantity <= quantity", name="paper_order_quantity"),
    CheckConstraint("limit_price IS NULL OR limit_price > 0", name="paper_order_limit_price"),
    CheckConstraint("version >= 0", name="paper_order_version"),
    CheckConstraint("side IN ('BUY','SELL')", name="paper_order_side"),
    UniqueConstraint("id", "account_id", name="uq_paper_order_account"),
    ForeignKeyConstraint(["strategy_run_id", "account_id"],
                         ["strategy_run.id", "strategy_run.account_id"], ondelete="RESTRICT"),
)
paper_fill = Table(
    "paper_fill", metadata, uid(True), ref("order_id", "paper_order"),
    string("fill_key"), time("filled_at"), money("quantity"), money("price"),
    money("fee"), money("tax"), money("slippage"), string("data_snapshot_hash", 64),
    UniqueConstraint("order_id", "fill_key", name="uq_paper_fill_key"),
    CheckConstraint("quantity > 0 AND price > 0 AND fee >= 0 AND tax >= 0 AND slippage >= 0", name="paper_fill_amounts"),
    UniqueConstraint("id", "order_id", name="uq_paper_fill_order"),
)
account_ledger = Table(
    "account_ledger", metadata, uid(True), ref("account_id", "paper_account"),
    string("event_key"), string("event_type", 32), ref("order_id", "paper_order", True),
    ref("fill_id", "paper_fill", True), ref("instrument_id", "instrument", True),
    money("cash_delta"), money("reserved_cash_delta"), money("quantity_delta"),
    money("reserved_quantity_delta"), string("currency", 3), time("occurred_at"),
    UniqueConstraint("account_id", "event_key", name="uq_ledger_event_key"),
    CheckConstraint("fill_id IS NULL OR order_id IS NOT NULL", name="ledger_fill_requires_order"),
    ForeignKeyConstraint(["order_id", "account_id"],
                         ["paper_order.id", "paper_order.account_id"], ondelete="RESTRICT"),
    ForeignKeyConstraint(["fill_id", "order_id"],
                         ["paper_fill.id", "paper_fill.order_id"], ondelete="RESTRICT"),
)
Index("ix_ledger_replay", account_ledger.c.account_id, account_ledger.c.occurred_at, account_ledger.c.id)
position = Table(
    "position", metadata,
    Column("account_id", UUID(as_uuid=True), ForeignKey("paper_account.id", ondelete="RESTRICT"), primary_key=True),
    Column("instrument_id", UUID(as_uuid=True), ForeignKey("instrument.id", ondelete="RESTRICT"), primary_key=True),
    money("quantity"), money("average_cost"), money("realized_pnl"),
    Column("version", Integer, nullable=False),
    CheckConstraint("quantity >= 0 AND average_cost >= 0 AND version >= 0", name="position_nonnegative"),
)
risk_policy = Table(
    "risk_policy", metadata, uid(True), ref("account_id", "paper_account"),
    Column("version", Integer, nullable=False), document("allowed_symbols_json"),
    money("max_order_amount"), money("max_position_amount"),
    Column("max_positions", Integer, nullable=False),
    Column("stale_data_limit", Integer, nullable=False), time("enabled_at"),
    UniqueConstraint("account_id", "version", name="uq_risk_policy_version"),
    CheckConstraint("version > 0 AND max_order_amount > 0 AND max_position_amount > 0 AND max_positions > 0 AND stale_data_limit > 0", name="risk_policy_limits"),
)
risk_event = Table(
    "risk_event", metadata, uid(True), ref("account_id", "paper_account"),
    ref("order_id", "paper_order", True), ref("policy_id", "risk_policy", True),
    string("code", 64), string("decision", 32), document("observed_json"), time("occurred_at"),
)
system_event = Table(
    "system_event", metadata, uid(True), string("kind", 32), string("severity", 16),
    string("subject_type", 32), Column("subject_id", UUID(as_uuid=True)),
    string("message_code", 64), document("context_json"), time("occurred_at"),
)
job = Table(
    "job", metadata, uid(True), string("kind", 32), string("idempotency_key"),
    string("status", 32), string("owner", 128, True), time("lease_until", True),
    document("payload_json"), Column("attempts", Integer, nullable=False), time("created_at"),
    UniqueConstraint("idempotency_key", name="uq_job_idempotency_key"),
    CheckConstraint("attempts >= 0", name="job_attempts"),
)
admin_user = Table(
    "admin_user", metadata, uid(True), string("username", 128),
    string("password_hash", 256), time("created_at"), time("disabled_at", True),
    UniqueConstraint("username", name="uq_admin_username"),
)
admin_session = Table(
    "admin_session", metadata, uid(True), ref("user_id", "admin_user"),
    string("token_hash", 128), time("created_at"), time("expires_at"),
    time("revoked_at", True), UniqueConstraint("token_hash", name="uq_admin_token_hash"),
    CheckConstraint("expires_at > created_at", name="admin_session_expiry"),
)
