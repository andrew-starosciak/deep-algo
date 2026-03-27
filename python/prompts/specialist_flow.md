# Options Flow Analysis — {ticker}

Analyze the options flow, IV data, and Trending OI below.

## Raw Data

{raw_data}

## Instructions

### Standard Options Flow
1. Assess P/C volume ratio and P/C OI ratio — what's the directional lean?
2. Check IV skew (ATM put IV minus call IV): positive = bearish hedging, negative = bullish
3. Identify top OI strikes (call and put) — these act as price magnets near expiry
4. Flag volume/OI ratio > 50% as unusual fresh positioning
5. Extract IV Rank from the data (look for "IV Rank: XX.X%") and set iv_rank to that exact value

### Trending OI (Seller Positioning)
If "Trending OI" data is present, analyze it carefully — this is the refined PCR signal:
6. Check the filtered Net PCR (ATM +/- 7 strikes only, excludes hedging noise)
7. Assess OI changes: which side are sellers building? Put writers aggressive = bullish, Call writers aggressive = bearish
8. Check for reversal signals: if the difference is shrinking, the current trend may be weakening
9. Look at top strike movers — where exactly are sellers concentrating?
10. Weight Trending OI heavily in flow_bias — it is cleaner than raw P/C ratios

### Synthesis
11. Determine flow_bias: bullish, bearish, or neutral (Trending OI should be primary if available)
12. Set smart_money_signal to true if there is clear unusual activity OR strong Trending OI signal

Be specific with numbers.
