import { useEffect, useRef, useState } from "react";
import { CandlestickSeries, ColorType, HistogramSeries, createChart } from "lightweight-charts";
import type { IChartApi, Time } from "lightweight-charts";
import { decimalText } from "../shared/api";
import type { Candle } from "../shared/api";

const kstDay = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Seoul" });
const priceNumber = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
const ranges = [20, 60, 120, 0] as const;
type ChartBar = Pick<Candle, "as_of" | "bar_start_at" | "open" | "high" | "low" | "close" | "volume">
  & Partial<Pick<Candle, "quality_status">>;

function day(bar: ChartBar): string {
  return kstDay.format(new Date(bar.bar_start_at ?? bar.as_of));
}

export function TerminalChart({ candles, symbol, source = "합성" }: {
  candles: ChartBar[]; symbol: string; source?: "합성" | "토스증권";
}) {
  const chartNode = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const [windowSize, setWindowSize] = useState<number>(60);
  const [inspected, setInspected] = useState<string | null>(null);
  const barIndex = inspected === null ? candles.length - 1 : candles.findIndex((bar) => day(bar) === inspected);
  const selected = candles[barIndex] ?? candles.at(-1);

  useEffect(() => {
    if (!chartNode.current || !candles.length) return;
    const instance = createChart(chartNode.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "#111820" }, textColor: "#a9b8c6", fontSize: 11 },
      grid: { vertLines: { color: "#202a34" }, horzLines: { color: "#202a34" } },
      crosshair: { vertLine: { color: "#77909f", labelBackgroundColor: "#2e4350" },
        horzLine: { color: "#77909f", labelBackgroundColor: "#2e4350" } },
      rightPriceScale: { borderColor: "#2d3c49", scaleMargins: { top: 0.1, bottom: 0.24 } },
      timeScale: { borderColor: "#2d3c49", rightOffset: 3 },
      localization: { locale: "ko-KR", priceFormatter: (value: number) => priceNumber.format(value) },
      handleScroll: { vertTouchDrag: false },
    });
    chart.current = instance;
    const price = instance.addSeries(CandlestickSeries, {
      upColor: "#43c8a8", downColor: "#f07d88", wickUpColor: "#43c8a8", wickDownColor: "#f07d88",
      borderVisible: false, priceLineColor: "#76bcd1", priceFormat: { type: "price", precision: 0, minMove: 1 },
    });
    price.setData(candles.map((bar) => ({ time: day(bar), open: Number(bar.open), high: Number(bar.high),
      low: Number(bar.low), close: Number(bar.close) })));
    const volume = instance.addSeries(HistogramSeries, {
      priceScaleId: "volume", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false,
    });
    volume.priceScale().applyOptions({ scaleMargins: { top: 0.81, bottom: 0 } });
    volume.setData(candles.flatMap((bar) => bar.volume === undefined ? [] : [{ time: day(bar), value: Number(bar.volume),
      color: Number(bar.close) >= Number(bar.open) ? "#2b6f65" : "#75494f" }]));
    instance.subscribeCrosshairMove(({ time }: { time?: Time }) => {
      if (typeof time === "string") setInspected(time);
      else if (typeof time === "object") setInspected(`${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`);
      else setInspected(null);
    });
    return () => {
      chart.current = null;
      instance.remove();
    };
  }, [candles]);

  useEffect(() => {
    if (!chart.current) return;
    if (windowSize === 0 || candles.length <= windowSize) chart.current.timeScale().fitContent();
    else chart.current.timeScale().setVisibleLogicalRange({ from: candles.length - windowSize, to: candles.length + 2 });
  }, [candles, windowSize]);

  return <figure className="terminal-chart-figure">
    <div className="ohlc-toolbar">
      <div className="chart-ranges" role="group" aria-label="차트 표시 기간">
        {ranges.map((range) => <button type="button" key={range} aria-pressed={windowSize === range}
          onClick={() => setWindowSize(range)}>{range ? `${range}봉` : "전체"}</button>)}
      </div>
      <span className="chart-unit">일봉 · KRW</span>
    </div>
    <div className="ohlc-readout" aria-label="선택한 일봉 값">
      {selected && <><time>{day(selected)}</time><span>시 <b>{decimalText(selected.open)}</b></span>
        <span>고 <b>{decimalText(selected.high)}</b></span><span>저 <b>{decimalText(selected.low)}</b></span>
        <span>종 <b>{decimalText(selected.close)}</b></span><span>거래량 <b>{decimalText(selected.volume)}</b></span></>}
    </div>
    <div className="terminal-chart" ref={chartNode} role="img" aria-label={`${symbol} ${source} 일봉과 거래량 차트`} />
    <figcaption className="terminal-chart-footer">
      <span>{source === "토스증권" ? "토스증권 · 원주가 · 당일 봉은 장중 변동" :
        `합성 데이터 · 서울 기준${selected?.quality_status ? ` · 품질 ${selected.quality_status}` : ""}`}</span>
      <div className="chart-ranges" role="group" aria-label="일봉 값 이동">
        <button type="button" disabled={barIndex <= 0} onClick={() => setInspected(day(candles[barIndex - 1]))}>이전 봉</button>
        <button type="button" disabled={barIndex >= candles.length - 1} onClick={() => setInspected(day(candles[barIndex + 1]))}>다음 봉</button>
      </div>
    </figcaption>
  </figure>;
}
