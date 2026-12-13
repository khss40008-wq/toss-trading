import { useState } from "react";
import { command, decimalText, krTime } from "../shared/api";
import { Field, Form, Panel, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";
import { Paper } from "./paper";
import type { Workspace } from "./research";

type Terms = { symbol: string; side: string; limit_price: string };
type Preview = {
  symbol: string;
  last_price: string;
  observed_at: string;
  started_at: string | null;
  preview_token: string | null;
  decision: string;
  simulated_price: string | null;
};

const decisions: Record<string, string> = {
  PREVIEW_STARTED: "기준 시각을 설정했습니다. 이후 시세로 체결 조건을 확인하세요.",
  OUTSIDE_SESSION: "정규장 연속 거래 시간에만 체결 조건을 확인할 수 있습니다.",
  QUOTE_NOT_LATER_THAN_ORDER: "기준 시각 이후에 발표된 시세를 기다리는 중입니다.",
  QUOTE_STALE: "시세 기준 시각이 30초 이상 지났습니다.",
  LIMIT_NOT_REACHED: "지정가에 도달하지 않았습니다.",
  PAPER_MATCH: "관측된 시세가 지정가 조건을 충족했습니다.",
};

export function TossPaper(props: Workspace) {
  const { token, revision } = props;
  const availability = useResource<{ enabled: boolean }>("/toss-paper", revision);
  const [terms, setTerms] = useState<Terms | null>(null);
  const [result, setResult] = useState<Preview | null>(null);
  const startedAt = result?.started_at;

  async function check(input: Terms, followUp?: Preview) {
    const preview = await command<Preview>("/toss-paper/preview", token,
      { ...input, started_at: followUp?.started_at, preview_token: followUp?.preview_token });
    setResult(preview);
    setTerms(input);
    return decisions[preview.decision] ?? "체결 조건을 확인하지 못했습니다. 새 미리보기를 시작하세요.";
  }

  return <div className="stack"><Panel title="실제 시세 · Paper 체결 미리보기"
    note="토스증권의 국내 주식 현재가를 확인합니다. 결과는 주문과 원장에 반영되지 않습니다.">
    {availability.error ? <p className="error" role="alert">{availability.error}</p> :
      !availability.data ? <p role="status">토스증권 연결 설정 확인 중…</p> :
      !availability.data.enabled ? <p>이 서버에서 토스증권 Paper 미리보기가 비활성화되어 있습니다.</p> :
      <Form label={terms && startedAt ? "후속 시세 확인" : "미리보기 시작"}
        submit={(data) => terms && result && startedAt ? check(terms, result) : check({
          symbol: picked(data, "symbol").toUpperCase(), side: picked(data, "side"),
          limit_price: picked(data, "limit_price"),
        })}>
        {terms && startedAt ? <>
          <p>{terms.symbol} · {terms.side === "BUY" ? "매수" : "매도"} · {decimalText(terms.limit_price)}원</p>
          <button className="secondary" type="button" onClick={() => { setTerms(null); setResult(null); }}>새 미리보기</button>
        </> : <>
          <Field label="종목 코드"><input name="symbol" pattern="[A-Za-z0-9]{6}" defaultValue="005930" required /></Field>
          <Field label="매매 방향"><select name="side"><option value="BUY">매수</option><option value="SELL">매도</option></select></Field>
          <Field label="지정가 (원)"><input name="limit_price" inputMode="numeric" pattern="[1-9][0-9]{0,11}" required /></Field>
        </>}
      </Form>}
    {result && <dl>
      <dt>종목</dt><dd>{result.symbol}</dd>
      <dt>현재가</dt><dd>{decimalText(result.last_price)}원</dd>
      <dt>시세 기준 시각 (KST)</dt><dd>{krTime(result.observed_at)}</dd>
      {result.simulated_price && <><dt>모의 판정가</dt><dd>{decimalText(result.simulated_price)}원</dd></>}
    </dl>}
  </Panel>{availability.data?.enabled && <Paper {...props} mode="TOSS_PAPER" />}</div>;
}
