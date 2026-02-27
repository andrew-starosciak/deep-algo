"""Market regime detection — quantitative risk-on/risk-off scoring.

Runs pre-market (~8 AM ET) and optionally post-open (~9:35 AM ET) to detect
broad sell-off conditions that individual ticker analysis misses.

Signals (all available via yfinance before market open):
1. VIX level + term structure  (25%)
2. Pre-market breadth           (20%)
3. ES/NQ futures velocity       (15%)
4. Global equities              (15%)
5. Treasury yield move          (15%)
6. Economic calendar proximity  (10%)
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import zoneinfo

logger = logging.getLogger(__name__)

ET = zoneinfo.ZoneInfo("America/New_York")

# Weights for each signal component (must sum to 1.0)
WEIGHTS = {
    "vix": 0.25,
    "breadth": 0.20,
    "futures": 0.15,
    "global": 0.15,
    "treasury": 0.15,
    "calendar": 0.10,
}

# Mega-cap tickers used for breadth calculation.
# These are the names most correlated to QQQ/SPY and likely on the watchlist.
BREADTH_TICKERS = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN",
    "META", "TSLA", "AVGO", "JPM", "UNH",
]

# Global index ETFs that trade pre-market or have futures
GLOBAL_ETFS = {
    "EWG": "Germany (DAX proxy)",    # iShares MSCI Germany
    "EWJ": "Japan (Nikkei proxy)",   # iShares MSCI Japan
    "FEZ": "Eurozone (STOXX 50)",    # SPDR Euro STOXX 50
    "EEM": "Emerging Markets",       # iShares MSCI EM
}

# FOMC 2026 decision dates (second day = announcement at 2 PM ET)
FOMC_DATES = [
    _dt.date(2026, 1, 29),
    _dt.date(2026, 3, 19),
    _dt.date(2026, 4, 30),
    _dt.date(2026, 6, 11),
    _dt.date(2026, 7, 30),
    _dt.date(2026, 9, 17),
    _dt.date(2026, 11, 5),
    _dt.date(2026, 12, 17),
]

# Known recurring high-impact data release days (approximate — always Wed/Fri)
# CPI: ~12th-15th of month, 8:30 AM ET
# PPI: day after CPI typically
# NFP/Jobs: first Friday of month, 8:30 AM ET
# Jobless claims: every Thursday, 8:30 AM ET


def _score_vix(vix_level: float, vix_1m: float | None, vix_3m: float | None) -> float:
    """Score VIX component.  Returns 0.0 (extreme fear) to 1.0 (complacent).

    Factors:
    - VIX absolute level (>30 = fear, <15 = complacent)
    - VIX vs 20-day average: spike above average = acute stress
    """
    # Level score
    if vix_level >= 40:
        level_score = 0.0
    elif vix_level >= 30:
        level_score = 0.15
    elif vix_level >= 25:
        level_score = 0.30
    elif vix_level >= 20:
        level_score = 0.50
    elif vix_level >= 15:
        level_score = 0.75
    else:
        level_score = 1.0

    # Spike score: VIX well above its 20-day average = acute fear
    spike_score = 0.5  # neutral default if no data
    if vix_1m is not None and vix_3m is not None and vix_3m > 0:
        ratio = vix_1m / vix_3m
        if ratio > 1.30:      # VIX 30%+ above average — extreme spike
            spike_score = 0.1
        elif ratio > 1.15:    # Elevated spike
            spike_score = 0.3
        elif ratio < 0.85:    # VIX well below average — complacent
            spike_score = 0.9
        else:
            spike_score = 0.6  # Near average

    return level_score * 0.6 + spike_score * 0.4


def _score_breadth(changes_pct: list[float]) -> float:
    """Score pre-market breadth.  Returns 0.0 (all red) to 1.0 (all green).

    Simple: what fraction of mega-caps are positive pre-market?
    Also penalizes for magnitude of declines.
    """
    if not changes_pct:
        return 0.5  # No data = neutral

    positive = sum(1 for c in changes_pct if c > 0.1)
    breadth_ratio = positive / len(changes_pct)

    # Magnitude: average change (clamp to -5% to +5% range)
    avg_change = sum(max(-5.0, min(5.0, c)) for c in changes_pct) / len(changes_pct)
    # Map -5..+5 to 0..1
    magnitude_score = (avg_change + 5.0) / 10.0

    return breadth_ratio * 0.6 + magnitude_score * 0.4


def _score_futures(es_change_pct: float, nq_change_pct: float, es_velocity: float) -> float:
    """Score futures.  Returns 0.0 (sharp sell-off) to 1.0 (strong rally).

    es_velocity: change in last 2 hours (captures accelerating selling).
    """
    avg_change = (es_change_pct + nq_change_pct) / 2

    # Level score: map -3% to +3% → 0.0 to 1.0
    level_score = max(0.0, min(1.0, (avg_change + 3.0) / 6.0))

    # Velocity score: accelerating selling is worse than steady decline
    # es_velocity is the 2-hour change; -1% in 2h is very fast selling
    velocity_score = max(0.0, min(1.0, (es_velocity + 1.5) / 3.0))

    return level_score * 0.6 + velocity_score * 0.4


def _score_global(changes: dict[str, float]) -> float:
    """Score global equities.  Returns 0.0 (global sell-off) to 1.0 (risk-on).

    changes: {etf_symbol: overnight_change_pct}
    """
    if not changes:
        return 0.5

    avg_change = sum(changes.values()) / len(changes)
    # Map -3% to +3% → 0.0 to 1.0
    return max(0.0, min(1.0, (avg_change + 3.0) / 6.0))


def _score_treasury(yield_change_bps: float) -> float:
    """Score treasury move.  Returns 0.0 (flight to safety) to 1.0 (risk-on).

    yield_change_bps: overnight change in 10Y yield in basis points.
    Negative = yields falling = bonds rallying = flight to safety = risk-off.
    """
    # Map -15bps to +15bps → 0.0 to 1.0
    # -15bps (strong flight to safety) = 0.0
    # +15bps (selling bonds / risk-on) = 1.0
    return max(0.0, min(1.0, (yield_change_bps + 15.0) / 30.0))


def _score_calendar(today: _dt.date) -> float:
    """Score economic calendar proximity.  Returns 0.0 (event today) to 1.0 (clear).

    Days near FOMC or first-Friday-of-month (NFP) are higher risk for
    sudden moves.  This doesn't predict direction, but increases uncertainty.
    """
    # Check FOMC proximity
    min_fomc_days = 999
    for fomc_date in FOMC_DATES:
        days_until = (fomc_date - today).days
        if 0 <= days_until < min_fomc_days:
            min_fomc_days = days_until

    # Check if today is NFP day (first Friday of month)
    is_nfp_day = (today.weekday() == 4 and today.day <= 7)

    # Check if today is potential CPI day (12th-15th of month, weekday)
    is_cpi_window = (12 <= today.day <= 15 and today.weekday() < 5)

    # Thursday = weekly jobless claims
    is_claims_day = (today.weekday() == 3)

    # Score: events today push toward 0.0 (uncertainty, not directional)
    score = 1.0

    if min_fomc_days == 0:
        score -= 0.50  # FOMC day: maximum uncertainty
    elif min_fomc_days == 1:
        score -= 0.25  # Day before FOMC

    if is_nfp_day:
        score -= 0.30
    if is_cpi_window:
        score -= 0.20
    if is_claims_day:
        score -= 0.05  # Minor

    return max(0.0, score)


async def compute_regime(
    watchlist_tickers: list[str] | None = None,
) -> dict:
    """Compute the market regime signal.

    Returns a dict matching RegimeSignal fields:
    {
        "regime": "risk_on" | "neutral" | "risk_off",
        "confidence": 0.0-1.0,
        "score": 0.0 (fear) to 1.0 (greed),
        "action": "proceed" | "defer" | "reduce" | "alert",
        "factors": {signal_name: component_score},
        "summary": "human-readable summary",
    }
    """
    tickers = watchlist_tickers or BREADTH_TICKERS

    try:
        import yfinance as yf
    except ImportError:
        logger.error("yfinance not installed — regime detection unavailable")
        return _neutral_signal("yfinance not installed")

    def _fetch_all():
        """Blocking yfinance calls — run in executor."""
        data = {}

        # 1. VIX
        try:
            vix = yf.Ticker("^VIX")
            # Use fast_info (chart API, no crumb needed) instead of .info
            try:
                data["vix_level"] = vix.fast_info.last_price
            except Exception:
                data["vix_level"] = 20.0

            # VIX mean-reversion proxy: compare current VIX to its 20-day average.
            # Spot VIX significantly above average = acute fear spike.
            # Not true term structure (would need VX futures), but captures the
            # "VIX spike" regime well enough for a pre-market filter.
            vix_hist = vix.history(period="1mo", interval="1d")
            if not vix_hist.empty and len(vix_hist) >= 5:
                data["vix_1m"] = float(vix_hist["Close"].iloc[-1])
                data["vix_3m"] = float(vix_hist["Close"].mean())
            else:
                data["vix_1m"] = None
                data["vix_3m"] = None
        except Exception as e:
            logger.warning("VIX fetch failed: %s", e)
            data["vix_level"] = 20.0  # neutral assumption
            data["vix_1m"] = None
            data["vix_3m"] = None

        # 2. Pre-market breadth (use fast_info — chart API, no crumb needed)
        breadth_changes = []
        for ticker in tickers[:10]:  # Cap at 10 to limit API calls
            try:
                stock = yf.Ticker(ticker)
                fi = stock.fast_info
                prev_close = fi.previous_close
                current = fi.last_price
                if prev_close and current and prev_close > 0:
                    change_pct = ((current - prev_close) / prev_close) * 100
                    breadth_changes.append(change_pct)
            except Exception as e:
                logger.debug("Breadth fetch failed for %s: %s", ticker, e)
        data["breadth_changes"] = breadth_changes

        # 3. Futures (ES, NQ) — level + velocity (use fast_info, no crumb)
        for symbol in ("ES=F", "NQ=F"):
            try:
                fut = yf.Ticker(symbol)
                fi = fut.fast_info
                prev_close = fi.previous_close
                current = fi.last_price
                if prev_close and prev_close > 0:
                    data[f"{symbol}_change"] = ((current - prev_close) / prev_close) * 100
                else:
                    data[f"{symbol}_change"] = 0.0

                # Velocity: compare intraday high/low to approximate selling pressure
                # (yfinance doesn't give intraday granularity easily, so we approximate
                # from the 5-min chart if available, else use the daily change)
                try:
                    intraday = fut.history(period="1d", interval="5m")
                    if not intraday.empty and len(intraday) >= 24:
                        # Last 2 hours = last 24 five-min bars
                        recent_close = intraday["Close"].iloc[-1]
                        two_hr_ago = intraday["Close"].iloc[-24]
                        data[f"{symbol}_velocity"] = (
                            (recent_close - two_hr_ago) / two_hr_ago * 100
                        )
                    else:
                        data[f"{symbol}_velocity"] = 0.0
                except Exception:
                    data[f"{symbol}_velocity"] = 0.0
            except Exception as e:
                logger.warning("Futures %s fetch failed: %s", symbol, e)
                data[f"{symbol}_change"] = 0.0
                data[f"{symbol}_velocity"] = 0.0

        # 4. Global equities (use fast_info, no crumb)
        global_changes = {}
        for etf in GLOBAL_ETFS:
            try:
                g = yf.Ticker(etf)
                fi = g.fast_info
                prev = fi.previous_close
                curr = fi.last_price
                if prev and prev > 0:
                    global_changes[etf] = ((curr - prev) / prev) * 100
            except Exception as e:
                logger.debug("Global ETF %s failed: %s", etf, e)
        data["global_changes"] = global_changes

        # 5. Treasury 10Y yield
        try:
            tnx = yf.Ticker("^TNX")
            tnx_hist = tnx.history(period="5d", interval="1d")
            if not tnx_hist.empty and len(tnx_hist) >= 2:
                current_yield = float(tnx_hist["Close"].iloc[-1])
                prev_yield = float(tnx_hist["Close"].iloc[-2])
                # ^TNX is quoted as yield * 10 (e.g., 45.0 = 4.50%)
                # Change in bps = (current - prev) * 10
                data["yield_change_bps"] = (current_yield - prev_yield) * 10
            else:
                data["yield_change_bps"] = 0.0
        except Exception as e:
            logger.warning("Treasury yield fetch failed: %s", e)
            data["yield_change_bps"] = 0.0

        return data

    # Run blocking I/O in executor
    loop = asyncio.get_event_loop()
    raw = await loop.run_in_executor(None, _fetch_all)

    # Score each component
    factors = {}

    factors["vix"] = _score_vix(
        raw["vix_level"], raw.get("vix_1m"), raw.get("vix_3m"),
    )
    factors["breadth"] = _score_breadth(raw["breadth_changes"])
    factors["futures"] = _score_futures(
        raw.get("ES=F_change", 0.0),
        raw.get("NQ=F_change", 0.0),
        raw.get("ES=F_velocity", 0.0),
    )
    factors["global"] = _score_global(raw.get("global_changes", {}))
    factors["treasury"] = _score_treasury(raw.get("yield_change_bps", 0.0))

    today = _dt.datetime.now(ET).date()
    factors["calendar"] = _score_calendar(today)

    # Weighted composite score
    score = sum(factors[k] * WEIGHTS[k] for k in WEIGHTS)

    # Classify regime
    if score >= 0.60:
        regime = "risk_on"
    elif score >= 0.40:
        regime = "neutral"
    else:
        regime = "risk_off"

    # Determine confidence: distance from the neutral band edges
    if score >= 0.60:
        confidence = min(1.0, (score - 0.60) / 0.30)  # 0.60→0.0, 0.90→1.0
    elif score <= 0.40:
        confidence = min(1.0, (0.40 - score) / 0.30)  # 0.40→0.0, 0.10→1.0
    else:
        confidence = 0.0  # In neutral band

    # Determine recommended action
    if regime == "risk_off" and confidence >= 0.5:
        action = "reduce"
    elif regime == "risk_off":
        action = "defer"
    elif regime == "neutral" and factors["calendar"] < 0.5:
        action = "defer"  # Economic event today — be cautious with new entries
    else:
        action = "proceed"

    # Build human-readable summary
    summary_parts = []
    vix_lvl = raw.get("vix_level", 0)
    es_chg = raw.get("ES=F_change", 0)
    nq_chg = raw.get("NQ=F_change", 0)
    breadth_green = sum(1 for c in raw.get("breadth_changes", []) if c > 0.1)
    breadth_total = len(raw.get("breadth_changes", []))

    summary_parts.append(f"VIX: {vix_lvl:.1f}")
    summary_parts.append(f"ES: {es_chg:+.2f}%")
    summary_parts.append(f"NQ: {nq_chg:+.2f}%")
    if breadth_total > 0:
        summary_parts.append(f"Breadth: {breadth_green}/{breadth_total} green")
    else:
        summary_parts.append("Breadth: no data")
    if raw.get("yield_change_bps", 0) != 0:
        summary_parts.append(f"10Y: {raw['yield_change_bps']:+.1f}bps")
    if factors["calendar"] < 0.7:
        summary_parts.append("Economic event proximity")

    summary = f"Regime: {regime.upper()} (score={score:.2f}) | " + " | ".join(summary_parts)

    return {
        "regime": regime,
        "confidence": round(confidence, 3),
        "score": round(score, 4),
        "action": action,
        "factors": {k: round(v, 4) for k, v in factors.items()},
        "summary": summary,
        "raw": {
            "vix_level": vix_lvl,
            "es_change_pct": es_chg,
            "nq_change_pct": nq_chg,
            "breadth_green": breadth_green,
            "breadth_total": breadth_total,
            "yield_change_bps": raw.get("yield_change_bps", 0),
        },
    }


async def format_regime_report(signal: dict) -> str:
    """Format regime signal into a markdown section for the LLM pipeline."""
    regime = signal.get("regime", "neutral").upper()
    score = signal.get("score", 0.5)
    action = signal.get("action", "proceed").upper()
    confidence = signal.get("confidence", 0.0)
    factors = signal.get("factors", {})
    raw = signal.get("raw", {})

    # Regime indicator
    if regime == "RISK_OFF":
        icon = "RED"
    elif regime == "RISK_ON":
        icon = "GREEN"
    else:
        icon = "YELLOW"

    lines = [
        f"**Market Regime: {icon} {regime}** (score: {score:.2f}, confidence: {confidence:.0%})",
        f"Recommended action: **{action}**",
        "",
        "Component scores (0=fear, 1=greed):",
    ]

    component_names = {
        "vix": f"VIX ({raw.get('vix_level', '?')})",
        "breadth": f"Pre-market breadth ({raw.get('breadth_green', '?')}/{raw.get('breadth_total', '?')} green)",
        "futures": f"ES/NQ ({raw.get('es_change_pct', 0):+.2f}% / {raw.get('nq_change_pct', 0):+.2f}%)",
        "global": "Global equities",
        "treasury": f"10Y yield ({raw.get('yield_change_bps', 0):+.1f}bps)",
        "calendar": "Economic calendar",
    }

    for key, name in component_names.items():
        s = factors.get(key, 0.5)
        bar = _score_bar(s)
        lines.append(f"  {bar} {name}: {s:.2f}")

    # Actionable warnings
    warnings = []
    if factors.get("vix", 1.0) < 0.3:
        warnings.append("VIX elevated — broad fear in options market")
    if factors.get("breadth", 1.0) < 0.3:
        warnings.append("Majority of mega-caps red pre-market — correlated sell-off likely")
    if factors.get("futures", 1.0) < 0.3:
        warnings.append("Futures selling off — gap-down risk at open")
    if factors.get("treasury", 1.0) < 0.3:
        warnings.append("Bond rally (yields falling) — flight to safety underway")
    if factors.get("global", 1.0) < 0.3:
        warnings.append("Global equities weak — international risk-off")
    if factors.get("calendar", 1.0) < 0.5:
        warnings.append("High-impact economic data expected today — volatility risk")

    if warnings:
        lines.append("")
        lines.append("Warnings:")
        for w in warnings:
            lines.append(f"  - {w}")

    return "\n".join(lines)


def _score_bar(score: float) -> str:
    """Visual bar for a 0-1 score."""
    filled = int(score * 5)
    return "[" + "#" * filled + "." * (5 - filled) + "]"


def _neutral_signal(reason: str) -> dict:
    """Return a neutral signal when data is unavailable."""
    return {
        "regime": "neutral",
        "confidence": 0.0,
        "score": 0.5,
        "action": "proceed",
        "factors": {k: 0.5 for k in WEIGHTS},
        "summary": f"Regime: NEUTRAL (data unavailable: {reason})",
        "raw": {},
    }
