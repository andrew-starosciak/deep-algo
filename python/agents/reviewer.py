"""Reviewer agent — evaluates open positions and recommends actions."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal as D
from typing import Any

from pydantic import BaseModel

from agents.base import BaseAgent
from openclaw.llm import LLMClient


class ReviewerAgent(BaseAgent):
    """Reviews open positions: thesis validity, P&L, recommended actions."""

    def __init__(self, llm: LLMClient, db: Any = None):
        super().__init__(llm, db)
        self._position: dict | None = None
        self._post_close: bool = False

    def set_review_context(self, position: dict, *, post_close: bool = False) -> None:
        """Stash position details before the workflow runs."""
        self._position = position
        self._post_close = post_close

    @property
    def role(self) -> str:
        return (
            "portfolio manager reviewing open options positions. "
            "For each position, you evaluate whether the original thesis is still valid, "
            "assess P&L trajectory, and recommend one of: hold, add, reduce, close, or roll. "
            "You consider new information, technical changes, and theta decay impact."
        )

    @property
    def prompt_file(self) -> str:
        return "post_close_review.md" if self._post_close else "position_review.md"

    async def gather_context(self, input_data: BaseModel) -> dict:
        """Pull position details, original thesis, and previous reviews from DB."""
        if self.db is None or self._position is None:
            return {
                "positions": "No position context available.",
                "original_thesis": "N/A",
                "previous_reviews": "None",
                "thesis_progress": "No thesis data available.",
                "pnl_trajectory": "No P&L history available.",
                "review_patterns": "",
            }

        pos = self._position
        position_id = pos.get("id")

        # Format current position details
        days_held = 0
        days_held_str = ""
        if pos.get("opened_at"):
            opened = pos["opened_at"]
            if hasattr(opened, "date"):
                delta = _dt.datetime.now(_dt.timezone.utc) - opened
                days_held = delta.days
                days_held_str = f", held {days_held} days"

        # Compute P&L percentage for the LLM
        cost_basis = pos.get("cost_basis")
        is_closed = pos.get("status") == "closed"
        pnl_value = pos.get("realized_pnl") if is_closed else pos.get("unrealized_pnl")
        pnl_pct_str = "N/A"
        if cost_basis and pnl_value:
            try:
                cb = D(str(cost_basis))
                pv = D(str(pnl_value))
                if cb:
                    pnl_pct_str = f"{float(pv / cb * 100):+.1f}%"
            except Exception:
                pass

        qty = pos.get("quantity", "?")
        orig_qty = pos.get("original_quantity")
        qty_display = str(qty)
        if orig_qty and orig_qty != qty:
            qty_display = f"{qty} (originally {orig_qty}, profit targets sold {orig_qty - qty})"

        if is_closed:
            position_text = (
                f"Position ID: {position_id} | Ticker: {pos.get('ticker')} | **CLOSED**\n"
                f"**{pos.get('ticker')}** {pos.get('right', '?')} "
                f"${pos.get('strike', '?')} exp {pos.get('expiry', '?')}\n"
                f"  Qty: {qty_display} | "
                f"Cost basis: ${pos.get('cost_basis', '?')} | "
                f"Realized P&L: ${pos.get('realized_pnl', '?')} ({pnl_pct_str})"
                f"{days_held_str}\n"
                f"  Close reason: {pos.get('close_reason', '?')} | "
                f"Closed at: {pos.get('closed_at', '?')}"
            )
        else:
            position_text = (
                f"Position ID: {position_id} | Ticker: {pos.get('ticker')}\n"
                f"**{pos.get('ticker')}** {pos.get('right', '?')} "
                f"${pos.get('strike', '?')} exp {pos.get('expiry', '?')}\n"
                f"  Qty: {qty_display} | "
                f"Cost basis: ${pos.get('cost_basis', '?')} | "
                f"Current price: ${pos.get('current_price', '?')} | "
                f"Unrealized P&L: ${pos.get('unrealized_pnl', '?')} ({pnl_pct_str})"
                f"{days_held_str}"
            )
            if pos.get("realized_pnl"):
                try:
                    rp = float(pos["realized_pnl"])
                    if rp != 0:
                        position_text += f"\n  Realized P&L (from partial closes): ${rp:+,.2f}"
                except (ValueError, TypeError):
                    pass

        # Fetch original thesis
        original_thesis = "No linked thesis found."
        thesis_row = None
        if position_id:
            thesis_row = await self.db.get_thesis_for_position(position_id)
            if thesis_row:
                parts = [
                    f"**Direction:** {thesis_row.get('direction', '?')}",
                    f"**Score:** {thesis_row.get('overall_score', '?')}/10",
                    f"**Thesis:** {thesis_row.get('thesis_text', 'N/A')}",
                ]
                if thesis_row.get("analyst_reasoning"):
                    parts.append(
                        f"**Analyst reasoning:** {thesis_row['analyst_reasoning']}"
                    )
                if thesis_row.get("critic_reasoning"):
                    parts.append(
                        f"**Critic reasoning:** {thesis_row['critic_reasoning']}"
                    )
                original_thesis = "\n".join(parts)

        # Build thesis progress tracker
        thesis_progress = self._build_thesis_progress(
            thesis_row, pos, days_held
        )

        # Fetch P&L trajectory from review history
        pnl_trajectory = "No P&L history available."
        pnl_stats = None
        if position_id:
            pnl_stats = await self.db.get_review_pnl_stats(position_id) or {}
            pnl_trajectory = self._build_pnl_trajectory(pnl_stats)

        # Fetch previous reviews for trend tracking
        previous_reviews = "No previous reviews."
        if position_id:
            reviews = await self.db.get_recent_reviews(position_id, limit=3)
            if reviews:
                lines = []
                for r in reviews:
                    lines.append(
                        f"- [{r.get('created_at', '?')}] "
                        f"Action: **{r.get('recommended_action', '?')}** | "
                        f"Thesis valid: {r.get('thesis_still_valid', '?')} | "
                        f"P&L: {r.get('pnl_pct', 'N/A')}% | "
                        f"{r.get('reasoning', '')[:200]}"
                    )
                previous_reviews = "\n".join(lines)

        ctx = {
            "positions": position_text,
            "original_thesis": original_thesis,
            "previous_reviews": previous_reviews,
            "thesis_progress": thesis_progress,
            "pnl_trajectory": pnl_trajectory,
            "review_patterns": "",
        }

        # Cross-ticker review feedback
        if hasattr(self.db, "pool"):
            try:
                from db.feedback import FeedbackAggregator

                aggregator = FeedbackAggregator(self.db.pool)
                ctx["review_patterns"] = await aggregator.build_reviewer_feedback()
            except Exception:
                pass

        return ctx

    @staticmethod
    def _build_thesis_progress(
        thesis_row: dict | None,
        pos: dict,
        days_held: int,
    ) -> str:
        """Build a quantitative thesis progress section."""
        if not thesis_row:
            return "No linked thesis — cannot track progress."

        lines = []

        # Expected move
        expected_move = thesis_row.get("expected_move_pct")
        catalyst_days = thesis_row.get("catalyst_timeline_days")
        direction = thesis_row.get("direction", "bullish")

        if expected_move and catalyst_days and catalyst_days > 0:
            lines.append(f"- **Original expected move:** {expected_move:+.1f}% over {catalyst_days} days")
            lines.append(f"- **Days elapsed:** {days_held} of {catalyst_days} ({days_held / catalyst_days * 100:.0f}% of timeline)")

            # Timeline assessment
            pct_elapsed = days_held / catalyst_days
            if pct_elapsed > 0.5:
                lines.append(f"- **WARNING:** >50% of catalyst timeline elapsed ({days_held}/{catalyst_days} days)")
            if pct_elapsed > 0.75:
                lines.append(f"- **CRITICAL:** >75% of catalyst timeline elapsed — thesis timing is failing")
        else:
            lines.append("- Expected move / timeline data not available in thesis")

        # Quantity analysis
        qty = pos.get("quantity", 0)
        orig_qty = pos.get("original_quantity")
        if orig_qty and qty < orig_qty:
            pct_sold = (orig_qty - qty) / orig_qty * 100
            lines.append(
                f"- **Position scaled out:** {orig_qty - qty} of {orig_qty} contracts "
                f"sold ({pct_sold:.0f}%) via profit targets. "
                f"Remaining {qty} contract(s) are the 'runner'."
            )
            if qty <= orig_qty * 0.1:
                lines.append(
                    "- **NOTE:** <10% of original position remains. "
                    "The trade has already succeeded. Apply tight management to the runner."
                )

        # Scores from original thesis
        scores = thesis_row.get("scores")
        if scores and isinstance(scores, dict):
            tech_score = scores.get("technical_alignment")
            timing_score = scores.get("timing_edge")
            if tech_score:
                lines.append(f"- **Original technical alignment score:** {tech_score}/10")
            if timing_score:
                lines.append(f"- **Original timing edge score:** {timing_score}/10")

        return "\n".join(lines) if lines else "No thesis metrics available."

    @staticmethod
    def _build_pnl_trajectory(pnl_stats: dict | None) -> str:
        """Build P&L trajectory section from review stats."""
        if not pnl_stats or pnl_stats.get("total_reviews", 0) == 0:
            return "No P&L history from reviews yet (first review)."

        lines = []

        peak = pnl_stats.get("peak_pnl_pct")
        current = pnl_stats.get("current_pnl_pct")
        drawdown = pnl_stats.get("drawdown_from_peak")
        consec = pnl_stats.get("consecutive_holds", 0)
        total = pnl_stats.get("total_reviews", 0)
        trend = pnl_stats.get("pnl_trend", [])

        if peak is not None:
            lines.append(f"- **Peak P&L:** {peak:+.1f}%")
        if current is not None:
            lines.append(f"- **Latest reviewed P&L:** {current:+.1f}%")
        if drawdown is not None and drawdown > 0:
            lines.append(f"- **Drawdown from peak:** -{drawdown:.1f}pp")
            if drawdown > 30:
                lines.append("- **ALERT:** Drawdown exceeds 30pp from peak — strong case for REDUCE or CLOSE")
            elif drawdown > 20:
                lines.append("- **WARNING:** Drawdown exceeds 20pp from peak — consider REDUCE")

        lines.append(f"- **Consecutive 'hold' recommendations:** {consec} of {total} total reviews")
        if consec >= 5:
            lines.append(
                f"- **ALERT:** {consec} consecutive holds. You MUST justify why 'hold' is still correct, "
                "or default to 'reduce'."
            )
        elif consec >= 3:
            lines.append("- **NOTE:** 3+ consecutive holds — apply extra scrutiny before recommending hold again.")

        if trend:
            trend_str = " → ".join(f"{t['pnl_pct']:+.1f}% ({t['date']})" for t in trend)
            lines.append(f"- **Recent P&L trend:** {trend_str}")

            # Detect declining trend
            pnl_values = [t["pnl_pct"] for t in trend]
            if len(pnl_values) >= 3:
                declining = all(
                    pnl_values[i] > pnl_values[i + 1]
                    for i in range(len(pnl_values) - 1)
                )
                if declining:
                    lines.append("- **WARNING:** P&L has declined across every recent review — downtrend in progress")

        return "\n".join(lines) if lines else "No P&L trajectory data."
