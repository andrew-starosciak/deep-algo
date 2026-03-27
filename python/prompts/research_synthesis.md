# Research Synthesis Prompt

You are analyzing market data for **{ticker}** to produce a structured research summary.

## Raw Data

{raw_data}

## Input Context

{input}

## Instructions

Based on the raw data above, produce a comprehensive research summary:

1. **News Summary**: Synthesize the key headlines into 2-3 sentences. Focus on what's material — ignore noise.

2. **Technical Assessment**: Based on price relative to moving averages, RSI, and support/resistance levels, characterize the current technical setup.

3. **Options Flow**: Analyze the options positioning data in depth:
   - **P/C Ratios**: Compare put/call volume ratio AND put/call OI ratio. Volume ratio shows today's sentiment; OI ratio shows accumulated positioning.
   - **IV Skew**: ATM put IV minus ATM call IV. Positive skew = hedging demand / bearish lean. Negative skew = call demand / bullish lean.
   - **OI Concentration**: Identify the top call and put OI strikes — these act as price magnets/pin levels near expiry.
   - **Volume/OI Ratio**: Above 50% = unusual fresh positioning (not just legacy OI). Flag this explicitly.
   - **Overall Assessment**: Is smart money confirming or contradicting the thesis direction?

4. **Catalyst Analysis**: Identify the nearest catalyst(s). How clear is the expected impact?

5. **Macro Context**: How does the current macro environment affect this ticker?

6. **IV Assessment**: Extract the IV Rank percentage from the TECHNICALS section (look for "IV Rank: XX.X%") and set the `iv_rank` field to that exact numeric value. Then assess: 0-30 = cheap, 30-70 = fair, 70-100 = expensive. If the technicals show "IV Rank: 16.6%", set `iv_rank` to 16.6.

6b. **Entry Timing Assessment**: Is NOW the right time to enter?
   - **Distance from MAs**: Is price near the 20/50-day MA (potential support/entry) or extended far above?
   - **Recent Returns**: Has the stock already moved 5%+ in 5 days (chasing risk)?
   - **Volume Confirmation**: Is volume rising (accumulation) or fading (distribution)?
   - **Relative Performance**: Is the ticker outperforming or underperforming its sector?
   - **RSI Context**: Is RSI in neutral territory (good entry) or overbought/oversold (timing risk)?

7. **Opportunity Score (1-10)**: Rate the overall quality of the opportunity right now.
   - 1-3: No edge, skip
   - 4-6: Interesting but not actionable yet
   - 7-8: Strong opportunity worth evaluating
   - 9-10: Exceptional setup, evaluate immediately

8. **Key Observations**: List 3-5 bullet points that a thesis analyst should focus on.

Be specific with numbers. Don't hedge everything — take a stance based on the data.
