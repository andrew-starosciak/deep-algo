# Small Account Go-Live Plan ($2,500 Bankroll)

## Problem

The system is validated on a ~$1M IB paper account where 0.5-2% sizing gives $5k-$20k per position (5-136 contracts). With a $2.5k real account, the same percentages produce $12-$50 — not enough for a single options contract.

**Minimum viable position**: 1 contract x 100 shares x premium. Typical premiums on our watchlist tickers:

| Ticker | Typical Premium | Cost per Contract |
|--------|----------------|-------------------|
| GOOG   | $5-10          | $500-$1,000       |
| NVDA   | $5-8           | $500-$800         |
| AMZN   | $15-20         | $1,500-$2,000     |
| MSFT   | $15-18         | $1,500-$1,800     |
| TSLA   | $20-40         | $2,000-$4,000     |

With $2.5k, we can hold 1-3 positions depending on the underlying.

## Go-Live Validation Gate

Before switching to real money, the paper system must demonstrate:

- [ ] 200+ paper trades completed
- [ ] Positive realized P&L over rolling 30-day window
- [ ] Win rate >52% on closed trades (binomial p < 0.10)
- [ ] No single loss exceeding hard stop threshold
- [ ] Thesis quality feedback loop showing improvement over time
- [ ] All stop/target rules firing correctly (PT1, PT2, hard stop, time stop)

## Config Changes for $2.5k Account

### ManagerConfig (python/ib/types.py)

```python
# Paper ($1M)                    # Live ($2.5k)
max_allocation_pct = 10%    -->  max_allocation_pct = 70%
add_size_pct = 2%           -->  add_size_pct = 30%
# hard_stop_pct, profit targets: keep the same (percentage-based, scale-independent)
```

### Risk Checker (python/agents/risk_checker.py)

Update the system prompt constraints:

```
# Paper                          # Live ($2.5k)
max 2% per trade            -->  max 40% per trade
max 10% total allocation    -->  max 70% total allocation
max 3 correlated positions  -->  max 2 correlated positions
```

### Recommendation Schema (python/schemas/recommendation.py)

```python
# Paper                          # Live
position_size_pct: le=2.0   -->  position_size_pct: le=40.0
```

### Position Sizing Logic (python/openclaw/scheduler.py + cli.py + discord_bot.py)

Add a minimum position floor:

```python
position_size_usd = verification.position_size_pct * equity / Decimal("100")
position_size_usd = max(position_size_usd, Decimal("400"))  # at least 1 cheap contract
```

### Contract Selection

Prefer contracts the account can actually afford:

- Filter: `entry_price_high * 100 <= account_equity * 0.40` (single position can't exceed 40%)
- Prefer: premiums in $3-$15 range (affordable but not garbage)
- Avoid: deep ITM or high-premium contracts that would consume the entire account

## Operational Strategy

### Concentration Model (1-3 positions)

With $2.5k, diversification is not viable. The strategy shifts to:

1. **1-2 positions max** at any time
2. **High conviction only** — raise the thesis overall_score gate from current level
3. **Single contract per position** — no partial close (PT1 sell-half doesn't work with qty=1)
4. **Wider stop** — consider adjusting hard_stop_pct since 1 contract can't be scaled out

### PT1 with Quantity = 1

When quantity is 1, the current PT1 logic (`quantity > 1` guard) already skips the sell-half. Only PT2 (+100% close all) fires. This is correct behavior for a small account — let winners run to PT2.

### Add-On Reviews

Review "add" actions won't work well at this scale — adding to a 1-contract position means buying another contract, potentially doubling exposure. Consider:
- Disable "add" action in review prompt for small accounts
- Or: only allow "add" if total exposure stays under 70%

## Files to Modify

| File | Change |
|------|--------|
| `python/ib/types.py` | `ManagerConfig` defaults for small account |
| `python/agents/risk_checker.py` | System prompt: raise per-trade and total caps |
| `python/schemas/recommendation.py` | Raise `position_size_pct` upper bound |
| `python/schemas/risk.py` | Match new sizing limits |
| `python/openclaw/scheduler.py` | Add min position floor |
| `python/openclaw/cli.py` | Same min position floor |
| `python/openclaw/discord_bot.py` | Same min position floor |
| `python/prompts/risk_verification.md` | Update prompt with small-account rules |

## Option: Paper Trade at $2.5k First

IB allows resetting paper account equity. Before going live:

1. Reset paper account to $2.5k
2. Apply all config changes above
3. Run for 2-4 weeks to validate the system works at small scale
4. Verify: positions open correctly, stops fire, no allocation errors
5. Then switch to live account

This is the recommended path — validates the exact config that will run with real money.
