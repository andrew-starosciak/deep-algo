"""Database repositories — query patterns for workflow state and trading data."""

from __future__ import annotations

import json
import os
from decimal import Decimal

import asyncpg


class Database:
    """Async Postgres access for workflow state, research, theses, and positions."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @classmethod
    async def connect(cls, dsn: str | None = None) -> Database:
        dsn = dsn or os.environ.get("DATABASE_URL", "postgres://localhost/algo_trade")
        pool = await asyncpg.create_pool(dsn)
        return cls(pool)

    async def close(self):
        await self.pool.close()

    # --- Workflow tracking ---

    async def create_workflow_run(
        self, workflow_id: str, trigger: str, input_data: dict
    ) -> int:
        return await self.pool.fetchval(
            """
            INSERT INTO workflow_runs (workflow_id, trigger, input, status)
            VALUES ($1, $2, $3, 'running')
            RETURNING id
            """,
            workflow_id,
            trigger,
            json.dumps(input_data, default=str),
        )

    async def complete_workflow_run(
        self, run_id: int, status: str = "completed", result: dict | None = None
    ):
        await self.pool.execute(
            """
            UPDATE workflow_runs
            SET status = $2, result = $3, completed_at = NOW()
            WHERE id = $1
            """,
            run_id,
            status,
            json.dumps(result, default=str) if result else None,
        )

    async def log_step(
        self,
        run_id: int,
        step_id: str,
        agent: str,
        attempt: int,
        input_data: dict,
        output_data: dict | None,
        passed_gate: bool,
        duration_ms: int,
        model_used: str | None = None,
    ):
        await self.pool.execute(
            """
            INSERT INTO workflow_step_logs
                (run_id, step_id, agent, attempt, input, output, passed_gate, duration_ms, model_used)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            run_id,
            step_id,
            agent,
            attempt,
            json.dumps(input_data, default=str),
            json.dumps(output_data, default=str) if output_data else None,
            passed_gate,
            duration_ms,
            model_used,
        )

    # --- Watchlist ---

    async def get_watchlist(self) -> list[dict]:
        rows = await self.pool.fetch("SELECT * FROM options_watchlist ORDER BY ticker")
        return [dict(r) for r in rows]

    async def add_to_watchlist(self, ticker: str, sector: str, notes: str | None = None):
        await self.pool.execute(
            """
            INSERT INTO options_watchlist (ticker, sector, notes)
            VALUES ($1, $2, $3)
            ON CONFLICT (ticker) DO UPDATE SET sector = $2, notes = $3
            """,
            ticker.upper(),
            sector,
            notes,
        )

    # --- Research summaries ---

    async def save_research_summary(
        self, run_id: int, ticker: str, mode: str, summary: dict, opportunity_score: int
    ) -> int:
        """Persist a research summary to the research_summaries table."""
        return await self.pool.fetchval(
            """
            INSERT INTO research_summaries (run_id, ticker, mode, summary, opportunity_score)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
            """,
            run_id,
            ticker.upper(),
            mode,
            json.dumps(summary, default=str),
            opportunity_score,
        )

    # --- Theses ---

    async def save_thesis(
        self,
        run_id: int,
        thesis: dict,
        status: str = "approved",
        rejection_reason: str | None = None,
    ) -> int:
        # Merge top-level atr_multiple into scores JSONB for dashboard display
        scores = dict(thesis["scores"])
        if "atr_multiple" not in scores and thesis.get("atr_multiple"):
            scores["atr_multiple"] = thesis["atr_multiple"]
        return await self.pool.fetchval(
            """
            INSERT INTO theses
                (run_id, ticker, direction, thesis_text, catalyst, scores,
                 supporting_evidence, risks, overall_score,
                 analyst_reasoning, critic_reasoning,
                 status, rejection_reason)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            RETURNING id
            """,
            run_id,
            thesis["ticker"],
            thesis["direction"],
            thesis["thesis_text"],
            json.dumps(thesis.get("catalyst"), default=str),
            json.dumps(scores, default=str),
            json.dumps(thesis.get("supporting_evidence", []), default=str),
            json.dumps(thesis.get("risks", []), default=str),
            thesis["scores"]["overall"],
            thesis.get("analyst_reasoning"),
            thesis.get("critic_reasoning"),
            status,
            rejection_reason,
        )

    # --- Recommendations ---

    async def save_recommendation(self, thesis_id: int, run_id: int, rec: dict) -> int:
        import datetime as _dt

        contract = rec["contract"]
        expiry = contract["expiry"]
        if isinstance(expiry, str):
            expiry = _dt.date.fromisoformat(expiry)
        return await self.pool.fetchval(
            """
            INSERT INTO trade_recommendations
                (thesis_id, run_id, ticker, "right", strike, expiry,
                 entry_price_low, entry_price_high, position_size_pct,
                 position_size_usd, exit_targets, stop_loss, max_hold_days,
                 risk_verification, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, 'pending_review')
            RETURNING id
            """,
            thesis_id,
            run_id,
            contract["ticker"],
            contract["right"],
            float(contract["strike"]),
            expiry,
            float(contract["entry_price_low"]),
            float(contract["entry_price_high"]),
            float(rec["position_size_pct"]),
            float(rec["position_size_usd"]),
            json.dumps(rec.get("exit_targets", []), default=str),
            rec.get("stop_loss", ""),
            rec.get("max_hold_days", 30),
            json.dumps(rec.get("risk_verification"), default=str),
        )

    # --- Positions ---

    async def get_open_positions(self, account_type: str | None = None) -> list[dict]:
        if account_type:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE status = 'open' AND account_type = $1
                ORDER BY opened_at ASC
                """,
                account_type,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE status = 'open'
                ORDER BY opened_at ASC
                """
            )
        return [dict(r) for r in rows]

    async def insert_position(self, position: dict) -> int:
        qty = position["quantity"]
        return await self.pool.fetchval(
            """
            INSERT INTO options_positions
                (recommendation_id, ticker, "right", strike, expiry,
                 quantity, original_quantity, avg_fill_price, current_price,
                 cost_basis, unrealized_pnl, ib_con_id, account_type, status, opened_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, 'open', NOW())
            RETURNING id
            """,
            position.get("recommendation_id"),
            position["ticker"],
            position["right"],
            position["strike"],
            position["expiry"],
            qty,
            qty,  # original_quantity = initial quantity
            position["avg_fill_price"],
            position["current_price"],
            position["cost_basis"],
            position.get("unrealized_pnl", Decimal("0")),
            position.get("ib_con_id"),
            position.get("account_type", "paper"),
        )

    async def update_position_price(
        self, position_id: int, current_price: Decimal, unrealized_pnl: Decimal
    ):
        await self.pool.execute(
            """
            UPDATE options_positions
            SET current_price = $2, unrealized_pnl = $3, updated_at = NOW()
            WHERE id = $1
            """,
            position_id,
            current_price,
            unrealized_pnl,
        )

    async def update_position_from_ib(
        self,
        position_id: int,
        quantity: int,
        avg_fill_price: Decimal,
        current_price: Decimal,
        unrealized_pnl: Decimal,
        cost_basis: Decimal,
    ):
        """Sync position with IB portfolio data (quantity, avg cost, price)."""
        await self.pool.execute(
            """
            UPDATE options_positions
            SET quantity = $2, avg_fill_price = $3, current_price = $4,
                unrealized_pnl = $5, cost_basis = $6, updated_at = NOW()
            WHERE id = $1
            """,
            position_id,
            quantity,
            avg_fill_price,
            current_price,
            unrealized_pnl,
            cost_basis,
        )

    async def partial_close_position(
        self, position_id: int, new_quantity: int, realized_pnl: Decimal
    ):
        """Update a position after a partial close (reduce quantity, add realized P&L).

        Also recalculates cost_basis for the remaining contracts.
        """
        await self.pool.execute(
            """
            UPDATE options_positions
            SET quantity = $2,
                realized_pnl = realized_pnl + $3,
                cost_basis = avg_fill_price * $2 * 100,
                updated_at = NOW()
            WHERE id = $1
            """,
            position_id,
            new_quantity,
            realized_pnl,
        )

    async def close_position(self, position_id: int, reason: str, realized_pnl: Decimal):
        await self.pool.execute(
            """
            UPDATE options_positions
            SET status = 'closed', close_reason = $2,
                realized_pnl = $3, unrealized_pnl = 0,
                closed_at = NOW()
            WHERE id = $1 AND status = 'open'
            """,
            position_id,
            reason,
            realized_pnl,
        )

    async def get_total_options_exposure(self, account_type: str | None = None) -> Decimal:
        if account_type:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(cost_basis), 0) FROM options_positions WHERE status = 'open' AND account_type = $1",
                account_type,
            )
        else:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(cost_basis), 0) FROM options_positions WHERE status = 'open'"
            )
        return Decimal(str(val))

    # --- Position sync ---

    async def get_position_by_con_id(
        self, con_id: int, account_type: str | None = None
    ) -> dict | None:
        """Find an open position by IB contract ID."""
        if account_type:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ib_con_id = $1 AND status = 'open' AND account_type = $2
                """,
                con_id,
                account_type,
            )
        else:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ib_con_id = $1 AND status = 'open'
                """,
                con_id,
            )
        return dict(row) if row else None

    async def find_position_by_contract(
        self, ticker: str, right: str, strike, expiry, account_type: str | None = None
    ) -> dict | None:
        """Fallback: match by contract details when con_id not available."""
        if account_type:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ticker = $1 AND "right" = $2 AND strike = $3 AND expiry = $4
                  AND status = 'open' AND account_type = $5
                ORDER BY opened_at DESC
                LIMIT 1
                """,
                ticker,
                right,
                float(strike),
                expiry,
                account_type,
            )
        else:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ticker = $1 AND "right" = $2 AND strike = $3 AND expiry = $4
                  AND status = 'open'
                ORDER BY opened_at DESC
                LIMIT 1
                """,
                ticker,
                right,
                float(strike),
                expiry,
            )
        return dict(row) if row else None

    async def update_position_con_id(self, position_id: int, con_id: int):
        """Backfill ib_con_id on an existing position."""
        await self.pool.execute(
            "UPDATE options_positions SET ib_con_id = $2 WHERE id = $1",
            position_id,
            con_id,
        )

    async def find_position_by_con_id(
        self, con_id: int, account_type: str | None = None,
    ) -> dict | None:
        """Find any position (open or closed) by IB con_id."""
        if account_type:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ib_con_id = $1 AND account_type = $2
                ORDER BY opened_at DESC
                LIMIT 1
                """,
                con_id,
                account_type,
            )
        else:
            row = await self.pool.fetchrow(
                """
                SELECT * FROM options_positions
                WHERE ib_con_id = $1
                ORDER BY opened_at DESC
                LIMIT 1
                """,
                con_id,
            )
        return dict(row) if row else None

    async def update_position_timestamps(
        self, position_id: int, opened_at=None, closed_at=None,
    ):
        """Update opened_at and/or closed_at to actual trade times."""
        if opened_at and closed_at:
            await self.pool.execute(
                "UPDATE options_positions SET opened_at = $2, closed_at = $3 WHERE id = $1",
                position_id, opened_at, closed_at,
            )
        elif opened_at:
            await self.pool.execute(
                "UPDATE options_positions SET opened_at = $2 WHERE id = $1",
                position_id, opened_at,
            )
        elif closed_at:
            await self.pool.execute(
                "UPDATE options_positions SET closed_at = $2 WHERE id = $1",
                position_id, closed_at,
            )

    async def auto_link_position_to_thesis(self, position_id: int, ticker: str) -> int | None:
        """Link an external position to the most recent matching thesis.

        Prefers approved/scored theses, but falls back to any thesis for this
        ticker created in the last 24 hours (covers manually-traded filtered
        theses). Also matches direction: puts → bearish, calls → bullish.

        Creates a synthetic trade_recommendations row (status='filled', auto_linked=true)
        and updates the position's recommendation_id.  Returns the recommendation id or
        None if no matching thesis exists.
        """
        # Get the position's right to infer direction
        pos_right = await self.pool.fetchval(
            'SELECT "right" FROM options_positions WHERE id = $1', position_id,
        )
        # put → bearish, call → bullish
        direction_match = "bearish" if pos_right == "put" else "bullish"

        # Try 1: Most recent approved/scored thesis matching direction
        thesis_id = await self.pool.fetchval(
            """
            SELECT id FROM theses
            WHERE ticker = $1 AND status IN ('approved', 'scored')
              AND direction = $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker.upper(),
            direction_match,
        )

        # Try 2: Any thesis in last 24h matching direction (covers filtered theses)
        if thesis_id is None:
            thesis_id = await self.pool.fetchval(
                """
                SELECT id FROM theses
                WHERE ticker = $1
                  AND direction = $2
                  AND created_at > NOW() - INTERVAL '24 hours'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker.upper(),
                direction_match,
            )

        # Try 3: Any thesis at all for this ticker (original fallback)
        if thesis_id is None:
            thesis_id = await self.pool.fetchval(
                """
                SELECT id FROM theses
                WHERE ticker = $1 AND status IN ('approved', 'scored')
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker.upper(),
            )

        if thesis_id is None:
            return None

        # Create a synthetic recommendation linked to the thesis
        rec_id = await self.pool.fetchval(
            """
            INSERT INTO trade_recommendations
                (thesis_id, run_id, ticker, "right", strike, expiry,
                 entry_price_low, entry_price_high, position_size_pct,
                 position_size_usd, exit_targets, stop_loss, max_hold_days,
                 status, auto_linked)
            SELECT $1, t.run_id, p.ticker, p."right", p.strike, p.expiry,
                   p.avg_fill_price, p.avg_fill_price, 0, 0,
                   '[]', '', 30, 'filled', TRUE
            FROM theses t, options_positions p
            WHERE t.id = $1 AND p.id = $2
            RETURNING id
            """,
            thesis_id,
            position_id,
        )

        if rec_id:
            await self.pool.execute(
                "UPDATE options_positions SET recommendation_id = $2 WHERE id = $1",
                position_id,
                rec_id,
            )

        return rec_id

    # --- Recommendations (approval + status) ---

    async def get_approved_recommendations(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT * FROM trade_recommendations
            WHERE status = 'approved'
            ORDER BY approved_at ASC
            """
        )
        return [dict(r) for r in rows]

    async def update_recommendation_status(
        self, rec_id: int, status: str, reason: str | None = None
    ):
        await self.pool.execute(
            """
            UPDATE trade_recommendations
            SET status = $2, rejected_reason = $3
            WHERE id = $1
            """,
            rec_id,
            status,
            reason,
        )

    async def approve_recommendation(self, rec_id: int):
        await self.pool.execute(
            """
            UPDATE trade_recommendations
            SET status = 'approved', approved_at = NOW()
            WHERE id = $1
            """,
            rec_id,
        )

    async def reject_recommendation(self, rec_id: int, reason: str | None = None):
        await self.pool.execute(
            """
            UPDATE trade_recommendations
            SET status = 'rejected', rejected_reason = $2
            WHERE id = $1
            """,
            rec_id,
            reason,
        )

    async def get_recommendation(self, rec_id: int) -> dict | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM trade_recommendations WHERE id = $1",
            rec_id,
        )
        if not row:
            return None
        rec = dict(row)
        # Parse JSON fields
        for key in ("exit_targets", "risk_verification"):
            if isinstance(rec.get(key), str):
                try:
                    rec[key] = json.loads(rec[key])
                except (json.JSONDecodeError, TypeError):
                    pass
        return rec

    async def get_pending_recommendations(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT * FROM trade_recommendations
            WHERE status = 'pending_review'
            ORDER BY created_at DESC
            """
        )
        return [dict(r) for r in rows]

    async def get_total_realized_pnl(self, account_type: str | None = None) -> Decimal:
        """Sum realized P&L across all closed positions."""
        if account_type:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(realized_pnl), 0) FROM options_positions WHERE status = 'closed' AND account_type = $1",
                account_type,
            )
        else:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(realized_pnl), 0) FROM options_positions WHERE status = 'closed'"
            )
        return Decimal(str(val))

    async def get_total_realized_pnl_all(self, account_type: str | None = None) -> Decimal:
        """Sum realized P&L across ALL positions (open + closed).

        Open positions can have realized P&L from partial closes (e.g. PT1 sell half).
        """
        if account_type:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(realized_pnl), 0) FROM options_positions WHERE account_type = $1",
                account_type,
            )
        else:
            val = await self.pool.fetchval(
                "SELECT COALESCE(SUM(realized_pnl), 0) FROM options_positions"
            )
        return Decimal(str(val))

    async def get_latest_equity(self, account_type: str | None = None) -> Decimal:
        """Get the most recent net liquidation value from equity snapshots."""
        if account_type:
            val = await self.pool.fetchval(
                "SELECT net_liquidation FROM equity_snapshots WHERE account_type = $1 ORDER BY timestamp DESC LIMIT 1",
                account_type,
            )
        else:
            val = await self.pool.fetchval(
                "SELECT net_liquidation FROM equity_snapshots ORDER BY timestamp DESC LIMIT 1"
            )
        return Decimal(str(val)) if val else Decimal("0")

    async def get_positions_closed_today(self, account_type: str | None = None) -> list[dict]:
        """Get positions that were closed today (UTC)."""
        if account_type:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE status = 'closed'
                  AND closed_at >= CURRENT_DATE
                  AND account_type = $1
                ORDER BY closed_at DESC
                """,
                account_type,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE status = 'closed'
                  AND closed_at >= CURRENT_DATE
                ORDER BY closed_at DESC
                """
            )
        return [dict(r) for r in rows]

    async def get_closed_positions_count(self, account_type: str | None = None) -> int:
        if account_type:
            val = await self.pool.fetchval(
                "SELECT COUNT(*) FROM options_positions WHERE status = 'closed' AND account_type = $1",
                account_type,
            )
        else:
            val = await self.pool.fetchval(
                "SELECT COUNT(*) FROM options_positions WHERE status = 'closed'"
            )
        return int(val)

    # --- Recent workflow runs ---

    async def recent_runs(self, limit: int = 20) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT id, workflow_id, trigger, status, started_at, completed_at
            FROM workflow_runs
            ORDER BY started_at DESC
            LIMIT $1
            """,
            limit,
        )
        return [dict(r) for r in rows]

    async def get_workflow_runs_with_steps(self, limit: int = 20) -> list[dict]:
        """Fetch recent workflow runs with their step logs grouped under each run."""
        rows = await self.pool.fetch(
            """
            SELECT
                r.id, r.workflow_id, r.trigger, r.status,
                r.started_at, r.completed_at,
                s.step_id, s.agent, s.passed_gate, s.duration_ms AS step_duration_ms,
                s.attempt, s.model_used,
                CASE
                    WHEN s.passed_gate = FALSE AND s.agent = 'risk_checker'
                    THEN s.output->>'rejection_reason'
                END AS failure_reason
            FROM (SELECT * FROM workflow_runs ORDER BY started_at DESC LIMIT $1) r
            LEFT JOIN workflow_step_logs s ON s.run_id = r.id
            ORDER BY r.started_at DESC, s.id ASC
            """,
            limit,
        )
        # Group rows by run id, preserving order
        from collections import OrderedDict

        runs_map: OrderedDict[int, dict] = OrderedDict()
        for row in rows:
            rid = row["id"]
            if rid not in runs_map:
                dur = row["completed_at"] and row["started_at"] and (
                    row["completed_at"] - row["started_at"]
                )
                runs_map[rid] = {
                    "id": rid,
                    "workflow_id": row["workflow_id"],
                    "trigger": row["trigger"],
                    "status": row["status"],
                    "started_at": row["started_at"],
                    "completed_at": row["completed_at"],
                    "duration_ms": int(dur.total_seconds() * 1000) if dur else None,
                    "steps": [],
                }
            if row["step_id"] is not None:
                runs_map[rid]["steps"].append({
                    "step_id": row["step_id"],
                    "agent": row["agent"],
                    "passed_gate": row["passed_gate"],
                    "duration_ms": int(row["step_duration_ms"]) if row["step_duration_ms"] is not None else None,
                    "attempt": row["attempt"],
                    "failure_reason": row["failure_reason"],
                    "model_used": row.get("model_used"),
                })

        # Classify failed runs: "filtered" (low score) vs "rejected" (risk block)
        for run in runs_map.values():
            if run["status"] != "failed":
                run["fail_category"] = None
                continue
            failed_steps = [s for s in run["steps"] if not s["passed_gate"]]
            if any(s["agent"] == "risk_checker" for s in failed_steps):
                run["fail_category"] = "rejected"
            elif any(s["step_id"] in ("evaluate", "critique", "critique_deep") for s in failed_steps):
                run["fail_category"] = "filtered"
            else:
                run["fail_category"] = "error"

        result = list(runs_map.values())
        if len(result) > limit:
            result = result[:limit]
        return result

    # --- Equity snapshots ---

    async def insert_equity_snapshot(
        self,
        net_liquidation: Decimal,
        total_unrealized_pnl: Decimal,
        total_realized_pnl: Decimal,
        open_positions_count: int,
        total_options_exposure: Decimal,
        account_type: str = "paper",
    ):
        await self.pool.execute(
            """
            INSERT INTO equity_snapshots
                (timestamp, net_liquidation, total_unrealized_pnl, total_realized_pnl,
                 open_positions_count, total_options_exposure, account_type)
            VALUES (NOW(), $1, $2, $3, $4, $5, $6)
            ON CONFLICT (timestamp, account_type) DO NOTHING
            """,
            net_liquidation,
            total_unrealized_pnl,
            total_realized_pnl,
            open_positions_count,
            total_options_exposure,
            account_type,
        )

    async def get_equity_history(self, days: int = 30, account_type: str | None = None) -> list[dict]:
        if account_type:
            rows = await self.pool.fetch(
                """
                SELECT timestamp, net_liquidation, total_unrealized_pnl,
                       total_realized_pnl, open_positions_count, total_options_exposure,
                       account_type
                FROM equity_snapshots
                WHERE timestamp > NOW() - make_interval(days => $1)
                  AND account_type = $2
                ORDER BY timestamp ASC
                """,
                days,
                account_type,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT timestamp, net_liquidation, total_unrealized_pnl,
                       total_realized_pnl, open_positions_count, total_options_exposure,
                       account_type
                FROM equity_snapshots
                WHERE timestamp > NOW() - make_interval(days => $1)
                ORDER BY timestamp ASC
                """,
                days,
            )
        return [dict(r) for r in rows]

    # --- Dashboard queries ---

    async def get_all_positions(self, status: str | None = None, account_type: str | None = None) -> list[dict]:
        conditions = []
        params: list = []
        idx = 1
        if status:
            conditions.append(f"status = ${idx}")
            params.append(status)
            idx += 1
        if account_type:
            conditions.append(f"account_type = ${idx}")
            params.append(account_type)
            idx += 1
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = await self.pool.fetch(
            f"SELECT * FROM options_positions {where} ORDER BY opened_at DESC",
            *params,
        )
        return [dict(r) for r in rows]

    async def get_position_by_id(self, position_id: int) -> dict | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM options_positions WHERE id = $1", position_id
        )
        return dict(row) if row else None

    async def get_theses(
        self,
        ticker: str | None = None,
        status: str | None = None,
        limit: int = 50,
        account_type: str | None = None,
    ) -> list[dict]:
        conditions = []
        params: list = []
        idx = 1
        join = ""

        if ticker:
            conditions.append(f"t.ticker = ${idx}")
            params.append(ticker.upper())
            idx += 1

        if status:
            conditions.append(f"t.status = ${idx}")
            params.append(status)
            idx += 1

        if account_type:
            # Exclude theses linked to positions of a *different* account type
            join = "LEFT JOIN options_positions op ON op.id = t.outcome_position_id"
            conditions.append(
                f"(t.outcome_position_id IS NULL OR op.account_type = ${idx})"
            )
            params.append(account_type)
            idx += 1

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(limit)

        rows = await self.pool.fetch(
            f"""SELECT t.*, rs.summary AS research_summary
            FROM theses t
            LEFT JOIN research_summaries rs ON rs.run_id = t.run_id
            {join} {where}
            ORDER BY t.created_at DESC LIMIT ${idx}""",
            *params,
        )
        return [dict(r) for r in rows]

    async def get_all_recommendations(
        self, status: str | None = None, account_type: str | None = None
    ) -> list[dict]:
        conditions: list[str] = []
        params: list = []
        idx = 1
        join = ""

        if status and status != "all":
            conditions.append(f"r.status = ${idx}")
            params.append(status)
            idx += 1

        if account_type:
            # Only show recs that resulted in a position of this account type
            join = "JOIN options_positions op ON op.recommendation_id = r.id"
            conditions.append(f"op.account_type = ${idx}")
            params.append(account_type)
            idx += 1

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = await self.pool.fetch(
            f"SELECT r.* FROM trade_recommendations r {join} {where} ORDER BY r.created_at DESC",
            *params,
        )
        return [dict(r) for r in rows]

    # --- Thesis outcomes ---

    async def get_thesis_history_with_outcomes(
        self, ticker: str, limit: int = 5
    ) -> list[dict]:
        """Fetch recent theses for a ticker, including outcome columns from V016."""
        rows = await self.pool.fetch(
            """
            SELECT id, ticker, direction, thesis_text, overall_score,
                   outcome_realized_pnl, outcome_close_reason, outcome_closed_at,
                   created_at
            FROM theses
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            ticker.upper(),
            limit,
        )
        return [dict(r) for r in rows]

    async def get_thesis_id_for_position(self, position_id: int) -> int | None:
        """Walk FK chain: positions → recommendations → theses."""
        return await self.pool.fetchval(
            """
            SELECT t.id
            FROM options_positions p
            JOIN trade_recommendations r ON r.id = p.recommendation_id
            JOIN theses t ON t.id = r.thesis_id
            WHERE p.id = $1
            """,
            position_id,
        )

    async def update_thesis_outcome(
        self,
        thesis_id: int,
        realized_pnl: Decimal,
        close_reason: str,
        position_id: int,
    ):
        """Record the outcome of a thesis when its position closes."""
        await self.pool.execute(
            """
            UPDATE theses
            SET outcome_realized_pnl = $2,
                outcome_close_reason = $3,
                outcome_closed_at = NOW(),
                outcome_position_id = $4
            WHERE id = $1
            """,
            thesis_id,
            realized_pnl,
            close_reason,
            position_id,
        )

    async def get_open_positions_for_ticker(
        self, ticker: str, account_type: str | None = None
    ) -> list[dict]:
        """Get all open positions for a specific ticker."""
        if account_type:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE ticker = $1 AND status = 'open' AND account_type = $2
                ORDER BY opened_at ASC
                """,
                ticker.upper(),
                account_type,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT * FROM options_positions
                WHERE ticker = $1 AND status = 'open'
                ORDER BY opened_at ASC
                """,
                ticker.upper(),
            )
        return [dict(r) for r in rows]

    async def save_position_review(
        self,
        run_id: int,
        position_id: int,
        review_type: str,
        review_data: dict,
    ) -> int:
        """Persist a position review to the position_reviews table."""
        return await self.pool.fetchval(
            """
            INSERT INTO position_reviews
                (run_id, position_id, review_type, thesis_still_valid,
                 pnl_pct, recommended_action, reasoning)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id
            """,
            run_id,
            position_id,
            review_type,
            review_data.get("thesis_still_valid"),
            review_data.get("pnl_pct"),
            review_data.get("recommended_action"),
            review_data.get("reasoning"),
        )

    async def get_thesis_for_position(self, position_id: int) -> dict | None:
        """Walk FK chain: positions → recommendations → theses. Returns full thesis row."""
        row = await self.pool.fetchrow(
            """
            SELECT t.*
            FROM options_positions p
            JOIN trade_recommendations r ON r.id = p.recommendation_id
            JOIN theses t ON t.id = r.thesis_id
            WHERE p.id = $1
            """,
            position_id,
        )
        return dict(row) if row else None

    async def update_review_execution(
        self,
        review_id: int,
        status: str,
        executed_quantity: int | None = None,
        executed_pnl: object = None,
    ) -> None:
        """Mark a position review as executed with timestamp, status, quantity, and P&L."""
        await self.pool.execute(
            """
            UPDATE position_reviews
            SET executed_at = NOW(), executed_status = $2,
                executed_quantity = $3, executed_pnl = $4
            WHERE id = $1
            """,
            review_id,
            status,
            executed_quantity,
            float(executed_pnl) if executed_pnl is not None else None,
        )

    async def get_deferred_reviews(self) -> list[dict]:
        """Get reviews that were deferred until market open."""
        rows = await self.pool.fetch(
            """
            SELECT pr.*, p.status AS position_status
            FROM position_reviews pr
            JOIN options_positions p ON p.id = pr.position_id
            WHERE pr.executed_status = 'deferred'
              AND p.status = 'open'
              AND pr.created_at > NOW() - INTERVAL '1 day'
            ORDER BY pr.created_at ASC
            """
        )
        return [dict(r) for r in rows]

    async def get_recent_reviews(self, position_id: int, limit: int = 5) -> list[dict]:
        """Get recent position reviews for trend tracking."""
        rows = await self.pool.fetch(
            """
            SELECT * FROM position_reviews
            WHERE position_id = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            position_id,
            limit,
        )
        return [dict(r) for r in rows]

    async def get_review_pnl_stats(self, position_id: int) -> dict:
        """Get P&L stats from review history: peak, trend, consecutive holds."""
        rows = await self.pool.fetch(
            """
            SELECT pnl_pct, recommended_action, created_at
            FROM position_reviews
            WHERE position_id = $1
            ORDER BY created_at ASC
            """,
            position_id,
        )
        if not rows:
            return {
                "peak_pnl_pct": None,
                "current_pnl_pct": None,
                "drawdown_from_peak": None,
                "consecutive_holds": 0,
                "total_reviews": 0,
                "pnl_trend": [],
            }

        pnl_values = [r["pnl_pct"] for r in rows if r["pnl_pct"] is not None]
        actions = [r["recommended_action"] for r in rows]

        peak_pnl = max(pnl_values) if pnl_values else None
        current_pnl = pnl_values[-1] if pnl_values else None
        drawdown = None
        if peak_pnl is not None and current_pnl is not None:
            drawdown = round(max(0, peak_pnl - current_pnl), 1)

        # Count consecutive holds from the end
        consecutive_holds = 0
        for action in reversed(actions):
            if action == "hold":
                consecutive_holds += 1
            else:
                break

        # Last 5 P&L values for trend display
        pnl_trend = [
            {"pnl_pct": round(r["pnl_pct"], 1), "date": r["created_at"].strftime("%m/%d")}
            for r in rows
            if r["pnl_pct"] is not None
        ][-5:]

        return {
            "peak_pnl_pct": round(peak_pnl, 1) if peak_pnl is not None else None,
            "current_pnl_pct": round(current_pnl, 1) if current_pnl is not None else None,
            "drawdown_from_peak": drawdown,
            "consecutive_holds": consecutive_holds,
            "total_reviews": len(rows),
            "pnl_trend": pnl_trend,
        }

    async def get_position_research_chain(self, position_id: int) -> dict | None:
        """Return the full research chain for a position: position → rec → thesis → research + reviews."""
        pos = await self.get_position_by_id(position_id)
        if not pos:
            return None

        rec = None
        thesis = None
        research_summary = None

        if pos.get("recommendation_id"):
            row = await self.pool.fetchrow(
                "SELECT * FROM trade_recommendations WHERE id = $1",
                pos["recommendation_id"],
            )
            if row:
                rec = dict(row)
                # Parse JSON fields on recommendation
                for key in ("exit_targets", "risk_verification"):
                    if isinstance(rec.get(key), str):
                        try:
                            rec[key] = json.loads(rec[key])
                        except (json.JSONDecodeError, TypeError):
                            pass

            if rec and rec.get("thesis_id"):
                row = await self.pool.fetchrow(
                    "SELECT * FROM theses WHERE id = $1", rec["thesis_id"]
                )
                if row:
                    thesis = dict(row)

                # Research summary from the same run as the thesis
                if thesis and thesis.get("run_id"):
                    row = await self.pool.fetchrow(
                        "SELECT * FROM research_summaries WHERE run_id = $1",
                        thesis["run_id"],
                    )
                    if row:
                        research_summary = dict(row)

        reviews = await self.pool.fetch(
            """
            SELECT pr.*, rs.summary AS review_research
            FROM position_reviews pr
            LEFT JOIN research_summaries rs ON rs.run_id = pr.run_id
            WHERE pr.position_id = $1
            ORDER BY pr.created_at ASC
            """,
            position_id,
        )

        return {
            "position": pos,
            "recommendation": rec,
            "thesis": thesis,
            "research_summary": research_summary,
            "reviews": [dict(r) for r in reviews],
        }

    async def get_add_events_for_positions(self, position_ids: list[int]) -> dict[int, list]:
        """Batch-fetch executed add-on reviews for a set of positions."""
        if not position_ids:
            return {}
        rows = await self.pool.fetch(
            """
            SELECT id, position_id, reasoning, created_at, executed_at
            FROM position_reviews
            WHERE position_id = ANY($1)
              AND recommended_action = 'add'
              AND executed_status = 'success'
            ORDER BY created_at ASC
            """,
            position_ids,
        )
        result: dict[int, list] = {}
        for r in rows:
            pid = r["position_id"]
            result.setdefault(pid, []).append(dict(r))
        return result

    async def get_reduce_events_for_positions(self, position_ids: list[int]) -> dict[int, list]:
        """Batch-fetch executed reduce reviews for a set of positions."""
        if not position_ids:
            return {}
        rows = await self.pool.fetch(
            """
            SELECT id, position_id, reasoning, created_at, executed_at,
                   executed_quantity, executed_pnl
            FROM position_reviews
            WHERE position_id = ANY($1)
              AND recommended_action IN ('reduce', 'close')
              AND executed_status = 'success'
            ORDER BY created_at ASC
            """,
            position_ids,
        )
        result: dict[int, list] = {}
        for r in rows:
            pid = r["position_id"]
            result.setdefault(pid, []).append(dict(r))
        return result

    async def get_reviews_by_ticker(
        self, ticker: str | None = None, limit: int = 50, account_type: str | None = None
    ) -> list[dict]:
        """Fetch position reviews with position context (ticker, contract info, pnl).

        Joins position_reviews → options_positions and optionally LEFT JOINs
        research_summaries for review research context.  Shows reviews for
        open positions and post-close retrospectives for closed positions.
        """
        conditions = ["(p.status = 'open' OR pr.review_type = 'postclose')"]
        params: list = []
        idx = 1

        if ticker:
            conditions.append(f"p.ticker = ${idx}")
            params.append(ticker.upper())
            idx += 1

        if account_type:
            conditions.append(f"p.account_type = ${idx}")
            params.append(account_type)
            idx += 1

        where = "WHERE " + " AND ".join(conditions)
        params.append(limit)

        rows = await self.pool.fetch(
            f"""
            SELECT pr.id, pr.run_id, pr.position_id, pr.review_type,
                   pr.thesis_still_valid, pr.recommended_action, pr.reasoning,
                   pr.executed_status, pr.executed_at, pr.created_at,
                   p.ticker, p."right", p.strike, p.expiry,
                   p.unrealized_pnl, p.quantity, p.status AS position_status,
                   rs.summary AS review_research
            FROM position_reviews pr
            JOIN options_positions p ON p.id = pr.position_id
            LEFT JOIN research_summaries rs ON rs.run_id = pr.run_id
            {where}
            ORDER BY pr.created_at DESC
            LIMIT ${idx}
            """,
            *params,
        )
        return [dict(r) for r in rows]

    # --- Agent reflections ---

    async def save_agent_reflection(
        self,
        thesis_id: int,
        agent_role: str,
        reflection: str,
        outcome_pnl: float,
        outcome_direction: str,
    ) -> int:
        return await self.pool.fetchval(
            """
            INSERT INTO agent_reflections
                (thesis_id, agent_role, reflection, outcome_pnl, outcome_direction)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
            """,
            thesis_id,
            agent_role,
            reflection,
            outcome_pnl,
            outcome_direction,
        )

    async def get_agent_reflections(
        self, agent_role: str, ticker: str | None = None, limit: int = 10
    ) -> list[dict]:
        """Get recent reflections for an agent role, optionally filtered by ticker."""
        if ticker:
            rows = await self.pool.fetch(
                """
                SELECT ar.*, t.ticker
                FROM agent_reflections ar
                JOIN theses t ON t.id = ar.thesis_id
                WHERE ar.agent_role = $1 AND t.ticker = $2
                ORDER BY ar.created_at DESC
                LIMIT $3
                """,
                agent_role,
                ticker.upper(),
                limit,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT ar.*, t.ticker
                FROM agent_reflections ar
                JOIN theses t ON t.id = ar.thesis_id
                WHERE ar.agent_role = $1
                ORDER BY ar.created_at DESC
                LIMIT $2
                """,
                agent_role,
                limit,
            )
        return [dict(r) for r in rows]

    async def get_all_reflections(self, role: str | None = None, limit: int = 30) -> list[dict]:
        """Get recent reflections across all roles (dashboard endpoint)."""
        if role:
            rows = await self.pool.fetch(
                """
                SELECT ar.*, t.ticker
                FROM agent_reflections ar
                JOIN theses t ON t.id = ar.thesis_id
                WHERE ar.agent_role = $1
                ORDER BY ar.created_at DESC
                LIMIT $2
                """,
                role,
                limit,
            )
        else:
            rows = await self.pool.fetch(
                """
                SELECT ar.*, t.ticker
                FROM agent_reflections ar
                JOIN theses t ON t.id = ar.thesis_id
                ORDER BY ar.created_at DESC
                LIMIT $1
                """,
                limit,
            )
        return [dict(r) for r in rows]

    async def get_reflection_count(self) -> int:
        """Get total number of agent reflections."""
        val = await self.pool.fetchval("SELECT COUNT(*) FROM agent_reflections")
        return int(val) if val else 0

    async def has_reflections_for_thesis(self, thesis_id: int) -> bool:
        val = await self.pool.fetchval(
            "SELECT EXISTS(SELECT 1 FROM agent_reflections WHERE thesis_id = $1)",
            thesis_id,
        )
        return bool(val)

    async def get_thesis_run_id(self, thesis_id: int) -> int | None:
        """Get the workflow run_id for a thesis."""
        return await self.pool.fetchval(
            "SELECT run_id FROM theses WHERE id = $1", thesis_id
        )

    async def get_step_output(self, run_id: int, step_id: str) -> str | None:
        """Get the output JSON string from a passing step log."""
        row = await self.pool.fetchrow(
            """
            SELECT output FROM workflow_step_logs
            WHERE run_id = $1 AND step_id = $2 AND passed_gate = TRUE
            ORDER BY attempt DESC LIMIT 1
            """,
            run_id,
            step_id,
        )
        if not row or not row["output"]:
            return None
        val = row["output"]
        if isinstance(val, str):
            return val
        import json as _json
        return _json.dumps(val, default=str)

    # --- Trending OI ---

    async def save_trending_oi_snapshot(self, snapshot: dict):
        """Persist a trending OI snapshot to the trending_oi_snapshots table."""
        import datetime as _dt

        expiry = snapshot["expiry"]
        if isinstance(expiry, str):
            expiry = _dt.date.fromisoformat(expiry)

        await self.pool.execute(
            """
            INSERT INTO trending_oi_snapshots
                (timestamp, ticker, expiry, underlying_price, atm_strike,
                 total_call_oi, total_put_oi, call_oi_change, put_oi_change,
                 difference, net_pcr, sentiment, reversal_detected, shrink_streak,
                 strike_detail)
            VALUES (NOW(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            snapshot["ticker"],
            expiry,
            float(snapshot["underlying_price"]),
            float(snapshot["atm_strike"]),
            snapshot["total_call_oi"],
            snapshot["total_put_oi"],
            snapshot.get("call_oi_change"),
            snapshot.get("put_oi_change"),
            snapshot.get("difference"),
            float(snapshot["net_pcr"]) if snapshot.get("net_pcr") is not None else None,
            snapshot["sentiment"],
            snapshot.get("reversal_detected", False),
            snapshot.get("shrink_streak", 0),
            json.dumps(snapshot.get("strike_detail"), default=str),
        )

    async def get_trending_oi_history(
        self, ticker: str, limit: int = 10, hours: int = 24
    ) -> list[dict]:
        """Fetch recent trending OI snapshots for a ticker.

        Returns most recent first, used for computing OI changes and reversals.
        """
        rows = await self.pool.fetch(
            """
            SELECT timestamp, ticker, expiry, underlying_price, atm_strike,
                   total_call_oi, total_put_oi, call_oi_change, put_oi_change,
                   difference, net_pcr, sentiment, reversal_detected, shrink_streak,
                   strike_detail
            FROM trending_oi_snapshots
            WHERE ticker = $1
              AND timestamp > NOW() - make_interval(hours => $2)
            ORDER BY timestamp DESC
            LIMIT $3
            """,
            ticker.upper(),
            hours,
            limit,
        )
        results = []
        for r in rows:
            d = dict(r)
            # Parse JSONB strike_detail
            if isinstance(d.get("strike_detail"), str):
                try:
                    d["strike_detail"] = json.loads(d["strike_detail"])
                except (json.JSONDecodeError, TypeError):
                    d["strike_detail"] = []
            results.append(d)
        return results

    async def get_trending_oi_latest(self, ticker: str) -> dict | None:
        """Get the most recent trending OI snapshot for a ticker."""
        snapshots = await self.get_trending_oi_history(ticker, limit=1)
        return snapshots[0] if snapshots else None

    async def get_trending_oi_for_dashboard(
        self, ticker: str, hours: int = 8
    ) -> list[dict]:
        """Fetch trending OI time series for dashboard charting.

        Returns chronological order (oldest first) for line chart rendering.
        """
        rows = await self.pool.fetch(
            """
            SELECT timestamp, total_call_oi, total_put_oi,
                   call_oi_change, put_oi_change, difference,
                   net_pcr, sentiment, reversal_detected
            FROM trending_oi_snapshots
            WHERE ticker = $1
              AND timestamp > NOW() - make_interval(hours => $2)
            ORDER BY timestamp ASC
            """,
            ticker.upper(),
            hours,
        )
        return [dict(r) for r in rows]

    async def get_research_memory_stats(self) -> dict:
        """Get aggregate stats about the research memory / feedback loop."""
        row = await self.pool.fetchrow(
            """
            SELECT
                (SELECT COUNT(*) FROM research_summaries) AS total_research,
                (SELECT COUNT(*) FROM theses) AS total_theses,
                (SELECT COUNT(*) FROM theses WHERE outcome_realized_pnl IS NOT NULL) AS theses_with_outcome,
                (SELECT COUNT(*) FROM theses WHERE outcome_realized_pnl > 0) AS winning_theses,
                (SELECT COUNT(*) FROM theses WHERE outcome_realized_pnl <= 0) AS losing_theses,
                (SELECT COALESCE(SUM(outcome_realized_pnl), 0) FROM theses WHERE outcome_realized_pnl IS NOT NULL) AS total_outcome_pnl,
                (SELECT COUNT(DISTINCT ticker) FROM theses) AS tickers_analyzed,
                (SELECT COUNT(*) FROM trade_recommendations) AS total_recommendations,
                (SELECT COUNT(*) FROM trade_recommendations WHERE status = 'approved') AS approved_recommendations,
                (SELECT COUNT(*) FROM trade_recommendations WHERE status = 'filled') AS filled_recommendations
            """
        )
        return dict(row) if row else {}
