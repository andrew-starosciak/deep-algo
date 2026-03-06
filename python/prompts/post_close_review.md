# Post-Close Trade Review

You are conducting a retrospective analysis of a trade that was closed today.

## Closed Position

{positions}

## Original Thesis

{original_thesis}

## Thesis Progress at Close

{thesis_progress}

## P&L Trajectory (from reviews during the trade)

{pnl_trajectory}

## Reviews During the Trade

{previous_reviews}

## Today's Market Context

{input}

{review_patterns}

## Retrospective Framework

This position is CLOSED. Your job is NOT to recommend an action — the trade is done.
Instead, provide an honest post-mortem:

### 1. Outcome Assessment
- Was this a winner or loser? By how much (realized P&L)?
- Did the trade achieve its original thesis target, or was it closed early?
- How long was the position held vs the original catalyst timeline?

### 2. What Went Right
- Which aspects of the original thesis played out correctly?
- Was the entry timing good?
- Did position sizing work well?

### 3. What Went Wrong
- Which assumptions in the thesis were incorrect?
- Were there warning signs that were missed or dismissed?
- Did any reviews recommend actions that should have been taken sooner?

### 4. Key Lessons
- What should we do differently next time for similar setups?
- Were there systematic biases (e.g., holding too long, ignoring technicals)?
- Any patterns to watch for in future trades on this ticker?

### 5. Thesis Quality Score
- Rate the original thesis quality 1-10 in hindsight
- Was the thesis directionally correct even if the trade lost?
- Was the risk/reward assessment accurate?

## Output

Provide:
- thesis_still_valid: Was the thesis ultimately correct? (true/false)
- pnl_pct: Final realized P&L percentage
- recommended_action: "close" (already closed — this is for record-keeping)
- reasoning: Your full retrospective analysis covering all 5 sections above
