"use client";

import { useState } from "react";
import Link from "next/link";
import { useTickerTheses, useTickerReviews, useRecommendations } from "@/lib/hooks";
import ThesisCard from "./ThesisCard";
import ReviewCard from "./ReviewCard";
import TrendingOIPanel from "./TrendingOIPanel";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import { formatCurrency, formatDate } from "@/lib/utils";

type StatusFilter = "all" | "approved" | "filtered" | "rejected";

interface Props {
  ticker: string;
}

export default function TickerDetail({ ticker }: Props) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const { data: thesesData, isLoading } = useTickerTheses(ticker, "live");
  const { data: reviewsData } = useTickerReviews(ticker, "live");
  const { data: recsData } = useRecommendations("all", "live");

  const tickerRecs =
    recsData?.recommendations.filter((r) => r.ticker === ticker) || [];

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64 text-text-secondary">
        Loading {ticker}...
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <Link
          href="/research"
          className="text-text-secondary hover:text-text-primary text-sm"
        >
          Research
        </Link>
        <span className="text-text-secondary">/</span>
        <h1 className="text-xl font-bold">{ticker}</h1>
      </div>

      {/* Trending OI Panel — seller positioning */}
      <TrendingOIPanel ticker={ticker} />

      {tickerRecs.length > 0 && (
        <div>
          <h2 className="text-sm font-medium text-text-secondary mb-2">
            Recommendations
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {tickerRecs.map((r) => {
              const statusVariant =
                r.status === "executed" || r.status === "approved"
                  ? ("profit" as const)
                  : r.status === "rejected" || r.status === "failed"
                    ? ("loss" as const)
                    : ("accent" as const);

              return (
                <Card key={r.id}>
                  <div className="flex items-center justify-between mb-1">
                    <div className="flex items-center gap-2">
                      <Badge
                        label={r.right.toUpperCase()}
                        variant={r.right === "call" ? "profit" : "loss"}
                      />
                      <span className="text-sm">
                        {formatCurrency(r.strike)} {formatDate(r.expiry)}
                      </span>
                    </div>
                    <Badge label={r.status} variant={statusVariant} />
                  </div>
                  <div className="text-xs text-text-secondary">
                    Size: {formatCurrency(r.position_size_usd)} | Created:{" "}
                    {formatDate(r.created_at)}
                  </div>
                </Card>
              );
            })}
          </div>
        </div>
      )}

      <div>
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-medium text-text-secondary">
            Thesis History ({thesesData?.count || 0})
          </h2>
          <div className="flex gap-1">
            {(["all", "approved", "filtered", "rejected"] as StatusFilter[]).map(
              (f) => (
                <button
                  key={f}
                  onClick={() => setStatusFilter(f)}
                  className={`px-2 py-0.5 rounded text-xs font-medium transition-colors ${
                    statusFilter === f
                      ? "bg-accent/20 text-accent"
                      : "text-text-secondary hover:text-text-primary"
                  }`}
                >
                  {f === "all" ? "All" : f.charAt(0).toUpperCase() + f.slice(1)}
                </button>
              )
            )}
          </div>
        </div>
        {thesesData?.theses?.length ? (
          <div className="flex flex-col gap-3">
            {thesesData.theses
              .filter(
                (t) =>
                  statusFilter === "all" ||
                  (t.status || "approved") === statusFilter
              )
              .map((t, i) => (
                <ThesisCard key={t.id} thesis={t} expanded={i === 0} />
              ))}
          </div>
        ) : (
          <div className="text-text-secondary text-sm">
            No theses for {ticker}
          </div>
        )}
      </div>

      {/* Position reviews */}
      {reviewsData && reviewsData.reviews.length > 0 && (
        <div>
          <h2 className="text-sm font-medium text-text-secondary mb-2">
            Position Reviews ({reviewsData.count})
          </h2>
          <div className="flex flex-col gap-2">
            {reviewsData.reviews.map((r, i) => (
              <ReviewCard key={r.id} review={r} expanded={i === 0} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
