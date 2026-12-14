import { useEffect, useState } from "react";
import { decimalText, krTime, request } from "../shared/api";
import type { Candle } from "../shared/api";
import { Field, Select } from "../shared/ui";
import { useResource } from "../shared/useResource";
import { TerminalChart } from "./terminalChart";
import type { AccountRead } from "./tossAccounts";
import { TossOrderHistory } from "./tossOrderHistory";

type Stock = { symbol: string; name: string; market: string };
type Quote = { price: string; observed_at: string; stale: boolean };
type Bar = Pick<Candle, "as_of" | "open" | "high" | "low" | "close" | "volume">;
const won = (value?: string) => value === undefined ? "—" : `${decimalText(value)}원`;
const domestic = (symbol: string) => /^[A-Z0-9]{6}$/.test(symbol);

export function LiveTerminal({ token, revision }: { token: string; revision: number }) {
  const [symbol, setSymbol] = useState("");
  const [query, setQuery] = useState("");
  const [accountKey, setAccountKey] = useState("");
  const [balance, setBalance] = useState<{ key: string; overview: AccountRead["overview"] }>();
  const [choicesRevision, setChoicesRevision] = useState(0);
  const [accountError, setAccountError] = useState(false);
  const [accountRevision, setAccountRevision] = useState(0);
  const [marketRevision, setMarketRevision] = useState(0);
  const config = useResource<{ enabled: boolean }>("/toss-terminal", revision);
  const enabled = config.data?.enabled === true && !config.error;
  const stocks = useResource<Stock[]>(enabled ? "/toss-terminal/stocks" : null, marketRevision);

  const choices = useResource<Pick<AccountRead, "accounts" | "selected">>(
    enabled ? "/toss-accounts/choices" : null, choicesRevision);
  const account = choices.error ? undefined : choices.data;
  const selected = account?.accounts.some(({ key }) => key === accountKey) ? accountKey : account?.selected;
  useEffect(() => {
    if (!selected) return;
    setAccountError(false);
    setBalance(undefined);
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void request<AccountRead>("/toss-accounts/overview", {
        method: "POST", signal: controller.signal,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
        body: JSON.stringify({ key: selected }),
      }).then((result) => {
        if (!controller.signal.aborted) setBalance({ key: selected, overview: result.selected === selected ? result.overview : null });
      }).catch(() => {
        if (!controller.signal.aborted) setAccountError(true);
      });
    }, 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [selected, token, accountRevision]);

  const overview = balance?.key === selected ? balance?.overview : undefined;
  const holdings = (overview?.items ?? []).filter((item) => item.currency === "KRW" && domestic(item.symbol));
  const defaultSymbol = holdings[0]?.symbol ?? (stocks.data?.find((item) => item.symbol === "005930") ?? stocks.data?.[0])?.symbol;
  const active = symbol || defaultSymbol;
  const name = stocks.data?.find((item) => item.symbol === active)?.name ?? holdings.find((item) => item.symbol === active)?.name;
  const term = query.trim().toLowerCase();
  const matches = (stocks.data ?? []).filter((item) => !term || item.symbol.toLowerCase().includes(term) || item.name.toLowerCase().includes(term));
  const quote = useResource<Quote>(enabled && active ? `/toss-terminal/quote/${active}` : null, marketRevision, 10_000);
  const candles = useResource<Bar[]>(enabled && active ? `/toss-terminal/candles/${active}` : null, marketRevision);
  const last = quote.error ? undefined : quote.data;

  if (!enabled) return <section className="surface desk-price"><header className="surface-head"><h2>토스증권 연결</h2></header>
    <div className="chart-empty"><p>{config.error ? "토스증권 연결 상태를 확인하지 못했습니다." : config.data ?
      "이 서버에서 토스증권 조회를 활성화하면 실제 시세와 계좌가 표시됩니다." : "토스증권 연결 설정 확인 중…"}</p></div>
  </section>;

  return <div className="terminal">
    <section className="terminal-summary live-summary" aria-label="실계좌 요약">
      <div><span>원화 매수 가능</span><strong>{won(overview?.buying_power_krw)}</strong></div>
      <div><span>국내 평가금액</span><strong>{won(overview?.market_value_krw)}</strong></div>
    </section>
    <div className="terminal-desk live-desk">
    <section className="desk-watch surface" aria-labelledby="live-stocks">
      <header className="surface-head"><h2 id="live-stocks">국내 종목</h2></header>
      <div className="watch-select"><Field label="종목명 또는 코드"><input type="search" placeholder="종목명 또는 코드" value={query}
        onChange={(event) => setQuery(event.target.value)} /></Field></div>
      {stocks.error ? <p className="empty" role="alert">종목 목록을 조회하지 못했습니다.</p> : !stocks.data ?
        <p className="empty" role="status">종목 목록 조회 중…</p> : <>
        <div className="watch-list" aria-label="검색된 종목">
          {matches.slice(0, 40).map((item) => <button key={item.symbol} type="button" aria-pressed={active === item.symbol}
            onClick={() => setSymbol(item.symbol)}><b>{item.name}</b><small>{item.symbol} · {item.market}</small></button>)}
          {!matches.length && <p className="empty">검색 결과가 없습니다.</p>}
        </div>
        {matches.length > 40 && <p className="data-limit">40개 표시 · 종목명이나 코드로 검색하세요.</p>}
      </>}
    </section>

    <section className="desk-price surface" aria-labelledby="live-price">
      <header className="surface-head price-head"><div><h2 id="live-price">{name ?? active ?? "일봉 차트"}</h2>
        <span>{active ? `${active} · ` : ""}토스증권</span></div>
        <div className="price-value"><strong>{won(last?.price)}</strong><span>{quote.error ? "시세 갱신 실패" : last ?
          `${last.stale ? "마지막 체결" : "최근 체결"} · ${krTime(last.observed_at)}` : "체결가 조회 대기"}</span></div>
      </header>
      {candles.error ? <div className="chart-empty"><p role="alert">일봉을 조회하지 못했습니다.</p></div> : candles.data?.length ?
        <TerminalChart key={active} candles={candles.data} symbol={name ?? active ?? "국내 종목"} source="토스증권" /> :
        <div className="chart-empty"><p>{candles.data ? "표시할 일봉이 없습니다." : active ? "일봉 조회 중…" : "종목을 선택하세요."}</p></div>}
      <div className="watch-select"><button type="button" className="secondary" onClick={() => setMarketRevision((value) => value + 1)}>시세 다시 조회</button></div>
    </section>

    <aside className="desk-rail surface" aria-labelledby="live-account">
      <header className="surface-head"><h2 id="live-account">실계좌</h2><a href="#toss-accounts">상세 보기</a></header>
      <div className="watch-select">
        {account && account.accounts.length > 1 && <Select label="조회 계좌" name="live-account" value={selected ?? ""}
          options={[{ id: "", text: "계좌를 선택하세요" }, ...account.accounts.map(({ key, label }) => ({ id: key, text: label }))]}
          onChange={(key) => { setAccountError(false); setAccountKey(key); }} />}
        <button type="button" className="secondary" onClick={() => {
          if (choices.error) setChoicesRevision((value) => value + 1);
          setAccountRevision((value) => value + 1);
        }}>계좌 새로고침</button>
      </div>
      {(choices.error || (selected && accountError)) && <p className="empty" role="alert">실계좌를 조회하지 못했습니다.</p>}
      {!account && !choices.error && <p className="empty" role="status">실계좌 조회 중…</p>}
      {account?.accounts.length === 0 && <p className="empty">조회 가능한 위탁계좌가 없습니다.</p>}
      {overview && <><dl className="desk-readout live-account-balances">
        <div><dt>원화 매수 가능</dt><dd>{won(overview.buying_power_krw)}</dd></div>
        <div><dt>국내 평가금액</dt><dd>{won(overview.market_value_krw)}</dd></div>
      </dl><div className="watch-list" aria-label="국내 보유 종목">
        {holdings.map((item, index) => <button type="button" key={`${item.symbol}:${index}`} aria-pressed={active === item.symbol}
          onClick={() => setSymbol(item.symbol)}><b>{item.name}</b><small>{item.symbol} · {decimalText(item.quantity)}주</small></button>)}
        {!holdings.length && <p className="empty">국내 보유 종목이 없습니다.</p>}
      </div></>}
    </aside>
  </div>
    {selected && <TossOrderHistory key={selected} accountKey={selected} token={token} />}
  </div>;
}
