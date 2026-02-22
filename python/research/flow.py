"""Options flow — unusual activity detection.

Initially a stub. Integrate Unusual Whales API ($50/mo) when profitable.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


async def unusual_activity(ticker: str) -> str:
    """Check for unusual options activity across nearest 3 expirations.

    Collects per-expiry:
    - P/C volume and OI ratios
    - IV skew (ATM put IV minus ATM call IV)
    - Top 3 OI strike concentrations (call + put)
    - Volume/OI ratio (>50% = unusual fresh positioning)
    - Aggregate totals across expirations
    """
    logger.info("Checking options flow for %s", ticker)

    try:
        import numpy as np
        import yfinance as yf

        stock = yf.Ticker(ticker)
        expirations = stock.options
        if not expirations:
            return f"No options data available for {ticker}"

        current_price = stock.history(period="1d")["Close"].iloc[-1]

        # Analyze up to 3 nearest expirations
        exp_count = min(3, len(expirations))
        expiry_reports = []

        agg_call_vol = 0
        agg_put_vol = 0
        agg_call_oi = 0
        agg_put_oi = 0

        all_call_oi_strikes = []
        all_put_oi_strikes = []

        for exp in expirations[:exp_count]:
            chain = stock.option_chain(exp)
            calls = chain.calls
            puts = chain.puts

            # Volume
            call_vol = calls["volume"].sum() if "volume" in calls.columns else 0
            put_vol = puts["volume"].sum() if "volume" in puts.columns else 0
            pc_vol_ratio = put_vol / call_vol if call_vol > 0 else 0

            # Open interest
            call_oi = (
                calls["openInterest"].sum() if "openInterest" in calls.columns else 0
            )
            put_oi = (
                puts["openInterest"].sum() if "openInterest" in puts.columns else 0
            )
            pc_oi_ratio = put_oi / call_oi if call_oi > 0 else 0

            agg_call_vol += call_vol
            agg_put_vol += put_vol
            agg_call_oi += call_oi
            agg_put_oi += put_oi

            # Volume/OI ratio (fresh positioning indicator)
            total_vol = call_vol + put_vol
            total_oi = call_oi + put_oi
            vol_oi_ratio = total_vol / total_oi if total_oi > 0 else 0

            # IV skew: ATM put IV minus ATM call IV
            iv_skew = _calc_iv_skew(calls, puts, current_price)

            # Top 3 OI strikes
            top_call_strikes = _top_oi_strikes(calls, 3)
            top_put_strikes = _top_oi_strikes(puts, 3)
            all_call_oi_strikes.extend(
                [(s, oi, exp) for s, oi in top_call_strikes]
            )
            all_put_oi_strikes.extend(
                [(s, oi, exp) for s, oi in top_put_strikes]
            )

            unusual = "UNUSUAL" if vol_oi_ratio > 0.5 else "normal"

            lines = [
                f"  Expiry {exp}:",
                f"    Call vol: {call_vol:,.0f} | Put vol: {put_vol:,.0f} | P/C vol: {pc_vol_ratio:.2f}",
                f"    Call OI: {call_oi:,.0f} | Put OI: {put_oi:,.0f} | P/C OI: {pc_oi_ratio:.2f}",
                f"    Vol/OI: {vol_oi_ratio:.1%} ({unusual})",
                f"    IV skew: {iv_skew:+.2f}" if iv_skew is not None else "    IV skew: N/A",
                f"    Top call OI: {_format_strikes(top_call_strikes)}",
                f"    Top put OI: {_format_strikes(top_put_strikes)}",
            ]
            expiry_reports.append("\n".join(lines))

        # Aggregate totals
        agg_pc_vol = agg_put_vol / agg_call_vol if agg_call_vol > 0 else 0
        agg_pc_oi = agg_put_oi / agg_call_oi if agg_call_oi > 0 else 0
        agg_vol_oi = (
            (agg_call_vol + agg_put_vol) / (agg_call_oi + agg_put_oi)
            if (agg_call_oi + agg_put_oi) > 0
            else 0
        )

        # Overall top 3 call/put OI strikes across all expirations
        all_call_oi_strikes.sort(key=lambda x: x[1], reverse=True)
        all_put_oi_strikes.sort(key=lambda x: x[1], reverse=True)

        output = [
            f"Options flow for {ticker} (price: ${current_price:.2f}, {exp_count} expirations):",
            "",
        ]
        output.extend(expiry_reports)
        output.append("")
        output.append(f"  Aggregate ({exp_count} expirations):")
        output.append(
            f"    Total call vol: {agg_call_vol:,.0f} | Total put vol: {agg_put_vol:,.0f}"
        )
        output.append(f"    P/C volume ratio: {agg_pc_vol:.2f}")
        output.append(
            f"    Total call OI: {agg_call_oi:,.0f} | Total put OI: {agg_put_oi:,.0f}"
        )
        output.append(f"    P/C OI ratio: {agg_pc_oi:.2f}")
        output.append(f"    Vol/OI ratio: {agg_vol_oi:.1%}")

        if all_call_oi_strikes:
            top3_calls = all_call_oi_strikes[:3]
            output.append(
                f"    Top call OI magnets: {', '.join(f'${s:.0f} ({oi:,.0f} OI, {e})' for s, oi, e in top3_calls)}"
            )
        if all_put_oi_strikes:
            top3_puts = all_put_oi_strikes[:3]
            output.append(
                f"    Top put OI magnets: {', '.join(f'${s:.0f} ({oi:,.0f} OI, {e})' for s, oi, e in top3_puts)}"
            )

        output.append(f"    Expirations available: {len(expirations)}")

        return "\n".join(output)

    except ImportError:
        return f"yfinance not installed — cannot check flow for {ticker}"
    except Exception as e:
        return f"Options flow check failed for {ticker}: {e}"


def _calc_iv_skew(calls, puts, current_price: float) -> float | None:
    """Calculate IV skew: ATM put IV minus ATM call IV."""
    try:
        if "impliedVolatility" not in calls.columns or "impliedVolatility" not in puts.columns:
            return None

        # Find ATM strikes
        calls_valid = calls.dropna(subset=["impliedVolatility"])
        puts_valid = puts.dropna(subset=["impliedVolatility"])

        if calls_valid.empty or puts_valid.empty:
            return None

        atm_call_idx = (calls_valid["strike"] - current_price).abs().idxmin()
        atm_put_idx = (puts_valid["strike"] - current_price).abs().idxmin()

        call_iv = calls_valid.loc[atm_call_idx, "impliedVolatility"]
        put_iv = puts_valid.loc[atm_put_idx, "impliedVolatility"]

        return float(put_iv - call_iv)
    except Exception:
        return None


def _top_oi_strikes(chain, n: int = 3) -> list[tuple[float, float]]:
    """Return top N strikes by open interest as (strike, oi) pairs."""
    if "openInterest" not in chain.columns or chain.empty:
        return []
    sorted_chain = chain.nlargest(n, "openInterest")
    return [
        (row["strike"], row["openInterest"])
        for _, row in sorted_chain.iterrows()
        if row["openInterest"] > 0
    ]


def _format_strikes(strikes: list[tuple[float, float]]) -> str:
    """Format strike/OI pairs for display."""
    if not strikes:
        return "N/A"
    return ", ".join(f"${s:.0f} ({oi:,.0f})" for s, oi in strikes)
