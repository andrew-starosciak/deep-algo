"""Tests for PositionManager with mocked DB and IB client.

Covers: tick cycle, recommendation execution, allocation rejection,
hard stop, time stop, profit target 1 (partial), profit target 2 (full),
zero-quote rejection, notifier integration, and position sync.
"""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, call

import pytest

from ib.position_manager import PositionManager
from ib.types import AccountSummary, CloseReason, Fill, IBPortfolioItem, ManagerConfig, OptionQuote, OptionsPosition

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_quote(mid: Decimal) -> OptionQuote:
    spread = mid * Decimal("0.05")
    return OptionQuote(
        bid=mid - spread, ask=mid + spread, last=mid, mid=mid,
        volume=100, open_interest=500,
    )


def _make_fill(side: str, qty: int, price: Decimal, order_id: int = 1) -> Fill:
    return Fill(
        order_id=order_id, symbol="NVDA", side=side, quantity=qty,
        avg_fill_price=price, commission=Decimal("0.65") * qty,
        filled_at=_dt.datetime.now(_dt.UTC),
    )


def _make_rec(
    rec_id: int = 1,
    ticker: str = "NVDA",
    strike: Decimal = Decimal("140"),
    position_size_usd: Decimal = Decimal("2000"),
) -> dict:
    return {
        "id": rec_id,
        "ticker": ticker,
        "right": "call",
        "strike": strike,
        "expiry": _dt.date.today() + _dt.timedelta(days=30),
        "entry_price_low": Decimal("8.00"),
        "entry_price_high": Decimal("10.00"),
        "position_size_usd": position_size_usd,
    }


def _make_position(
    pos_id: int = 1,
    ticker: str = "NVDA",
    pnl: Decimal = Decimal("0"),
    cost_basis: Decimal = Decimal("1800"),
    quantity: int = 2,
    avg_fill_price: Decimal = Decimal("9.00"),
    dte_days: int = 30,
    ib_con_id: int | None = None,
) -> dict:
    """Return a position dict as it would come from the DB."""
    return {
        "id": pos_id,
        "recommendation_id": 1,
        "ticker": ticker,
        "right": "call",
        "strike": Decimal("140"),
        "expiry": _dt.date.today() + _dt.timedelta(days=dte_days),
        "quantity": quantity,
        "avg_fill_price": avg_fill_price,
        "current_price": avg_fill_price,
        "cost_basis": cost_basis,
        "unrealized_pnl": pnl,
        "realized_pnl": Decimal("0"),
        "status": "open",
        "ib_con_id": ib_con_id,
        "opened_at": _dt.datetime.now(_dt.UTC),
    }


def _make_ib_portfolio_item(
    con_id: int = 12345,
    symbol: str = "NVDA",
    right: str = "call",
    strike: Decimal = Decimal("140"),
    position: int = 2,
    avg_cost: Decimal = Decimal("9.00"),
    market_price: Decimal = Decimal("10.00"),
    unrealized_pnl: Decimal = Decimal("200"),
) -> IBPortfolioItem:
    return IBPortfolioItem(
        con_id=con_id,
        symbol=symbol,
        sec_type="OPT",
        right=right,
        strike=strike,
        expiry=_dt.date.today() + _dt.timedelta(days=30),
        position=position,
        avg_cost=avg_cost,
        market_price=market_price,
        market_value=market_price * position * 100,
        unrealized_pnl=unrealized_pnl,
        realized_pnl=Decimal("0"),
        account="U1234567",
    )


@pytest.fixture
def mock_db():
    db = AsyncMock()
    db.get_approved_recommendations.return_value = []
    db.get_open_positions.return_value = []
    db.get_total_options_exposure.return_value = Decimal("0")
    db.insert_position.return_value = 1
    return db


@pytest.fixture
def mock_ib():
    ib = AsyncMock()
    ib.account_summary.return_value = AccountSummary(
        net_liquidation=Decimal("200000"),
        buying_power=Decimal("800000"),
        available_funds=Decimal("200000"),
    )
    ib.portfolio.return_value = []
    # is_connected is a sync method on the real IBClient — must not be async
    ib.is_connected = Mock(return_value=True)
    return ib


@pytest.fixture
def config():
    return ManagerConfig()


@pytest.fixture
def manager(mock_db, mock_ib, config):
    return PositionManager(db=mock_db, ib_client=mock_ib, config=config)


# ---------------------------------------------------------------------------
# Tick cycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tick_empty_db(manager, mock_db):
    """Tick with no approved recs and no open positions is a no-op."""
    await manager._tick()

    mock_db.get_approved_recommendations.assert_awaited_once()
    # get_open_positions called twice: once by _sync_positions, once by _tick
    assert mock_db.get_open_positions.await_count == 2
    mock_db.insert_position.assert_not_awaited()
    mock_db.close_position.assert_not_awaited()


# ---------------------------------------------------------------------------
# Recommendation execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execute_recommendation_success(manager, mock_db, mock_ib):
    """Happy path: approved rec → quote → order → position inserted → status filled."""
    rec = _make_rec()
    mock_db.get_approved_recommendations.return_value = [rec]

    mid = Decimal("9.00")
    mock_ib.get_option_quote.return_value = _make_quote(mid)
    mock_ib.place_order.return_value = _make_fill("BUY", 2, mid)

    await manager._tick()

    # Status transitions: executing → filled
    assert mock_db.update_recommendation_status.await_count == 2
    calls = mock_db.update_recommendation_status.await_args_list
    assert calls[0] == call(1, "executing")
    assert calls[1] == call(1, "filled")

    # Position inserted with correct values
    mock_db.insert_position.assert_awaited_once()
    pos = mock_db.insert_position.await_args[0][0]
    assert pos["ticker"] == "NVDA"
    assert pos["quantity"] == 2
    assert pos["avg_fill_price"] == mid
    assert pos["cost_basis"] == mid * 2 * 100  # 9.00 * 2 * 100 = 1800


@pytest.mark.asyncio
async def test_execute_recommendation_allocation_rejected(manager, mock_db, mock_ib):
    """Rec rejected when allocation limit would be exceeded."""
    rec = _make_rec(position_size_usd=Decimal("15000"))
    mock_db.get_approved_recommendations.return_value = [rec]
    # Current exposure already at $8000, new $15000 → $23000 > $20000 (10% of $200k)
    mock_db.get_total_options_exposure.return_value = Decimal("8000")

    await manager._tick()

    # Should be marked failed, not filled
    calls = mock_db.update_recommendation_status.await_args_list
    assert calls[-1][0][1] == "failed"
    assert "Rejected" in calls[-1][0][2]
    mock_ib.place_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_recommendation_zero_quote(manager, mock_db, mock_ib):
    """Rec rejected when IB returns a zero mid price."""
    rec = _make_rec()
    mock_db.get_approved_recommendations.return_value = [rec]
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("0"))

    await manager._tick()

    calls = mock_db.update_recommendation_status.await_args_list
    assert calls[-1][0][1] == "failed"
    assert "Zero" in calls[-1][0][2]
    mock_ib.place_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_recommendation_order_failure(manager, mock_db, mock_ib):
    """Rec marked failed when place_order raises."""
    rec = _make_rec()
    mock_db.get_approved_recommendations.return_value = [rec]
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("9.00"))
    mock_ib.place_order.side_effect = RuntimeError("Order rejected by exchange")

    await manager._tick()

    calls = mock_db.update_recommendation_status.await_args_list
    assert calls[-1][0][1] == "failed"
    assert "Order rejected" in calls[-1][0][2]


# ---------------------------------------------------------------------------
# Hard stop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hard_stop_closes_position(manager, mock_db, mock_ib):
    """Position at -60% triggers hard stop → close all."""
    pos = _make_position(pnl=Decimal("-1080"), cost_basis=Decimal("1800"))
    mock_db.get_open_positions.return_value = [pos]

    # Quote returns a low price (doesn't matter, pnl comes from DB values
    # but _update_and_check recalculates from quote)
    new_mid = Decimal("3.60")  # 9.00 → 3.60 = -60% per contract
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)
    mock_ib.place_order.return_value = _make_fill("SELL", 2, new_mid)

    await manager._tick()

    mock_ib.place_order.assert_awaited_once()
    sell_call = mock_ib.place_order.await_args
    assert sell_call.kwargs["side"] == "SELL"
    assert sell_call.kwargs["quantity"] == 2
    assert sell_call.kwargs["order_type"] == "MKT"

    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[0] == 1  # position id
    assert close_args[1] == "stop_loss"


# ---------------------------------------------------------------------------
# Time stop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_time_stop_closes_losing_position_near_expiry(manager, mock_db, mock_ib):
    """Losing position at 5 DTE triggers time stop."""
    pos = _make_position(pnl=Decimal("-200"), cost_basis=Decimal("1800"), dte_days=5)
    mock_db.get_open_positions.return_value = [pos]

    # Quote still shows a loss
    new_mid = Decimal("8.00")  # 9.00 → 8.00 = losing
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)
    mock_ib.place_order.return_value = _make_fill("SELL", 2, new_mid)

    await manager._tick()

    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[1] == "time_stop"


@pytest.mark.asyncio
async def test_time_stop_does_not_trigger_when_profitable(manager, mock_db, mock_ib):
    """Winning position at 5 DTE should NOT trigger time stop."""
    pos = _make_position(pnl=Decimal("200"), cost_basis=Decimal("1800"), dte_days=5)
    mock_db.get_open_positions.return_value = [pos]

    new_mid = Decimal("10.00")  # 9.00 → 10.00 = profitable
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)

    await manager._tick()

    mock_db.close_position.assert_not_awaited()
    mock_db.partial_close_position.assert_not_awaited()
    mock_ib.place_order.assert_not_awaited()


# ---------------------------------------------------------------------------
# Profit targets
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_profit_target_1_partial_close(manager, mock_db, mock_ib):
    """At +60% with 4 contracts, sells half (2)."""
    pos = _make_position(
        pnl=Decimal("2160"), cost_basis=Decimal("3600"), quantity=4,
        avg_fill_price=Decimal("9.00"),
    )
    mock_db.get_open_positions.return_value = [pos]

    new_mid = Decimal("14.40")  # 9.00 → 14.40 = +60%
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)
    mock_ib.place_order.return_value = _make_fill("SELL", 2, new_mid)

    await manager._tick()

    # Should sell 2 (half of 4)
    sell_call = mock_ib.place_order.await_args
    assert sell_call.kwargs["quantity"] == 2
    assert sell_call.kwargs["side"] == "SELL"

    # Should call partial_close_position, NOT close_position
    mock_db.partial_close_position.assert_awaited_once()
    partial_args = mock_db.partial_close_position.await_args[0]
    assert partial_args[0] == 1  # position id
    assert partial_args[1] == 2  # remaining quantity
    mock_db.close_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_profit_target_2_full_close(manager, mock_db, mock_ib):
    """At +120%, closes all remaining."""
    pos = _make_position(
        pnl=Decimal("2160"), cost_basis=Decimal("1800"), quantity=2,
        avg_fill_price=Decimal("9.00"),
    )
    mock_db.get_open_positions.return_value = [pos]

    new_mid = Decimal("19.80")  # 9.00 → 19.80 = +120%
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)
    mock_ib.place_order.return_value = _make_fill("SELL", 2, new_mid)

    await manager._tick()

    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[1] == "profit_target"
    mock_db.partial_close_position.assert_not_awaited()


# ---------------------------------------------------------------------------
# Price update
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_price_update_no_action(manager, mock_db, mock_ib):
    """Position with small gain — updates price but takes no action."""
    pos = _make_position(pnl=Decimal("100"), cost_basis=Decimal("1800"))
    mock_db.get_open_positions.return_value = [pos]

    new_mid = Decimal("9.50")  # small gain, no threshold hit
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)

    await manager._tick()

    # Price should be updated in DB
    mock_db.update_position_price.assert_awaited_once()
    price_args = mock_db.update_position_price.await_args[0]
    assert price_args[0] == 1  # position id
    assert price_args[1] == new_mid

    # No close actions
    mock_db.close_position.assert_not_awaited()
    mock_db.partial_close_position.assert_not_awaited()
    mock_ib.place_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_quote_failure_skips_price_update(manager, mock_db, mock_ib):
    """If quote fails, position is not closed (uses stale values)."""
    pos = _make_position(pnl=Decimal("100"), cost_basis=Decimal("1800"))
    mock_db.get_open_positions.return_value = [pos]
    mock_ib.get_option_quote.side_effect = ValueError("No quote available")

    await manager._tick()

    mock_db.update_position_price.assert_not_awaited()
    mock_db.close_position.assert_not_awaited()
    mock_ib.place_order.assert_not_awaited()


# ---------------------------------------------------------------------------
# Notifier
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notifier_called_on_fill(mock_db, mock_ib, config):
    """Telegram notifier is called when a recommendation fills."""
    notifier = AsyncMock()
    manager = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    rec = _make_rec()
    mock_db.get_approved_recommendations.return_value = [rec]
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("9.00"))
    mock_ib.place_order.return_value = _make_fill("BUY", 2, Decimal("9.00"))

    await manager._tick()

    notifier.send.assert_awaited_once()
    msg = notifier.send.await_args[0][0]
    assert "Filled" in msg
    assert "NVDA" in msg


@pytest.mark.asyncio
async def test_notifier_called_on_close(mock_db, mock_ib, config):
    """Telegram notifier is called when a position is closed."""
    notifier = AsyncMock()
    manager = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    pos = _make_position(pnl=Decimal("-1080"), cost_basis=Decimal("1800"))
    mock_db.get_open_positions.return_value = [pos]

    new_mid = Decimal("3.60")
    mock_ib.get_option_quote.return_value = _make_quote(new_mid)
    mock_ib.place_order.return_value = _make_fill("SELL", 2, new_mid)

    await manager._tick()

    notifier.send.assert_awaited_once()
    msg = notifier.send.await_args[0][0]
    assert "Closed" in msg
    assert "stop_loss" in msg


@pytest.mark.asyncio
async def test_no_notifier_is_fine(mock_db, mock_ib, config):
    """Manager works without a notifier (notifier=None)."""
    manager = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=None)

    rec = _make_rec()
    mock_db.get_approved_recommendations.return_value = [rec]
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("9.00"))
    mock_ib.place_order.return_value = _make_fill("BUY", 2, Decimal("9.00"))

    # Should not raise
    await manager._tick()
    mock_db.update_recommendation_status.assert_awaited()


# ---------------------------------------------------------------------------
# Multiple positions in one tick
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tick_processes_multiple_positions(manager, mock_db, mock_ib):
    """Multiple open positions are each checked independently."""
    pos_ok = _make_position(pos_id=1, pnl=Decimal("100"), cost_basis=Decimal("1800"))
    pos_stop = _make_position(
        pos_id=2, ticker="AAPL", pnl=Decimal("-1080"), cost_basis=Decimal("1800"),
    )
    mock_db.get_open_positions.return_value = [pos_ok, pos_stop]

    # First position gets a healthy quote, second gets a bad one
    healthy_quote = _make_quote(Decimal("9.50"))
    losing_quote = _make_quote(Decimal("3.60"))
    mock_ib.get_option_quote.side_effect = [healthy_quote, losing_quote]
    mock_ib.place_order.return_value = _make_fill("SELL", 2, Decimal("3.60"))

    await manager._tick()

    # Only position 2 should be closed
    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[0] == 2  # position id for AAPL

    # Both positions should get price updates
    assert mock_db.update_position_price.await_count == 2


# ---------------------------------------------------------------------------
# Position sync from IB
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_discovers_new_ib_position(manager, mock_db, mock_ib):
    """IB has a position not in DB → inserted as external."""
    ib_item = _make_ib_portfolio_item(con_id=99999, symbol="AAPL")
    mock_ib.portfolio.return_value = [ib_item]
    mock_db.get_open_positions.return_value = []
    mock_db.find_position_by_contract.return_value = None

    await manager._sync_positions()

    mock_db.insert_position.assert_awaited_once()
    pos = mock_db.insert_position.await_args[0][0]
    assert pos["ticker"] == "AAPL"
    assert pos["ib_con_id"] == 99999
    assert pos["recommendation_id"] is None


@pytest.mark.asyncio
async def test_sync_updates_existing_position(manager, mock_db, mock_ib):
    """Both IB and DB have the position → price/pnl updated."""
    ib_item = _make_ib_portfolio_item(
        con_id=12345, market_price=Decimal("11.00"), unrealized_pnl=Decimal("400")
    )
    mock_ib.portfolio.return_value = [ib_item]

    db_pos = _make_position(pos_id=1, ib_con_id=12345)
    mock_db.get_open_positions.return_value = [db_pos]

    await manager._sync_positions()

    mock_db.update_position_price.assert_awaited_once_with(
        1, Decimal("11.00"), Decimal("400")
    )
    mock_db.insert_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_sync_closes_stale_position(manager, mock_db, mock_ib):
    """DB has a position with con_id, IB doesn't → marked closed."""
    mock_ib.portfolio.return_value = []

    db_pos = _make_position(pos_id=5, ib_con_id=55555)
    mock_db.get_open_positions.return_value = [db_pos]

    await manager._sync_positions()

    mock_db.close_position.assert_awaited_once_with(5, "external", Decimal("0"))


@pytest.mark.asyncio
async def test_sync_backfills_con_id(manager, mock_db, mock_ib):
    """Matched by contract details → con_id backfilled."""
    ib_item = _make_ib_portfolio_item(con_id=77777)
    mock_ib.portfolio.return_value = [ib_item]

    # No match by con_id (no positions have ib_con_id set)
    db_pos = _make_position(pos_id=3, ib_con_id=None)
    mock_db.get_open_positions.return_value = [db_pos]

    # But find_position_by_contract returns a match
    mock_db.find_position_by_contract.return_value = db_pos

    await manager._sync_positions()

    mock_db.update_position_con_id.assert_awaited_once_with(3, 77777)
    mock_db.update_position_price.assert_awaited_once()


@pytest.mark.asyncio
async def test_sync_skips_non_options(manager, mock_db, mock_ib):
    """Stocks in IB portfolio are ignored."""
    stock = IBPortfolioItem(
        con_id=11111, symbol="AAPL", sec_type="STK", position=100,
        avg_cost=Decimal("150"), market_price=Decimal("155"),
        market_value=Decimal("15500"), unrealized_pnl=Decimal("500"),
        realized_pnl=Decimal("0"), account="U1234567",
    )
    mock_ib.portfolio.return_value = [stock]
    mock_db.get_open_positions.return_value = []

    await manager._sync_positions()

    mock_db.insert_position.assert_not_awaited()
    mock_db.update_position_price.assert_not_awaited()


@pytest.mark.asyncio
async def test_sync_empty_portfolio(manager, mock_db, mock_ib):
    """Empty portfolio, no DB positions — no changes."""
    mock_ib.portfolio.return_value = []
    mock_db.get_open_positions.return_value = []

    await manager._sync_positions()

    mock_db.insert_position.assert_not_awaited()
    mock_db.update_position_price.assert_not_awaited()
    mock_db.close_position.assert_not_awaited()


# ---------------------------------------------------------------------------
# Review execution — close (TSLA scenario)
# ---------------------------------------------------------------------------


def _make_pos_obj(
    pos_id: int = 1,
    ticker: str = "TSLA",
    quantity: int = 2,
    avg_fill_price: Decimal = Decimal("9.00"),
    status: str = "open",
    recommendation_id: int | None = 1,
    dte_days: int = 30,
) -> OptionsPosition:
    """Build an OptionsPosition model for review tests."""
    cost_basis = avg_fill_price * quantity * 100
    return OptionsPosition(
        id=pos_id,
        recommendation_id=recommendation_id,
        ticker=ticker,
        right="call",
        strike=Decimal("250"),
        expiry=_dt.date.today() + _dt.timedelta(days=dte_days),
        quantity=quantity,
        avg_fill_price=avg_fill_price,
        current_price=avg_fill_price,
        cost_basis=cost_basis,
        unrealized_pnl=Decimal("0"),
        status=status,
    )


@pytest.mark.asyncio
async def test_review_close_tsla(manager, mock_db, mock_ib):
    """TSLA review says 'close' → MKT SELL all, position closed in DB."""
    pos = _make_pos_obj(ticker="TSLA", quantity=3, avg_fill_price=Decimal("12.50"))
    review = {"recommended_action": "close", "thesis_still_valid": False, "reasoning": "Thesis invalidated"}

    mock_ib.place_order.return_value = Fill(
        order_id=10, symbol="TSLA", side="SELL", quantity=3,
        avg_fill_price=Decimal("11.00"), commission=Decimal("1.95"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "success"
    assert qty == 3  # full close
    mock_ib.place_order.assert_awaited_once()
    sell_call = mock_ib.place_order.await_args
    assert sell_call.kwargs["side"] == "SELL"
    assert sell_call.kwargs["quantity"] == 3
    assert sell_call.kwargs["order_type"] == "MKT"

    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[0] == 1  # position id
    assert close_args[1] == CloseReason.REVIEW_CLOSE.value


@pytest.mark.asyncio
async def test_review_close_notifies_discord(mock_db, mock_ib, config):
    """Close review sends Discord notification."""
    notifier = AsyncMock()
    mgr = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    pos = _make_pos_obj(ticker="TSLA", quantity=2)
    review = {"recommended_action": "close"}

    mock_ib.place_order.return_value = Fill(
        order_id=10, symbol="TSLA", side="SELL", quantity=2,
        avg_fill_price=Decimal("8.00"), commission=Decimal("1.30"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    await mgr.execute_review(review, pos)

    notifier.send.assert_awaited_once()
    msg = notifier.send.await_args[0][0]
    assert "Closed" in msg
    assert "TSLA" in msg
    assert "review_close" in msg


# ---------------------------------------------------------------------------
# Review execution — reduce
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_reduce_sells_half(manager, mock_db, mock_ib):
    """Reduce with qty=4 → sells 2 (half), partial close in DB."""
    pos = _make_pos_obj(quantity=4, avg_fill_price=Decimal("10.00"))
    review = {"recommended_action": "reduce"}

    mock_ib.place_order.return_value = Fill(
        order_id=11, symbol="TSLA", side="SELL", quantity=2,
        avg_fill_price=Decimal("10.50"), commission=Decimal("1.30"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "success"
    assert qty == 2  # half of 4
    sell_call = mock_ib.place_order.await_args
    assert sell_call.kwargs["quantity"] == 2  # half of 4
    assert sell_call.kwargs["order_type"] == "MKT"

    mock_db.partial_close_position.assert_awaited_once()
    partial_args = mock_db.partial_close_position.await_args[0]
    assert partial_args[0] == 1  # position id
    assert partial_args[1] == 2  # remaining qty


@pytest.mark.asyncio
async def test_review_reduce_qty1_closes_entirely(manager, mock_db, mock_ib):
    """Reduce with qty=1 → can't halve, closes all instead."""
    pos = _make_pos_obj(quantity=1)
    review = {"recommended_action": "reduce"}

    mock_ib.place_order.return_value = Fill(
        order_id=12, symbol="TSLA", side="SELL", quantity=1,
        avg_fill_price=Decimal("9.50"), commission=Decimal("0.65"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "success"
    assert qty == 1  # full close since qty was 1
    mock_db.close_position.assert_awaited_once()
    close_args = mock_db.close_position.await_args[0]
    assert close_args[1] == CloseReason.REVIEW_REDUCE.value


# ---------------------------------------------------------------------------
# Review execution — add (AMZN scenario)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_add_amzn(manager, mock_db, mock_ib):
    """AMZN review says 'add' → BUY more of same contract, new position row."""
    pos = _make_pos_obj(
        ticker="AMZN", quantity=2, avg_fill_price=Decimal("15.00"),
        recommendation_id=5,
    )
    review = {"recommended_action": "add", "thesis_still_valid": True, "reasoning": "Strong momentum"}

    # Original recommendation had $3000 sizing
    mock_db.get_recommendation.return_value = {
        "id": 5, "position_size_usd": Decimal("3000"),
    }

    mock_ib.get_option_quote.return_value = _make_quote(Decimal("16.00"))
    mock_ib.place_order.return_value = Fill(
        order_id=20, symbol="AMZN", side="BUY", quantity=1,
        avg_fill_price=Decimal("16.80"), commission=Decimal("0.65"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "success"
    assert qty == 0  # add returns 0 for qty_sold

    # Should BUY with LMT at ask
    buy_call = mock_ib.place_order.await_args
    assert buy_call.kwargs["side"] == "BUY"
    assert buy_call.kwargs["order_type"] == "LMT"
    assert buy_call.kwargs["quantity"] == 1  # floor(3000 / (16.80 * 100)) = 1

    # New position row inserted (not merged)
    mock_db.insert_position.assert_awaited_once()
    new_pos = mock_db.insert_position.await_args[0][0]
    assert new_pos["ticker"] == "AMZN"
    assert new_pos["recommendation_id"] == 5
    assert new_pos["quantity"] == 1


@pytest.mark.asyncio
async def test_review_add_allocation_blocked(manager, mock_db, mock_ib):
    """Add blocked when allocation would be exceeded."""
    pos = _make_pos_obj(ticker="AMZN", recommendation_id=5)
    review = {"recommended_action": "add"}

    mock_db.get_recommendation.return_value = {"id": 5, "position_size_usd": Decimal("15000")}
    # Already at $8000 exposure, new $15000 → $23000 > $20000 limit
    mock_db.get_total_options_exposure.return_value = Decimal("8000")

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "failed"
    assert qty == 0
    mock_ib.place_order.assert_not_awaited()
    mock_db.insert_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_add_fallback_sizing(manager, mock_db, mock_ib):
    """Add uses 2% of equity when no original recommendation found."""
    pos = _make_pos_obj(ticker="AMZN", recommendation_id=None)
    review = {"recommended_action": "add"}

    # No recommendation to look up
    mock_db.get_recommendation.return_value = None

    mock_ib.get_option_quote.return_value = _make_quote(Decimal("5.00"))
    mock_ib.place_order.return_value = Fill(
        order_id=21, symbol="AMZN", side="BUY", quantity=7,
        avg_fill_price=Decimal("5.25"), commission=Decimal("4.55"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "success"
    assert qty == 0  # add returns 0 for qty_sold
    # 2% of $200k equity = $4000, at ask ~$5.25 → $525/contract → 7 contracts
    buy_call = mock_ib.place_order.await_args
    assert buy_call.kwargs["quantity"] == 7  # floor(4000 / (5.25 * 100))


@pytest.mark.asyncio
async def test_review_add_zero_quote(manager, mock_db, mock_ib):
    """Add fails gracefully when quote is zero."""
    pos = _make_pos_obj(ticker="AMZN", recommendation_id=5)
    review = {"recommended_action": "add"}

    mock_db.get_recommendation.return_value = {"id": 5, "position_size_usd": Decimal("3000")}
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("0"))

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "failed"
    assert qty == 0
    mock_ib.place_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_add_pending_fill(mock_db, mock_ib, config):
    """Add order submitted but not filled → success, no position inserted."""
    notifier = AsyncMock()
    mgr = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    pos = _make_pos_obj(ticker="AMZN", recommendation_id=5)
    review = {"recommended_action": "add"}

    mock_db.get_recommendation.return_value = {"id": 5, "position_size_usd": Decimal("3000")}
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("16.00"))
    mock_ib.place_order.return_value = Fill(
        order_id=22, symbol="AMZN", side="BUY", quantity=1,
        avg_fill_price=Decimal("16.80"), commission=Decimal("0"),
        filled_at=_dt.datetime.now(_dt.UTC),
        pending=True,
    )

    status, qty, pnl = await mgr.execute_review(review, pos)

    assert status == "success"
    assert qty == 0  # add returns 0 for qty_sold
    # Pending → no position inserted (sync will pick it up)
    mock_db.insert_position.assert_not_awaited()
    # Discord still notified
    notifier.send.assert_awaited_once()
    msg = notifier.send.await_args[0][0]
    assert "Submitted" in msg


# ---------------------------------------------------------------------------
# Review execution — hold, roll, unknown, closed position
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_hold_is_noop(manager, mock_db, mock_ib):
    """Hold action does nothing."""
    pos = _make_pos_obj()
    review = {"recommended_action": "hold"}

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "skipped"
    assert qty == 0
    mock_ib.place_order.assert_not_awaited()
    mock_db.close_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_roll_closes_and_reopens(mock_db, mock_ib, config):
    """Roll action closes the old position and opens a new one at further expiry."""
    notifier = AsyncMock()
    mgr = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    pos = _make_pos_obj(ticker="TSLA", quantity=2, avg_fill_price=Decimal("9.00"))
    review = {"recommended_action": "roll"}

    # Close fill (SELL old)
    close_fill = Fill(
        order_id=10, symbol="TSLA", side="SELL", quantity=2,
        avg_fill_price=Decimal("8.50"), commission=Decimal("1.30"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )
    # Open fill (BUY new)
    open_fill = Fill(
        order_id=11, symbol="TSLA", side="BUY", quantity=2,
        avg_fill_price=Decimal("10.00"), commission=Decimal("1.30"),
        filled_at=_dt.datetime.now(_dt.UTC),
        con_id=99999,
    )
    mock_ib.place_order.side_effect = [close_fill, open_fill]

    # Stock price for OTM calc and contract selection
    mock_ib.get_stock_price.return_value = Decimal("250")

    # Option chain and quote for new contract
    mock_ib.get_option_chain.return_value = {
        "expirations": [_dt.date.today() + _dt.timedelta(days=60)],
        "strikes": [245.0, 250.0, 255.0, 260.0],
    }
    mock_ib.get_option_quote.return_value = _make_quote(Decimal("10.00"))

    mock_db.get_recommendation.return_value = None

    status, qty, pnl = await mgr.execute_review(review, pos)

    assert status == "success"
    assert qty == 2  # closed 2 contracts from old position

    # Two place_order calls: SELL (close), then BUY (new)
    assert mock_ib.place_order.await_count == 2
    sell_call, buy_call = mock_ib.place_order.await_args_list
    assert sell_call.kwargs["side"] == "SELL"
    assert buy_call.kwargs["side"] == "BUY"

    # Old position closed, new position inserted
    mock_db.close_position.assert_awaited_once()
    mock_db.insert_position.assert_awaited_once()
    new_pos = mock_db.insert_position.await_args[0][0]
    assert new_pos["ticker"] == "TSLA"

    # Discord notified about the roll
    notifier.send.assert_awaited()
    roll_msgs = [c[0][0] for c in notifier.send.await_args_list]
    assert any("Roll" in m for m in roll_msgs)


@pytest.mark.asyncio
async def test_review_roll_no_contract_found(mock_db, mock_ib, config):
    """Roll closes old position but fails to find new contract — returns failed."""
    notifier = AsyncMock()
    mgr = PositionManager(db=mock_db, ib_client=mock_ib, config=config, notifier=notifier)

    pos = _make_pos_obj(ticker="TSLA", quantity=1, avg_fill_price=Decimal("9.00"))
    review = {"recommended_action": "roll"}

    # Close fill
    mock_ib.place_order.return_value = Fill(
        order_id=10, symbol="TSLA", side="SELL", quantity=1,
        avg_fill_price=Decimal("8.50"), commission=Decimal("0.65"),
        filled_at=_dt.datetime.now(_dt.UTC),
    )

    mock_ib.get_stock_price.return_value = Decimal("250")
    mock_ib.get_option_chain.return_value = {"expirations": [], "strikes": []}
    mock_db.get_recommendation.return_value = None

    status, qty, pnl = await mgr.execute_review(review, pos)

    assert status == "failed"
    # Old position was still closed
    mock_db.close_position.assert_awaited_once()


@pytest.mark.asyncio
async def test_review_skips_closed_position(manager, mock_db, mock_ib):
    """Review on a closed position is skipped."""
    pos = _make_pos_obj(status="closed")
    review = {"recommended_action": "close"}

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "skipped"
    assert qty == 0
    mock_ib.place_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_unknown_action(manager, mock_db, mock_ib):
    """Unknown action string returns skipped."""
    pos = _make_pos_obj()
    review = {"recommended_action": "yolo_all_in"}

    status, qty, pnl = await manager.execute_review(review, pos)

    assert status == "skipped"
    assert qty == 0
    mock_ib.place_order.assert_not_awaited()
