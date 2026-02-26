"""One-shot script: execute pending position reviews against IB.

Usage (on EC2):
    source ~/venv/bin/activate
    cd ~/python
    python scripts/execute_pending_reviews.py

Finds reviews with executed_status IS NULL and recommended_action
in ('close', 'reduce', 'add'), then executes them via PositionManager.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("execute_reviews")


async def main() -> None:
    from db.repositories import Database
    from ib.client import IBClient
    from ib.position_manager import PositionManager
    from ib.types import OptionsPosition

    db_url = os.environ.get(
        "DATABASE_URL", "postgres://algo:algo_trade_local@localhost/algo_trade"
    )
    db = await Database.connect(db_url)

    # Find un-executed actionable reviews
    rows = await db.pool.fetch(
        """
        SELECT pr.*, p.status AS position_status
        FROM position_reviews pr
        JOIN options_positions p ON p.id = pr.position_id
        WHERE pr.executed_status IS NULL
          AND pr.recommended_action IN ('close', 'reduce', 'add')
          AND p.status = 'open'
        ORDER BY pr.created_at ASC
        """
    )

    if not rows:
        logger.info("No pending actionable reviews found.")
        await db.close()
        return

    logger.info("Found %d pending review(s) to execute:", len(rows))
    for r in rows:
        logger.info(
            "  Review #%d: position #%d → %s",
            r["id"], r["position_id"], r["recommended_action"],
        )

    # Connect to IB — use client_id=101 to avoid conflict with running scheduler (100)
    from ib.client import IBConfig

    ib = IBClient(config=IBConfig(client_id=101))
    try:
        await ib.connect()
    except Exception:
        logger.exception("Failed to connect to IB Gateway")
        await db.close()
        sys.exit(1)

    manager = PositionManager(db=db, ib_client=ib)

    for review_row in rows:
        review_id = review_row["id"]
        position_id = review_row["position_id"]
        action = review_row["recommended_action"]

        logger.info("--- Executing review #%d (position #%d, action=%s) ---", review_id, position_id, action)

        try:
            pos_dict = await db.get_position_by_id(position_id)
            if not pos_dict or pos_dict.get("status") != "open":
                logger.warning("Position #%d not open — skipping", position_id)
                await db.update_review_execution(review_id, "skipped")
                continue

            pos = OptionsPosition(**pos_dict)
            review_data = {
                "recommended_action": action,
                "thesis_still_valid": review_row.get("thesis_still_valid"),
                "reasoning": review_row.get("reasoning"),
            }

            exec_status, exec_qty, exec_pnl = await manager.execute_review(review_data, pos)
            await db.update_review_execution(
                review_id, exec_status, exec_qty or None, exec_pnl or None,
            )
            logger.info("Review #%d executed: %s (qty=%d, pnl=%s)", review_id, exec_status, exec_qty, exec_pnl)

        except Exception:
            logger.exception("Failed to execute review #%d", review_id)
            await db.update_review_execution(review_id, "failed")

    await ib.disconnect()
    await db.close()
    logger.info("Done.")


if __name__ == "__main__":
    asyncio.run(main())
