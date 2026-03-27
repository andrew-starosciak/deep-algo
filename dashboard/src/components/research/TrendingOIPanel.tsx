"use client";

import { useEffect, useRef } from "react";
import { useTrendingOI } from "@/lib/hooks";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import { formatDateTime } from "@/lib/utils";

interface Props {
  ticker: string;
}

export default function TrendingOIPanel({ ticker }: Props) {
  const { data, isLoading } = useTrendingOI(ticker);
  const chartRef = useRef<HTMLDivElement>(null);
  const chartInstance = useRef<unknown>(null);

  const latest = data?.latest;
  const snapshots = data?.snapshots ?? [];

  useEffect(() => {
    if (!chartRef.current || snapshots.length < 2) return;

    let cancelled = false;

    import("lightweight-charts").then(({ createChart, ColorType }) => {
      if (cancelled || !chartRef.current) return;

      if (chartInstance.current) {
        (chartInstance.current as { remove: () => void }).remove();
      }

      const chart = createChart(chartRef.current, {
        width: chartRef.current.clientWidth,
        height: 200,
        layout: {
          background: { type: ColorType.Solid, color: "#141824" },
          textColor: "#8b95a5",
        },
        grid: {
          vertLines: { color: "#1c2130" },
          horzLines: { color: "#1c2130" },
        },
        rightPriceScale: { borderColor: "#2a3142" },
        timeScale: { borderColor: "#2a3142" },
      });

      // Call OI line (red)
      const callSeries = chart.addLineSeries({
        color: "#ef4444",
        lineWidth: 2,
        title: "Call OI",
      });

      // Put OI line (green)
      const putSeries = chart.addLineSeries({
        color: "#22c55e",
        lineWidth: 2,
        title: "Put OI",
      });

      const callData = snapshots.map((s) => ({
        time: (s.timestamp.slice(0, 10)) as string,
        value: s.total_call_oi,
      }));

      const putData = snapshots.map((s) => ({
        time: (s.timestamp.slice(0, 10)) as string,
        value: s.total_put_oi,
      }));

      // Deduplicate by date (keep last)
      const dedup = (arr: { time: string; value: number }[]) => {
        const map = new Map<string, number>();
        for (const p of arr) map.set(p.time, p.value);
        return Array.from(map.entries())
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([time, value]) => ({ time, value }));
      };

      callSeries.setData(dedup(callData) as Parameters<typeof callSeries.setData>[0]);
      putSeries.setData(dedup(putData) as Parameters<typeof putSeries.setData>[0]);

      chart.timeScale().fitContent();
      chartInstance.current = chart;

      const handleResize = () => {
        if (chartRef.current) {
          chart.applyOptions({ width: chartRef.current.clientWidth });
        }
      };
      window.addEventListener("resize", handleResize);

      return () => {
        window.removeEventListener("resize", handleResize);
      };
    });

    return () => {
      cancelled = true;
    };
  }, [snapshots]);

  if (isLoading) {
    return (
      <Card>
        <div className="text-text-secondary text-sm">Loading Trending OI...</div>
      </Card>
    );
  }

  if (!data || !latest) {
    return (
      <Card>
        <div className="text-text-secondary text-sm">
          No Trending OI data for {ticker}
        </div>
      </Card>
    );
  }

  const sentimentVariant =
    latest.sentiment === "bullish"
      ? ("profit" as const)
      : latest.sentiment === "bearish"
        ? ("loss" as const)
        : ("neutral" as const);

  return (
    <Card>
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium">Trending OI</span>
          <span className="text-xs text-text-secondary">(ATM +/- 7 strikes)</span>
        </div>
        <div className="flex items-center gap-2">
          <Badge label={latest.sentiment.toUpperCase()} variant={sentimentVariant} />
          {latest.reversal_detected && (
            <Badge label="REVERSAL" variant="accent" />
          )}
        </div>
      </div>

      {/* Key metrics row */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3 text-xs">
        <div>
          <div className="text-text-secondary">Call OI</div>
          <div className="font-mono">
            {latest.total_call_oi.toLocaleString()}
            {latest.call_oi_change !== null && (
              <span
                className={
                  latest.call_oi_change > 0
                    ? "text-loss ml-1"
                    : latest.call_oi_change < 0
                      ? "text-profit ml-1"
                      : "text-text-secondary ml-1"
                }
              >
                {latest.call_oi_change > 0 ? "+" : ""}
                {latest.call_oi_change.toLocaleString()}
              </span>
            )}
          </div>
        </div>
        <div>
          <div className="text-text-secondary">Put OI</div>
          <div className="font-mono">
            {latest.total_put_oi.toLocaleString()}
            {latest.put_oi_change !== null && (
              <span
                className={
                  latest.put_oi_change > 0
                    ? "text-profit ml-1"
                    : latest.put_oi_change < 0
                      ? "text-loss ml-1"
                      : "text-text-secondary ml-1"
                }
              >
                {latest.put_oi_change > 0 ? "+" : ""}
                {latest.put_oi_change.toLocaleString()}
              </span>
            )}
          </div>
        </div>
        <div>
          <div className="text-text-secondary">Difference</div>
          <div className="font-mono">
            {latest.difference !== null ? (
              <span
                className={
                  latest.difference > 0
                    ? "text-profit"
                    : latest.difference < 0
                      ? "text-loss"
                      : ""
                }
              >
                {latest.difference > 0 ? "+" : ""}
                {latest.difference.toLocaleString()}
              </span>
            ) : (
              <span className="text-text-secondary">--</span>
            )}
          </div>
        </div>
        <div>
          <div className="text-text-secondary">Net PCR</div>
          <div className="font-mono">{latest.net_pcr.toFixed(3)}</div>
        </div>
      </div>

      {/* Chart */}
      {snapshots.length >= 2 ? (
        <div ref={chartRef} className="w-full" />
      ) : (
        <div className="h-[200px] flex items-center justify-center text-text-secondary text-xs">
          Need 2+ snapshots for chart (collecting...)
        </div>
      )}

      {/* Interpretation */}
      <div className="mt-2 text-xs text-text-secondary">
        {latest.sentiment === "bullish" && (
          <span>Put writers dominant - sellers confident market won&apos;t fall</span>
        )}
        {latest.sentiment === "bearish" && (
          <span>Call writers dominant - sellers confident market won&apos;t rise</span>
        )}
        {latest.sentiment === "neutral" && (
          <span>No clear dominance - wait for one side to build position</span>
        )}
        {latest.reversal_detected && (
          <span className="text-accent ml-2">
            Trend weakening - difference shrinking
          </span>
        )}
        <span className="float-right">
          {formatDateTime(latest.timestamp)}
        </span>
      </div>
    </Card>
  );
}
