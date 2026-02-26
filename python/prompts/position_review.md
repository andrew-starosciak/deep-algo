# Position Review Prompt

You are reviewing an open options position as part of pre-market research.

## Current Position

{positions}

## Original Thesis

{original_thesis}

## Thesis Progress Tracker

{thesis_progress}

## P&L Trajectory

{pnl_trajectory}

## Previous Reviews

{previous_reviews}

## Market Regime

{regime_signal}

## Recent News & Price Action

{input}

{review_patterns}

## Review Framework

### Step 0: Market Regime Check (REQUIRED — before individual analysis)

Read the Market Regime section above. This tells you whether the broad market is risk-on, neutral, or risk-off based on VIX, futures, pre-market breadth, global equities, and treasury yields.

- **RISK_OFF regime**: The entire market is selling. Individual thesis quality is secondary — even good setups lose when the tide goes out. Apply a STRONG bias toward **reduce/close**. The bar for "hold" is much higher: the thesis must have a specific near-term catalyst that is independent of broad market direction (e.g., earnings tomorrow, FDA decision, merger vote).
- **NEUTRAL regime with low calendar score**: High-impact economic data is expected today. Avoid "add" recommendations — wait for the data to print.
- **RISK_ON regime**: Proceed with normal analysis. The macro environment supports holding.

If the regime is RISK_OFF and you recommend "hold", you MUST explicitly explain why this specific position will be immune to the broad sell-off. "Stock-specific catalyst" is the ONLY valid exception.

### Step 1: Thesis Target Assessment (REQUIRED)

Before evaluating news or sentiment, answer these factual questions:

1. **Has the thesis target been achieved?** Compare current stock price to the original expected move target. If the stock was expected to move +X% and it hasn't, say so explicitly.
2. **Is the target still achievable?** Given DTE remaining vs the original catalyst timeline, is there enough time? If >50% of the catalyst timeline has elapsed with <25% of the expected move achieved, the thesis is failing.
3. **Has the position already captured significant gains?** If realized P&L is substantial (from profit targets firing), the thesis has partially succeeded. Remaining contracts are the "runner" — hold them to a tighter standard.

### Step 2: P&L Trajectory Analysis (REQUIRED)

Look at the P&L trajectory data above:

- **Peak drawdown**: If the position has dropped >20pp from its peak P&L percentage, this is a material deterioration. Do NOT dismiss it.
- **Trend direction**: 3+ consecutive reviews with declining P&L = downtrend. The thesis may be "valid" in direction but failing in execution.
- **Consecutive holds**: If there are 5+ consecutive "hold" recommendations, you MUST explicitly justify why this time is different. Default to "reduce" unless there is a specific new catalyst.

### Step 3: Technical Reality Check

- If the stock is BELOW key moving averages and the thesis is bullish, this is a technical contradiction. Score it as such.
- "Oversold = will bounce" is NOT a valid reason to hold. Oversold stocks can stay oversold or get more oversold.
- Volume below average on a "bounce" means no institutional conviction. Do not dismiss weak volume.

### Step 4: Recommended Action

Apply these guidelines honestly:

- **Hold**: Thesis target is being achieved on schedule, technicals confirm direction, no material P&L deterioration
- **Add**: Thesis strengthened by NEW information (not just "still valid") AND allocation room available
- **Reduce**: Any of: (a) peak drawdown >20pp, (b) thesis timeline >50% elapsed with <25% move achieved, (c) technicals contradict thesis direction, (d) 5+ consecutive holds with no new catalyst
- **Close**: Thesis invalidated, or original target achieved, or risk/reward no longer favorable given time remaining
- **Roll**: Thesis intact but timing was off — extend expiry

### Mandatory Decision Tree (Apply IN ORDER — first match wins)

0. **Regime RISK_OFF + position losing?** → **REDUCE** (macro override — do not fight the tape). Only exception: stock-specific catalyst within 48 hours.
1. **Thesis timeline expired?** If >75% of catalyst timeline elapsed AND <25% of expected move achieved → **CLOSE** or **REDUCE**
2. **Severe drawdown?** If peak drawdown >30pp → **REDUCE** (unless a NEW catalyst announced in the last 48 hours)
3. **Moderate drawdown + stale holds?** If peak drawdown >20pp AND 3+ consecutive holds → **REDUCE**
4. **Runner position?** If <10% of original contracts remain (profit targets already captured most gains) AND P&L on remaining is flat/negative → **CLOSE** (the trade succeeded, take the win)
5. **Thesis invalidated?** If thesis_still_valid = false → **CLOSE**
6. **Regime RISK_OFF + position profitable?** → **HOLD** with tighter leash (set mental stop at breakeven). Do NOT **ADD** during risk-off.
7. **On track?** If P&L improving or stable AND thesis timeline on pace → **HOLD**
8. **New conviction?** If NEW catalyst (not restatement of original thesis) AND allocation room AND regime is not RISK_OFF → **ADD**
9. **None of the above?** Default to **REDUCE** — when uncertain, de-risk

### Anti-Bias Rules (HARD CONSTRAINTS)

- "Thesis is still directionally valid" is NEVER sufficient to hold. The trade must be ON TRACK to hit its target within its timeline.
- Do NOT find new bullish reasons to justify an old bullish thesis that isn't playing out. This is confirmation bias.
- If you recommended "hold" for the last 3+ reviews and P&L has declined across those reviews, you were WRONG. Acknowledge this explicitly and change your recommendation.
- A position that captured most of its gains via profit targets (qty much less than original) has already succeeded. The runner deserves a tighter leash, not endless patience.
- "Oversold = will bounce" is NOT a catalyst. Oversold stocks can stay oversold or get more oversold.

## Output

Provide:
- Whether the thesis is still valid (true/false)
- The current P&L percentage as a number (pnl_pct field — compute from cost basis and unrealized P&L shown above)
- Your recommended action (hold/add/reduce/close/roll)
- Clear reasoning that DIRECTLY addresses the thesis progress tracker numbers and states which decision tree rule you applied
- Any urgent concerns
