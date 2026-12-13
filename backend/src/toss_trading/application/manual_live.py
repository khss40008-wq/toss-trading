"""An attended first-order workflow for a single Toss brokerage account."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from toss_trading.adapters.persistence.models import system_event
from toss_trading.adapters.persistence.toss_submissions import TossSubmissionJournal
from toss_trading.adapters.toss.live_orders import LiveOrderApproval, ReconciledAccount, TossLiveOrders
from toss_trading.adapters.toss.order_adapter import OrderBlocked
from toss_trading.adapters.toss.probe import _money
from toss_trading.application.toss_paper import TossPaperPreview
from toss_trading.domain.risk.dry_run import AccountEvidence, LimitIntent, RiskLimits, prepare_manual_limit
from toss_trading.domain.risk.submission import SubmissionState

_KST = timezone(timedelta(hours=9))
_STRATEGY = sha256(b"operator-confirmed-first-domestic-limit-v1").hexdigest()
WINDOW_SECONDS = 45
_CONTROL = 0x544F53534D414E55
STOP_EVENT = "TOSS_MANUAL_STOP"


@dataclass(frozen=True)
class ManualTerms:
    symbol: str
    side: str
    quantity: int
    limit_price: Decimal
    order_cap: Decimal
    domestic_cap: Decimal
    loss_cap: Decimal
    fee_buffer: Decimal


def _active_order_list_is_empty(result: dict) -> bool:
    # An empty complete response is different from a missing page or missing data.
    return (result.get("orders") == [] and result.get("hasNext") is False
            and "nextCursor" in result and result["nextCursor"] is None)


def lock_live_control(conn) -> bool:
    return conn.scalar(select(func.pg_try_advisory_xact_lock(_CONTROL))) is True


class ManualLive:
    def __init__(self, engine, client, market: TossPaperPreview, *, live_enabled: bool,
                 clock=lambda: datetime.now(timezone.utc), create_gateway=TossLiveOrders) -> None:
        self.engine = engine
        self.client = client
        self.market = market
        self.clock = clock
        self.journal = TossSubmissionJournal(engine)
        self.enabled = live_enabled and client is not None
        self._gateway = create_gateway(self.journal, client, live_enabled=self.enabled,
                                       dispatch_allowed=self.allowed, clock=self.clock)

    def allowed(self) -> bool:
        if not self.enabled:
            return False
        with self.engine.connect() as conn:
            stopped = conn.scalar(select(system_event.c.id).where(
                system_event.c.message_code.in_((STOP_EVENT, "PAPER_STOP_ALL"))).limit(1))
        return stopped is None

    def account(self) -> tuple[int, str]:
        if not self.allowed():
            raise OrderBlocked("LIVE_STOPPED_OR_DISABLED")
        rows = self.client.accounts()
        if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("accountType") != "BROKERAGE":
            raise OrderBlocked("LIVE_REQUIRES_SINGLE_BROKERAGE_ACCOUNT")
        seq = rows[0].get("accountSeq")
        digits = rows[0].get("accountNo")
        if (type(seq) is not int or not 0 < seq < 2**63 or not isinstance(digits, str)
                or not digits.isascii() or not digits.isdecimal() or len(digits) < 4):
            raise OrderBlocked("LIVE_ACCOUNT_INVALID")
        return seq, f"••••{digits[-4:]}"

    @staticmethod
    def _intent(account: int, terms: ManualTerms, issued_at: datetime) -> LimitIntent:
        return LimitIntent(account, _STRATEGY, terms.symbol, terms.side, terms.quantity,
                           terms.limit_price, issued_at, 0, terms.fee_buffer)

    def submit(self, account: int, terms: ManualTerms, issued_at: datetime, *, admin_id: UUID) -> str:
        intent = self._intent(account, terms, issued_at)
        with self.engine.begin() as conn:
            if not lock_live_control(conn):
                raise OrderBlocked("LIVE_MANUAL_BUSY")
            if not self.allowed():
                raise OrderBlocked("LIVE_STOPPED_OR_DISABLED")
            prior = self._gateway.lookup_create(intent)
            if prior is not None and prior.state is not SubmissionState.PREPARED:
                return prior.state.value
            if self.journal.acknowledged_count(account) or self.journal.unresolved(account):
                raise OrderBlocked("LIVE_ACCOUNT_HAS_PRIOR_SUBMISSION")

            sample = self.market.observe(terms.symbol)
            now = self.clock()
            if (issued_at > now or now >= issued_at + timedelta(seconds=WINDOW_SECONDS)
                    or sample.session is None or not sample.session.opens_at <= now < sample.session.closes_at
                    or not sample.session.opens_at <= sample.quote.observed_at <= sample.checked_at <= now
                    or (now - sample.quote.observed_at).total_seconds() > 30):
                raise OrderBlocked("LIVE_MARKET_OR_CONFIRMATION_EXPIRED")
            day = now.astimezone(_KST).date()
            if (not _active_order_list_is_empty(self.client.open_orders(account))
                    or not _active_order_list_is_empty(self.client.orders(account, group="CLOSED", first_day=day, last_day=day))):
                raise OrderBlocked("LIVE_BROKER_ORDERS_EXIST")

            evidence, loss_bound = self._inspect_account(account, terms, now)
            limits = RiskLimits(account, _STRATEGY, frozenset({terms.symbol}), terms.order_cap,
                                terms.domestic_cap, terms.domestic_cap, terms.loss_cap, WINDOW_SECONDS)
            timing = LiveOrderApproval(limits, issued_at, issued_at + timedelta(seconds=WINDOW_SECONDS))
            prepare_manual_limit(intent, limits, evidence, sample.session, now=self.clock())
            self._record_confirmation(intent, terms, admin_id)
            self._gateway.create_attended(intent, timing, ReconciledAccount(evidence, 0), sample.session,
                                          verified_downside=loss_bound)
            return SubmissionState.ACKNOWLEDGED.value

    def _record_confirmation(self, intent: LimitIntent, terms: ManualTerms, admin_id: UUID) -> None:
        identity = self._gateway.create_identity(intent)
        with self.engine.begin() as conn:
            conn.execute(insert(system_event).values(
                id=UUID(identity.client_order_id), kind="ADMIN_COMMAND", severity="INFO", subject_type="LIVE_ORDER",
                subject_id=admin_id, message_code="LIVE_MANUAL_ORDER_CONFIRMED", occurred_at=self.clock(),
                context_json={"request_hash": identity.request_hash, "symbol": terms.symbol, "side": terms.side,
                              "quantity": terms.quantity, "limit_price": str(terms.limit_price),
                              "order_cap": str(terms.order_cap), "domestic_cap": str(terms.domestic_cap),
                              "loss_cap": str(terms.loss_cap), "fee_buffer": str(terms.fee_buffer)},
            ).on_conflict_do_nothing(index_elements=["id"]))

    def _inspect_account(self, account: int, terms: ManualTerms, observed_from: datetime) -> tuple[AccountEvidence, Decimal]:
        payload = self.client.holdings(account)
        cash = self.client.buying_power_krw(account)
        sellable = self.client.domestic_sellable_quantity(account, terms.symbol) if terms.side == "SELL" else 0
        try:
            items = payload["items"]
            if cash["currency"] != "KRW" or not isinstance(items, list):
                raise ValueError
            domestic = _money(payload["marketValue"]["amount"]["krw"])
            selected = [item for item in items if item["symbol"] == terms.symbol and item["currency"] == "KRW"]
            if len(selected) > 1:
                raise ValueError
            owned_value = _money(selected[0]["marketValue"]["amount"]) if selected else Decimal(0)
            buying_power = _money(cash["cashBuyingPower"])
            with localcontext() as context:
                context.prec = 48
                if terms.side == "SELL":
                    if not selected or _money(selected[0]["quantity"]) < terms.quantity:
                        raise OrderBlocked("LIVE_INSUFFICIENT_HOLDING")
                    loss_bound = _money(selected[0]["averagePurchasePrice"]) * terms.quantity + terms.fee_buffer
                    if loss_bound <= terms.fee_buffer:
                        raise OrderBlocked("LIVE_COST_BASIS_UNAVAILABLE")
                else:
                    loss_bound = terms.limit_price * terms.quantity + terms.fee_buffer
                if loss_bound > terms.loss_cap:
                    raise OrderBlocked("LIVE_LOSS_BUDGET_EXCEEDED")
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            if isinstance(error, OrderBlocked):
                raise
            raise OrderBlocked("LIVE_ACCOUNT_DATA_INVALID") from None
        return (AccountEvidence(account, terms.symbol, observed_from, buying_power, sellable,
                                owned_value, domestic, None, False), loss_bound)
