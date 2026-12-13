import { useState } from "react";
import { command, decimalText, krTime } from "../shared/api";
import { Field, Form, Panel, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";

type Terms = {
  symbol: string; side: string; quantity: number; limit_price: string;
  order_cap: string; domestic_cap: string; loss_cap: string; fee_buffer: string;
};
type Ticket = { account_label: string; terms: Terms; issued_at: string; expires_at: string; notional: string; ticket: string };

const outcomes: Record<string, string> = {
  ACKNOWLEDGED: "토스증권이 주문을 접수했습니다. 체결 여부는 토스증권에서 확인하세요.",
  UNKNOWN: "주문 결과를 확인하지 못했습니다. 다시 주문하기 전에 토스증권 주문 내역을 확인하세요.",
  SENDING: "이 요청의 결과를 아직 확인하지 못했습니다. 토스증권 주문 내역을 확인하세요.",
  NOT_SENT: "조건이 바뀌어 주문을 전송하지 않았습니다.",
};

function Amount({ name, label }: { name: string; label: string }) {
  return <Field label={label}><input name={name} inputMode="numeric" pattern="[1-9][0-9]{0,11}" required /></Field>;
}

export function TossManual({ token, revision }: { token: string; revision: number }) {
  const [refresh, setRefresh] = useState(0);
  const status = useResource<{ enabled: boolean; ready: boolean }>("/toss-manual", revision + refresh);
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [result, setResult] = useState("");
  const [submitting, setSubmitting] = useState(false);
  return <div className="stack"><Panel title="토스증권 수동 실주문" note="연결된 단일 위탁계좌에서 정규장 연속 거래 시간에 국내 지정가 주문 한 건을 접수하는 첫 이용 모드입니다.">
    {status.error ? <p className="error" role="alert">{status.error}</p> : !status.data ?
      <p role="status">실주문 설정 확인 중…</p> : !status.data.enabled ?
      <p>로컬 실행 설정에서 수동 실주문이 비활성화되어 있습니다.</p> : !status.data.ready ?
      <p>실주문 전송이 정지되어 있습니다.</p> : <>
      {ticket === null ? <Form label="주문 내용 확인" submit={async (data) => {
        setTicket(await command<Ticket>("/toss-manual/preview", token, {
          symbol: picked(data, "symbol").toUpperCase(), side: picked(data, "side"), quantity: Number(picked(data, "quantity")),
          limit_price: picked(data, "limit_price"), order_cap: picked(data, "order_cap"),
          domestic_cap: picked(data, "domestic_cap"), loss_cap: picked(data, "loss_cap"), fee_buffer: picked(data, "fee_buffer"),
        }));
        return "";
      }}>
        <Field label="종목 코드"><input name="symbol" pattern="[A-Za-z0-9]{6}" required /></Field>
        <Field label="매수·매도"><select name="side"><option value="BUY">매수</option><option value="SELL">매도</option></select></Field>
        <Field label="수량"><input name="quantity" type="number" min="1" max="1000000" required /></Field>
        <Amount name="limit_price" label="지정가 (원)" />
        <Amount name="order_cap" label="최대 주문액 (원)" />
        <Amount name="domestic_cap" label="국내 보유·신규 노출 한도 (원)" />
        <Amount name="loss_cap" label="이번 주문 최대 위험 예산 (원)" />
        <Amount name="fee_buffer" label="수수료·세금 여유액 (원)" />
      </Form> : <>
        <dl className="summary">
          <div><dt>실제 위탁계좌</dt><dd>{ticket.account_label}</dd></div>
          <div><dt>실제 주문</dt><dd>{ticket.terms.symbol} · {ticket.terms.side === "BUY" ? "매수" : "매도"} · {ticket.terms.quantity}주</dd></div>
          <div><dt>지정가</dt><dd>{decimalText(ticket.terms.limit_price)}원</dd></div>
          <div><dt>주문액</dt><dd>{decimalText(ticket.notional)}원</dd></div>
          <div><dt>최대 주문액</dt><dd>{decimalText(ticket.terms.order_cap)}원</dd></div>
          <div><dt>국내 보유·신규 노출 한도</dt><dd>{decimalText(ticket.terms.domestic_cap)}원</dd></div>
          <div><dt>이번 주문 위험 예산</dt><dd>{decimalText(ticket.terms.loss_cap)}원</dd></div>
          <div><dt>수수료·세금 여유액</dt><dd>{decimalText(ticket.terms.fee_buffer)}원</dd></div>
          <div><dt>확인 만료 시각 (KST)</dt><dd>{krTime(ticket.expires_at)}</dd></div>
        </dl>
        <Form label="토스증권에 실주문 전송" submit={async (data) => {
          setSubmitting(true);
          try {
            const response = await command<{ status: string }>("/toss-manual/submit", token, {
              terms: ticket.terms, ticket: ticket.ticket, issued_at: ticket.issued_at, confirmation: picked(data, "confirmation"),
            });
            setResult(outcomes[response.status] ?? "주문 처리 상태를 확인할 수 없습니다.");
          } finally { setSubmitting(false); }
        }}>
          <Field label="확인 문구 ‘실주문 전송’"><input name="confirmation" pattern="실주문 전송" autoComplete="off" required /></Field>
          <button type="button" className="secondary" disabled={submitting} onClick={() => { setResult(""); setTicket(null); }}>다른 조건 입력</button>
        </Form>
      </>}
      {result && <p role="status">{result}</p>}
    </>}
  </Panel>
    {status.data?.enabled && status.data.ready && <Panel title="실주문 정지" note="새 실주문 전송을 막습니다. 토스증권에 이미 접수된 주문은 토스증권에서 취소할 수 있습니다.">
      <Form label="실주문 전송 정지" submit={async () => {
        await command("/toss-manual/stop", token);
        setTicket(null);
        setRefresh((current) => current + 1);
        return "실주문 전송을 정지했습니다.";
      }}><label className="check"><input type="checkbox" required /> 새 실주문 전송을 정지합니다.</label></Form>
    </Panel>}
  </div>;
}
