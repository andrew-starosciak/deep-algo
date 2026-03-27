"""Technical analysis — price action, moving averages, RSI, support/resistance."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


async def analyze(ticker: str) -> str:
    """Run technical analysis for a ticker using yfinance + ta library.

    Returns a text summary of:
    - Current price vs 20/50/200 day MAs
    - RSI (14)
    - Key support/resistance levels
    - Volume trend
    - IV Rank (implied volatility percentile)
    """
    logger.info("Running technicals for %s", ticker)

    try:
        import yfinance as yf

        stock = yf.Ticker(ticker)
        hist = stock.history(period="6mo")

        if hist.empty:
            return f"No price data available for {ticker}"

        close = hist["Close"]
        current = close.iloc[-1]
        ma_20 = close.rolling(20).mean().iloc[-1]
        ma_50 = close.rolling(50).mean().iloc[-1]
        ma_200 = close.rolling(200).mean().iloc[-1] if len(close) >= 200 else None

        # RSI calculation
        delta = close.diff()
        gain = delta.where(delta > 0, 0.0).rolling(14).mean()
        loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
        rs = gain.iloc[-1] / loss.iloc[-1] if loss.iloc[-1] != 0 else 0
        rsi = 100 - (100 / (1 + rs))

        lines = [
            f"Price: ${current:.2f}",
            f"20-day MA: ${ma_20:.2f} ({'above' if current > ma_20 else 'below'})",
            f"50-day MA: ${ma_50:.2f} ({'above' if current > ma_50 else 'below'})",
        ]
        if ma_200 is not None:
            lines.append(f"200-day MA: ${ma_200:.2f} ({'above' if current > ma_200 else 'below'})")
        lines.append(f"RSI(14): {rsi:.1f}")

        # Simple support/resistance from recent highs/lows
        recent = hist.tail(20)
        support = recent["Low"].min()
        resistance = recent["High"].max()
        lines.append(f"20-day support: ${support:.2f}")
        lines.append(f"20-day resistance: ${resistance:.2f}")

        # Distance from MAs (%)
        dist_ma20 = ((current - ma_20) / ma_20) * 100
        dist_ma50 = ((current - ma_50) / ma_50) * 100
        lines.append(f"\nMA Distance:")
        lines.append(f"  From 20d MA: {dist_ma20:+.2f}%")
        lines.append(f"  From 50d MA: {dist_ma50:+.2f}%")
        if ma_200 is not None:
            dist_ma200 = ((current - ma_200) / ma_200) * 100
            lines.append(f"  From 200d MA: {dist_ma200:+.2f}%")

        # Recent returns
        ret_5d = ((current / close.iloc[-5]) - 1) * 100 if len(close) >= 5 else 0
        ret_20d = ((current / close.iloc[-20]) - 1) * 100 if len(close) >= 20 else 0
        lines.append(f"\nRecent Returns:")
        lines.append(f"  5-day: {ret_5d:+.2f}%")
        lines.append(f"  20-day: {ret_20d:+.2f}%")

        # Volume analysis
        volume = hist["Volume"]
        current_vol = volume.iloc[-1]
        avg_vol_20d = volume.rolling(20).mean().iloc[-1]
        vol_ratio = current_vol / avg_vol_20d if avg_vol_20d > 0 else 1.0
        lines.append(f"\nVolume:")
        lines.append(f"  Today: {current_vol:,.0f}")
        lines.append(f"  20d avg: {avg_vol_20d:,.0f}")
        lines.append(f"  Ratio: {vol_ratio:.2f}x ({'above' if vol_ratio > 1.0 else 'below'} average)")

        # --- Trend Context (ADX, ATR, trend duration, weekly alignment) ---
        try:
            import ta

            # ADX(14) — trend strength
            adx_indicator = ta.trend.ADXIndicator(
                high=hist["High"], low=hist["Low"], close=close, window=14
            )
            adx_val = adx_indicator.adx().iloc[-1]

            # ATR(14) — volatility sizing
            atr_indicator = ta.volatility.AverageTrueRange(
                high=hist["High"], low=hist["Low"], close=close, window=14
            )
            atr_val = atr_indicator.average_true_range().iloc[-1]
            atr_stop = atr_val * 2.0

            # Trend duration — consecutive days above/below 20d MA
            above_ma20 = close > close.rolling(20).mean()
            trend_dir = above_ma20.iloc[-1]  # True = above, False = below
            duration = 0
            for val in reversed(above_ma20.tolist()):
                if val == trend_dir:
                    duration += 1
                else:
                    break

            # Weekly MA alignment
            weekly_trend = "neutral"
            try:
                weekly_hist = stock.history(period="1y", interval="1wk")
                if len(weekly_hist) >= 20:
                    wk_close = weekly_hist["Close"]
                    wk_ma10 = wk_close.rolling(10).mean().iloc[-1]
                    wk_ma20 = wk_close.rolling(20).mean().iloc[-1]
                    if wk_ma10 > wk_ma20:
                        weekly_trend = "bullish"
                    elif wk_ma10 < wk_ma20:
                        weekly_trend = "bearish"
            except Exception:
                pass  # non-critical

            # ADX slope for trend maturity
            adx_series = adx_indicator.adx().dropna()
            if len(adx_series) >= 5:
                adx_slope = adx_series.iloc[-1] - adx_series.iloc[-5]
            else:
                adx_slope = 0.0

            if adx_val < 20 or duration < 5:
                trend_maturity = "early"
            elif adx_slope < -3 or duration > 60:
                trend_maturity = "exhausted"
            else:
                trend_maturity = "established"

            lines.append(f"\nTrend Context:")
            lines.append(f"  ADX(14): {adx_val:.1f} ({'strong trend' if adx_val > 25 else 'weak/no trend'})")
            lines.append(f"  ATR(14): ${atr_val:.2f} ({atr_val / current * 100:.1f}% of price)")
            lines.append(f"  ATR stop distance: ${atr_stop:.2f} (2x ATR)")
            trend_side = "above" if trend_dir else "below"
            lines.append(f"  Trend duration: {duration} days {trend_side} 20d MA")
            lines.append(f"  Trend maturity: {trend_maturity}")
            lines.append(f"  Weekly trend: {weekly_trend} (10w vs 20w MA)")
        except ImportError:
            pass  # ta library not installed
        except Exception as e:
            logger.warning("Trend context failed for %s: %s", ticker, e)

        # Sector relative performance
        from research.sectors import TICKER_SECTORS

        sector_etf = TICKER_SECTORS.get(ticker.upper())
        if sector_etf:
            try:
                import yfinance as yf

                sector = yf.Ticker(sector_etf)
                sector_hist = sector.history(period="1mo")
                if len(sector_hist) >= 5:
                    sector_close = sector_hist["Close"]
                    sector_ret_5d = ((sector_close.iloc[-1] / sector_close.iloc[-5]) - 1) * 100
                    relative_5d = ret_5d - sector_ret_5d
                    lines.append(f"\nRelative Performance (vs {sector_etf}):")
                    lines.append(f"  {ticker} 5d: {ret_5d:+.2f}% vs {sector_etf} 5d: {sector_ret_5d:+.2f}%")
                    lines.append(f"  Relative: {relative_5d:+.2f}% ({'outperforming' if relative_5d > 0 else 'underperforming'})")
            except Exception:
                pass  # non-critical

        # IV Rank calculation
        iv_rank_result = await iv_rank(ticker)
        if iv_rank_result:
            lines.append(f"\n{iv_rank_result}")

        return "\n".join(lines)

    except ImportError:
        return f"yfinance not installed — cannot analyze {ticker}"
    except Exception as e:
        return f"Technical analysis failed for {ticker}: {e}"


async def iv_rank(ticker: str) -> str:
    """Calculate IV Rank for a ticker.

    IV Rank = (current_iv - 52w_low_iv) / (52w_high_iv - 52w_low_iv) * 100

    Shows where current implied volatility sits relative to its 52-week range:
    - 0-30%: Options are cheap (low IV historically)
    - 30-70%: Normal range
    - 70-100%: Options are expensive (high IV historically)

    Note: Uses ATM option IV for current, and historical volatility (HV) of
    underlying as proxy for IV range. This is an approximation - storing
    actual historical IV in TimescaleDB would be more accurate.
    """
    logger.info("Calculating IV rank for %s", ticker)

    try:
        import yfinance as yf
        import numpy as np

        stock = yf.Ticker(ticker)

        # Get 52 weeks of price history for HV calculation
        hist = stock.history(period="1y")
        if hist.empty or len(hist) < 200:  # ~9 months of trading days
            return f"IV Rank: Insufficient historical data (need ~1 year, got {len(hist)} days)"

        # Calculate current IV from ATM options
        try:
            # Get options expirations
            expirations = stock.options
            if not expirations:
                return "IV Rank: No options data available"

            # Select expiration closest to 30 DTE (minimum 7 DTE).
            # Near-expiry options have collapsed IV due to theta decay,
            # which produces artificially low IV rank readings.
            from datetime import datetime as _dt

            today = _dt.now()
            target_exp = None
            best_diff = 999
            for exp in expirations:
                dte = (_dt.strptime(exp, "%Y-%m-%d") - today).days
                if dte >= 7 and abs(dte - 30) < best_diff:
                    best_diff = abs(dte - 30)
                    target_exp = exp
            if target_exp is None:
                # Fallback: use first expiration with DTE >= 2
                for exp in expirations:
                    dte = (_dt.strptime(exp, "%Y-%m-%d") - today).days
                    if dte >= 2:
                        target_exp = exp
                        break
            if target_exp is None:
                target_exp = expirations[0]

            chain = stock.option_chain(target_exp)

            # Find ATM option (closest strike to current price)
            current_price = hist["Close"].iloc[-1]

            calls = chain.calls
            if calls.empty:
                return "IV Rank: No call options found"

            # Get strike closest to current price
            calls["strike_diff"] = abs(calls["strike"] - current_price)
            atm_call = calls.loc[calls["strike_diff"].idxmin()]

            current_iv = atm_call.get("impliedVolatility")
            if current_iv is None or np.isnan(current_iv):
                return "IV Rank: No IV data for ATM option"

            current_iv = float(current_iv)

            # yfinance returns 0 IV during premarket/after-hours when options
            # market is closed. Flag this so downstream consumers know.
            if current_iv < 0.001:
                return (
                    "IV Rank: Options market closed — IV data unavailable "
                    "(impliedVolatility=0, likely premarket/after-hours)"
                )

        except Exception as e:
            logger.warning("Failed to get current IV for %s: %s", ticker, e)
            return f"IV Rank: Failed to fetch current IV ({e})"

        # Calculate historical volatility range (52 weeks)
        # Use rolling 30-day HV as proxy for IV
        returns = np.log(hist["Close"] / hist["Close"].shift(1))
        returns = returns.dropna()

        # Calculate 30-day rolling volatility (annualized)
        rolling_vol = returns.rolling(window=30).std() * np.sqrt(252)
        rolling_vol = rolling_vol.dropna()

        if len(rolling_vol) < 30:
            return "IV Rank: Insufficient data for volatility range"

        hv_52w_low = rolling_vol.min()
        hv_52w_high = rolling_vol.max()

        # Calculate IV Rank using current IV vs HV range
        # This is an approximation - ideally we'd compare IV to historical IV
        if hv_52w_high == hv_52w_low:
            iv_rank_pct = 50.0  # Default to middle if no range
        else:
            iv_rank_pct = ((current_iv - hv_52w_low) / (hv_52w_high - hv_52w_low)) * 100
            iv_rank_pct = max(0, min(100, iv_rank_pct))  # Clamp to 0-100

        # Interpretation
        if iv_rank_pct < 30:
            interpretation = "cheap (low IV)"
        elif iv_rank_pct > 70:
            interpretation = "expensive (high IV)"
        else:
            interpretation = "normal range"

        from datetime import datetime as _dt2

        dte = (_dt2.strptime(target_exp, "%Y-%m-%d") - _dt2.now()).days
        return (
            f"IV Rank: {iv_rank_pct:.1f}% ({interpretation})\n"
            f"Current IV: {current_iv:.2%} ({target_exp}, {dte} DTE), "
            f"52w HV range: {hv_52w_low:.2%} - {hv_52w_high:.2%}"
        )

    except ImportError:
        return "IV Rank: Required libraries not installed (yfinance, numpy)"
    except Exception as e:
        logger.error("IV rank calculation failed for %s: %s", ticker, e)
        return f"IV Rank: Calculation failed ({e})"
