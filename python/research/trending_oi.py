"""Trending OI — refined PCR analysis on ATM +/- 7 strikes.

Tracks where serious option *sellers* are building positions.
Filters out deep ITM/OTM hedging noise to give clean directional signal.

Key insight: OI analysis is always from the SELLER's perspective.
- Put writers aggressive (rising put OI) → sellers bet market WON'T fall → bullish
- Call writers aggressive (rising call OI) → sellers bet market WON'T rise → bearish

Reference: "Trending OI" methodology for intraday options positioning.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

# Number of strikes above/below ATM to include
STRIKES_ABOVE = 7
STRIKES_BELOW = 7

# Minimum readings before declaring reversal
REVERSAL_STREAK_THRESHOLD = 3

# Minimum minutes after market open before data is reliable
MIN_MINUTES_AFTER_OPEN = 15


def _find_atm_strike(strikes: list[float], current_price: float) -> float:
    """Find the strike closest to the current underlying price."""
    return min(strikes, key=lambda s: abs(s - current_price))


def _filter_active_strikes(
    strikes: list[float], atm_strike: float, above: int = STRIKES_ABOVE, below: int = STRIKES_BELOW
) -> list[float]:
    """Return only ATM +/- N strikes (the 'active' strikes)."""
    sorted_strikes = sorted(strikes)
    try:
        atm_idx = sorted_strikes.index(atm_strike)
    except ValueError:
        # ATM not in sorted list — find nearest index
        atm_idx = min(range(len(sorted_strikes)), key=lambda i: abs(sorted_strikes[i] - atm_strike))

    lo = max(0, atm_idx - below)
    hi = min(len(sorted_strikes), atm_idx + above + 1)
    return sorted_strikes[lo:hi]


def _compute_oi_for_strikes(
    calls_df: Any,
    puts_df: Any,
    active_strikes: list[float],
) -> dict:
    """Compute call/put OI totals and per-strike breakdown for active strikes.

    Returns dict with:
        total_call_oi, total_put_oi, strike_detail (list of per-strike dicts)
    """
    total_call_oi = 0
    total_put_oi = 0
    strike_detail = []

    for strike in active_strikes:
        call_rows = calls_df[calls_df["strike"] == strike]
        put_rows = puts_df[puts_df["strike"] == strike]

        call_oi = int(call_rows["openInterest"].sum()) if not call_rows.empty and "openInterest" in call_rows.columns else 0
        put_oi = int(put_rows["openInterest"].sum()) if not put_rows.empty and "openInterest" in put_rows.columns else 0

        total_call_oi += call_oi
        total_put_oi += put_oi

        strike_detail.append({
            "strike": strike,
            "call_oi": call_oi,
            "put_oi": put_oi,
        })

    return {
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "strike_detail": strike_detail,
    }


def _determine_sentiment(
    call_oi_change: int | None,
    put_oi_change: int | None,
    difference: int | None,
) -> str:
    """Determine sentiment from OI changes.

    - Positive difference (put OI growing faster) → bullish (put writers aggressive)
    - Negative difference (call OI growing faster) → bearish (call writers aggressive)
    - Both growing similarly or no data → neutral
    """
    if difference is None or call_oi_change is None or put_oi_change is None:
        return "neutral"

    # Need meaningful change to declare direction
    if abs(difference) < 100:
        return "neutral"

    if difference > 0:
        return "bullish"
    return "bearish"


def _detect_reversal(
    current_abs_diff: int | None,
    previous_abs_diffs: list[int],
    prev_shrink_streak: int,
) -> tuple[bool, int]:
    """Detect trend reversal by tracking shrinking difference.

    Returns (reversal_detected, shrink_streak).
    Reversal = abs(difference) has been shrinking for REVERSAL_STREAK_THRESHOLD+ readings.
    """
    if current_abs_diff is None or not previous_abs_diffs:
        return False, 0

    last_abs_diff = previous_abs_diffs[-1]

    if current_abs_diff < last_abs_diff:
        new_streak = prev_shrink_streak + 1
    else:
        new_streak = 0

    reversal = new_streak >= REVERSAL_STREAK_THRESHOLD
    return reversal, new_streak


async def analyze(ticker: str, previous_snapshots: list[dict] | None = None) -> str:
    """Compute Trending OI for a ticker and return formatted text for LLM.

    Uses yfinance to fetch current options chain. Computes changes against
    previous_snapshots if provided, otherwise reports absolute levels.

    Args:
        ticker: Stock ticker symbol.
        previous_snapshots: List of prior trending OI results (from DB) for
            computing changes and detecting reversals. Most recent first.

    Returns:
        Formatted text string for inclusion in research pipeline.
    """
    logger.info("Computing Trending OI for %s", ticker)

    try:
        import yfinance as yf

        stock = yf.Ticker(ticker)
        expirations = stock.options
        if not expirations:
            return f"Trending OI: No options data available for {ticker}"

        current_price = stock.history(period="1d")["Close"].iloc[-1]

        # Pick nearest expiration with DTE >= 2 and closest to 7 DTE
        # (near-term expiry has the most active OI for intraday positioning)
        from datetime import datetime as _dt

        today = _dt.now()
        target_exp = None
        best_diff = 999
        for exp in expirations:
            dte = (_dt.strptime(exp, "%Y-%m-%d") - today).days
            if dte >= 2 and abs(dte - 7) < best_diff:
                best_diff = abs(dte - 7)
                target_exp = exp
        if target_exp is None:
            target_exp = expirations[0]

        chain = stock.option_chain(target_exp)
        calls = chain.calls
        puts = chain.puts

        if calls.empty or puts.empty:
            return f"Trending OI: Empty options chain for {ticker} ({target_exp})"

        # Find ATM and active strikes
        all_strikes = sorted(set(calls["strike"].tolist()) & set(puts["strike"].tolist()))
        if not all_strikes:
            return f"Trending OI: No common strikes for {ticker}"

        atm_strike = _find_atm_strike(all_strikes, current_price)
        active_strikes = _filter_active_strikes(all_strikes, atm_strike)

        # Compute OI totals for active strikes
        oi_data = _compute_oi_for_strikes(calls, puts, active_strikes)
        total_call_oi = oi_data["total_call_oi"]
        total_put_oi = oi_data["total_put_oi"]
        strike_detail = oi_data["strike_detail"]

        # Net PCR (filtered)
        net_pcr = total_put_oi / total_call_oi if total_call_oi > 0 else 0.0

        # Compute changes from previous snapshot
        call_oi_change = None
        put_oi_change = None
        difference = None
        reversal_detected = False
        shrink_streak = 0

        if previous_snapshots:
            prev = previous_snapshots[0]  # most recent
            prev_call_oi = prev.get("total_call_oi", 0)
            prev_put_oi = prev.get("total_put_oi", 0)

            call_oi_change = total_call_oi - prev_call_oi
            put_oi_change = total_put_oi - prev_put_oi
            difference = put_oi_change - call_oi_change

            # Add per-strike changes
            prev_detail = {d["strike"]: d for d in (prev.get("strike_detail") or [])}
            for sd in strike_detail:
                prev_sd = prev_detail.get(sd["strike"], {})
                sd["call_oi_change"] = sd["call_oi"] - prev_sd.get("call_oi", sd["call_oi"])
                sd["put_oi_change"] = sd["put_oi"] - prev_sd.get("put_oi", sd["put_oi"])

            # Reversal detection
            prev_abs_diffs = [
                abs(s.get("difference", 0))
                for s in previous_snapshots
                if s.get("difference") is not None
            ]
            prev_streak = previous_snapshots[0].get("shrink_streak", 0) if previous_snapshots else 0
            current_abs_diff = abs(difference) if difference is not None else None
            reversal_detected, shrink_streak = _detect_reversal(
                current_abs_diff, prev_abs_diffs, prev_streak
            )

        sentiment = _determine_sentiment(call_oi_change, put_oi_change, difference)

        # Build result dict (for DB storage)
        result = {
            "ticker": ticker,
            "expiry": target_exp,
            "underlying_price": float(current_price),
            "atm_strike": float(atm_strike),
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "call_oi_change": call_oi_change,
            "put_oi_change": put_oi_change,
            "difference": difference,
            "net_pcr": round(net_pcr, 3),
            "sentiment": sentiment,
            "reversal_detected": reversal_detected,
            "shrink_streak": shrink_streak,
            "strike_detail": strike_detail,
            "active_strikes_count": len(active_strikes),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # Format for LLM consumption
        return _format_for_llm(result, target_exp)

    except ImportError:
        return f"Trending OI: yfinance not installed — cannot analyze {ticker}"
    except Exception as e:
        logger.warning("Trending OI failed for %s: %s", ticker, e, exc_info=True)
        return f"Trending OI: Analysis failed for {ticker}: {e}"


def _format_for_llm(result: dict, expiry: str) -> str:
    """Format trending OI result as readable text for LLM pipeline."""
    ticker = result["ticker"]
    price = result["underlying_price"]
    atm = result["atm_strike"]
    n_strikes = result["active_strikes_count"]

    lines = [
        f"Trending OI for {ticker} (price: ${price:.2f}, expiry: {expiry})",
        f"  ATM strike: ${atm:.0f} | Active strikes: {n_strikes} (ATM +/- 7)",
        f"  Filtered Call OI: {result['total_call_oi']:,}",
        f"  Filtered Put OI: {result['total_put_oi']:,}",
        f"  Net PCR (filtered): {result['net_pcr']:.3f}",
    ]

    if result["call_oi_change"] is not None:
        lines.append("")
        lines.append("  OI Changes (from previous snapshot):")
        lines.append(f"    Call OI change: {result['call_oi_change']:+,}")
        lines.append(f"    Put OI change: {result['put_oi_change']:+,}")
        lines.append(f"    Difference (Put - Call): {result['difference']:+,}")
        lines.append(f"    Sentiment: {result['sentiment'].upper()}")

        if result["reversal_detected"]:
            lines.append(f"    ** REVERSAL DETECTED ** (difference shrinking for {result['shrink_streak']} readings)")
        elif result["shrink_streak"] > 0:
            lines.append(f"    Warning: difference shrinking ({result['shrink_streak']} readings)")
    else:
        lines.append("")
        lines.append("  (First reading — no change data yet. Need 2+ snapshots for trend.)")

    # Per-strike breakdown (top movers only to keep context manageable)
    detail = result.get("strike_detail", [])
    if detail and result["call_oi_change"] is not None:
        # Show strikes with biggest OI changes
        movers = sorted(
            [d for d in detail if d.get("call_oi_change") is not None],
            key=lambda d: abs(d.get("call_oi_change", 0)) + abs(d.get("put_oi_change", 0)),
            reverse=True,
        )[:5]

        if movers:
            lines.append("")
            lines.append("  Top 5 active strike movers:")
            for m in movers:
                c_chg = m.get("call_oi_change", 0)
                p_chg = m.get("put_oi_change", 0)
                lines.append(
                    f"    ${m['strike']:.0f}: Call OI {c_chg:+,} | Put OI {p_chg:+,}"
                )

    lines.append("")
    lines.append("  Interpretation:")
    if result["sentiment"] == "bullish":
        lines.append("    Put writers dominant — sellers confident market won't fall")
    elif result["sentiment"] == "bearish":
        lines.append("    Call writers dominant — sellers confident market won't rise")
    else:
        lines.append("    No clear dominance — wait for one side to build position")

    return "\n".join(lines)


async def compute_snapshot(
    ticker: str,
    db: Any | None = None,
) -> dict | None:
    """Compute trending OI and optionally persist to database.

    This is the entry point for the scheduler/collector.
    Fetches previous snapshots from DB for change computation.

    Returns the snapshot dict, or None on failure.
    """
    previous_snapshots: list[dict] = []

    if db is not None:
        try:
            previous_snapshots = await db.get_trending_oi_history(ticker, limit=5)
        except Exception as e:
            logger.warning("Failed to fetch previous trending OI for %s: %s", ticker, e)

    # Run analysis (the text output is for LLM, but we parse the internal dict)
    try:
        import yfinance as yf

        stock = yf.Ticker(ticker)
        expirations = stock.options
        if not expirations:
            return None

        current_price = stock.history(period="1d")["Close"].iloc[-1]

        from datetime import datetime as _dt

        today = _dt.now()
        target_exp = None
        best_diff = 999
        for exp in expirations:
            dte = (_dt.strptime(exp, "%Y-%m-%d") - today).days
            if dte >= 2 and abs(dte - 7) < best_diff:
                best_diff = abs(dte - 7)
                target_exp = exp
        if target_exp is None:
            target_exp = expirations[0]

        chain = stock.option_chain(target_exp)
        calls = chain.calls
        puts = chain.puts

        if calls.empty or puts.empty:
            return None

        all_strikes = sorted(set(calls["strike"].tolist()) & set(puts["strike"].tolist()))
        if not all_strikes:
            return None

        atm_strike = _find_atm_strike(all_strikes, current_price)
        active_strikes = _filter_active_strikes(all_strikes, atm_strike)
        oi_data = _compute_oi_for_strikes(calls, puts, active_strikes)

        total_call_oi = oi_data["total_call_oi"]
        total_put_oi = oi_data["total_put_oi"]
        strike_detail = oi_data["strike_detail"]
        net_pcr = total_put_oi / total_call_oi if total_call_oi > 0 else 0.0

        call_oi_change = None
        put_oi_change = None
        difference = None
        reversal_detected = False
        shrink_streak = 0

        if previous_snapshots:
            prev = previous_snapshots[0]
            prev_call_oi = prev.get("total_call_oi", 0)
            prev_put_oi = prev.get("total_put_oi", 0)

            call_oi_change = total_call_oi - prev_call_oi
            put_oi_change = total_put_oi - prev_put_oi
            difference = put_oi_change - call_oi_change

            prev_detail = {d["strike"]: d for d in (prev.get("strike_detail") or [])}
            for sd in strike_detail:
                prev_sd = prev_detail.get(sd["strike"], {})
                sd["call_oi_change"] = sd["call_oi"] - prev_sd.get("call_oi", sd["call_oi"])
                sd["put_oi_change"] = sd["put_oi"] - prev_sd.get("put_oi", sd["put_oi"])

            prev_abs_diffs = [
                abs(s.get("difference", 0))
                for s in previous_snapshots
                if s.get("difference") is not None
            ]
            prev_streak = previous_snapshots[0].get("shrink_streak", 0)
            current_abs_diff = abs(difference) if difference is not None else None
            reversal_detected, shrink_streak = _detect_reversal(
                current_abs_diff, prev_abs_diffs, prev_streak
            )

        sentiment = _determine_sentiment(call_oi_change, put_oi_change, difference)

        snapshot = {
            "ticker": ticker,
            "expiry": target_exp,
            "underlying_price": float(current_price),
            "atm_strike": float(atm_strike),
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "call_oi_change": call_oi_change,
            "put_oi_change": put_oi_change,
            "difference": difference,
            "net_pcr": round(net_pcr, 3),
            "sentiment": sentiment,
            "reversal_detected": reversal_detected,
            "shrink_streak": shrink_streak,
            "strike_detail": strike_detail,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if db is not None:
            try:
                await db.save_trending_oi_snapshot(snapshot)
            except Exception as e:
                logger.warning("Failed to save trending OI for %s: %s", ticker, e)

        return snapshot

    except Exception as e:
        logger.warning("Trending OI snapshot failed for %s: %s", ticker, e, exc_info=True)
        return None
