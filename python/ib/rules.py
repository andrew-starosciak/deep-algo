"""Deterministic stop, target, and allocation rules.

Pure functions — no I/O, no side effects. Ported from crates/options-manager.
All financial math uses Decimal.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from ib.types import (
    CloseReason,
    ManagerConfig,
    OptionsPosition,
    RegimeAction,
    RegimeSignal,
    StopAction,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stop rules
# ---------------------------------------------------------------------------


def check_hard_stop(pos: OptionsPosition, config: ManagerConfig) -> StopAction | None:
    """Close if position has lost more than hard_stop_pct of cost basis."""
    loss_pct = -pos.pnl_pct()
    if loss_pct >= config.hard_stop_pct:
        logger.warning(
            "Hard stop triggered: %s pnl_pct=%.1f%% threshold=%.1f%%",
            pos.ticker, pos.pnl_pct(), config.hard_stop_pct,
        )
        return StopAction(close_all=True, reason=CloseReason.HARD_STOP)
    return None


def check_time_stop(pos: OptionsPosition, config: ManagerConfig) -> StopAction | None:
    """Close losing positions within time_stop_dte days of expiry."""
    dte = pos.days_to_expiry()
    is_losing = pos.unrealized_pnl < 0

    if dte <= config.time_stop_dte and is_losing:
        logger.warning(
            "Time stop triggered: %s dte=%d pnl_pct=%.1f%%",
            pos.ticker, dte, pos.pnl_pct(),
        )
        return StopAction(close_all=True, reason=CloseReason.TIME_STOP)
    return None


def check_stop_rules(pos: OptionsPosition, config: ManagerConfig) -> StopAction | None:
    """Run all stop checks in priority order. Returns first triggered action."""
    action = check_hard_stop(pos, config)
    if action is not None:
        return action

    action = check_time_stop(pos, config)
    if action is not None:
        return action

    return None


# ---------------------------------------------------------------------------
# Profit targets
# ---------------------------------------------------------------------------


def check_profit_targets(pos: OptionsPosition, config: ManagerConfig) -> StopAction | None:
    """Mechanical profit-taking ladder.

    Target 2 (+100%): close all remaining.
    Target 1 (+50%): sell half if quantity > 1 AND PT1 hasn't already fired.

    PT1 detection: if quantity < original_quantity, we've already taken partial
    profits so only PT2 should trigger on the remaining runner.
    """
    pnl_pct = pos.pnl_pct()

    # Target 2 checked first (higher priority)
    if pnl_pct >= config.profit_target_2_pct:
        logger.info(
            "Profit target 2 hit: %s pnl_pct=%.1f%% — closing remaining",
            pos.ticker, pnl_pct,
        )
        return StopAction(close_all=True, reason=CloseReason.PROFIT_TARGET)

    # Target 1: sell half — only if we haven't already taken partial profits
    pt1_already_taken = (
        pos.original_quantity is not None and pos.quantity < pos.original_quantity
    )
    if pt1_already_taken:
        return None

    if pnl_pct >= config.profit_target_1_pct and pos.quantity > 1:
        half = pos.quantity // 2
        if half > 0:
            logger.info(
                "Profit target 1 hit: %s pnl_pct=%.1f%% — selling %d of %d",
                pos.ticker, pnl_pct, half, pos.quantity,
            )
            return StopAction(close_all=False, quantity=half, reason=CloseReason.PROFIT_TARGET)

    return None


# ---------------------------------------------------------------------------
# Allocation
# ---------------------------------------------------------------------------


def check_allocation(
    new_position_usd: Decimal,
    current_options_total_usd: Decimal,
    account_equity: Decimal,
    config: ManagerConfig,
) -> tuple[bool, str]:
    """Check if a new position would exceed allocation limits.

    Returns (approved, reason_string).
    """
    if account_equity <= 0:
        return (False, "Rejected: account equity is zero or negative")

    max_allowed = account_equity * config.max_allocation_pct / Decimal("100")
    after_trade = current_options_total_usd + new_position_usd

    if after_trade > max_allowed:
        current_pct = (current_options_total_usd / account_equity) * 100
        would_be_pct = (after_trade / account_equity) * 100
        return (
            False,
            f"Rejected: would be {would_be_pct:.1f}% (current {current_pct:.1f}%, "
            f"max {config.max_allocation_pct}%)",
        )

    remaining = max_allowed - after_trade
    utilization = (after_trade / max_allowed) * 100 if max_allowed else Decimal("0")
    return (
        True,
        f"Approved: {utilization:.1f}% utilized, ${remaining:.0f} remaining capacity",
    )


# ---------------------------------------------------------------------------
# Market regime overrides
# ---------------------------------------------------------------------------


def check_regime_position(
    pos: OptionsPosition, regime: RegimeSignal,
) -> StopAction | None:
    """Apply regime-level overrides to an existing position.

    These fire BEFORE the LLM review — they are deterministic guardrails.

    Rules (applied in order):
    1. RISK_OFF (high confidence) + position losing → REDUCE (sell half)
    2. RISK_OFF (high confidence) + position small runner → CLOSE
    3. RISK_OFF (any confidence) + severe loss (>30%) → CLOSE
    """
    if regime.regime.value != "risk_off":
        return None

    pnl_pct = pos.pnl_pct()
    is_losing = pos.unrealized_pnl < 0
    is_runner = (
        pos.original_quantity is not None
        and pos.quantity <= max(1, pos.original_quantity // 4)
    )

    # Rule 3: Risk-off + severe loss → close regardless of confidence
    if pnl_pct <= Decimal("-30"):
        logger.warning(
            "Regime override: CLOSE %s — RISK_OFF + severe loss (%.1f%%)",
            pos.ticker, pnl_pct,
        )
        return StopAction(close_all=True, reason=CloseReason.REGIME_REDUCE)

    # Only apply rules 1-2 with high confidence
    if regime.confidence < 0.5:
        return None

    # Rule 2: Risk-off + small runner → close (protect the gains)
    if is_runner and pnl_pct <= Decimal("0"):
        logger.warning(
            "Regime override: CLOSE runner %s — RISK_OFF + runner flat/negative",
            pos.ticker,
        )
        return StopAction(close_all=True, reason=CloseReason.REGIME_REDUCE)

    # Rule 1: Risk-off + losing → sell half
    if is_losing and pos.quantity > 1:
        half = pos.quantity // 2
        if half > 0:
            logger.warning(
                "Regime override: REDUCE %s by %d — RISK_OFF + losing (%.1f%%)",
                pos.ticker, half, pnl_pct,
            )
            return StopAction(close_all=False, quantity=half, reason=CloseReason.REGIME_REDUCE)

    return None


def check_regime_entry(regime: RegimeSignal) -> tuple[bool, str]:
    """Check if a new position entry should proceed given current regime.

    Returns (approved, reason).
    """
    if regime.action == RegimeAction.REDUCE_LOSERS:
        return (
            False,
            f"Blocked: market regime is RISK_OFF (confidence={regime.confidence:.0%}). "
            f"New entries deferred until regime improves. {regime.summary}",
        )

    if regime.action == RegimeAction.DEFER_ENTRIES:
        return (
            False,
            f"Deferred: market regime uncertain ({regime.regime.value}, "
            f"score={regime.score:.2f}). Wait for post-open confirmation. "
            f"{regime.summary}",
        )

    return (True, f"Regime clear: {regime.summary}")
