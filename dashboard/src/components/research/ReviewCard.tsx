"use client";

import { useState } from "react";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import { formatDate, formatDateTime } from "@/lib/utils";
import type { TickerReview } from "@/lib/types";

const actionVariant = (a: string) => {
  if (a === "hold") return "neutral" as const;
  if (a === "add") return "accent" as const;
  if (a === "close" || a === "reduce") return "loss" as const;
  return "neutral" as const;
};

/** Minimal markdown→HTML for review reasoning (headers, bold, lists, paragraphs). */
function renderMarkdown(text: string) {
  return text.split("\n\n").map((block, i) => {
    const trimmed = block.trim();
    if (!trimmed) return null;

    // Headers
    if (trimmed.startsWith("### ")) {
      return (
        <h4
          key={i}
          className="text-xs font-semibold text-text-primary mt-3 mb-1"
        >
          {trimmed.slice(4)}
        </h4>
      );
    }
    if (trimmed.startsWith("## ")) {
      return (
        <h3
          key={i}
          className="text-sm font-semibold text-text-primary mt-3 mb-1"
        >
          {trimmed.slice(3)}
        </h3>
      );
    }

    // Bullet list block
    const lines = trimmed.split("\n");
    if (lines.every((l) => l.trimStart().startsWith("- "))) {
      return (
        <ul key={i} className="list-disc list-inside space-y-0.5 text-xs text-text-secondary">
          {lines.map((l, j) => (
            <li key={j}>{formatInline(l.trimStart().slice(2))}</li>
          ))}
        </ul>
      );
    }

    // Paragraph
    return (
      <p key={i} className="text-xs text-text-secondary mt-1">
        {formatInline(trimmed)}
      </p>
    );
  });
}

/** Handle **bold** inline formatting. */
function formatInline(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return (
        <strong key={i} className="text-text-primary font-medium">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return part;
  });
}

interface Props {
  review: TickerReview;
  expanded?: boolean;
  showTicker?: boolean;
}

export default function ReviewCard({
  review,
  expanded: initialExpanded = false,
  showTicker = false,
}: Props) {
  const [expanded, setExpanded] = useState(initialExpanded);
  const isPostClose = review.review_type === "postclose";

  return (
    <Card className="!p-3">
      {/* Header — clickable to toggle */}
      <div
        className="flex items-center justify-between cursor-pointer"
        onClick={() => setExpanded((e) => !e)}
      >
        <div className="flex items-center gap-2 flex-wrap">
          {showTicker && (
            <span className="text-sm font-bold">{review.ticker}</span>
          )}
          {isPostClose && (
            <Badge label="POST-CLOSE" variant="accent" />
          )}
          <Badge
            label={review.recommended_action?.toUpperCase() || review.review_type}
            variant={actionVariant(review.recommended_action)}
          />
          {review.thesis_still_valid ? (
            <span className="text-xs text-profit">thesis valid</span>
          ) : (
            <span className="text-xs text-loss">thesis invalidated</span>
          )}
          <span className="text-xs text-text-secondary">
            {review.right?.toUpperCase()} ${parseFloat(review.strike).toFixed(0)}{" "}
            {formatDate(review.expiry)} &middot; qty {review.quantity}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-text-secondary whitespace-nowrap">
            {formatDateTime(review.created_at)}
          </span>
          <span className="text-xs text-text-secondary">
            {expanded ? "▾" : "▸"}
          </span>
        </div>
      </div>

      {/* Reasoning */}
      {review.reasoning && (
        <div className={`mt-1.5 ${expanded ? "" : "line-clamp-3"}`}>
          {expanded ? (
            renderMarkdown(review.reasoning)
          ) : (
            <p className="text-xs text-text-secondary line-clamp-3">
              {review.reasoning}
            </p>
          )}
        </div>
      )}

      {/* Execution status */}
      {review.executed_status && (
        <div className="mt-1">
          <Badge
            label={review.executed_status}
            variant={review.executed_status === "success" ? "profit" : "neutral"}
          />
        </div>
      )}
    </Card>
  );
}
