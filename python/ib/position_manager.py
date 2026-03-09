"""Position manager — poll DB, execute approved recs, monitor, enforce rules."""

from __future__ import annotations

import asyncio
import logging
import math
from decimal import Decimal

from ib.rules import check_allocation, check_profit_targets, check_stop_rules
from ib.types import CloseReason, ManagerConfig, OptionsPosition, StopAction
from openclaw.reflection import ReflectionGenerator
from schemas.thesis import ContractSpec

logger = logging.getLogger(__name__)


class PositionManager:
    """Main service loop for options position management.

    Polls the database for:
    1. Approved recommendations → execute orders
    2. Open positions → update prices, enforce stop/target rules
    """

    def __init__(
        self,
        db,
        ib_client,
        config: ManagerConfig | None = None,
        notifier=None,
        account_type: str = "paper",
    ):
        self.db = db
        self.ib = ib_client
        self.config = config or ManagerConfig()
        self.notifier = notifier
        self.account_type = account_type
        self._log_prefix = f"[{account_type.upper()}]"
        self._background_tasks: set[asyncio.Task] = set()

    async def run(self) -> None:
        """Run the service loop until cancelled."""
        logger.info(
            "%s PositionManager starting (poll every %ds)",
            self._log_prefix, self.config.poll_interval_secs,
        )

        # Connect to IB Gateway with retry logic (handles ib_insync bug #303)
        logger.info("%s Connecting to IB Gateway (may take 30-60s on fresh starts)...", self._log_prefix)
        try:
            await self.ib.connect(max_retries=5, retry_delay=5.0)
        except RuntimeError as e:
            logger.error("%s Failed to connect to IB Gateway: %s", self._log_prefix, e)
            logger.error(
                "Troubleshooting:\n"
                "  1. Check IB Gateway container is running: docker ps | grep ib-gateway\n"
                "  2. Check IB Gateway logs: docker logs ib-gateway\n"
                "  3. Verify 2FA approval: Check IBKR Mobile app for push notification\n"
                "  4. VNC into Gateway UI: vncviewer localhost:5900 (password: ibgateway)\n"
                "  5. Verify API enabled in IBKR account settings"
            )
            raise

        logger.info("%s Successfully connected to IB Gateway — position manager running", self._log_prefix)

        try:
            while True:
                try:
                    await self._tick()
                except Exception:
                    logger.exception("Error in position manager tick")
                await asyncio.sleep(self.config.poll_interval_secs)
        finally:
            await self.ib.disconnect()
            logger.info("Position manager stopped")

    async def _tick(self) -> None:
        """One poll cycle: sync IB → execute recs → check rules."""
        # 1. Sync positions from IB (IB is source of truth)
        await self._sync_positions()

        # 2. Execute approved recommendations (paper account only —
        #    live positions are entered manually and auto-linked to theses)
        if self.account_type == "paper":
            approved = await self.db.get_approved_recommendations()
            for rec in approved:
                await self._execute_recommendation(rec)

        # 3. Fetch open positions and check stop/target rules
        positions = await self.db.get_open_positions(account_type=self.account_type)
        for pos_dict in positions:
            pos = OptionsPosition(**pos_dict)
            await self._update_and_check(pos)

    async def _sync_positions(self) -> None:
        """Reconcile DB positions with IB portfolio (IB is source of truth)."""
        # Guard: skip sync if IB connection is not alive
        if not self.ib.is_connected():
            logger.warning("%s IB not connected — skipping sync", self._log_prefix)
            return

        try:
            ib_items = await self.ib.portfolio()
        except Exception:
            logger.warning("%s Failed to fetch IB portfolio — skipping sync", self._log_prefix)
            return

        # Split IB items: active (position != 0) vs closed (position == 0 with realizedPNL)
        ib_options = [i for i in ib_items if i.sec_type == "OPT" and i.position != 0]
        ib_closed = {
            i.con_id: Decimal(str(i.realized_pnl))
            for i in ib_items
            if i.sec_type == "OPT" and i.position == 0 and i.realized_pnl != 0
        }

        db_positions = await self.db.get_open_positions(account_type=self.account_type)
        db_by_con_id = {
            p["ib_con_id"]: p for p in db_positions if p.get("ib_con_id")
        }

        seen_db_ids: set[int] = set()

        for ib_item in ib_options:
            # Try to match by con_id first
            db_pos = db_by_con_id.get(ib_item.con_id)

            if db_pos is None:
                # Fallback: match by contract details (scoped to this account)
                db_pos = await self.db.find_position_by_contract(
                    ib_item.symbol, ib_item.right, ib_item.strike, ib_item.expiry,
                    account_type=self.account_type,
                )
                if db_pos:
                    await self.db.update_position_con_id(db_pos["id"], ib_item.con_id)

            if db_pos:
                # Known position — sync price, quantity, avg cost from IB
                seen_db_ids.add(db_pos["id"])
                ib_qty = abs(ib_item.position)
                db_qty = db_pos.get("quantity", 0)
                if ib_qty != db_qty:
                    per_share = ib_item.avg_cost / 100 if ib_item.sec_type == "OPT" else ib_item.avg_cost
                    cost_basis = ib_item.avg_cost * ib_qty
                    logger.info(
                        "%s Syncing %s qty: DB=%d → IB=%d (avg_cost=%s)",
                        self._log_prefix, ib_item.symbol, db_qty, ib_qty, per_share,
                    )
                    await self.db.update_position_from_ib(
                        db_pos["id"], ib_qty, per_share,
                        ib_item.market_price, ib_item.unrealized_pnl, cost_basis,
                    )
                else:
                    await self.db.update_position_price(
                        db_pos["id"], ib_item.market_price, ib_item.unrealized_pnl
                    )
            else:
                # New position not in our DB — insert as external
                # IB avgCost for options includes the 100x multiplier
                # (e.g. avgCost=790.59 means $7.91/share × 100)
                qty = abs(ib_item.position)
                per_share = ib_item.avg_cost / 100 if ib_item.sec_type == "OPT" else ib_item.avg_cost
                cost_basis = ib_item.avg_cost * qty  # avg_cost already has multiplier
                pos_id = await self.db.insert_position({
                    "recommendation_id": None,
                    "ib_con_id": ib_item.con_id,
                    "ticker": ib_item.symbol,
                    "right": ib_item.right,
                    "strike": ib_item.strike,
                    "expiry": ib_item.expiry,
                    "quantity": qty,
                    "avg_fill_price": per_share,
                    "current_price": ib_item.market_price,
                    "cost_basis": cost_basis,
                    "unrealized_pnl": ib_item.unrealized_pnl,
                    "account_type": self.account_type,
                })
                logger.info(
                    "%s Synced external position: %s (con_id=%d, pos_id=%d)",
                    self._log_prefix, ib_item.symbol, ib_item.con_id, pos_id,
                )
                # Auto-link to most recent thesis for this ticker
                try:
                    rec_id = await self.db.auto_link_position_to_thesis(pos_id, ib_item.symbol)
                    if rec_id:
                        logger.info(
                            "%s Auto-linked position #%d (%s) to thesis via rec #%d",
                            self._log_prefix, pos_id, ib_item.symbol, rec_id,
                        )
                except Exception:
                    logger.warning(
                        "%s Failed to auto-link position #%d", self._log_prefix, pos_id
                    )

        # Positions in DB but gone from IB → mark closed
        # Safety: if IB returned zero options but DB has positions, the connection
        # likely dropped mid-request — don't close anything.
        if not ib_options and db_positions:
            logger.warning(
                "%s IB returned 0 options but DB has %d positions — skipping stale-close",
                self._log_prefix, len(db_positions),
            )
            return

        ib_con_ids = {i.con_id for i in ib_options}
        for db_pos in db_positions:
            if db_pos["id"] not in seen_db_ids:
                con_id = db_pos.get("ib_con_id")
                if con_id and con_id not in ib_con_ids:
                    # Prefer IB's reported realizedPNL (from zero-position portfolio items)
                    # over our unrealized_pnl approximation
                    if con_id in ib_closed:
                        pnl = ib_closed[con_id]
                        pnl_source = "IB realizedPNL"
                    else:
                        pnl = Decimal(str(db_pos.get("unrealized_pnl") or 0))
                        pnl_source = "last unrealized"
                    await self.db.close_position(
                        db_pos["id"], "external", pnl
                    )
                    logger.info(
                        "%s Closed stale position %d (no longer in IB), realized_pnl=%s (%s)",
                        self._log_prefix, db_pos["id"], pnl, pnl_source,
                    )
                    # Record outcome on the originating thesis
                    try:
                        thesis_id = await self.db.get_thesis_id_for_position(db_pos["id"])
                        if thesis_id:
                            await self.db.update_thesis_outcome(
                                thesis_id, realized_pnl=pnl,
                                close_reason="external", position_id=db_pos["id"],
                            )
                            self._spawn_reflection(thesis_id, float(pnl), "external")
                    except Exception:
                        logger.warning(
                            "%s Failed to update thesis outcome for position %d",
                            self._log_prefix, db_pos["id"],
                        )

    async def _execute_recommendation(self, rec: dict) -> None:
        """Execute an approved recommendation: place order, record position."""
        rec_id = rec["id"]
        ticker = rec["ticker"]

        try:
            await self.db.update_recommendation_status(rec_id, "executing")

            # Check allocation before executing
            account = await self.ib.account_summary()
            exposure = await self.db.get_total_options_exposure(account_type=self.account_type)
            position_usd = Decimal(str(rec["position_size_usd"]))

            approved, reason = check_allocation(
                position_usd, exposure, account.net_liquidation, self.config
            )
            if not approved:
                logger.warning("Allocation check failed for rec %d: %s", rec_id, reason)
                await self.db.update_recommendation_status(rec_id, "failed", reason)
                return

            # Build contract spec
            contract = ContractSpec(
                ticker=ticker,
                right=rec["right"],
                strike=Decimal(str(rec["strike"])),
                expiry=rec["expiry"],
                entry_price_low=Decimal(str(rec["entry_price_low"])),
                entry_price_high=Decimal(str(rec["entry_price_high"])),
            )

            # Get quote and calculate quantity
            quote = await self.ib.get_option_quote(contract)
            # Use ask for BUY orders — mid sits between bid/ask and won't
            # fill on IB paper (simulator waits for last trade to cross limit).
            limit_price = quote.ask if quote.ask > 0 else quote.mid
            if limit_price <= 0:
                # Fallback: use thesis entry price for limit order
                entry_mid = (contract.entry_price_low + contract.entry_price_high) / 2
                if entry_mid > 0:
                    logger.warning(
                        "Quote returned $0 for rec %d — using thesis entry $%s as limit",
                        rec_id, entry_mid,
                    )
                    limit_price = entry_mid
                else:
                    await self.db.update_recommendation_status(
                        rec_id, "failed", "Zero or negative quote"
                    )
                    return

            price_per_contract = limit_price * 100  # Options are 100 shares
            quantity = max(1, int(position_usd / price_per_contract))

            # Place order
            fill = await self.ib.place_order(
                contract=contract,
                side="BUY",
                quantity=quantity,
                order_type="LMT",
                limit_price=limit_price,
            )

            if fill.pending:
                # Order accepted but not yet filled (after-hours / working order).
                # Don't insert a position — _sync_positions will create it when the
                # order fills and appears in IB's portfolio with correct avg cost.
                await self.db.update_recommendation_status(rec_id, "submitted")
                logger.info(
                    "Submitted rec %d: BUY %d %s %s %s @ %s (pending fill)",
                    rec_id, fill.quantity, ticker,
                    rec["right"], rec["strike"], fill.avg_fill_price,
                )
            else:
                # Immediately filled — record position in DB
                cost_basis = fill.avg_fill_price * fill.quantity * 100
                await self.db.insert_position({
                    "recommendation_id": rec_id,
                    "ib_con_id": fill.con_id,
                    "ticker": ticker,
                    "right": rec["right"],
                    "strike": Decimal(str(rec["strike"])),
                    "expiry": rec["expiry"],
                    "quantity": fill.quantity,
                    "avg_fill_price": fill.avg_fill_price,
                    "current_price": fill.avg_fill_price,
                    "cost_basis": cost_basis,
                    "unrealized_pnl": Decimal("0"),
                    "status": "open",
                    "account_type": self.account_type,
                })

                await self.db.update_recommendation_status(rec_id, "filled")
                logger.info(
                    "Executed rec %d: BUY %d %s %s %s @ %s",
                    rec_id, fill.quantity, ticker,
                    rec["right"], rec["strike"], fill.avg_fill_price,
                )

            if self.notifier:
                label = "*Submitted*" if fill.pending else "*Filled*"
                await self.notifier.send(
                    f"{self._log_prefix} {label} rec #{rec_id}: {fill.quantity}x {ticker} "
                    f"{rec['right']} {rec['strike']} @ ${fill.avg_fill_price}"
                )

        except Exception as e:
            logger.exception("%s Failed to execute rec %d", self._log_prefix, rec_id)
            await self.db.update_recommendation_status(rec_id, "failed", str(e))

    async def _update_and_check(self, pos: OptionsPosition) -> None:
        """Update a position's price and check stop/target rules."""
        # Build a ContractSpec to query the quote
        contract = ContractSpec(
            ticker=pos.ticker,
            right=pos.right,
            strike=pos.strike,
            expiry=pos.expiry,
            entry_price_low=pos.avg_fill_price,
            entry_price_high=pos.avg_fill_price,
        )

        try:
            quote = await self.ib.get_option_quote(contract)
            new_price = quote.mid
            # Guard against bad quotes (NaN, zero, negative) — do NOT update
            # price or run rules with garbage data (would trigger false stop-loss)
            if new_price is None or new_price <= 0 or math.isnan(float(new_price)):
                logger.warning(
                    "Invalid quote for %s (mid=%s) — skipping price update and rule checks",
                    pos.ticker, new_price,
                )
                return

            unrealized = (new_price - pos.avg_fill_price) * pos.quantity * 100
            await self.db.update_position_price(pos.id, new_price, unrealized)

            # Update the in-memory position for rule checks
            pos = pos.model_copy(update={
                "current_price": new_price,
                "unrealized_pnl": unrealized,
            })
        except Exception:
            logger.warning("Failed to get quote for %s — skipping price update and rule checks", pos.ticker)
            return

        # Check stop rules (hard stop, time stop)
        action = check_stop_rules(pos, self.config)
        if action is not None:
            await self._execute_action(pos, action)
            return

        # Check profit targets
        action = check_profit_targets(pos, self.config)
        if action is not None:
            await self._execute_action(pos, action)

    async def _execute_action(self, pos: OptionsPosition, action: StopAction) -> Decimal:
        """Execute a close action on a position. Returns realized P&L."""
        contract = ContractSpec(
            ticker=pos.ticker,
            right=pos.right,
            strike=pos.strike,
            expiry=pos.expiry,
            entry_price_low=pos.avg_fill_price,
            entry_price_high=pos.avg_fill_price,
        )

        qty = pos.quantity if action.close_all else action.quantity
        try:
            fill = await self.ib.place_order(
                contract=contract,
                side="SELL",
                quantity=qty,
                order_type="MKT",
            )

            if fill.pending:
                # MKT order didn't fill within timeout — _sync_positions will
                # reconcile once the fill appears in IB's portfolio.
                logger.warning(
                    "SELL order for %s pending (not filled yet) — skipping DB update. "
                    "Position will reconcile on next sync cycle.",
                    pos.ticker,
                )
                return Decimal("0")

            realized = (fill.avg_fill_price - pos.avg_fill_price) * qty * 100

            if action.close_all:
                await self.db.close_position(pos.id, action.reason.value, realized)
                # Record outcome on the originating thesis
                # Include accumulated P&L from prior partial closes
                try:
                    total_realized = (pos.realized_pnl or Decimal("0")) + realized
                    thesis_id = await self.db.get_thesis_id_for_position(pos.id)
                    if thesis_id:
                        await self.db.update_thesis_outcome(
                            thesis_id, realized_pnl=total_realized,
                            close_reason=action.reason.value, position_id=pos.id,
                        )
                        self._spawn_reflection(
                            thesis_id, float(total_realized), action.reason.value
                        )
                except Exception:
                    logger.warning("Failed to update thesis outcome for position %d", pos.id)
            else:
                # Partial close — persist new quantity and realized P&L
                remaining = pos.quantity - qty
                await self.db.partial_close_position(pos.id, remaining, realized)

            logger.info(
                "%s: %s %d %s (reason: %s, realized: $%s)",
                "CLOSED" if action.close_all else "PARTIAL CLOSE",
                pos.ticker, qty, pos.right, action.reason.value, realized,
            )

            if self.notifier:
                await self.notifier.send(
                    f"{self._log_prefix} *{'Closed' if action.close_all else 'Partial close'}* "
                    f"{pos.ticker} {qty}x {pos.right} {pos.strike} "
                    f"— {action.reason.value} (${realized})"
                )

            return realized

        except Exception:
            logger.exception("Failed to execute %s on %s", action.reason.value, pos.ticker)
            raise

    def _spawn_reflection(
        self, thesis_id: int, pnl: float, close_reason: str
    ) -> None:
        """Fire-and-forget reflection generation with tracked task reference."""
        task = asyncio.create_task(
            self._generate_reflections(thesis_id, pnl, close_reason)
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _generate_reflections(
        self, thesis_id: int, pnl: float, close_reason: str
    ) -> None:
        """Generate reflections. Must not break position management."""
        try:
            gen = ReflectionGenerator(self.db)
            await gen.generate_reflections_for_thesis(thesis_id, pnl, close_reason)
        except Exception:
            logger.warning(
                "Reflection generation failed for thesis %d (non-fatal)",
                thesis_id, exc_info=True,
            )

    async def execute_review(self, review: dict, pos: OptionsPosition) -> tuple[str, int, Decimal]:
        """Execute a position review action. Returns (status, quantity_sold, realized_pnl)."""
        zero = Decimal("0")
        if pos.status != "open":
            logger.info("Skipping review execution for %s — position not open", pos.ticker)
            return ("skipped", 0, zero)

        action_name = review.get("recommended_action", "hold")

        if action_name == "hold":
            return ("skipped", 0, zero)

        if action_name == "roll":
            msg = f"Review for {pos.ticker} recommends **roll** — not yet implemented, skipping"
            logger.warning(msg)
            if self.notifier:
                await self.notifier.send(msg)
            return ("skipped", 0, zero)

        if action_name == "close":
            action = StopAction(close_all=True, reason=CloseReason.REVIEW_CLOSE)
            try:
                realized = await self._execute_action(pos, action)
                return ("success", pos.quantity, realized)
            except Exception:
                return ("failed", 0, zero)

        if action_name == "reduce":
            if pos.quantity <= 1:
                # Can't sell half of 1 — close entirely
                qty = pos.quantity
                action = StopAction(close_all=True, reason=CloseReason.REVIEW_REDUCE)
            else:
                qty = pos.quantity // 2
                action = StopAction(close_all=False, quantity=qty, reason=CloseReason.REVIEW_REDUCE)
            try:
                realized = await self._execute_action(pos, action)
                return ("success", qty, realized)
            except Exception:
                return ("failed", 0, zero)

        if action_name == "add":
            result = await self._execute_review_add(pos)
            return (result, 0, zero)

        logger.warning("Unknown review action '%s' for %s — skipping", action_name, pos.ticker)
        return ("skipped", 0, zero)

    async def _execute_review_add(self, pos: OptionsPosition) -> str:
        """Execute an 'add' review action — buy more of the same contract."""
        try:
            # Determine sizing: prefer original recommendation's position_size_usd
            position_size_usd = None
            if pos.recommendation_id:
                rec = await self.db.get_recommendation(pos.recommendation_id)
                if rec and rec.get("position_size_usd"):
                    position_size_usd = Decimal(str(rec["position_size_usd"]))

            # Fallback: add_size_pct of account equity
            account = await self.ib.account_summary()
            equity = account.net_liquidation
            if position_size_usd is None:
                position_size_usd = equity * self.config.add_size_pct / Decimal("100")

            # Allocation check
            exposure = await self.db.get_total_options_exposure(account_type=self.account_type)
            approved, reason = check_allocation(
                position_size_usd, exposure, equity, self.config
            )
            if not approved:
                logger.warning("Allocation check failed for add on %s: %s", pos.ticker, reason)
                if self.notifier:
                    await self.notifier.send(
                        f"Review add for **{pos.ticker}** blocked: {reason}"
                    )
                return "failed"

            # Build contract from existing position
            contract = ContractSpec(
                ticker=pos.ticker,
                right=pos.right,
                strike=pos.strike,
                expiry=pos.expiry,
                entry_price_low=pos.avg_fill_price,
                entry_price_high=pos.avg_fill_price,
            )

            # Get quote and calculate quantity
            quote = await self.ib.get_option_quote(contract)
            limit_price = quote.ask if quote.ask > 0 else quote.mid
            if limit_price <= 0:
                logger.warning("Zero quote for add on %s — skipping", pos.ticker)
                return "failed"

            price_per_contract = limit_price * 100
            quantity = max(1, int(position_size_usd / price_per_contract))

            # Place order
            fill = await self.ib.place_order(
                contract=contract,
                side="BUY",
                quantity=quantity,
                order_type="LMT",
                limit_price=limit_price,
            )

            if fill.pending:
                logger.info(
                    "Review add for %s: BUY %d @ %s (pending fill)",
                    pos.ticker, quantity, limit_price,
                )
            else:
                cost_basis = fill.avg_fill_price * fill.quantity * 100
                await self.db.insert_position({
                    "recommendation_id": pos.recommendation_id,
                    "ib_con_id": fill.con_id,
                    "ticker": pos.ticker,
                    "right": pos.right,
                    "strike": pos.strike,
                    "expiry": pos.expiry,
                    "quantity": fill.quantity,
                    "avg_fill_price": fill.avg_fill_price,
                    "current_price": fill.avg_fill_price,
                    "cost_basis": cost_basis,
                    "unrealized_pnl": Decimal("0"),
                    "account_type": self.account_type,
                })
                logger.info(
                    "Review add filled: BUY %d %s %s %s @ %s",
                    fill.quantity, pos.ticker, pos.right, pos.strike, fill.avg_fill_price,
                )

            if self.notifier:
                label = "*Submitted*" if fill.pending else "*Filled*"
                await self.notifier.send(
                    f"{self._log_prefix} {label} review add: {fill.quantity}x {pos.ticker} "
                    f"{pos.right} {pos.strike} @ ${fill.avg_fill_price}"
                )

            return "success"

        except Exception:
            logger.exception("Failed to execute review add for %s", pos.ticker)
            return "failed"
