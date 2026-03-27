"""Trending OI endpoints — ATM +/- 7 strikes positioning data."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from dashboard.auth import verify_token
from dashboard.serialization import serialize_row

router = APIRouter(prefix="/api", tags=["trending"], dependencies=[Depends(verify_token)])


@router.get("/trending-oi/{ticker}")
async def trending_oi_for_ticker(
    request: Request,
    ticker: str,
    hours: int = Query(default=8, ge=1, le=72),
):
    """Get trending OI time series for a ticker.

    Returns chronological snapshots for charting, plus the latest snapshot
    with current sentiment and reversal status.
    """
    db = request.app.state.db
    snapshots = await db.get_trending_oi_for_dashboard(ticker.upper(), hours=hours)
    latest = await db.get_trending_oi_latest(ticker.upper())

    return {
        "ticker": ticker.upper(),
        "snapshots": [serialize_row(s, parse_json=True) for s in snapshots],
        "latest": serialize_row(latest, parse_json=True) if latest else None,
    }
