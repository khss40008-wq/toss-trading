import { useState } from "react";
import { command, decimalText } from "../shared/api";
import { Form, Panel, Select, Table, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";

type Holding = { symbol: string; name: string; currency: string; quantity: string; market_value: string | null };
export type AccountRead = {
  accounts: { key: string; label: string }[];
  selected: string | null;
  overview: { buying_power_krw: string; market_value_krw: string; market_value_usd: string | null; items: Holding[] } | null;
};

export function TossAccounts({ token, revision }: { token: string; revision: number }) {
  const status = useResource<{ enabled: boolean }>("/toss-accounts", revision);
  const [result, setResult] = useState<AccountRead | null>(null);
  const overview = result?.overview;
  const choose = (result?.accounts.length ?? 0) > 1;

  return <div className="stack"><Panel title="토스증권 실계좌" note="보유 종목과 원화 매수 가능 금액을 조회합니다.">
    {status.error ? <p className="error" role="alert">{status.error}</p> : !status.data ?
      <p role="status">연결 설정 확인 중…</p> : !status.data.enabled ?
      <p>이 서버에서 토스증권 조회가 비활성화되어 있습니다.</p> :
      <Form label={choose ? "선택 계좌 조회" : "실계좌 조회"} submit={async (data) => {
        setResult((current) => current && { ...current, overview: null });
        const dataResult = await command<AccountRead>("/toss-accounts/overview", token,
          { key: choose ? picked(data, "account") : null });
        setResult(dataResult);
        if (!dataResult.accounts.length) return "조회 가능한 위탁계좌가 없습니다.";
        return dataResult.overview ? "실계좌 정보를 조회했습니다." : "조회할 계좌를 선택하세요.";
      }}>
        {choose && result && <>
          <Select label="계좌 선택" name="account" options={result.accounts.map(
            (account) => ({ id: account.key, text: account.label }))} />
          <button className="secondary" type="button" onClick={() => setResult(null)}>계좌 목록 다시 불러오기</button>
        </>}
      </Form>}
    {overview && <dl className="summary">
      <div><dt>원화 매수 가능 금액</dt><dd>{decimalText(overview.buying_power_krw)}원</dd></div>
      <div><dt>국내 종목 평가금액</dt><dd>{decimalText(overview.market_value_krw)}원</dd></div>
      {overview.market_value_usd !== null && <div><dt>해외 종목 평가금액</dt><dd>{decimalText(overview.market_value_usd)} USD</dd></div>}
    </dl>}
  </Panel>
    {overview && <Panel title="보유 종목">
      <Table headings={["종목명", "종목 코드", "수량", "평가금액"]} rows={overview.items.map((item, index) => ({
        id: `${item.symbol}:${index}`,
        cells: [item.name, item.symbol, decimalText(item.quantity),
          item.market_value === null ? "—" : `${decimalText(item.market_value)} ${item.currency}`],
      }))} />
    </Panel>}
  </div>;
}
