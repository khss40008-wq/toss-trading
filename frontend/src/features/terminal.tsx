import { useState } from "react";
import { command, decimalText, krTime } from "../shared/api";
import type { Account, Backtest, Candle, Job, Ledger, Order, Page, PaperRun } from "../shared/api";
import { Field, Form, Select, Table, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";
import { TerminalChart } from "./terminalChart";
import type { Workspace } from "./research";

const tabs = ["전략", "주문", "체결", "수익률"] as const;
const poll = 10000;
const won = (value?: string) => value === undefined ? "—" : `${decimalText(value)}원`;
const percent = (value?: string | null) => value == null ? "—" : new Intl.NumberFormat("ko-KR", {
  style: "percent", signDisplay: "exceptZero", maximumFractionDigits: 2,
}).format(Number(value));
const side = (value: string) => value === "BUY" ? "매수" : value === "SELL" ? "매도" : value;
const states: Record<string, string> = { RUNNING: "가동", PAUSED: "일시 정지", PAUSED_RECOVERY: "복구 대기", STOPPED: "정지",
  READY: "준비", EMERGENCY_STOP: "비상정지", OPEN: "미체결", PARTIALLY_FILLED: "부분 체결", FILLED: "체결", CANCELLED: "취소", EXPIRED: "만료" };

export function Terminal(props: Workspace) {
  const [datasetId, setDatasetId] = useState("");
  const [instrumentId, setInstrumentId] = useState("");
  const [accountId, setAccountId] = useState("");
  const [tab, setTab] = useState<(typeof tabs)[number]>("주문");
  const dataset = props.datasets.find((item) => item.id === datasetId) ?? props.datasets[0];
  const instruments = props.instruments.filter((item) => (!dataset?.source_id || item.source_id === dataset.source_id)
    && (!Array.isArray(dataset?.symbols) || dataset.symbols.includes(item.symbol)));
  const instrument = instruments.find((item) => item.id === instrumentId) ?? instruments[0];
  const candles = useResource<Page<Candle>>(dataset && instrument
    ? `/market/candles?dataset_version_id=${dataset.id}&instrument_id=${instrument.id}&limit=200` : null, props.revision);
  const synthetic = useResource<Page<Account>>("/paper/accounts?limit=200", props.revision, poll);
  const quoteBased = useResource<Page<Account>>("/paper/accounts?mode=TOSS_PAPER&limit=200", props.revision, poll);
  const accounts = [...(synthetic.data?.items ?? []).map((item) => ({ item, mode: "SYNTHETIC" })),
    ...(quoteBased.data?.items ?? []).map((item) => ({ item, mode: "TOSS_PAPER" }))];
  const account = accounts.find(({ item }) => item.id === accountId) ?? accounts[0];
  const path = account ? `/paper/accounts/${account.item.id}` : null;
  const detail = useResource<Account>(path, props.revision, poll);
  const orders = useResource<Page<Order>>(account && (tab === "주문" || tab === "체결") ?
    `/paper/orders?mode=${account.mode}&account_id=${account.item.id}&limit=200` : null, props.revision, poll);
  const ledger = useResource<Page<Ledger>>(path && tab === "체결" ? `${path}/ledger?limit=200` : null, props.revision, poll);
  const runs = useResource<Page<PaperRun>>("/paper/runs?limit=200", props.revision, poll);
  const jobs = useResource<Page<Job>>("/system/jobs?limit=200", props.revision, poll);
  const completed = jobs.data?.items.filter((job) => job.kind === "BACKTEST" && job.status === "COMPLETED")
    .reduce<Job | undefined>((recent, job) => !recent || job.created_at > recent.created_at ? job : recent, undefined);
  const performance = useResource<Backtest>(completed ? `/backtests/${completed.id}` : null, props.revision);
  const metrics = jobs.error || performance.error ? undefined : performance.data?.summary?.metrics;
  const running = runs.data?.items.filter((run) => run.state === "RUNNING").length;
  const accountData = detail.error ? undefined : detail.data;
  const recovery = accountData?.recovery_state;
  const accountState = accountData ? states[accountData.status] ?? accountData.status : "—";
  const latest = candles.data?.items.at(-1);
  const previous = candles.data?.items.at(-2);
  const change = latest && previous && Number(previous.close) > 0
    ? String(Number(latest.close) / Number(previous.close) - 1) : undefined;
  const labelFor = (id?: string) => props.instruments.find((item) => item.id === id)?.symbol ?? "—";
  const paneError = tab === "주문" ? orders.error : tab === "체결" ? ledger.error : tab === "전략" ? runs.error : performance.error || jobs.error;
  const fills = (ledger.data?.items ?? []).filter((item) => item.event_type === "FILL").sort((a, b) => b.occurred_at.localeCompare(a.occurred_at));
  const orderRows = [...(orders.data?.items ?? [])].sort((a, b) => (b.submitted_at ?? "").localeCompare(a.submitted_at ?? ""));

  return <div className="terminal">
    <section className="terminal-summary" aria-label="운용 요약">
      <div><span>Paper 계좌</span><strong>{accountState}</strong><small>{detail.error ? "조회 실패" : recovery === "PAUSED_RECOVERY" ? "복구 대기" : account?.mode === "TOSS_PAPER" ? "실제 시세 모의" : "합성 모의"}</small></div>
      <div><span>가상 현금</span><strong>{won(accountData?.cash)}</strong><small>예약 {won(accountData?.reserved_cash)}</small></div>
      <div><span>가동 중인 모의 전략</span><strong className={running ? "tone-up" : undefined}>{running === undefined || runs.error ? "—" : `${running}건`}</strong><small>{runs.error ? "조회 실패" : "합성 Paper"}</small></div>
      <div><span>최근 백테스트 수익률</span><strong className={metrics ? Number(metrics.total_return) < 0 ? "tone-down" : "tone-up" : undefined}>{percent(metrics?.total_return)}</strong><small>{completed ? krTime(completed.created_at) : "완료된 실행 없음"}</small></div>
    </section>

    <div className="terminal-desk">
      <section className="desk-watch surface" aria-labelledby="watch-heading">
        <header className="surface-head"><h2 id="watch-heading">종목</h2><span>합성</span></header>
        <div className="watch-select"><Select name="dataset" label="데이터셋" value={dataset?.id ?? ""}
          options={props.datasets.map((item) => ({ id: item.id, text: `시드 ${item.seed} · ${item.content_hash.slice(0, 6)}` }))}
          onChange={(value) => { setDatasetId(value); setInstrumentId(""); }} /></div>
        <div className="watch-list" aria-label="차트 종목 선택">
          {instruments.map((item) => <button key={item.id} type="button" aria-pressed={instrument?.id === item.id}
            onClick={() => setInstrumentId(item.id)}><b>{item.symbol}</b><small>{item.name === item.symbol ? item.market : item.name}</small></button>)}
          {!instruments.length && <p className="empty">등록된 합성 종목이 없습니다.</p>}
        </div>
        <details className="data-tools" open={!dataset || undefined}>
          <summary>합성 데이터 생성</summary>
          <Form label="데이터 생성" submit={async (data) => {
            const created = await command<{ id: string }>("/datasets", props.token, {
              start: picked(data, "start"), seed: Number(picked(data, "seed")),
              sessions: Number(picked(data, "sessions")), symbols: [picked(data, "symbol")],
            });
            setDatasetId(created.id);
            setInstrumentId("");
            props.refresh();
            return "합성 데이터셋을 생성했습니다.";
          }}>
            <Field label="시작일"><input name="start" type="date" required defaultValue="2026-01-05" /></Field>
            <Field label="시드"><input name="seed" type="number" required defaultValue="17" min="0" /></Field>
            <Field label="거래일 수"><input name="sessions" type="number" required defaultValue="90" min="2" max="500" /></Field>
            <Field label="합성 종목 코드"><input name="symbol" required defaultValue="SYN001" pattern="SYN[A-Za-z0-9_\-]+" /></Field>
          </Form>
        </details>
      </section>

      <section className="desk-price surface" aria-labelledby="price-heading">
        <header className="surface-head price-head">
          <div><h2 id="price-heading">{instrument?.symbol ?? "일봉 차트"}</h2>
            {instrument && <span>{instrument.name === instrument.symbol ? instrument.market : instrument.name} · 합성 시세</span>}</div>
          <div className="price-value"><strong>{latest ? won(latest.close) : "—"}</strong>
            {change !== undefined && <span className={Number(change) < 0 ? "tone-down" : "tone-up"}>{percent(change)} <small>전봉 대비</small></span>}</div>
        </header>
        {candles.error ? <p className="error" role="alert">{candles.error}</p> : candles.data?.items.length ?
          <TerminalChart key={`${dataset?.id}:${instrument?.id}`} candles={candles.data.items} symbol={instrument?.symbol ?? "합성 종목"} /> :
          <div className="chart-empty"><p>{dataset && instrument ? candles.data ? "이 종목의 일봉이 없습니다." : "일봉 조회 중…" : "합성 데이터셋과 종목을 선택하면 차트가 표시됩니다."}</p></div>}
        {candles.data?.next_cursor && <p className="data-limit">이 화면은 조회된 앞 200봉을 표시합니다.</p>}
      </section>

      <aside className="desk-rail surface" aria-label="계좌 및 운용 상태">
        <div className="rail-account">
        <header className="surface-head"><h2>모의 계좌</h2><a href="#toss-accounts">실계좌 조회</a></header>
        <div className="watch-select"><Select name="account" label="조회 계좌" value={account?.item.id ?? ""}
          options={accounts.map(({ item, mode }) => ({ id: item.id, text: `${mode === "TOSS_PAPER" ? "실제 시세" : "합성"} · ${item.id.slice(0, 8)}` }))}
          onChange={setAccountId} /></div>
        {synthetic.error || quoteBased.error || detail.error ? <p className="error" role="alert">계좌 상태를 확인하지 못했습니다.</p> : null}
        <dl className="desk-readout"><div><dt>상태</dt><dd>{accountState}</dd></div>
          <div><dt>초기 자본</dt><dd>{won(accountData?.initial_cash)}</dd></div>
          <div><dt>가상 현금</dt><dd>{won(accountData?.cash)}</dd></div>
          <div><dt>예약 현금</dt><dd>{won(accountData?.reserved_cash)}</dd></div></dl>
        <a className="desk-link" href={account?.mode === "TOSS_PAPER" ? "#toss-paper" : "#paper"}>모의 계좌 관리</a>
        </div>
        <div className="rail-performance">
        <header className="surface-head"><h2>최근 백테스트</h2><a href="#backtests">결과 비교</a></header>
        {jobs.error || performance.error ? <p className="error" role="alert">백테스트 결과를 확인하지 못했습니다.</p> : null}
        <dl className="desk-readout"><div><dt>수익률</dt><dd className={metrics && Number(metrics.total_return) < 0 ? "tone-down" : "tone-up"}>{percent(metrics?.total_return)}</dd></div>
          <div><dt>최대 낙폭</dt><dd>{percent(metrics?.max_drawdown)}</dd></div>
          <div><dt>승률</dt><dd>{percent(metrics?.win_rate)}</dd></div></dl>
        <a className="desk-link" href="#strategies">전략 설정</a>
        </div>
      </aside>
    </div>

    <section className="surface terminal-blotter" aria-label="운용 내역">
      <div className="blotter-head"><div className="chart-ranges" role="group" aria-label="운용 내역 선택">
        {tabs.map((item) => <button type="button" key={item} aria-pressed={tab === item} onClick={() => setTab(item)}>{item}</button>)}
      </div><span>{tab === "수익률" ? "최근 완료 백테스트" : tab === "전략" ? "합성 Paper" : account?.mode === "TOSS_PAPER" ? "실제 시세 모의" : "합성 모의"}</span></div>
      {paneError ? <p className="error" role="alert">{paneError}</p> : null}
      {tab === "주문" && <Table compact headings={["종목", "방향", "상태", "지정가", "체결 / 주문", "접수 (KST)"]} rows={orderRows.map((item) => ({
        id: item.id, cells: [item.symbol ?? labelFor(item.instrument_id), side(item.side), states[item.status] ?? item.status, won(item.limit_price),
          `${decimalText(item.filled_quantity)} / ${decimalText(item.quantity)}`, krTime(item.submitted_at ?? null)],
      }))} />}
      {tab === "체결" && <Table compact headings={["체결 (KST)", "종목", "수량 변동", "현금 변동"]} rows={fills.map((item) => ({
        id: item.id, cells: [krTime(item.occurred_at), orders.data?.items.find((order) => order.id === item.order_id)?.symbol
          ?? labelFor(item.instrument_id), decimalText(item.quantity_delta), won(item.cash_delta)],
      }))} />}
      {tab === "전략" && <Table compact headings={["전략", "실행 상태", "최근 평가 (KST)"]} rows={(runs.data?.items ?? []).map((item) => ({
        id: item.id, cells: [props.strategies.find((strategy) => strategy.id === accounts.find(({ item: candidate }) => candidate.id === item.account_id)?.item.strategy_id)?.display_name ?? item.id.slice(0, 8),
          states[item.state] ?? item.state, krTime(item.last_evaluated_at)],
      }))} />}
      {tab === "수익률" && (metrics ? <Table compact headings={["수익률", "연환산 수익률", "최대 낙폭", "승률", "청산 건수"]} rows={[
        { id: completed!.id, cells: [percent(metrics.total_return), percent(metrics.cagr), percent(metrics.max_drawdown), percent(metrics.win_rate), metrics.closed_trade_count] },
      ]} /> : <p className="empty">완료된 백테스트의 성과가 여기에 표시됩니다.</p>)}
      {(tab === "주문" && orders.data?.next_cursor || tab === "체결" && ledger.data?.next_cursor || tab === "전략" && runs.data?.next_cursor) &&
        <p className="data-limit">이 화면은 조회된 200건을 표시합니다.</p>}
    </section>
  </div>;
}
