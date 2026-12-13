import { useRef, useState } from "react";
import { command, decimalText, krTime } from "../shared/api";
import type { Account, Job, Ledger, Order, Page, PaperRun, Policy, Position, RiskEvent, SystemEvent } from "../shared/api";
import { Field, Form, Panel, Select, Table, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";
import { RunInputs } from "./research";
import type { Workspace } from "./research";

const orderChecks: Record<string, string> = {
  FILLED: "가상 체결을 원장에 기록했습니다.", OPEN: "가상 주문을 접수했습니다.",
  OUTSIDE_SESSION: "정규장 연속 거래 시간이 아닙니다.", QUOTE_STALE: "시세가 오래되어 체결하지 않았습니다.",
  LIMIT_NOT_REACHED: "지정가에 도달하지 않았습니다.", QUOTE_NOT_LATER_THAN_ORDER: "주문 이후 시세를 기다리고 있습니다.",
  EXPIRED: "가상 주문이 만료되어 예약을 해제했습니다.",
};

export function Paper(props: Workspace & { mode?: "TOSS_PAPER" }) {
  const toss = props.mode === "TOSS_PAPER";
  const [selected, setSelected] = useState("");
  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision((value) => value + 1);
  const accounts = useResource<Page<Account>>(toss ? "/paper/accounts?mode=TOSS_PAPER" : "/paper/accounts", revision, 2000);
  const accountId = selected || accounts.data?.items[0]?.id || "";
  const path = accountId ? `/paper/accounts/${accountId}` : null;
  const detail = useResource<Account>(path, revision, 2000);
  const positions = useResource<Page<Position>>(path ? `${path}/positions` : null, revision, 2000);
  const ledger = useResource<Page<Ledger>>(path ? `${path}/ledger` : null, revision, 2000);
  const policies = useResource<Page<Policy>>(accountId ? `/risk/policies?account_id=${accountId}` : null, revision);
  const runs = useResource<Page<PaperRun>>(toss ? null : "/paper/runs", revision, 1800);
  const orders = useResource<Page<Order>>(toss ? accountId ? `/paper/orders?mode=TOSS_PAPER&account_id=${accountId}` : null : "/paper/orders", revision, 1800);
  const risk = useResource<Page<RiskEvent>>("/risk/events", revision, 3500);
  const accountOrders = (orders.data?.items ?? []).filter((item) => item.account_id === accountId);
  const accountRuns = (runs.data?.items ?? []).filter((item) => item.account_id === accountId);
  const [actionStatus, setActionStatus] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const orderAttempt = useRef<{ input: string; key: string } | null>(null);
  async function act(path: string) {
    if (actionBusy) return;
    setActionBusy(true);
    setActionStatus("");
    try {
      const result = await command<{ status?: string }>(path, props.token);
      refresh();
      setActionStatus(result.status ? orderChecks[result.status] ?? `처리 결과 ${result.status}` : "변경을 저장했습니다.");
    } catch (failure) {
      setActionStatus(failure instanceof Error ? failure.message : "변경 실패");
    } finally {
      setActionBusy(false);
    }
  }
  const accountOptions = (accounts.data?.items ?? []).map((item) => ({
    id: item.id, text: `${props.strategies.find((strategy) => strategy.id === item.strategy_id)?.display_name ?? "가상 계좌"} · ${item.id.slice(0, 8)}`,
  }));
  const policyOptions = (policies.data?.items ?? []).map((item) => ({
    id: item.id, text: `정책 ${item.version} · ${item.allowed_symbols_json.join(", ")}`,
  }));
  return <div className="stack">
    <Panel title="가상 계좌" note="모의매매 · 가상 주문·체결·잔고">
      <Form label="가상 계좌 생성" submit={async (data) => {
        const account = await command<{ id: string }>("/paper/accounts", props.token, {
          strategy_id: picked(data, "strategy_id"), initial_cash: picked(data, "initial_cash"), mode: props.mode,
        });
        setSelected(account.id);
        refresh();
      }}>
        <Select name="strategy_id" label="계좌 전략" options={props.strategies.map((item) => ({
          id: item.id, text: item.display_name,
        }))} />
        <Field label="가상 초기 현금 (원)"><input name="initial_cash" inputMode="decimal" required defaultValue="1000000" /></Field>
      </Form>
      <div className="filters"><Select name="selected_account" label="조회할 가상 계좌"
        options={accountOptions} value={accountId} onChange={setSelected} /></div>
      {detail.error && <p role="alert" className="error">{detail.error}</p>}
      {detail.data && <dl className="summary"><div><dt>가상 현금</dt><dd>{decimalText(detail.data.cash)}원</dd></div>
        <div><dt>예약 현금</dt><dd>{decimalText(detail.data.reserved_cash)}원</dd></div>
        <div><dt>상태</dt><dd>{detail.data.status}</dd></div><div><dt>복구</dt><dd>{detail.data.recovery_state}</dd></div></dl>}
    </Panel>
    <div className="columns">
      <Panel title="위험 정책" note={toss ? "가상 주문과 체결을 검사할 때 최신 버전을 적용합니다." : "새 버전은 이후 시작하는 실행에서 선택합니다."}>
        <Form label="정책 저장" submit={async (data) => {
          if (!accountId) throw new Error("가상 계좌를 먼저 선택해 주세요.");
          await command("/risk/policies", props.token, {
            account_id: accountId, allowed_symbols: [toss ? picked(data, "symbol").toUpperCase() : picked(data, "symbol")],
            max_order_amount: picked(data, "max_order_amount"), max_position_amount: picked(data, "max_position_amount"),
            max_positions: Number(picked(data, "max_positions")), stale_data_limit: Number(picked(data, "stale_data_limit")),
          });
          refresh();
        }}>
          {toss ? <Field label="허용 종목 코드"><input name="symbol" pattern="[A-Za-z0-9]{6}" required /></Field> :
            <Field label="허용 합성 종목"><select name="symbol" required><option value="">선택</option>
              {props.instruments.map((item) => <option key={item.id} value={item.symbol}>{item.symbol}</option>)}</select></Field>}
          <Field label="최대 주문액 (원)"><input name="max_order_amount" inputMode="decimal" required defaultValue="1000000" /></Field>
          <Field label="최대 포지션 (원)"><input name="max_position_amount" inputMode="decimal" required defaultValue="1000000" /></Field>
          <Field label="종목 수 한도"><input name="max_positions" type="number" min="1" max="32" required defaultValue="1" /></Field>
          <Field label="신선도 한도 (초)"><input name="stale_data_limit" type="number" min="1" max={toss ? 30 : 86400} required defaultValue={toss ? 30 : 300} /></Field>
        </Form>
      </Panel>
      {toss ? <Panel title="가상 지정가 주문" note="모의 비용은 매수·매도 수수료 0.05%, 매도세 0.20%를 각각 원 단위로 올림 적용합니다.">
        <Form label="가상 주문 접수" submit={async (data) => {
          if (!accountId) throw new Error("가상 계좌를 먼저 선택해 주세요.");
          const order = {
            symbol: picked(data, "symbol").toUpperCase(), side: picked(data, "side"),
            quantity: Number(picked(data, "quantity")), limit_price: picked(data, "limit_price"),
          };
          const input = JSON.stringify([accountId, order]);
          if (orderAttempt.current?.input !== input) orderAttempt.current = { input, key: crypto.randomUUID() };
          await command(`/toss-paper/accounts/${accountId}/orders`, props.token, order, "POST", orderAttempt.current.key);
          orderAttempt.current = null;
          refresh();
          return "가상 주문을 접수했습니다.";
        }}>
          <Field label="주문 종목 코드"><input name="symbol" pattern="[A-Za-z0-9]{6}" required /></Field>
          <Field label="주문 방향"><select name="side"><option value="BUY">매수</option><option value="SELL">매도</option></select></Field>
          <Field label="주문 수량"><input name="quantity" type="number" min="1" max="1000000" defaultValue="1" required /></Field>
          <Field label="주문 지정가 (원)"><input name="limit_price" inputMode="numeric" pattern="[1-9][0-9]{0,11}" required /></Field>
        </Form>
      </Panel> : <Panel title="모의매매 시작">
        <Form label="Paper 시작" submit={async (data) => {
          if (!accountId) throw new Error("가상 계좌를 먼저 선택해 주세요.");
          await command("/paper/runs", props.token, {
            account_id: accountId, strategy_version_id: picked(data, "strategy_version_id"),
            dataset_version_id: picked(data, "dataset_version_id"), instrument_id: picked(data, "instrument_id"),
            policy_id: picked(data, "policy_id"),
          });
          refresh();
          return "모의매매 실행을 시작했습니다.";
        }}>
          <RunInputs props={props} />
          <Select label="위험 정책 버전" name="policy_id" options={policyOptions} />
        </Form>
      </Panel>}
    </div>
    <Panel title="가상 실행과 주문">
      {actionStatus && <p role="status">{actionStatus}</p>}
      {!toss && <Table headings={["실행", "상태", "마지막 평가 (KST)", "조작"]} rows={accountRuns.map((run) => ({
        id: run.id, cells: [run.id.slice(0, 8), run.state, krTime(run.last_evaluated_at),
          <div className="actions"><button className="secondary" type="button" disabled={actionBusy || run.state !== "RUNNING"}
            onClick={() => void act(`/paper/runs/${run.id}/pause`)}>일시 정지</button>
          <button className="secondary" type="button" disabled={actionBusy || run.state === "STOPPED"}
            onClick={() => void act(`/paper/runs/${run.id}/stop`)}>실행 정지</button></div>],
      }))} />}
      <Table headings={["가상 주문", "방향", "체결 / 수량", "지정가", "상태", "조작"]} rows={accountOrders.map((order) => ({
        id: order.id, cells: [order.symbol ?? order.id.slice(0, 8), order.side, `${order.filled_quantity} / ${order.quantity}`,
          decimalText(order.limit_price), order.status, <div className="actions">{toss && <button className="secondary" type="button"
            disabled={actionBusy || !["OPEN", "PARTIALLY_FILLED"].includes(order.status)}
            onClick={() => void act(`/toss-paper/orders/${order.id}/check`)}>체결 조건 확인</button>}
          <button className="secondary" type="button"
            disabled={actionBusy || !["OPEN", "PARTIALLY_FILLED"].includes(order.status)}
            onClick={() => void act(`/paper/orders/${order.id}/cancel`)}>잔량 취소</button></div>],
      }))} />
    </Panel>
    <Panel title="가상 포지션과 원장">
      <Table headings={["종목", "가상 수량", "평균원가", "실현손익"]} rows={(positions.data?.items ?? []).map((item) => ({
        id: item.instrument_id, cells: [item.symbol ?? props.instruments.find((instrument) => instrument.id === item.instrument_id)?.symbol ?? item.instrument_id.slice(0, 8),
          decimalText(item.quantity), decimalText(item.average_cost), decimalText(item.realized_pnl)],
      }))} />
      <Table headings={["원장 사건", "시각 (KST)", "현금 변동", "예약 변동"]} rows={(ledger.data?.items ?? []).map((item) => ({
        id: item.id, cells: [item.event_type, krTime(item.occurred_at), decimalText(item.cash_delta), decimalText(item.reserved_cash_delta)],
      }))} />
    </Panel>
    <Panel title="위험 기록"><Table headings={["시각 (KST)", "판정", "사유"]} rows={(risk.data?.items ?? []).map((item) => ({
      id: item.id, cells: [krTime(item.occurred_at), item.decision, item.code],
    }))} /></Panel>
  </div>;
}

export function Operations(props: Workspace) {
  const [revision, setRevision] = useState(0);
  const jobs = useResource<Page<Job>>("/system/jobs", revision, 2200);
  const events = useResource<Page<SystemEvent>>("/system/events", revision, 3500);
  return <div className="stack">
    <Panel title="전체 비상 정지" note="모든 가상 실행을 정지하고 새 Paper 실행을 차단합니다.">
      <div className="danger"><Form label="전체 비상 정지" submit={async () => {
        const result = await command<{ confirmed: boolean; stopped_accounts: number }>("/paper/stop-all", props.token);
        if (!result.confirmed) throw new Error("정지 확정을 확인하지 못했습니다.");
        setRevision((value) => value + 1);
        return `전체 비상 정지를 확정했습니다. 변경 계좌 ${result.stopped_accounts}개.`;
      }}><label className="check"><input type="checkbox" required /> 모든 가상 실행 정지를 확인합니다.</label></Form></div>
    </Panel>
    <Panel title="작업 대기열">
      {jobs.error && <p role="alert" className="error">{jobs.error}</p>}
      <Table headings={["시각 (KST)", "작업", "상태", "시도"]} rows={(jobs.data?.items ?? []).map((item) => ({
        id: item.id, cells: [krTime(item.created_at), item.kind, item.status, item.attempts],
      }))} />
    </Panel>
    <Panel title="운영 감사 기록">
      {events.error && <p role="alert" className="error">{events.error}</p>}
      <Table headings={["시각 (KST)", "종류", "등급", "사유"]} rows={(events.data?.items ?? []).map((item) => ({
        id: item.id, cells: [krTime(item.occurred_at), item.kind, item.severity, item.message_code],
      }))} />
    </Panel>
  </div>;
}
