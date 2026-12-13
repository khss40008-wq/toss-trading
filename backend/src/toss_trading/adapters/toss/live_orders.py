"""Explicit, unwired live-order boundary for domestic limit orders."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from typing import Callable
from uuid import NAMESPACE_URL, uuid5

from toss_trading.adapters.persistence.toss_submissions import TossSubmissionJournal
from toss_trading.adapters.toss.order_adapter import (
    OrderAcknowledgement, OrderBlocked, OrderUnconfirmed, _HIGH_VALUE_KRW, _ORDER_ID, _match,
    limit_order_fields,
)
from toss_trading.adapters.toss.read_client import BrokerError, TossReadClient, Transport, _exchange
from toss_trading.domain.risk.dry_run import (
    AccountEvidence, DryRunBlocked, LimitIntent, RiskLimits, TradingWindow, prepare_dry_run, prepare_manual_limit,
)
from toss_trading.domain.risk.execution_reconciliation import (
    ExecutionCheck, LedgerExecution, OrderReference, reconcile_execution,
)
from toss_trading.domain.risk.submission import Submission, SubmissionBlocked, SubmissionState

_MUTATION = re.compile(r"/api/v1/orders(?:/[A-Za-z0-9_-]{1,256}/(?:modify|cancel))?")
_OPEN_ORDER = frozenset({"PENDING", "PARTIAL_FILLED"})


def _live_https(method: str, target: str, headers: dict[str, str], body: bytes | None) -> tuple[int, object]:
    if method != "POST" or not _match(_MUTATION, target):
        raise BrokerError("TOSS_ROUTE_BLOCKED")
    return _exchange(method, target, headers, body)


@dataclass(frozen=True)
class LiveOrderApproval:
    limits: RiskLimits = field(repr=False)
    starts_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class ReconciledAccount:
    """Trusted account evidence reconciled through the recorded ACK count."""

    evidence: AccountEvidence = field(repr=False)
    acknowledged_submissions: int


@dataclass(frozen=True)
class ManagedOrder:
    intent: LimitIntent = field(repr=False)
    broker_order_id: str = field(repr=False)
    replaced_order_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Mutation:
    identity: Submission = field(repr=False)
    path: str = field(repr=False)
    body: bytes | None = field(repr=False)
    check_client_id: bool = False


def _client_id(intent: LimitIntent, operation: str, target_id: str | None) -> str:
    stamp = None if operation == "cancel" else intent.decided_at.astimezone(timezone.utc).isoformat()
    sequence = None if operation == "cancel" else intent.sequence
    key = ["toss-live-v1", operation, intent.account_seq, intent.strategy_fingerprint, intent.symbol,
           target_id, stamp, sequence]
    return str(uuid5(NAMESPACE_URL, json.dumps(key, separators=(",", ":"))))


def _mutation(intent: LimitIntent, operation: str, target: str | None = None) -> _Mutation:
    if operation != "create" and not _match(_ORDER_ID, target):
        raise OrderBlocked("TOSS_INVALID_BROKER_ORDER_ID")
    key = _client_id(intent, operation, target)
    path = "/api/v1/orders" if operation == "create" else f"/api/v1/orders/{target}/{operation}"
    body = None
    if operation != "cancel":
        values = limit_order_fields(intent.quantity, intent.limit_price, _HIGH_VALUE_KRW - 1)
        if operation == "create":
            values.update(clientOrderId=key, symbol=intent.symbol, side=intent.side)
        body = json.dumps(values, separators=(",", ":"), sort_keys=True).encode("ascii")
    scope_identity = json.dumps([intent.account_seq, intent.strategy_fingerprint, intent.symbol, intent.side])
    request_hash = sha256(scope_identity.encode() + b"\n" + path.encode() + b"\n" + (body or b"")).hexdigest()
    return _Mutation(Submission(intent.account_seq, key, request_hash), path, body, operation == "create")


class TossLiveOrders:
    """Own one dispatch attempt. Runtime callers must enforce their approval boundary."""

    def __init__(self, journal: TossSubmissionJournal, reader: TossReadClient, *, live_enabled: bool = False,
                 transport: Transport = _live_https, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 dispatch_allowed: Callable[[], bool] | None = None) -> None:
        self._journal = journal
        self._reader = reader
        self._enabled = live_enabled
        self._transport = transport
        self._clock = clock
        self._dispatch_allowed = dispatch_allowed

    def create(self, intent: LimitIntent, approval: LiveOrderApproval, account: ReconciledAccount,
               session: TradingWindow, *, stopped: bool = True) -> ManagedOrder:
        def authorize():
            stamp = self._authorize(intent, approval, session, stopped)
            prepare_dry_run(intent, approval.limits, account.evidence, session, now=stamp)

        return self._create(intent, authorize, account=account)

    def create_attended(self, intent: LimitIntent, approval: LiveOrderApproval, account: ReconciledAccount,
                        session: TradingWindow, *, verified_downside: Decimal) -> ManagedOrder:
        if account.acknowledged_submissions != 0:
            raise OrderBlocked("TOSS_ATTENDED_ORDER_REQUIRES_FRESH_JOURNAL")
        if (not verified_downside.is_finite() or verified_downside <= 0
                or verified_downside > approval.limits.max_daily_loss):
            raise OrderBlocked("TOSS_ATTENDED_RISK_LIMIT")

        def authorize():
            stamp = self._authorize(intent, approval, session, False)
            prepare_manual_limit(intent, approval.limits, account.evidence, session, now=stamp)

        return self._create(intent, authorize, account=account)

    def _create(self, intent: LimitIntent, authorize: Callable[[], None], *, account: ReconciledAccount) -> ManagedOrder:
        authorize()
        order = self._dispatch(_mutation(intent, "create"), authorize, account=account)
        return ManagedOrder(intent, order.broker_order_id)

    def lookup_create(self, intent: LimitIntent) -> Submission | None:
        try:
            return self._journal.lookup(self.create_identity(intent))
        except SubmissionBlocked:
            return None

    @staticmethod
    def create_identity(intent: LimitIntent) -> Submission:
        return _mutation(intent, "create").identity

    def modify(self, source: ManagedOrder, replacement: LimitIntent, approval: LiveOrderApproval,
               account: ReconciledAccount, session: TradingWindow, *, stopped: bool = True) -> ManagedOrder:
        def authorize():
            stamp = self._authorize(replacement, approval, session, stopped)
            prepare_dry_run(replacement, approval.limits, account.evidence, session, now=stamp)

        authorize()
        if self._scope(source.intent) != self._scope(replacement):
            raise OrderBlocked("TOSS_ORDER_SCOPE_MISMATCH")
        self._verify_open_order(source)
        order = self._dispatch(_mutation(replacement, "modify", source.broker_order_id), authorize,
                               account=account, source=source)
        return ManagedOrder(replacement, order.broker_order_id, source.broker_order_id)

    def cancel(self, source: ManagedOrder, approval: LiveOrderApproval, session: TradingWindow,
               *, stopped: bool = True) -> OrderAcknowledgement:
        def authorize():
            self._authorize(source.intent, approval, session, stopped)

        authorize()
        self._verify_open_order(source)
        return self._dispatch(_mutation(source.intent, "cancel", source.broker_order_id), authorize, source=source)

    def reconcile(self, source: ManagedOrder, ledger: tuple[LedgerExecution, ...]) -> ExecutionCheck:
        report = self._read_owned_order(source)
        intent = source.intent
        return reconcile_execution(OrderReference(source.broker_order_id, intent.symbol, intent.side,
                                                  intent.quantity, intent.limit_price),
                                   report, ledger)

    @staticmethod
    def _scope(intent: LimitIntent) -> tuple:
        return intent.account_seq, intent.strategy_fingerprint, intent.symbol, intent.side

    def _authorize(self, intent: LimitIntent, approval: LiveOrderApproval, session: TradingWindow,
                   stopped: bool) -> datetime:
        if (self._enabled is not True or stopped is not False or self._dispatch_allowed is None
                or self._dispatch_allowed() is not True):
            raise OrderBlocked("TOSS_LIVE_ORDER_DISABLED")
        now = self._clock()
        if (any(value.utcoffset() is None for value in (now, approval.starts_at, approval.expires_at,
                                                        session.opens_at, session.closes_at))
                or not approval.starts_at <= now < approval.expires_at):
            raise OrderBlocked("TOSS_LIVE_APPROVAL_EXPIRED")
        limits = approval.limits
        if (intent.account_seq != limits.account_seq or intent.strategy_fingerprint != limits.strategy_fingerprint
                or intent.symbol not in limits.symbols or session.is_open is not True
                or not session.opens_at <= now < session.closes_at):
            raise OrderBlocked("TOSS_ORDER_SCOPE_MISMATCH")
        return now

    def _read_owned_order(self, source: ManagedOrder) -> dict:
        intent = source.intent
        if not _match(_ORDER_ID, source.broker_order_id):
            raise OrderBlocked("TOSS_INVALID_BROKER_ORDER_ID")
        parent = source.replaced_order_id
        command = _mutation(intent, "create" if parent is None else "modify", parent)
        try:
            recorded = self._journal.lookup(command.identity)
        except SubmissionBlocked:
            raise OrderBlocked("TOSS_ORDER_NOT_OWNED") from None
        if recorded.state is not SubmissionState.ACKNOWLEDGED or recorded.broker_order_id != source.broker_order_id:
            raise OrderBlocked("TOSS_ORDER_NOT_OWNED")
        report = self._reader.order_detail(intent.account_seq, source.broker_order_id)
        if (report.get("orderId"), report.get("symbol"), report.get("side"), report.get("orderType"),
                report.get("currency")) != (source.broker_order_id, intent.symbol, intent.side, "LIMIT", "KRW"):
            raise OrderBlocked("TOSS_ORDER_LOOKUP_MISMATCH")
        return report

    def _verify_open_order(self, source: ManagedOrder) -> None:
        report = self._read_owned_order(source)
        status = report.get("status")
        if not isinstance(status, str) or status not in _OPEN_ORDER:
            raise OrderBlocked("TOSS_ORDER_NOT_OPEN")

    def _dispatch(self, command: _Mutation, authorize: Callable[[], None], *, account: ReconciledAccount | None = None,
                  source: ManagedOrder | None = None) -> OrderAcknowledgement:
        identity = command.identity
        self._journal.prepare(identity)
        if self._journal.unresolved(identity.account_seq) is not None:
            raise SubmissionBlocked("account has an unresolved submission")
        expected = account.acknowledged_submissions if account else None
        if account is not None and (type(expected) is not int or expected < 0
                                    or self._journal.acknowledged_count(identity.account_seq) != expected):
            raise SubmissionBlocked("account evidence predates a broker acknowledgement")
        token = self._reader._access_token()
        headers = {"Authorization": f"Bearer {token.value}", "Accept": "application/json",
                   "X-Tossinvest-Account": str(identity.account_seq)}
        if command.body is not None:
            headers["Content-Type"] = "application/json"
        authorize()

        def final_check():
            try:
                if source is not None:
                    self._verify_open_order(source)
                authorize()
            except (OrderBlocked, DryRunBlocked, BrokerError):
                raise
            except Exception:
                raise OrderBlocked("TOSS_PRE_DISPATCH_CHECK_FAILED") from None

        self._journal.begin_send(identity, expected_acknowledgements=expected, pre_dispatch=final_check)
        try:
            status, reply = self._transport("POST", command.path, headers, command.body)
            result = reply.get("result") if status == 200 and isinstance(reply, dict) and "error" not in reply else None
            if not isinstance(result, dict) or not _match(_ORDER_ID, result.get("orderId")):
                raise OrderUnconfirmed()
            if command.check_client_id and result.get("clientOrderId") != identity.client_order_id:
                raise OrderUnconfirmed()
            broker_id = result["orderId"]
            self._journal.acknowledge(identity, broker_id)
        except BaseException as error:
            try:
                self._journal.mark_unknown(identity)
            except Exception:
                # The already committed SENDING row still blocks later dispatches.
                pass
            if not isinstance(error, Exception):
                raise
            raise OrderUnconfirmed() from None
        return OrderAcknowledgement(broker_id, identity.client_order_id if command.check_client_id else None)
