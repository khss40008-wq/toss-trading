import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  CandlestickSeries, ColorType, LineSeries, createChart,
} from "lightweight-charts";
import type { UTCTimestamp } from "lightweight-charts";
import { krTime } from "./api";
import type { Candle } from "./api";

export function Panel({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return <section className="panel"><header><h2>{title}</h2>{note && <p>{note}</p>}</header>{children}</section>;
}

export function Form({ children, submit, label }: {
  children: ReactNode; submit: (data: FormData) => Promise<string | void>; label: string;
}) {
  const [message, setMessage] = useState("");
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  async function handle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setMessage("");
    setError(false);
    try {
      setMessage(await submit(data) ?? "저장했습니다.");
    } catch (problem) {
      setError(true);
      setMessage(problem instanceof Error ? problem.message : "요청을 처리할 수 없습니다.");
    } finally {
      setBusy(false);
    }
  }
  return <form onSubmit={handle} className="edit-form">
    <fieldset disabled={busy}>{children}</fieldset>
    <button disabled={busy} type="submit">{busy ? "처리 중…" : label}</button>
    {message && <p className={error ? "error" : "notice"} role={error ? "alert" : "status"}>{message}</p>}
  </form>;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label><span>{label}</span>{children}</label>;
}

export function Select({ name, options, label, value, onChange }: {
  name: string; options: { id: string; text: string }[]; label: string;
  value?: string; onChange?: (value: string) => void;
}) {
  return <Field label={label}><select required name={name} value={value}
    onChange={onChange ? (event) => onChange(event.target.value) : undefined}>
    <option value="">선택</option>{options.map((item) => <option key={item.id} value={item.id}>{item.text}</option>)}
  </select></Field>;
}

export function Table({ headings, rows, compact = false }: { headings: string[]; rows: { id: string; cells: ReactNode[] }[]; compact?: boolean }) {
  if (!rows.length) return <p className="empty">표시할 항목이 없습니다.</p>;
  return <div className={compact ? "table-wrap compact-table" : "table-wrap"} tabIndex={0}><table role="table"><thead><tr>
    {headings.map((heading) => <th key={heading} scope="col">{heading}</th>)}
  </tr></thead><tbody>{rows.map((row) => <tr key={row.id}>
    {row.cells.map((cell, index) => <td key={index}>{compact && <span aria-hidden="true" className="compact-field">{headings[index]}</span>}{cell}</td>)}
  </tr>)}</tbody></table></div>;
}

export const picked = (data: FormData, name: string) => String(data.get(name) ?? "").trim();

type LinePoint = { at: string; equity: string };
const timestamp = (value: string) => Math.floor(Date.parse(value) / 1000) as UTCTimestamp;

export function MarketChart({ candles, equity, label }: { candles?: Candle[]; equity?: LinePoint[]; label: string }) {
  const node = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!node.current) return;
    const chart = createChart(node.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "#121b2d" }, textColor: "#bac6dc" },
      grid: { vertLines: { color: "#202c42" }, horzLines: { color: "#202c42" } },
      rightPriceScale: { borderColor: "#354260" },
      timeScale: { borderColor: "#354260" },
    });
    if (candles) {
      chart.addSeries(CandlestickSeries, { upColor: "#48e1b7", downColor: "#ff8490",
        wickUpColor: "#48e1b7", wickDownColor: "#ff8490", borderVisible: false,
      }).setData(candles.map((bar) => ({
        time: timestamp(bar.as_of), open: Number(bar.open), high: Number(bar.high),
        low: Number(bar.low), close: Number(bar.close),
      })));
    } else if (equity) {
      chart.addSeries(LineSeries, { color: "#88a8ff", lineWidth: 2 }).setData(
        equity.map((point) => ({ time: timestamp(point.at), value: Number(point.equity) })),
      );
    }
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [candles, equity]);
  const last = candles?.at(-1);
  const latest = equity?.at(-1);
  if (!last && !latest) return <p className="empty">차트를 표시할 데이터가 없습니다.</p>;
  return <figure><div ref={node} className="chart" role="img" aria-label={label} />
    <figcaption>{last ? `합성 시세 · 종가 ${last.close}원 · 품질 ${last.quality_status} · 기준 ${krTime(last.as_of)} · 가용 ${krTime(last.collected_at)} (KST)`
      : `과거 시뮬레이션 · 마지막 평가액 ${latest?.equity}원 · ${krTime(latest?.at ?? null)} (KST)`}</figcaption>
  </figure>;
}
