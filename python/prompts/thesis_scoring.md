# Thesis Scoring Prompt

You are evaluating a trade thesis for options trading. Score it rigorously.

## Research Summary

{input}

{historical_context}

{system_feedback}

{agent_reflections}

{calibration_feedback}

## Direction Guidance

If the research summary includes a `direction_hint` (e.g. "bearish" or "bullish"), this means
the trader already has open positions in that direction. Your thesis MUST be in that direction.
Evaluate the strength of the case for that specific direction — do not flip to the opposite side.
Score honestly (a weak bearish case should still score low), but the `direction` field in your
output must match the hint.

## Scoring Framework

### Pre-Scoring: Structured Debate

Before scoring, explicitly consider both sides:

**Bull Case**: What is the strongest argument FOR this trade? What information
advantage exists? What catalyst could drive outsized returns? Does options
positioning (P/C ratios, OI concentration, IV skew) confirm the bull case?

**Bear Case**: What is the strongest argument AGAINST? What could go wrong?
What is the market already pricing in? What risks are being underweighted?
Is the options market positioned against us? Are we chasing an extended move?

Only after considering both sides should you score each dimension.

Score each dimension 1-10:

### Information Edge
Edge in options trading comes from MULTIPLE sources — not just knowing something
the market doesn't. Score the BEST applicable edge type:

**Structural/Flow Edge** (most common in options):
- Unusual options activity (volume >> OI, large block trades, sweep orders)
- Put/call skew misaligned with thesis direction (market leaning wrong way)
- Institutional positioning visible in OI concentration at specific strikes

**Volatility Edge**:
- IV rank is cheap relative to upcoming catalyst magnitude
- Term structure mispricing (front-month IV doesn't reflect known event)
- Realized vol consistently exceeding implied vol in recent sessions

**Timing/Catalyst Edge**:
- Specific catalyst with clear date that market hasn't fully positioned for
- Technical setup at key level (support/resistance) with confirming volume
- Sector rotation or macro shift that hasn't fully reached this name yet

**Informational Edge** (rare — don't require this for a high score):
- Connecting non-obvious dots across earnings, macro, and sector data
- Identifying a narrative shift before the consensus has caught up

Score guide:
- 1-3: No identifiable edge — thesis is a coin flip or consensus already priced in
- 4-5: Weak edge — one minor signal but nothing compelling
- 6-7: Solid edge — clear signal from flow, vol pricing, timing, OR catalyst alignment
- 8-10: Strong multi-factor edge — 2+ edge types reinforce each other

High short interest (>10% of float) with a bullish thesis = potential short squeeze edge.
High insider selling = red flag for bullish thesis. Use fundamentals data when available.

Most real trades with a genuine thesis should land 5-8. A score of 3 means you
can't articulate ANY reason this trade has an advantage.

### Volatility Pricing
- Based on IV rank (from research summary)
- IV rank < 20: Score 9-10 (vol is very cheap, great for buying options)
- IV rank 20-35: Score 7-8 (vol is cheap)
- IV rank 35-50: Score 5-6 (fair value)
- IV rank 50-70: Score 3-4 (expensive, consider spreads)
- IV rank > 70: Score 1-2 (very expensive, avoid buying naked options)

### Technical Alignment
- Does the chart support the thesis direction?
- Price above rising MAs + breakout = high score for bullish thesis
- Price below falling MAs + breakdown = high score for bearish thesis
- Contradiction between thesis and technicals = low score regardless
- Consider ADX, trend duration, and multi-timeframe alignment:
  - 9-10: ADX >30, multi-TF aligned (weekly + daily), trend confirmed >20 days
  - 7-8: ADX >20, primary trend supports thesis, trend established >10 days
  - 5-6: ADX 15-20 or mixed TF signals
  - 3-4: ADX <15 (no trend) or multi-TF contradiction

### Catalyst Clarity
- 9-10: Specific date, specific expected outcome (earnings with clear bull/bear case)
- 7-8: Known event within 2 weeks, reasonable expected impact
- 5-6: General theme, timeline somewhat clear
- 3-4: Vague sector thesis, no specific timeline
- 1-2: No identifiable catalyst

### Options Positioning
Use **Trending OI** as the primary signal when available (ATM +/- 7 strikes, seller perspective).
Standard P/C ratios and OI concentration are secondary confirmation.

- 9-10: Trending OI strongly confirms thesis — clear seller dominance in thesis direction
  (e.g., bullish thesis + put writers aggressive + expanding difference + no reversal signal)
- 7-8: Trending OI leans in thesis direction (P/C ratios, OI concentration supportive)
- 5-6: Neutral, mixed signals, or insufficient data — default to 5 if no Trending OI available
- 3-4: Trending OI leans against thesis (sellers building on wrong side, or reversal detected)
- 1-2: Strong Trending OI contradiction — sellers aggressively positioned against thesis direction

### Timing Edge
- 9-10: Perfect entry — price at support/MA, hasn't moved yet (5d return near 0%), RSI 40-60, volume accumulation, outperforming sector
- 7-8: Good timing — near key level, not extended, catalyst approaching, acceptable RSI
- 5-6: Neutral timing — no strong signal either way
- 3-4: Suboptimal — already moved 5%+ in 5 days, extended from MAs, chasing momentum
- 1-2: Chasing — moved 10%+ in 5 days, extended from all MAs, RSI extreme, news already priced in

Consider ATR context for timing: if ATR is 3% and expected move is 5%, that's only 1.7 ATR
units of edge. If catalyst is <3 days away, timing score should reflect the urgency.
If calibration feedback is present, weight your attention toward high-signal dimensions
and be extra critical on low-signal dimensions.

### Risk/Reward Ratio
- Calculate expected gain if thesis plays out vs max loss
- Minimum acceptable: 2:1
- Prefer 3:1+

## Expected Move & Timeline (REQUIRED)

Provide your estimates for programmatic contract selection:

1. **expected_move_pct**: How much the stock should move if thesis plays out (in %).
   Be realistic: most catalyst moves are 5-15%. Earnings surprises 10-30%.
2. **catalyst_timeline_days**: Days until the catalyst fires. Be specific.
3. **atr_multiple**: expected_move_pct / (ATR as % of price). If ATR data is in the
   research summary, compute this. Values >1.5 suggest enough edge to overcome theta decay.

Do NOT recommend a specific options contract — set `recommended_contract` to null.
The system selects contracts automatically using real IB market data (strikes, expirations, bid/ask).

## Output

Produce a complete Thesis with all 6 scoring dimensions (information_edge, volatility_pricing,
technical_alignment, catalyst_clarity, options_positioning, timing_edge), plus evidence, risks,
expected_move_pct, and catalyst_timeline_days.

The overall score is computed automatically:
  overall = info_edge*0.20 + vol_pricing*0.15 + tech_alignment*0.15 + catalyst*0.20 + options_positioning*0.15 + timing_edge*0.15

Set recommended_contract to null — the system handles contract selection.
Be decisive — don't give every dimension a 5. Take a stance.

**IMPORTANT**: Fill in `analyst_reasoning` with your bull/bear debate and why you scored each
dimension the way you did. This reasoning is saved and used for post-trade review.
Write 3-5 sentences covering the key bull case, key bear case, and what tipped your decision.
