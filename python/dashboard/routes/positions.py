"""Position endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from dashboard.auth import verify_token
from dashboard.serialization import serialize_row

router = APIRouter(prefix="/api", tags=["positions"], dependencies=[Depends(verify_token)])


@router.get("/positions")
async def list_positions(
    request: Request,
    status: Literal["open", "closed", "all"] = "open",
    account: str | None = Query(default=None),
):
    db = request.app.state.db
    s = status if status != "all" else None
    acct = account if account and account != "all" else None
    rows = await db.get_all_positions(status=s, account_type=acct)
    positions = [serialize_row(r) for r in rows]

    # Attach add-on and reduce events to each position
    ids = [r["id"] for r in rows]
    add_events = await db.get_add_events_for_positions(ids)
    reduce_events = await db.get_reduce_events_for_positions(ids)
    for p in positions:
        pid = p["id"]
        p["add_events"] = [serialize_row(e) for e in add_events.get(pid, [])]
        p["reduce_events"] = [serialize_row(e) for e in reduce_events.get(pid, [])]

    return {"count": len(positions), "positions": positions}


@router.get("/positions/{position_id}")
async def get_position(request: Request, position_id: int):
    db = request.app.state.db
    row = await db.get_position_by_id(position_id)
    if not row:
        raise HTTPException(status_code=404, detail="Position not found")
    return serialize_row(row)


@router.get("/positions/{position_id}/research")
async def get_position_research(request: Request, position_id: int):
    db = request.app.state.db
    chain = await db.get_position_research_chain(position_id)
    if not chain:
        raise HTTPException(status_code=404, detail="Position not found")
    return {
        "position": serialize_row(chain["position"], parse_json=True),
        "recommendation": serialize_row(chain["recommendation"], parse_json=True) if chain["recommendation"] else None,
        "thesis": serialize_row(chain["thesis"], parse_json=True) if chain["thesis"] else None,
        "research_summary": serialize_row(chain["research_summary"], parse_json=True) if chain["research_summary"] else None,
        "reviews": [serialize_row(r, parse_json=True) for r in chain["reviews"]],
    }
