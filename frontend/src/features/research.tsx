import { useState } from "react";
import { command, decimalText, krTime, request } from "../shared/api";
import type { Backtest, Candle, Dataset, Instrument, Job, Page, Strategy, Trade, Version } from "../shared/api";
import { Field, Form, MarketChart, Panel, Select, Table, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";

export type Workspace = {
  token: string;
  strategies: Strategy[];
  datasets: Dataset[];
  instruments: Instrument[];
  revision: number;
  refresh: () => void;
};

const options = (strategies: Strategy[]) => strategies.map((item) => ({ id: item.id, text: item.display_name }));
const dataOptions = (sets: Dataset[]) => sets.map((item) => ({ id: item.id, text: `시드 ${item.seed} · ${item.content_hash.slice(0, 8)}` }));
const symbols = (items: Instrument[]) => items.map((item) => ({ id: item.id, text: item.symbol }));
const versionOptions = (items: Version[]) => items.map((item) => ({ id: item.id, text: `버전 ${item.version} · ${item.parameters_json.short_window}/${item.parameters_json.long_window}일` }));

export function Dashboard(props: Workspace) {
  const [dataset, setDataset] = useState("");
  const [instrument, setInstrument] = useState("");
  const activeDataset = dataset || props.datasets[0]?.id || "";
  const activeInstrument = instrument || props.instruments[0]?.id || "";
  const result = useResource<Page<Candle>>(activeDataset && activeInstrument
    ? `/market/candles?dataset_version_id=${activeDataset}&instrument_id=${activeInstrument}&limit=200` : null, props.revision);
  return <div className="stack">
    <div className="metrics">
      <article><span>합성 데이터셋</span><strong>{props.datasets.length}</strong><small>등록된 표본</small></article>
      <article><span>등록 전략</span><strong>{props.strategies.length}</strong><small>국내 일봉 이동평균</small></article>
      <article><span>합성 종목</span><strong>{props.instruments.length}</strong><small>KRX 형식 · KRW</small></article>
    </div>
    <Panel title="합성 시장" note="국내 일봉 · 원화 · 한국 표준시">
      <div className="filters"><Select name="dataset" options={dataOptions(props.datasets)} label="데이터셋" value={activeDataset} onChange={setDataset} />
        <Select name="instrument" options={symbols(props.instruments)} label="종목" value={activeInstrument} onChange={setInstrument} /></div>
      {result.error && <p role="alert" className="error">{result.error}</p>}
      <MarketChart candles={result.data?.items} label="합성 일봉 가격 차트" />
    </Panel>
    <Panel title="합성 데이터 생성">
      <Form label="데이터 생성" submit={async (data) => {
        const created = await command<{ id: string }>("/datasets", props.token, {
          start: picked(data, "start"), seed: Number(picked(data, "seed")),
          sessions: Number(picked(data, "sessions")), symbols: [picked(data, "symbol")],
        });
        setDataset(created.id);
        props.refresh();
        return "합성 데이터셋을 생성했습니다.";
      }}>
        <Field label="시작일"><input name="start" type="date" required defaultValue="2026-01-05" /></Field>
        <Field label="시드"><input name="seed" type="number" required defaultValue="17" min="0" /></Field>
        <Field label="거래일 수"><input name="sessions" type="number" required defaultValue="90" min="2" max="500" /></Field>
        <Field label="합성 종목 코드"><input name="symbol" required defaultValue="SYN001" pattern="SYN[A-Za-z0-9_\-]+" /></Field>
      </Form>
    </Panel>
  </div>;
}

export function Strategies(props: Workspace) {
  const [strategy, setStrategy] = useState("");
  const versions = useResource<Page<Version>>(strategy ? `/strategies/${strategy}/versions` : null, props.revision);
  return <div className="stack">
    <Panel title="이동평균 교차 전략">
      <Form label="전략 등록" submit={async (data) => {
        const created = await command<{ id: string }>("/strategies", props.token, {
          slug: picked(data, "slug"), display_name: picked(data, "display_name"),
        });
        setStrategy(created.id);
        props.refresh();
      }}>
        <Field label="전략 이름"><input name="display_name" required maxLength={128} placeholder="국내 일봉 이동평균" /></Field>
        <Field label="식별자"><input name="slug" required maxLength={64} pattern="[a-z0-9][a-z0-9\-]*" placeholder="daily-sma" /></Field>
      </Form>
    </Panel>
    <Panel title="전략 버전" note="기간을 바꾸면 새 버전을 만듭니다. 기존 실행은 원래 버전을 사용합니다.">
      <Form label="버전 저장" submit={async (data) => {
        await command(`/strategies/${strategy}/versions`, props.token, {
          short_window: Number(picked(data, "short_window")), long_window: Number(picked(data, "long_window")),
        });
        props.refresh();
      }}>
        <Select name="strategy" options={options(props.strategies)} label="전략" value={strategy} onChange={setStrategy} />
        <Field label="단기 평균 (거래일)"><input type="number" required min="1" max="249" name="short_window" defaultValue="5" /></Field>
        <Field label="장기 평균 (거래일)"><input type="number" required min="2" max="250" name="long_window" defaultValue="20" /></Field>
      </Form>
      {versions.error && <p role="alert" className="error">{versions.error}</p>}
      <Table headings={["버전", "단기 평균", "장기 평균"]} rows={(versions.data?.items ?? []).map((item) => ({
        id: item.id, cells: [item.version, `${item.parameters_json.short_window}일`, `${item.parameters_json.long_window}일`],
      }))} />
    </Panel>
  </div>;
}

export function RunInputs({ props }: { props: Workspace }) {
  const [strategy, setStrategy] = useState("");
  const versions = useResource<Page<Version>>(strategy ? `/strategies/${strategy}/versions` : null, props.revision);
  return <>
    <Select name="strategy" options={options(props.strategies)} label="전략" value={strategy} onChange={setStrategy} />
    <Select name="strategy_version_id" options={versionOptions(versions.data?.items ?? [])} label="전략 버전" />
    <Select name="dataset_version_id" options={dataOptions(props.datasets)} label="데이터셋" />
    <Select name="instrument_id" options={symbols(props.instruments)} label="종목" />
    {versions.error && <p role="alert" className="error">{versions.error}</p>}
  </>;
}

export function Backtests(props: Workspace) {
  const [selected, setSelected] = useState("");
  const [comparison, setComparison] = useState("");
  const jobs = useResource<Page<Job>>("/system/jobs?limit=200", props.revision, 1800);
  const details = useResource<Backtest>(selected ? `/backtests/${selected}` : null, 0, 1800);
  const trades = useResource<Page<Trade>>(details.data?.status === "COMPLETED"
    ? `/backtests/${selected}/trades?limit=200` : null);
  const entries = (jobs.data?.items ?? []).filter((item) => item.kind === "BACKTEST")
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  const completed = entries.filter((item) => item.status === "COMPLETED")
    .map((item) => ({ id: item.id, text: `${krTime(item.created_at)} · ${item.id.slice(0, 8)}` }));
  return <div className="stack">
    <Panel title="백테스트 실행" note="과거 시뮬레이션 · 합성 일봉만 사용">
      <Form label="백테스트 요청" submit={async (data) => {
        const datasetId = picked(data, "dataset_version_id");
        const dataset = props.datasets.find((item) => item.id === datasetId);
        if (!dataset) throw new Error("데이터셋을 선택해 주세요.");
        const created = await command<{ id: string }>("/backtests", props.token, {
          strategy_version_id: picked(data, "strategy_version_id"), dataset_version_id: datasetId,
          instrument_id: picked(data, "instrument_id"), seed: dataset.seed, initial_cash: picked(data, "initial_cash"),
          fee_bps: picked(data, "fee_bps"), sell_tax_bps: picked(data, "sell_tax_bps"), slippage_bps: picked(data, "slippage_bps"),
        });
        setSelected(created.id);
        return "백테스트를 대기열에 추가했습니다.";
      }}>
        <RunInputs props={props} />
        <Field label="초기 자본 (원)"><input name="initial_cash" inputMode="decimal" required defaultValue="1000000" /></Field>
        <Field label="수수료 (bp)"><input name="fee_bps" inputMode="decimal" required defaultValue="1" /></Field>
        <Field label="매도세 (bp)"><input name="sell_tax_bps" inputMode="decimal" required defaultValue="0" /></Field>
        <Field label="슬리피지 (bp)"><input name="slippage_bps" inputMode="decimal" required defaultValue="0" /></Field>
      </Form>
    </Panel>
    <Panel title="실행 결과">
      {jobs.error && <p role="alert" className="error">{jobs.error}</p>}
      <Table headings={["요청 시각 (KST)", "상태", "결과"]} rows={entries.map((item) => ({
        id: item.id, cells: [krTime(item.created_at), item.status, <button type="button" className="secondary"
          onClick={() => setSelected(item.id)}>조회 {item.id.slice(0, 8)}</button>],
      }))} />
      {details.error && <p role="alert" className="error">{details.error}</p>}
      {details.data && <p role="status">선택한 실행 · {details.data.status} {details.data.failure_code ?? ""}</p>}
      {details.data?.summary && <><dl className="summary">
        <div><dt>수익률 (비율)</dt><dd>{decimalText(details.data.summary.metrics.total_return)}</dd></div>
        <div><dt>연환산 수익률</dt><dd>{decimalText(details.data.summary.metrics.cagr)}</dd></div>
        <div><dt>최대 낙폭</dt><dd>{decimalText(details.data.summary.metrics.max_drawdown)}</dd></div>
        <div><dt>승률</dt><dd>{decimalText(details.data.summary.metrics.win_rate)}</dd></div>
      </dl><MarketChart equity={details.data.summary.equity_curve} label="백테스트 자산곡선" />
      <Table headings={["체결 시각 (KST)", "방향", "수량", "가격", "비용"]} rows={(trades.data?.items ?? []).map((trade) => ({
        id: trade.id, cells: [krTime(trade.fill_at), trade.side, decimalText(trade.quantity), decimalText(trade.price), decimalText(trade.fee)],
      }))} /></>}
    </Panel>
    <Panel title="백테스트 비교">
      <Form label="비교하기" submit={async (data) => {
        const result = await request<{ return_difference: string }>("/backtests/compare", { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ left_id: picked(data, "left"), right_id: picked(data, "right") }),
        });
        setComparison(result.return_difference);
        return "같은 조건의 실행을 비교했습니다.";
      }}>
        <Select name="left" label="기준 실행" options={completed} />
        <Select name="right" label="비교 실행" options={completed} />
      </Form>
      {comparison && <p>수익률 차이 (비율) · {decimalText(comparison)}</p>}
    </Panel>
  </div>;
}
