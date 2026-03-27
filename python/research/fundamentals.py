"""Fundamentals — short interest, insider activity, analyst targets."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


async def analyze(ticker: str) -> str:
    """Fetch fundamental data from yfinance: short interest, insiders, analyst targets.

    Returns a text summary for LLM consumption.
    """
    logger.info("Running fundamentals for %s", ticker)

    try:
        import yfinance as yf

        stock = yf.Ticker(ticker)
        info = stock.info
        lines: list[str] = []

        # Short interest
        short_pct = info.get("shortPercentOfFloat")
        short_ratio = info.get("shortRatio")
        if short_pct is not None or short_ratio is not None:
            lines.append("Short Interest:")
            if short_pct is not None:
                pct_display = short_pct * 100 if short_pct < 1 else short_pct
                level = "HIGH" if pct_display > 10 else "moderate" if pct_display > 5 else "low"
                lines.append(f"  Short % of float: {pct_display:.1f}% ({level})")
            if short_ratio is not None:
                lines.append(f"  Days to cover: {short_ratio:.1f}")
        else:
            lines.append("Short Interest: not available")

        # Institutional holdings
        inst_pct = info.get("heldPercentInstitutions")
        if inst_pct is not None:
            lines.append(f"\nInstitutional Ownership: {inst_pct * 100:.1f}%")

        # Insider transactions (last 90 days)
        try:
            insider_txns = stock.insider_transactions
            if insider_txns is not None and not insider_txns.empty:
                cutoff = datetime.now() - timedelta(days=90)
                if "Start Date" in insider_txns.columns:
                    recent = insider_txns[insider_txns["Start Date"] >= cutoff]
                else:
                    recent = insider_txns.head(10)

                if not recent.empty:
                    buys = 0
                    sells = 0
                    for _, row in recent.iterrows():
                        text = str(row.get("Text", "")).lower()
                        if "purchase" in text or "buy" in text:
                            buys += 1
                        elif "sale" in text or "sell" in text:
                            sells += 1

                    lines.append(f"\nInsider Activity (last 90 days):")
                    lines.append(f"  Transactions: {len(recent)}")
                    lines.append(f"  Buys: {buys}, Sells: {sells}")
                    net = "net buying" if buys > sells else "net selling" if sells > buys else "balanced"
                    lines.append(f"  Signal: {net}")
                else:
                    lines.append("\nInsider Activity: none in last 90 days")
            else:
                lines.append("\nInsider Activity: no data available")
        except Exception:
            lines.append("\nInsider Activity: fetch failed")

        # Analyst price targets
        target_mean = info.get("targetMeanPrice")
        target_low = info.get("targetLowPrice")
        target_high = info.get("targetHighPrice")
        current_price = info.get("currentPrice") or info.get("regularMarketPrice")
        num_analysts = info.get("numberOfAnalystOpinions")

        if target_mean is not None and current_price:
            upside = ((target_mean - current_price) / current_price) * 100
            lines.append(f"\nAnalyst Targets ({num_analysts or '?'} analysts):")
            lines.append(f"  Mean: ${target_mean:.2f} ({upside:+.1f}% from ${current_price:.2f})")
            if target_low is not None:
                lines.append(f"  Low: ${target_low:.2f}")
            if target_high is not None:
                lines.append(f"  High: ${target_high:.2f}")

        return "\n".join(lines) if lines else f"No fundamental data available for {ticker}"

    except ImportError:
        return f"yfinance not installed — cannot analyze {ticker}"
    except Exception as e:
        return f"Fundamentals analysis failed for {ticker}: {e}"
