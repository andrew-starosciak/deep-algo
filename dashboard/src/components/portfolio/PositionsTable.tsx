"use client";

import { Fragment, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import { usePositions, useRecommendations } from "@/lib/hooks";
import {
  formatCurrency,
  formatPnL,
  getPnLColor,
  formatDate,
  formatDateTime,
  daysToExpiry,
} from "@/lib/utils";

export default function PositionsTable({ account }: { account?: string }) {
  const { data: openData } = usePositions("open", account);
  const { data: closedData } = usePositions("closed", account);
  const { data: recsData } = useRecommendations();

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <h2 className="text-sm font-medium text-text-secondary mb-3">
          Open Positions ({openData?.count ?? 0})
        </h2>
        <OpenPositionRows positions={openData?.positions || []} />
      </Card>

      <Card>
        <h2 className="text-sm font-medium text-text-secondary mb-3">
          Closed Trades ({closedData?.count ?? 0})
        </h2>
        <ClosedPositionRows positions={closedData?.positions || []} />
      </Card>

      {(recsData?.count ?? 0) > 0 && (
        <Card>
          <h2 className="text-sm font-medium text-text-secondary mb-3">
            Recommendations ({recsData?.count ?? 0})
          </h2>
          <RecommendationRows recommendations={recsData?.recommendations || []} />
        </Card>
      )}
    </div>
  );
}

// --- Sortable header ---

type SortDir = "asc" | "desc";

function SortHeader({
  label,
  active,
  dir,
  onClick,
  align = "left",
}: {
  label: string;
  active: boolean;
  dir: SortDir;
  onClick: () => void;
  align?: "left" | "right";
}) {
  return (
    <th
      className={`py-2 px-2 cursor-pointer select-none hover:text-text-primary ${
        align === "right" ? "text-right" : "text-left"
      } ${active ? "text-accent" : ""}`}
      onClick={onClick}
    >
      {label}
      {active && (
        <span className="ml-0.5">{dir === "asc" ? "\u25B2" : "\u25BC"}</span>
      )}
    </th>
  );
}

function useSortState<K extends string>(defaultKey: K, defaultDir: SortDir = "asc") {
  const [sortKey, setSortKey] = useState<K>(defaultKey);
  const [sortDir, setSortDir] = useState<SortDir>(defaultDir);

  const toggle = (key: K) => {
    if (key === sortKey) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("asc");
    }
  };

  return { sortKey, sortDir, toggle };
}

// --- Position type ---

type PositionItem = NonNullable<
  ReturnType<typeof usePositions>["data"]
>["positions"][number];

// --- Open Positions ---

type OpenSortKey = "ticker" | "strike" | "expiry" | "qty" | "cost" | "current" | "exposure" | "pnl" | "pnlPct" | "dte";

function OpenPositionRows({ positions }: { positions: PositionItem[] }) {
  const router = useRouter();
  const { sortKey, sortDir, toggle } = useSortState<OpenSortKey>("ticker");

  const enriched = useMemo(
    () =>
      positions.map((p) => {
        const cost = parseFloat(p.cost_basis);
        const unrealized = parseFloat(p.unrealized_pnl);
        const realized = parseFloat(p.realized_pnl);
        const totalPnL = unrealized + realized;
        const pnlPct = cost > 0 ? (unrealized / cost) * 100 : 0;
        const origQty = p.original_quantity ?? p.quantity;
        const originalCost = origQty * parseFloat(p.avg_fill_price) * 100;
        const totalPct = originalCost > 0 ? (totalPnL / originalCost) * 100 : 0;
        const dte = daysToExpiry(p.expiry);
        return { ...p, cost, unrealized, realized, totalPnL, pnlPct, totalPct, dte, hasRealized: realized !== 0 };
      }),
    [positions]
  );

  const sorted = useMemo(() => {
    const arr = [...enriched];
    const m = sortDir === "asc" ? 1 : -1;
    arr.sort((a, b) => {
      switch (sortKey) {
        case "ticker": return m * a.ticker.localeCompare(b.ticker);
        case "strike": return m * (parseFloat(a.strike) - parseFloat(b.strike));
        case "expiry": return m * a.expiry.localeCompare(b.expiry);
        case "qty": return m * (a.quantity - b.quantity);
        case "cost": return m * (a.cost - b.cost);
        case "current": return m * (parseFloat(a.current_price) - parseFloat(b.current_price));
        case "exposure": return m * (a.cost - b.cost);
        case "pnl": return m * (a.totalPnL - b.totalPnL);
        case "pnlPct": return m * (a.totalPct - b.totalPct);
        case "dte": return m * (a.dte - b.dte);
        default: return 0;
      }
    });
    return arr;
  }, [enriched, sortKey, sortDir]);

  if (!positions.length) {
    return (
      <div className="text-center text-text-secondary py-6 text-sm">
        No open positions
      </div>
    );
  }

  const h = (key: OpenSortKey, label: string, align?: "left" | "right") => (
    <SortHeader
      key={key}
      label={label}
      active={sortKey === key}
      dir={sortDir}
      onClick={() => toggle(key)}
      align={align}
    />
  );

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-text-secondary text-xs">
            {h("ticker", "Ticker")}
            <th className="text-left py-2 px-2">Type</th>
            {h("strike", "Strike", "right")}
            {h("expiry", "Expiry")}
            {h("qty", "Qty", "right")}
            {h("cost", "Avg Cost", "right")}
            {h("current", "Current", "right")}
            {h("exposure", "Exposure", "right")}
            {h("pnl", "P&L", "right")}
            {h("pnlPct", "P&L %", "right")}
            {h("dte", "DTE", "right")}
          </tr>
        </thead>
        <tbody>
          {sorted.map((p) => {
            const ext = p as PositionItem & {
              add_events?: { id: number; created_at: string; reasoning: string }[];
              reduce_events?: { id: number; created_at: string; reasoning: string; executed_quantity: number | null; executed_pnl: number | string | null }[];
            };
            const addEvents = ext.add_events;
            const reduceEvents = ext.reduce_events;
            return (
              <Fragment key={p.id}>
                <tr
                  className="border-t border-border/50 hover:bg-bg-hover cursor-pointer"
                  onClick={() => router.push(`/position?id=${p.id}`)}
                >
                  <td className="py-2 px-2 font-medium">
                    {p.ticker}
                    {p.account_type && (
                      <span className={`ml-1 text-[10px] font-normal ${
                        p.account_type === "live" ? "text-profit" : "text-text-secondary"
                      }`}>
                        {p.account_type === "live" ? "L" : "P"}
                      </span>
                    )}
                  </td>
                  <td className="py-2 px-2">
                    <Badge
                      label={p.right.toUpperCase()}
                      variant={p.right === "call" ? "profit" : "loss"}
                    />
                  </td>
                  <td className="py-2 px-2 text-right">{formatCurrency(p.strike)}</td>
                  <td className="py-2 px-2">{formatDate(p.expiry)}</td>
                  <td className="py-2 px-2 text-right">{p.quantity}</td>
                  <td className="py-2 px-2 text-right">
                    {formatCurrency(p.avg_fill_price)}
                  </td>
                  <td className="py-2 px-2 text-right">
                    {formatCurrency(p.current_price)}
                  </td>
                  <td className="py-2 px-2 text-right">
                    {formatCurrency(p.cost)}
                  </td>
                  <td className="py-2 px-2 text-right">
                    <span className={getPnLColor(p.unrealized)}>
                      {formatPnL(p.unrealized)}
                    </span>
                    {p.hasRealized && (
                      <div className={`text-xs ${getPnLColor(p.realized)}`}>
                        {formatPnL(p.realized)} realized
                      </div>
                    )}
                  </td>
                  <td className="py-2 px-2 text-right">
                    {p.hasRealized ? (
                      <>
                        <span className={getPnLColor(p.totalPnL)}>
                          {p.totalPct >= 0 ? "+" : ""}{p.totalPct.toFixed(1)}%
                        </span>
                        <div className="text-xs text-text-secondary">
                          {p.pnlPct >= 0 ? "+" : ""}{p.pnlPct.toFixed(1)}% open
                        </div>
                      </>
                    ) : (
                      <span className={getPnLColor(p.pnlPct)}>
                        {p.pnlPct >= 0 ? "+" : ""}{p.pnlPct.toFixed(1)}%
                      </span>
                    )}
                  </td>
                  <td
                    className={`py-2 px-2 text-right ${
                      p.dte <= 7 ? "text-loss" : "text-text-secondary"
                    }`}
                  >
                    {p.dte}d
                  </td>
                </tr>
                {addEvents && addEvents.length > 0 && addEvents.map((ev) => (
                  <tr
                    key={`add-${ev.id}`}
                    className="hover:bg-bg-hover cursor-pointer"
                    onClick={() => router.push(`/position?id=${p.id}#reviews`)}
                  >
                    <td colSpan={11} className="py-1 px-2 pl-6 text-xs text-text-secondary">
                      <span className="text-accent mr-1">+ADD</span>
                      {formatDateTime(ev.created_at)}
                      {ev.reasoning && (
                        <span className="ml-2 italic truncate inline-block max-w-[300px] align-bottom">
                          &ldquo;{ev.reasoning.slice(0, 80)}{ev.reasoning.length > 80 ? "..." : ""}&rdquo;
                        </span>
                      )}
                      <span className="ml-2 text-accent hover:underline">View &rarr;</span>
                    </td>
                  </tr>
                ))}
                {reduceEvents && reduceEvents.length > 0 && reduceEvents.map((ev) => (
                  <tr
                    key={`reduce-${ev.id}`}
                    className="hover:bg-bg-hover cursor-pointer"
                    onClick={() => router.push(`/position?id=${p.id}#reviews`)}
                  >
                    <td colSpan={11} className="py-1 px-2 pl-6 text-xs text-text-secondary">
                      <span className="text-loss mr-1">
                        &minus;REDUCE{ev.executed_quantity ? ` (${ev.executed_quantity})` : ""}
                      </span>
                      {ev.executed_pnl != null && (
                        <span className={`mr-1 font-medium ${getPnLColor(parseFloat(String(ev.executed_pnl)))}`}>
                          {formatPnL(parseFloat(String(ev.executed_pnl)))}
                        </span>
                      )}
                      {formatDateTime(ev.created_at)}
                      {ev.reasoning && (
                        <span className="ml-2 italic truncate inline-block max-w-[300px] align-bottom">
                          &ldquo;{ev.reasoning.slice(0, 80)}{ev.reasoning.length > 80 ? "..." : ""}&rdquo;
                        </span>
                      )}
                      <span className="ml-2 text-accent hover:underline">View &rarr;</span>
                    </td>
                  </tr>
                ))}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// --- Closed Positions ---

type ClosedSortKey = "ticker" | "strike" | "expiry" | "qty" | "cost" | "realized" | "reason" | "closed";

function ClosedPositionRows({ positions }: { positions: PositionItem[] }) {
  const router = useRouter();
  const { sortKey, sortDir, toggle } = useSortState<ClosedSortKey>("closed", "desc");

  const sorted = useMemo(() => {
    const arr = [...positions];
    const m = sortDir === "asc" ? 1 : -1;
    arr.sort((a, b) => {
      switch (sortKey) {
        case "ticker": return m * a.ticker.localeCompare(b.ticker);
        case "strike": return m * (parseFloat(a.strike) - parseFloat(b.strike));
        case "expiry": return m * a.expiry.localeCompare(b.expiry);
        case "qty": return m * (a.quantity - b.quantity);
        case "cost": return m * (parseFloat(a.cost_basis) - parseFloat(b.cost_basis));
        case "realized": return m * (parseFloat(a.realized_pnl) - parseFloat(b.realized_pnl));
        case "reason": return m * (a.close_reason || "").localeCompare(b.close_reason || "");
        case "closed": return m * (a.closed_at || "").localeCompare(b.closed_at || "");
        default: return 0;
      }
    });
    return arr;
  }, [positions, sortKey, sortDir]);

  if (!positions.length) {
    return (
      <div className="text-center text-text-secondary py-6 text-sm">
        No closed trades yet
      </div>
    );
  }

  const h = (key: ClosedSortKey, label: string, align?: "left" | "right") => (
    <SortHeader
      key={key}
      label={label}
      active={sortKey === key}
      dir={sortDir}
      onClick={() => toggle(key)}
      align={align}
    />
  );

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-text-secondary text-xs">
            {h("ticker", "Ticker")}
            <th className="text-left py-2 px-2">Type</th>
            {h("strike", "Strike", "right")}
            {h("expiry", "Expiry")}
            {h("qty", "Qty", "right")}
            <th className="text-right py-2 px-2">Entry</th>
            {h("cost", "Cost", "right")}
            {h("realized", "Realized P&L", "right")}
            {h("reason", "Reason")}
            {h("closed", "Closed")}
          </tr>
        </thead>
        <tbody>
          {sorted.map((p) => {
            const realized = parseFloat(p.realized_pnl);
            const origQty = p.original_quantity ?? p.quantity;
            const originalCost = origQty * parseFloat(p.avg_fill_price) * 100;
            const reason = p.close_reason || "—";

            return (
              <tr
                key={p.id}
                className="border-t border-border/50 hover:bg-bg-hover cursor-pointer"
                onClick={() => router.push(`/position?id=${p.id}`)}
              >
                <td className="py-2 px-2 font-medium">
                  {p.ticker}
                  {p.account_type && (
                    <span className={`ml-1 text-[10px] font-normal ${
                      p.account_type === "live" ? "text-profit" : "text-text-secondary"
                    }`}>
                      {p.account_type === "live" ? "L" : "P"}
                    </span>
                  )}
                </td>
                <td className="py-2 px-2">
                  <Badge
                    label={p.right.toUpperCase()}
                    variant={p.right === "call" ? "profit" : "loss"}
                  />
                </td>
                <td className="py-2 px-2 text-right">{formatCurrency(p.strike)}</td>
                <td className="py-2 px-2">{formatDate(p.expiry)}</td>
                <td className="py-2 px-2 text-right">{p.quantity}</td>
                <td className="py-2 px-2 text-right">
                  {formatCurrency(p.avg_fill_price)}
                </td>
                <td className="py-2 px-2 text-right">
                  {formatCurrency(originalCost)}
                </td>
                <td className={`py-2 px-2 text-right ${getPnLColor(realized)}`}>
                  {formatPnL(realized)}
                </td>
                <td className="py-2 px-2">
                  <Badge
                    label={reason}
                    variant={
                      reason === "profit_target"
                        ? "profit"
                        : reason === "stop_loss"
                          ? "loss"
                          : "neutral"
                    }
                  />
                </td>
                <td className="py-2 px-2 text-text-secondary">
                  {p.closed_at ? formatDateTime(p.closed_at) : "—"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// --- Recommendations ---

type RecItem = NonNullable<
  ReturnType<typeof useRecommendations>["data"]
>["recommendations"][number];

function RecommendationRows({ recommendations }: { recommendations: RecItem[] }) {
  if (!recommendations.length) {
    return (
      <div className="text-center text-text-secondary py-6 text-sm">
        No recommendations
      </div>
    );
  }

  const statusVariant = (s: string) => {
    if (s === "executed" || s === "approved") return "profit" as const;
    if (s === "rejected" || s === "failed") return "loss" as const;
    if (s === "pending_review") return "accent" as const;
    return "neutral" as const;
  };

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-text-secondary text-xs">
            <th className="text-left py-2 px-2">Ticker</th>
            <th className="text-left py-2 px-2">Type</th>
            <th className="text-right py-2 px-2">Strike</th>
            <th className="text-left py-2 px-2">Expiry</th>
            <th className="text-right py-2 px-2">Size (USD)</th>
            <th className="text-left py-2 px-2">Status</th>
            <th className="text-left py-2 px-2">Created</th>
          </tr>
        </thead>
        <tbody>
          {recommendations.map((r) => (
            <tr
              key={r.id}
              className="border-t border-border/50 hover:bg-bg-hover"
            >
              <td className="py-2 px-2 font-medium">{r.ticker}</td>
              <td className="py-2 px-2">
                <Badge
                  label={r.right.toUpperCase()}
                  variant={r.right === "call" ? "profit" : "loss"}
                />
              </td>
              <td className="py-2 px-2 text-right">{formatCurrency(r.strike)}</td>
              <td className="py-2 px-2">{formatDate(r.expiry)}</td>
              <td className="py-2 px-2 text-right">
                {formatCurrency(r.position_size_usd)}
              </td>
              <td className="py-2 px-2">
                <Badge label={r.status} variant={statusVariant(r.status)} />
              </td>
              <td className="py-2 px-2 text-text-secondary">
                {formatDate(r.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
