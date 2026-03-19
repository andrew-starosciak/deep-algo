"""Cron-driven workflow scheduling with lightweight async cron loop.

Runs three types of jobs:
1. Research workflows — trade-thesis for each watchlist ticker
2. Position monitoring — position manager tick cycle (30s loop during market hours)
3. Position reviews — LLM-driven review of open positions
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import zoneinfo
from decimal import Decimal
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

ET = zoneinfo.ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# Lightweight async cron — replaces APScheduler v4 alpha (which has a bug
# where CronTrigger.next() skips same-day fire times).
# ---------------------------------------------------------------------------


class _CronJob:
    """A single cron-scheduled async job."""

    __slots__ = ("name", "func", "hour", "minute", "days", "_last_fire")

    def __init__(
        self,
        name: str,
        func: Callable[[], Coroutine],
        hour: int,
        minute: int,
        days: set[int],  # weekday numbers, 0=Mon … 6=Sun
    ):
        self.name = name
        self.func = func
        self.hour = hour
        self.minute = minute
        self.days = days
        self._last_fire: _dt.date | None = None

    def should_fire(self, now: _dt.datetime) -> bool:
        if now.weekday() not in self.days:
            return False
        if (now.hour, now.minute) < (self.hour, self.minute):
            return False
        # Only fire within 30 min of scheduled time (prevents re-fire on restart)
        scheduled = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if (now - scheduled).total_seconds() > 1800:
            return False
        # Fire at most once per calendar day
        if self._last_fire == now.date():
            return False
        return True

    def mark_fired(self, now: _dt.datetime) -> None:
        self._last_fire = now.date()


MON_FRI = {0, 1, 2, 3, 4}
SAT = {5}


def _classify_thesis_outcome(result) -> tuple[str, str | None]:
    """Classify a workflow result into (status, rejection_reason)."""
    if not result.aborted:
        return "approved", None

    step = result.abort_step or ""
    error = result.abort_error

    if step in ("evaluate", "critique", "critique_deep"):
        return "filtered", error or f"Did not pass {step} gate"
    if step == "verify":
        return "rejected", error or "Risk verification failed"
    return "filtered", error or f"Aborted at {step}"


class WorkflowScheduler:
    """Schedule and run workflows + position management on cron triggers."""

    def __init__(
        self,
        engine: Any,
        db: Any,
        ib_client: Any = None,
        notifier: Any = None,
        auto_approve: bool = False,
        *,
        ib_paper: Any = None,
        ib_live: Any = None,
        account_type: str = "paper",
    ):
        self.engine = engine
        self.db = db
        # Backward compat: single ib_client treated as paper
        self.ib_client = ib_client
        self.ib_paper = ib_paper
        self.ib_live = ib_live
        self.notifier = notifier
        self.auto_approve = auto_approve
        self._single_account_type = account_type
        self._position_manager = None  # Legacy single-account ref
        self._position_managers: dict[str, Any] = {}  # account_type → PositionManager
        self._cron_jobs: list[_CronJob] = []
        self._current_regime: dict | None = None  # Latest regime signal

    @property
    def _is_dual_mode(self) -> bool:
        return bool(self.ib_paper or self.ib_live)

    @property
    def _primary_account_type(self) -> str:
        if self._is_dual_mode:
            return "live"
        return self._single_account_type

    def _register_cron_jobs(self) -> None:
        """Register all scheduled jobs."""
        self._cron_jobs = [
            _CronJob("premarket_research", self._premarket_research, 8, 0, MON_FRI),
            _CronJob("post_open_regime_check", self._post_open_regime_check, 9, 35, MON_FRI),
            _CronJob("midday_position_review", self._midday_position_review, 12, 30, MON_FRI),
            _CronJob("postmarket_position_review", self._postmarket_position_review, 16, 30, MON_FRI),
            _CronJob("weekly_deep_dive", self._weekly_deep_dive, 10, 0, SAT),
        ]
        for job in self._cron_jobs:
            days_str = "Mon-Fri" if job.days == MON_FRI else "Sat"
            logger.info(
                "Scheduled %s: %02d:%02d ET %s", job.name, job.hour, job.minute, days_str,
            )

    async def _cron_loop(self) -> None:
        """Check cron jobs every 30s and fire when due."""
        while True:
            try:
                now = _dt.datetime.now(ET)
                for job in self._cron_jobs:
                    if job.should_fire(now):
                        job.mark_fired(now)
                        logger.info("Cron firing: %s", job.name)
                        try:
                            await job.func()
                        except Exception:
                            logger.exception("Cron job %s failed", job.name)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Cron loop error")
            await asyncio.sleep(30)

    async def start(self) -> None:
        """Start Discord, connect IB (if not sim), then run cron loops."""
        # Start Discord bot FIRST — ib_async conflicts with discord.py
        # if IB connects before the Discord event loop is running.
        if self.notifier:
            self.notifier.set_context(
                db=self.db, engine=self.engine, auto_approve=self.auto_approve,
            )
            await self.notifier.start()
            logger.info("Discord bot started")

        is_sim = self._single_account_type == "sim"

        if not is_sim:
            from ib.position_manager import PositionManager

            # Dual-account mode: connect both gateways
            if self.ib_paper or self.ib_live:
                connect_tasks = []
                if self.ib_paper:
                    connect_tasks.append(("paper", self.ib_paper))
                if self.ib_live:
                    connect_tasks.append(("live", self.ib_live))

                results = await asyncio.gather(
                    *[client.connect() for _, client in connect_tasks],
                    return_exceptions=True,
                )
                for (acct_type, client), result in zip(connect_tasks, results):
                    if isinstance(result, Exception):
                        logger.error(
                            "%s gateway failed to connect: %s", acct_type.upper(), result
                        )
                    else:
                        logger.info("%s gateway connected", acct_type.upper())
                        mgr = PositionManager(
                            db=self.db, ib_client=client, notifier=self.notifier,
                            account_type=acct_type,
                        )
                        self._position_managers[acct_type] = mgr

                # Set legacy ref to paper manager for backward compat
                self._position_manager = self._position_managers.get("paper")
                # Also set ib_client to paper for thesis workflows (contract selection, etc.)
                self.ib_client = self.ib_paper or self.ib_live
            else:
                # Single-account mode (backward compat)
                await self.ib_client.connect()
                acct = self._single_account_type
                mgr = PositionManager(
                    db=self.db, ib_client=self.ib_client, notifier=self.notifier,
                    account_type=acct,
                )
                self._position_manager = mgr
                self._position_managers[acct] = mgr

            # Wire position manager into Discord bot (after IB is connected)
            if self.notifier:
                self.notifier.set_context(position_manager=self._position_manager)

        self._register_cron_jobs()

        # Background tasks: cron + trending OI always, position tick only if IB connected
        tasks = []
        if self._position_managers:
            tasks.append(asyncio.create_task(self._position_tick_loop()))
        cron_task = asyncio.create_task(self._cron_loop())
        oi_task = asyncio.create_task(self._trending_oi_loop())
        tasks.extend([cron_task, oi_task])

        mode_label = "SIM (no IB)" if is_sim else f"{self._single_account_type.upper()}"
        logger.info("Scheduler started [%s] — waiting for triggers", mode_label)

        try:
            await asyncio.Event().wait()
        except (KeyboardInterrupt, asyncio.CancelledError):
            logger.info("Scheduler shutting down")
        finally:
            for t in tasks:
                t.cancel()
            for acct_type, mgr in self._position_managers.items():
                try:
                    await mgr.ib.disconnect()
                except Exception:
                    logger.warning("Failed to disconnect %s gateway", acct_type)
            if self.ib_client and not self.ib_paper and not self.ib_live and not is_sim:
                await self.ib_client.disconnect()

    async def _collect_trending_oi(self) -> None:
        """Collect trending OI snapshots for all watchlist tickers.

        Runs during market hours to track intraday seller positioning changes.
        Stores snapshots in DB for dashboard display and research pipeline use.
        """
        from research.trending_oi import compute_snapshot

        tickers = await self._get_watchlist_tickers()
        if not tickers:
            return

        logger.info("Collecting trending OI for %d tickers", len(tickers))

        for ticker in tickers:
            try:
                snapshot = await compute_snapshot(ticker, db=self.db)
                if snapshot:
                    sentiment = snapshot.get("sentiment", "neutral")
                    reversal = snapshot.get("reversal_detected", False)
                    suffix = " [REVERSAL]" if reversal else ""
                    logger.info(
                        "Trending OI %s: %s%s (PCR=%.3f)",
                        ticker, sentiment.upper(), suffix,
                        snapshot.get("net_pcr", 0),
                    )
                else:
                    logger.debug("No trending OI data for %s", ticker)
            except Exception:
                logger.warning("Trending OI collection failed for %s", ticker, exc_info=True)

    async def _trending_oi_loop(self) -> None:
        """Collect trending OI every 15 minutes during market hours.

        Per the article: don't analyze before 9:45 AM (market needs time
        to build meaningful OI). We start at 9:45 and run every 15 min
        until market close at 4:00 PM ET.
        """
        OI_INTERVAL_SECS = 900  # 15 minutes

        while True:
            try:
                now = _dt.datetime.now(ET)
                # Only collect during market hours, after 9:45 AM
                oi_start = now.replace(hour=9, minute=45, second=0, microsecond=0)
                market_close = now.replace(hour=16, minute=0, second=0, microsecond=0)
                is_weekday = now.weekday() < 5

                if is_weekday and oi_start <= now <= market_close:
                    await self._collect_trending_oi()
                elif is_weekday and now < oi_start:
                    wait_secs = (oi_start - now).total_seconds()
                    logger.debug("Trending OI waiting until 9:45 AM ET (%.0fm)", wait_secs / 60)
                    await asyncio.sleep(min(wait_secs, 300))
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Trending OI loop error")

            await asyncio.sleep(OI_INTERVAL_SECS)

    async def _position_tick_loop(self) -> None:
        """Continuous position monitoring during market hours (every 30s)."""
        # Use first manager's poll interval (they should all match)
        first_mgr = next(iter(self._position_managers.values()), None)
        poll_interval = first_mgr.config.poll_interval_secs if first_mgr else 30

        logger.info("Position tick loop started (every %ds during market hours)", poll_interval)

        # Initial sync on startup — always run once regardless of market hours
        # so positions are visible in dashboard even after-hours
        for mgr in self._position_managers.values():
            if mgr.account_type == "paper" and self._is_dual_mode:
                continue
            try:
                logger.info("Initial position sync for %s account", mgr.account_type)
                await mgr._tick()
            except Exception:
                logger.exception(
                    "Initial position sync failed for %s account", mgr.account_type
                )
            # Also import completed trades (closed positions not in our DB)
            try:
                imported = await mgr.sync_completed_trades()
                if imported:
                    logger.info(
                        "Imported %d completed trade(s) for %s account",
                        imported, mgr.account_type,
                    )
            except Exception:
                logger.exception(
                    "Completed trades sync failed for %s account", mgr.account_type
                )

        while True:
            try:
                now = _dt.datetime.now(ET)
                market_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
                market_close = now.replace(hour=16, minute=0, second=0, microsecond=0)
                is_weekday = now.weekday() < 5

                if is_weekday and market_open <= now <= market_close:
                    for mgr in self._position_managers.values():
                        # In dual mode, only tick live — paper is just for contract selection
                        if mgr.account_type == "paper" and self._is_dual_mode:
                            continue
                        try:
                            await mgr._tick()
                        except Exception:
                            logger.exception(
                                "Position tick error for %s account", mgr.account_type
                            )
                    await self._execute_deferred_reviews()
                    await self._record_equity_snapshots()
                elif is_weekday and now < market_open:
                    # Sleep until market open
                    wait_secs = (market_open - now).total_seconds()
                    logger.info("Pre-market — next tick at 9:30 AM ET (%.0fm)", wait_secs / 60)
                    await asyncio.sleep(min(wait_secs, 300))
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Position tick loop error")

            await asyncio.sleep(poll_interval)

    async def _record_equity_snapshots(self) -> None:
        """Record equity snapshots for the primary account."""
        for acct_type, mgr in self._position_managers.items():
            if acct_type == "paper" and self._is_dual_mode:
                continue
            try:
                account = await mgr.ib.account_summary()
                positions = await self.db.get_open_positions(account_type=acct_type)
                total_unrealized = sum(
                    Decimal(str(p.get("unrealized_pnl", 0))) for p in positions
                )
                total_exposure = await self.db.get_total_options_exposure(
                    account_type=acct_type
                )
                total_realized = await self.db.get_total_realized_pnl(
                    account_type=acct_type
                )

                await self.db.insert_equity_snapshot(
                    net_liquidation=account.net_liquidation,
                    total_unrealized_pnl=total_unrealized,
                    total_realized_pnl=total_realized,
                    open_positions_count=len(positions),
                    total_options_exposure=total_exposure,
                    account_type=acct_type,
                )
            except Exception:
                logger.warning(
                    "Failed to record equity snapshot for %s", acct_type, exc_info=True
                )

    def _get_manager_for_position(self, pos: dict):
        """Return the PositionManager for a position's account_type."""
        acct = pos.get("account_type", "paper")
        mgr = self._position_managers.get(acct)
        if mgr is None and not self._is_dual_mode and self._position_managers:
            # Single-mode: use the only available manager regardless of stored account_type
            mgr = next(iter(self._position_managers.values()))
        if mgr is None:
            logger.warning(
                "No manager for account_type=%s (position #%s) — falling back",
                acct, pos.get("id"),
            )
            mgr = self._position_manager
        return mgr

    async def _execute_deferred_reviews(self) -> None:
        """Pick up reviews deferred from premarket and execute during market hours."""
        try:
            deferred = await self.db.get_deferred_reviews()
        except Exception:
            logger.warning("Failed to fetch deferred reviews", exc_info=True)
            return

        if not deferred:
            return

        from ib.types import OptionsPosition as _OP

        for review in deferred:
            review_id = review["id"]
            position_id = review["position_id"]
            try:
                fresh_pos = await self.db.get_position_by_id(position_id)
                if not fresh_pos or fresh_pos.get("status") != "open":
                    await self.db.update_review_execution(review_id, "skipped")
                    continue

                mgr = self._get_manager_for_position(fresh_pos)
                if mgr is None:
                    await self.db.update_review_execution(review_id, "skipped")
                    continue

                pos_obj = _OP(**fresh_pos)
                review_data = {
                    "recommended_action": review["recommended_action"],
                    "thesis_still_valid": review.get("thesis_still_valid"),
                    "reasoning": review.get("reasoning"),
                }
                exec_status, exec_qty, exec_pnl = await mgr.execute_review(
                    review_data, pos_obj
                )
                await self.db.update_review_execution(
                    review_id, exec_status, exec_qty or None, exec_pnl or None,
                )
                logger.info(
                    "Executed deferred review #%d for position #%d: %s",
                    review_id, position_id, exec_status,
                )
            except Exception:
                logger.exception(
                    "Failed to execute deferred review #%d for position #%d",
                    review_id, position_id,
                )
                await self.db.update_review_execution(review_id, "failed")

    async def _sync_positions_from_ib(self, include_completed: bool = False) -> None:
        """Sync all non-paper position managers with IB before workflow runs.

        Without this, the DB may contain stale position data from the last
        market-hours sync (4pm previous day).  Any positions opened/closed
        via the IB phone app after hours would be invisible to the thesis
        workflow, causing it to generate duplicate theses instead of reviews.
        """
        for mgr in self._position_managers.values():
            if mgr.account_type == "paper" and self._is_dual_mode:
                continue
            try:
                await mgr._sync_positions()
                logger.info("Pre-workflow position sync done for %s", mgr.account_type)
            except Exception:
                logger.warning(
                    "Pre-workflow position sync failed for %s", mgr.account_type,
                    exc_info=True,
                )
            if include_completed:
                try:
                    imported = await mgr.sync_completed_trades()
                    if imported:
                        logger.info(
                            "Imported %d completed trade(s) for %s",
                            imported, mgr.account_type,
                        )
                except Exception:
                    logger.warning(
                        "Completed trades sync failed for %s", mgr.account_type,
                        exc_info=True,
                    )

    async def _premarket_research(self) -> None:
        """Run market regime check, then trade-thesis workflow for each ticker."""
        logger.info("Pre-market research starting")

        # Sync positions from IB FIRST — catch any trades made after hours
        # via the phone app.  Also import completed trades so closed positions
        # don't generate new theses for the same ticker.
        await self._sync_positions_from_ib(include_completed=True)
        tickers = await self._get_watchlist_tickers()

        # Collect trending OI snapshots (pre-market OI from prior day close)
        # This seeds the DB so the research pipeline has data for analysis
        try:
            await self._collect_trending_oi()
        except Exception:
            logger.warning("Pre-market trending OI collection failed", exc_info=True)

        # Run regime signal FIRST — this gates everything else
        await self._update_regime(tickers)

        regime = self._current_regime
        if regime:
            regime_str = regime.get("regime", "neutral").upper()
            action = regime.get("action", "proceed")
            score = regime.get("score", 0.5)
            logger.info(
                "Market regime: %s (score=%.2f, action=%s)",
                regime_str, score, action,
            )

            if self.notifier:
                from research.regime import format_regime_report
                report = await format_regime_report(regime)
                await self.notifier.send(f"**Pre-Market Regime Check**\n{report}")

            # Apply regime overrides to existing positions
            await self._apply_regime_overrides(regime)

            # Block new entries if regime says defer/reduce
            if action in ("defer", "reduce"):
                logger.info(
                    "Regime action=%s — skipping new thesis generation, "
                    "will re-check at 9:35 AM post-open",
                    action,
                )
                # Still run position reviews for open positions
                for ticker in tickers:
                    try:
                        open_positions = await self.db.get_open_positions_for_ticker(ticker, account_type=self._primary_account_type)
                        if open_positions:
                            await self._run_position_review(ticker, open_positions)
                    except Exception:
                        logger.warning("Failed to review %s during regime defer", ticker)
                return

        for ticker in tickers:
            await self._run_thesis_for_ticker(ticker)

    async def _update_regime(self, tickers: list[str] | None = None) -> None:
        """Compute and cache the current market regime signal."""
        try:
            from research.regime import compute_regime
            self._current_regime = await compute_regime(tickers)
        except Exception:
            logger.exception("Regime computation failed — defaulting to neutral")
            self._current_regime = None

    async def _apply_regime_overrides(self, regime_signal: dict) -> None:
        """Apply deterministic regime rules to all open positions."""
        from ib.rules import check_regime_position
        from ib.types import OptionsPosition as _OP, RegimeSignal

        try:
            regime = RegimeSignal(**{
                k: v for k, v in regime_signal.items() if k != "raw"
            })
        except Exception:
            logger.warning("Could not parse regime signal for overrides", exc_info=True)
            return

        if regime.regime.value != "risk_off":
            return

        try:
            all_open = await self.db.get_open_positions(account_type=self._primary_account_type)
        except Exception:
            logger.exception("Failed to fetch positions for regime overrides")
            return

        for pos_data in all_open:
            try:
                pos = _OP(**pos_data)
                action = check_regime_position(pos, regime)
                if action is None:
                    continue

                # Find the correct manager for this position's account
                mgr = self._get_manager_for_position(pos_data)

                # Execute the override
                if mgr:
                    if action.close_all:
                        logger.warning(
                            "REGIME OVERRIDE: closing %s (reason=%s)",
                            pos.ticker, action.reason,
                        )
                    else:
                        logger.warning(
                            "REGIME OVERRIDE: reducing %s by %d (reason=%s)",
                            pos.ticker, action.quantity, action.reason,
                        )

                    # Defer actual execution to market hours — IB will queue MKT orders
                    now_et = _dt.datetime.now(ET)
                    market_open = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
                    market_close = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
                    if now_et < market_open or now_et > market_close:
                        logger.info(
                            "Regime override for %s deferred until market open",
                            pos.ticker,
                        )
                        # Save as a deferred review so _execute_deferred_reviews picks it up
                        review_data = {
                            "recommended_action": "close" if action.close_all else "reduce",
                            "thesis_still_valid": False,
                            "reasoning": f"Regime override: {regime.summary}",
                        }
                        await self.db.save_position_review(
                            run_id=f"regime-{now_et.strftime('%Y%m%d-%H%M')}",
                            position_id=pos.id,
                            review_type="regime_override",
                            review_data=review_data,
                        )
                    else:
                        await mgr._execute_action(pos, action)

                    if self.notifier:
                        action_str = "CLOSE" if action.close_all else f"REDUCE by {action.quantity}"
                        await self.notifier.send(
                            f"**REGIME OVERRIDE: {action_str} {pos.ticker}**\n"
                            f"Reason: {action.reason.value}\n"
                            f"P&L: {pos.pnl_pct():+.1f}%\n"
                            f"Regime: {regime.summary}"
                        )
            except Exception:
                ticker = pos_data.get("ticker", "?")
                logger.exception("Regime override failed for %s", ticker)

    async def _post_open_regime_check(self) -> None:
        """9:35 AM ET — re-check regime 5 minutes after market open.

        Catches scenarios where pre-market was flat but the open sells off.
        If pre-market deferred entries, this decides whether to proceed or cancel.
        """
        logger.info("Post-open regime check starting")
        tickers = await self._get_watchlist_tickers()

        premarket_regime = self._current_regime
        await self._update_regime(tickers)
        regime = self._current_regime

        if not regime:
            logger.info("Post-open regime check: no data, proceeding normally")
            return

        regime_str = regime.get("regime", "neutral").upper()
        action = regime.get("action", "proceed")
        score = regime.get("score", 0.5)

        logger.info(
            "Post-open regime: %s (score=%.2f, action=%s)",
            regime_str, score, action,
        )

        # Compare to pre-market regime
        premarket_score = premarket_regime.get("score", 0.5) if premarket_regime else 0.5
        score_change = score - premarket_score

        if self.notifier:
            from research.regime import format_regime_report
            report = await format_regime_report(regime)
            direction = "improved" if score_change > 0.05 else (
                "deteriorated" if score_change < -0.05 else "unchanged"
            )
            await self.notifier.send(
                f"**Post-Open Regime Check (9:35 AM)**\n"
                f"{report}\n"
                f"Change from pre-market: {direction} ({score_change:+.2f})"
            )

        # If regime deteriorated at open, apply overrides
        if regime.get("regime") == "risk_off" and score_change < -0.05:
            logger.warning(
                "Regime deteriorated at open (%.2f → %.2f) — applying overrides",
                premarket_score, score,
            )
            await self._apply_regime_overrides(regime)

        # If pre-market deferred entries and regime is now clear, run thesis generation
        premarket_action = premarket_regime.get("action") if premarket_regime else None
        if premarket_action in ("defer", "reduce") and action == "proceed":
            logger.info("Regime cleared post-open — running deferred thesis generation")
            for ticker in tickers:
                await self._run_thesis_for_ticker(ticker)

    async def _midday_position_review(self) -> None:
        """12:30 PM ET — review open positions + scan watchlist for new opportunities."""
        logger.info("Midday review starting")

        # Sync positions from IB before reviewing
        await self._sync_positions_from_ib()

        # 1. Review all open live positions
        try:
            all_open = await self.db.get_open_positions(account_type=self._primary_account_type)
        except Exception:
            logger.exception("Failed to fetch open positions for midday review")
            all_open = []

        by_ticker: dict[str, list[dict]] = {}
        for pos in all_open:
            ticker = pos.get("ticker", "")
            by_ticker.setdefault(ticker, []).append(pos)

        for ticker, positions in by_ticker.items():
            await self._run_position_review(ticker, positions)

        # 2. Run trade-thesis for watchlist tickers without open positions
        tickers = await self._get_watchlist_tickers()
        for ticker in tickers:
            if ticker not in by_ticker:
                await self._run_thesis_for_ticker(ticker, mode="midday")

    async def _postmarket_position_review(self) -> None:
        """4:30 PM ET — end-of-day review of open positions + post-close analysis."""
        logger.info("Post-market position review starting")

        # Sync positions from IB (catches intraday trades + completed trades)
        await self._sync_positions_from_ib(include_completed=True)

        # 1. Review open positions
        try:
            all_open = await self.db.get_open_positions(account_type=self._primary_account_type)
        except Exception:
            logger.exception("Failed to fetch open positions for post-market review")
            all_open = []

        by_ticker: dict[str, list[dict]] = {}
        for pos in all_open:
            ticker = pos.get("ticker", "")
            by_ticker.setdefault(ticker, []).append(pos)

        if not by_ticker:
            logger.info("Post-market review: no open positions")
        else:
            for ticker, positions in by_ticker.items():
                await self._run_position_review(ticker, positions)

        # 2. Post-close retrospective for positions closed today
        try:
            closed_today = await self.db.get_positions_closed_today(account_type=self._primary_account_type)
        except Exception:
            logger.exception("Failed to fetch positions closed today")
            closed_today = []

        if closed_today:
            logger.info("Post-close retrospective: %d position(s) closed today", len(closed_today))
            for pos in closed_today:
                await self._run_post_close_review(pos)
        else:
            logger.info("Post-close retrospective: no positions closed today")

    async def _weekly_deep_dive(self) -> None:
        """Saturday deep dive — research all watchlist tickers."""
        logger.info("Weekly deep dive starting")

        # Sync positions before generating theses
        await self._sync_positions_from_ib(include_completed=True)

        tickers = await self._get_watchlist_tickers()

        for ticker in tickers:
            await self._run_thesis_for_ticker(ticker)

    async def _run_thesis_for_ticker(self, ticker: str, mode: str = "premarket") -> None:
        """Run trade-thesis or position-review depending on open positions."""
        # Check for open live positions — route to position-review if found
        try:
            open_positions = await self.db.get_open_positions_for_ticker(ticker, account_type=self._primary_account_type)
        except Exception:
            logger.warning("Failed to check positions for %s, falling back to trade-thesis", ticker)
            open_positions = []

        if open_positions:
            logger.info(
                "Found %d open position(s) for %s — running position-review",
                len(open_positions), ticker,
            )
            await self._run_position_review(ticker, open_positions)
            return

        # Before generating a new thesis, run post-close retro for any
        # positions on this ticker that closed today but haven't been reviewed.
        # This ensures the system learns from the closed trade before moving on.
        try:
            closed_today = await self.db.get_positions_closed_today(account_type=self._primary_account_type)
            closed_for_ticker = [p for p in closed_today if p.get("ticker") == ticker]
            for pos in closed_for_ticker:
                position_id = pos.get("id")
                try:
                    reviews = await self.db.get_recent_reviews(position_id, limit=1)
                    has_postclose = reviews and reviews[0].get("review_type") == "postclose"
                except Exception:
                    has_postclose = False
                if not has_postclose:
                    logger.info(
                        "Running post-close retro for %s #%s before new thesis",
                        ticker, position_id,
                    )
                    await self._run_post_close_review(pos)
        except Exception:
            logger.warning("Failed to check closed positions for %s", ticker, exc_info=True)

        from openclaw.workflows import get_workflow
        from schemas.research import ResearchRequest
        from schemas.risk import RiskVerification
        from schemas.thesis import Thesis

        workflow = get_workflow("trade-thesis")
        initial_input = ResearchRequest(ticker=ticker, mode=mode)

        logger.info("Running trade-thesis for %s", ticker)
        try:
            result = await self.engine.run(workflow, initial_input)
        except Exception:
            logger.exception("Workflow failed for %s", ticker)
            return

        if result is None:
            logger.info("Workflow returned None for %s", ticker)
            return

        # Persist research summary (valuable even if later gates fail)
        try:
            research_output = result.step_outputs.get("research")
            if research_output is not None:
                await self.db.save_research_summary(
                    run_id=result.run_id, ticker=ticker, mode=mode,
                    summary=research_output.model_dump(),
                    opportunity_score=research_output.opportunity_score,
                )
        except Exception:
            logger.warning("Failed to save research summary for %s", ticker, exc_info=True)

        # Save thesis regardless of outcome (filtered, rejected, or approved)
        thesis = result.step_outputs.get("critique_deep") or result.step_outputs.get("critique") or result.step_outputs.get("evaluate")
        if isinstance(thesis, Thesis):
            status, reason = _classify_thesis_outcome(result)
            try:
                thesis_id = await self.db.save_thesis(
                    result.run_id, thesis.model_dump(),
                    status=status, rejection_reason=reason,
                )
                logger.info("Thesis #%d saved for %s (status=%s)", thesis_id, ticker, status)
            except Exception:
                logger.exception("Failed to save thesis for %s", ticker)
                return
        else:
            logger.info("No thesis produced for %s", ticker)
            return

        if result.aborted:
            logger.info("Workflow aborted for %s (did not pass gates, status=%s)", ticker, status)
            return

        # Save recommendation if thesis passed risk verification
        verification = result.step_outputs.get("verify")

        if (
            not isinstance(verification, RiskVerification)
            or not verification.approved
        ):
            logger.info("No actionable recommendation for %s", ticker)
            return

        # Check regime gate for new entries
        if self._current_regime:
            from ib.rules import check_regime_entry
            from ib.types import RegimeSignal

            try:
                regime = RegimeSignal(**{
                    k: v for k, v in self._current_regime.items() if k != "raw"
                })
                approved, reason = check_regime_entry(regime)
                if not approved:
                    logger.info("Regime blocked new entry for %s: %s", ticker, reason)
                    return
            except Exception:
                logger.warning("Regime entry check failed for %s", ticker, exc_info=True)

        # Programmatic contract selection using real IB data
        if thesis.recommended_contract is None:
            try:
                from ib.contract_selector import ContractSelector

                selector = ContractSelector(self.ib_client)
                selected = await selector.select(thesis)
                if not selected:
                    logger.info("No suitable contract for %s", ticker)
                    return
                thesis.recommended_contract = selected
            except Exception as e:
                logger.warning("Contract selection failed for %s: %s", ticker, e)
                return

        try:
            # Get equity from IB for accurate sizing
            account = await self.ib_client.account_summary()
            equity = account.net_liquidation
            position_size_usd = verification.position_size_pct * equity / Decimal("100")

            rec_data = {
                "contract": thesis.recommended_contract.model_dump(),
                "position_size_pct": str(verification.position_size_pct),
                "position_size_usd": str(position_size_usd),
                "exit_targets": ["+50% sell half", "+100% close"],
                "stop_loss": "-50% hard stop",
                "max_hold_days": 30,
                "risk_verification": verification.model_dump(),
            }
            rec_id = await self.db.save_recommendation(thesis_id, result.run_id, rec_data)

            logger.info(
                "Recommendation #%d saved for %s (size: $%s)",
                rec_id, ticker, position_size_usd,
            )

            if self.notifier:
                await self.notifier.send_recommendation({
                    "id": rec_id,
                    "ticker": ticker,
                    "direction": thesis.direction,
                    "contract": str(thesis.recommended_contract),
                    "position_size_usd": str(position_size_usd),
                    "overall_score": thesis.scores.overall,
                })

            # Auto-approve: skip human gate, approve immediately for execution
            if self.auto_approve:
                await self._auto_approve_recommendation(rec_id, ticker)

        except Exception:
            logger.exception("Failed to save recommendation for %s", ticker)

    async def _auto_approve_recommendation(self, rec_id: int, ticker: str) -> None:
        """Auto-approve a recommendation and trigger immediate execution."""
        try:
            await self.db.approve_recommendation(rec_id)
            logger.info("Auto-approved recommendation #%d for %s", rec_id, ticker)

            if self.notifier:
                await self.notifier.send(
                    f"Auto-approved recommendation #{rec_id} for **{ticker}** — "
                    f"executing on next position manager tick."
                )

            # Trigger immediate execution instead of waiting for next tick
            if self._position_manager:
                rec = await self.db.get_recommendation(rec_id)
                if rec:
                    await self._position_manager._execute_recommendation(rec)

        except Exception:
            logger.exception("Failed to auto-approve recommendation #%d", rec_id)

    async def _run_position_review(self, ticker: str, positions: list[dict]) -> None:
        """Run position-review workflow for each open position on this ticker."""
        from agents.reviewer import ReviewerAgent
        from openclaw.workflows import get_workflow
        from schemas.research import ResearchRequest
        from schemas.review import PositionReview

        workflow = get_workflow("position-review")

        for pos in positions:
            position_id = pos.get("id")
            logger.info("Running position-review for %s (position #%s)", ticker, position_id)

            # Create a fresh reviewer per position to avoid shared mutable state
            reviewer = ReviewerAgent(llm=self.engine.llm, db=self.db)
            reviewer.set_review_context(pos)
            original_reviewer = self.engine.agents.get("reviewer")
            self.engine.agents["reviewer"] = reviewer

            initial_input = ResearchRequest(ticker=ticker, mode="premarket")

            try:
                result = await self.engine.run(workflow, initial_input)
            except Exception:
                logger.exception("Position-review workflow failed for %s #%s", ticker, position_id)
                continue
            finally:
                # Restore the original reviewer agent
                if original_reviewer is not None:
                    self.engine.agents["reviewer"] = original_reviewer

            if result is None:
                logger.info("Position-review aborted for %s #%s", ticker, position_id)
                continue

            # Save research summary (valuable even if review step fails)
            try:
                research_output = result.step_outputs.get("research")
                if research_output is not None:
                    await self.db.save_research_summary(
                        run_id=result.run_id, ticker=ticker, mode="position_review",
                        summary=research_output.model_dump(),
                        opportunity_score=research_output.opportunity_score,
                    )
            except Exception:
                logger.warning("Failed to save research summary for %s review", ticker, exc_info=True)

            # Save review to position_reviews table
            review_output = result.step_outputs.get("review")
            if not isinstance(review_output, PositionReview):
                logger.info("No review output for %s #%s", ticker, position_id)
                continue

            try:
                review_id = await self.db.save_position_review(
                    run_id=result.run_id,
                    position_id=position_id,
                    review_type="premarket",
                    review_data=review_output.model_dump(),
                )
                logger.info(
                    "Position review #%d saved for %s #%s: %s",
                    review_id, ticker, position_id, review_output.recommended_action,
                )
            except Exception:
                logger.exception("Failed to save position review for %s #%s", ticker, position_id)
                continue

            # Notify Discord
            if self.notifier:
                action = review_output.recommended_action
                urgent = action in ("close", "reduce")
                prefix = "URGENT " if urgent else ""
                msg = (
                    f"{prefix}**Position Review: {ticker}** (#{position_id})\n"
                    f"Action: **{action}**\n"
                    f"Thesis valid: {review_output.thesis_still_valid}\n"
                    f"P&L: {review_output.pnl_pct:+.1f}%\n"
                    f"Reasoning: {review_output.reasoning[:300]}"
                )
                try:
                    await self.notifier.send(msg)
                except Exception:
                    logger.warning("Failed to send review notification", exc_info=True)

            # Auto-execute review action
            action = review_output.recommended_action
            mgr = self._get_manager_for_position(pos)
            if mgr and action != "hold":
                # Defer "add" to market hours — LMT buys at stale premarket
                # prices are risky.  Close/reduce use MKT and IB will queue.
                now_et = _dt.datetime.now(ET)
                market_open = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
                if action == "add" and now_et < market_open:
                    logger.info(
                        "Deferring review add for %s #%s until market open",
                        ticker, position_id,
                    )
                    await self.db.update_review_execution(review_id, "deferred")
                else:
                    try:
                        from ib.types import OptionsPosition as _OP

                        fresh_pos = await self.db.get_position_by_id(position_id)
                        if fresh_pos and fresh_pos.get("status") == "open":
                            pos_obj = _OP(**fresh_pos)
                            exec_status, exec_qty, exec_pnl = await mgr.execute_review(
                                review_output.model_dump(), pos_obj
                            )
                        else:
                            exec_status, exec_qty, exec_pnl = "skipped", 0, None
                    except Exception:
                        logger.exception(
                            "Failed to execute review action for %s #%s", ticker, position_id
                        )
                        exec_status, exec_qty, exec_pnl = "failed", 0, None
                    await self.db.update_review_execution(
                        review_id, exec_status,
                        exec_qty or None, exec_pnl or None,
                    )
            else:
                await self.db.update_review_execution(review_id, "skipped")

    async def _run_post_close_review(self, pos: dict) -> None:
        """Run a retrospective analysis on a position closed today."""
        from agents.reviewer import ReviewerAgent
        from openclaw.workflows import get_workflow
        from schemas.research import ResearchRequest
        from schemas.review import PositionReview

        ticker = pos.get("ticker", "?")
        position_id = pos.get("id")
        logger.info("Running post-close review for %s (position #%s)", ticker, position_id)

        # Check if we already did a post-close review for this position today
        try:
            existing = await self.db.get_recent_reviews(position_id, limit=1)
            if existing and existing[0].get("review_type") == "postclose":
                logger.info("Post-close review already exists for %s #%s — skipping", ticker, position_id)
                return
        except Exception:
            pass

        workflow = get_workflow("position-review")

        reviewer = ReviewerAgent(llm=self.engine.llm, db=self.db)
        reviewer.set_review_context(pos, post_close=True)
        original_reviewer = self.engine.agents.get("reviewer")
        self.engine.agents["reviewer"] = reviewer

        initial_input = ResearchRequest(ticker=ticker, mode="postmarket")

        try:
            result = await self.engine.run(workflow, initial_input)
        except Exception:
            logger.exception("Post-close review workflow failed for %s #%s", ticker, position_id)
            return
        finally:
            if original_reviewer is not None:
                self.engine.agents["reviewer"] = original_reviewer

        if result is None:
            logger.info("Post-close review aborted for %s #%s", ticker, position_id)
            return

        # Save research summary
        try:
            research_output = result.step_outputs.get("research")
            if research_output is not None:
                await self.db.save_research_summary(
                    run_id=result.run_id, ticker=ticker, mode="post_close_review",
                    summary=research_output.model_dump(),
                    opportunity_score=research_output.opportunity_score,
                )
        except Exception:
            logger.warning("Failed to save research summary for %s post-close review", ticker, exc_info=True)

        # Save review
        review_output = result.step_outputs.get("review")
        if not isinstance(review_output, PositionReview):
            logger.info("No review output for post-close %s #%s", ticker, position_id)
            return

        try:
            review_id = await self.db.save_position_review(
                run_id=result.run_id,
                position_id=position_id,
                review_type="postclose",
                review_data=review_output.model_dump(),
            )
            logger.info(
                "Post-close review #%d saved for %s #%s: %s",
                review_id, ticker, position_id, review_output.reasoning[:200],
            )
        except Exception:
            logger.exception("Failed to save post-close review for %s #%s", ticker, position_id)
            return

        # Notify Discord
        if self.notifier:
            realized = pos.get("realized_pnl", "?")
            msg = (
                f"**Post-Close Review: {ticker}** (#{position_id})\n"
                f"Realized P&L: ${realized}\n"
                f"Thesis valid: {review_output.thesis_still_valid}\n"
                f"Analysis: {review_output.reasoning[:400]}"
            )
            try:
                await self.notifier.send(msg)
            except Exception:
                logger.warning("Failed to send post-close notification", exc_info=True)

    async def _get_watchlist_tickers(self) -> list[str]:
        """Get tickers from the watchlist."""
        try:
            watchlist = await self.db.get_watchlist()
            tickers = [row["ticker"] for row in watchlist]
            logger.info("Watchlist: %s", ", ".join(tickers))
            return tickers
        except Exception:
            logger.exception("Failed to load watchlist")
            return []
