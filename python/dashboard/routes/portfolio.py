"""Portfolio overview and equity history endpoints."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request

from dashboard.auth import verify_token
from dashboard.serialization import serialize_row

router = APIRouter(prefix="/api", tags=["portfolio"], dependencies=[Depends(verify_token)])


def _dec(v) -> str:
    if v is None:
        return "0"
    return str(v)


@router.get("/portfolio")
async def portfolio_overview(
    request: Request,
    account: str | None = Query(default=None),
):
    db = request.app.state.db
    acct = account if account and account != "all" else None

    positions, total_exposure, closed_count, latest_equity = await asyncio.gather(
        db.get_open_positions(account_type=acct),
        db.get_total_options_exposure(account_type=acct),
        db.get_closed_positions_count(account_type=acct),
        db.get_latest_equity(account_type=acct),
    )

    total_unrealized = sum(Decimal(str(p.get("unrealized_pnl", 0))) for p in positions)
    total_cost = sum(Decimal(str(p.get("cost_basis", 0))) for p in positions)
    # Include realized P&L from ALL positions (open + closed) — partial closes
    # on open positions also have realized P&L
    all_realized = await db.get_total_realized_pnl_all(account_type=acct)

    calls = [p for p in positions if p.get("right") == "call"]
    puts = [p for p in positions if p.get("right") == "put"]

    return {
        "account_equity": _dec(latest_equity),
        "open_positions": len(positions),
        "closed_trades": closed_count,
        "total_unrealized_pnl": _dec(total_unrealized),
        "total_realized_pnl": _dec(all_realized),
        "total_options_exposure": _dec(total_exposure),
        "total_cost_basis": _dec(total_cost),
        "calls_count": len(calls),
        "puts_count": len(puts),
        "positions": [serialize_row(p) for p in positions],
    }


@router.get("/portfolio/history")
async def portfolio_history(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    account: str | None = Query(default=None),
):
    db = request.app.state.db
    acct = account if account and account != "all" else None
    rows = await db.get_equity_history(days=days, account_type=acct)
    return {"days": days, "snapshots": [serialize_row(r) for r in rows]}
