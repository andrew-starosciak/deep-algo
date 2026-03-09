# Options Flow Analysis — {ticker}

Analyze the options flow and IV data below.

## Raw Data

{raw_data}

## Instructions

1. Assess P/C volume ratio and P/C OI ratio — what's the directional lean?
2. Check IV skew (ATM put IV minus call IV): positive = bearish hedging, negative = bullish
3. Identify top OI strikes (call and put) — these act as price magnets near expiry
4. Flag volume/OI ratio > 50% as unusual fresh positioning
5. Extract IV Rank from the data (look for "IV Rank: XX.X%") and set iv_rank to that exact value
6. Determine flow_bias: bullish, bearish, or neutral
7. Set smart_money_signal to true only if there is clear unusual activity

Be specific with numbers.
