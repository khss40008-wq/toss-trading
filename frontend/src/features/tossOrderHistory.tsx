import { useEffect, useState } from "react";
import { decimalText, krTime, request } from "../shared/api";
import { Table } from "../shared/ui";

type BrokerOrder = {
  key: string; symbol: string; side: "BUY" | "SELL"; currency: string; status: string; order_type: string;
  price: string | null; quantity: string; filled_quantity: string; average_filled_price: string | null;
  ordered_at: string; filled_at: string | null;
};
type OrderHistory = {
  open_error: string | null; closed_error: string | null;
  open: BrokerOrder[]; closed: BrokerOrder[]; closed_truncated: boolean; closed_from: string; closed_to: string;
};
const labels: Record<string, string> = {PENDING: "접수", PARTIAL_FILLED: "부분 체결", PENDING_CANCEL: "취소 대기",
  PENDING_REPLACE: "정정 대기", FILLED: "체결", CANCELED: "취소", REJECTED: "거절", REPLACED: "정정",
  CANCEL_REJECTED: "취소 거절", REPLACE_REJECTED: "정정 거절"};

export function TossOrderHistory({ token, accountKey }: { token: string; accountKey: string }) {
  const [tab, setTab] = useState<"open" | "closed">("open");
  const [refresh, setRefresh] = useState(0);
  const [result, setResult] = useState<{ revision: number; orders: OrderHistory | null; failed?: boolean }>();
  const current = result?.revision === refresh ? result : undefined;
  const history = result?.orders;

  useEffect(() => {
    if (!refresh) return;
    const controller = new AbortController();
    void request<{ orders: OrderHistory | null }>("/toss-accounts/orders", {
      method: "POST", signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
      body: JSON.stringify({ key: accountKey }),
    }).then(({ orders }) => {
      if (!controller.signal.aborted) setResult((previous) => orders?.open_error && orders.closed_error && previous?.orders
        ? { revision: refresh, orders: previous.orders, failed: true }
        : { revision: refresh, orders, failed: orders === null });
    }).catch(() => {
      if (!controller.signal.aborted) setResult((previous) => ({
        revision: refresh, orders: previous?.orders ?? null, failed: true,
      }));
    });
    return () => controller.abort();
  }, [accountKey, refresh, token]);

  const pending = refresh !== 0 && !current;
  return <section className="surface terminal-blotter" aria-label="실계좌 주문 내역">
    <header className="surface-head"><h2>실계좌 주문</h2>
      <button type="button" disabled={pending} className="secondary" onClick={() => setRefresh(refresh + 1)}>
        {history ? "새로고침" : "주문 조회"}
      </button></header>
    {pending && <p className="empty" role="status">주문 조회 중…</p>}
    {current?.failed && <p className="empty" role="alert">{history
      ? "주문 갱신 실패 · 이전 조회 결과를 표시합니다." : "토스증권 주문 내역을 확인하지 못했습니다."}</p>}
    {history && <>{(history.open_error || history.closed_error) && <p className="empty" role="alert">
      주문 조회가 불완전합니다. {history.open_error && "미체결 조회 실패. "}{history.closed_error && "종료 주문 조회 실패. "}
      {(history.open_error === "RATE_LIMITED" || history.closed_error === "RATE_LIMITED") && "호출 제한이 해제된 뒤 다시 조회하세요."}
    </p>}<div className="blotter-head"><div className="chart-ranges" role="group" aria-label="실계좌 주문 상태">
      <button type="button" aria-pressed={tab === "open"} onClick={() => setTab("open")}>미체결</button>
      <button type="button" aria-pressed={tab === "closed"} onClick={() => setTab("closed")}>종료·체결</button>
    </div><span>{tab === "open" ? "토스증권 미결 주문" : `${history.closed_from} ~ ${history.closed_to} 접수 기준`}</span></div>
      {tab === "closed" && history.closed_truncated && <p className="empty" role="status">최대 100건 표시 · 기간 내 추가 주문이 있습니다.</p>}
      {history[tab].length ? <Table compact headings={["종목", "방향", "상태", "주문가", "누적 체결 / 주문", "평균 체결가", "최종 체결", "접수"]}
        rows={history[tab].map((item) => ({ id: item.key, cells: [item.symbol, item.side === "BUY" ? "매수" : "매도",
          labels[item.status] ?? item.status, item.price === null ? item.order_type === "MARKET" ? "시장가" : "—" : `${decimalText(item.price)} ${item.currency}`,
          `${decimalText(item.filled_quantity)} / ${decimalText(item.quantity)}`,
          item.average_filled_price === null ? "—" : `${decimalText(item.average_filled_price)} ${item.currency}`,
          krTime(item.filled_at), krTime(item.ordered_at)] }))} /> : <p className="empty">표시할 주문이 없습니다.</p>}
    </>}
  </section>;
}
