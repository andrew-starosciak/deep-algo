"""CLI entrypoint for OpenClaw."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(
        prog="openclaw",
        description="LLM-driven options trading orchestrator",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging"
    )
    parser.add_argument(
        "--db-url", help="Postgres connection URL (omit for in-memory mode)"
    )

    subparsers = parser.add_subparsers(dest="command")

    # run <workflow> [--ticker TICKER]
    run_parser = subparsers.add_parser("run", help="Run a workflow")
    run_parser.add_argument("workflow", help="Workflow name (e.g., trade-thesis)")
    run_parser.add_argument("--ticker", help="Ticker symbol (for trade-thesis workflow)")
    run_parser.add_argument(
        "--model", default="claude-sonnet-4-5-20250929",
        help="Claude model to use",
    )
    run_parser.add_argument(
        "--equity", type=float, default=None,
        help="Account equity for position sizing (queries IB if omitted)",
    )
    run_parser.add_argument(
        "--direction", choices=["bullish", "bearish"],
        help="Force thesis direction (for re-evaluating existing positions)",
    )
    run_parser.add_argument(
        "--skip-verify", action="store_true",
        help="Skip risk verification step (for re-evaluating existing positions)",
    )

    # research <ticker> — quick research without full workflow
    research_parser = subparsers.add_parser("research", help="Run research pipeline only")
    research_parser.add_argument("ticker", help="Ticker symbol")

    # approve <rec_id> — approve a pending recommendation
    approve_parser = subparsers.add_parser("approve", help="Approve a trade recommendation")
    approve_parser.add_argument("rec_id", type=int, help="Recommendation ID to approve")

    # position-manager — run the position management service loop
    pm_parser = subparsers.add_parser(
        "position-manager", help="Run the position manager service"
    )
    pm_parser.add_argument(
        "--mode", choices=["sim", "paper", "live"], default="sim",
        help="sim=local shim, paper=IB paper(4002), live=IB live(4001) (default: sim)",
    )
    pm_parser.add_argument(
        "--host", default="127.0.0.1",
        help="IB Gateway host (default: 127.0.0.1)",
    )
    pm_parser.add_argument(
        "--port", type=int, default=None,
        help="IB Gateway port (default: auto by mode — paper=4002, live=4001)",
    )
    pm_parser.add_argument(
        "--poll-interval", type=int, default=30,
        help="Seconds between poll cycles (default: 30)",
    )
    pm_parser.add_argument(
        "--confirm-live", action="store_true",
        help="Skip interactive live-mode confirmation (for systemd/headless use)",
    )
    pm_parser.add_argument(
        "--sync-only", action="store_true",
        help="Only sync positions from IB — no rule checks, no order execution",
    )

    # status
    subparsers.add_parser("status", help="Show running/recent workflows")

    # watchlist
    wl_parser = subparsers.add_parser("watchlist", help="Manage watchlist")
    wl_sub = wl_parser.add_subparsers(dest="wl_command")
    wl_add = wl_sub.add_parser("add", help="Add ticker to watchlist")
    wl_add.add_argument("ticker")
    wl_add.add_argument("--sector", required=True)
    wl_sub.add_parser("show", help="Show current watchlist")

    # run-all — run trade-thesis for all watchlist tickers
    runall_parser = subparsers.add_parser(
        "run-all", help="Run trade-thesis for all watchlist tickers (one-shot)"
    )
    runall_parser.add_argument(
        "--mode", choices=["sim", "paper", "live"], default="paper",
        help="IB mode for contract selection (default: paper)",
    )
    runall_parser.add_argument("--host", default="127.0.0.1")
    runall_parser.add_argument("--port", type=int, default=None)
    runall_parser.add_argument(
        "--client-id", type=int, default=200,
        help="IB client ID (use different from scheduler's 100, default: 200)",
    )
    runall_parser.add_argument(
        "--model", default="claude-sonnet-4-5-20250929",
        help="Claude model to use",
    )
    runall_parser.add_argument(
        "--auto-approve", action="store_true",
        help="Auto-approve recommendations for immediate execution",
    )

    # scheduler
    sched_parser = subparsers.add_parser("scheduler", help="Start the cron scheduler daemon")
    sched_parser.add_argument(
        "--mode", choices=["sim", "paper", "live", "dual"], default="sim",
        help="sim=local shim, paper=IB paper(4002), live=IB live(4001), dual=both (default: sim)",
    )
    sched_parser.add_argument(
        "--host", default="127.0.0.1",
        help="IB Gateway host (default: 127.0.0.1)",
    )
    sched_parser.add_argument(
        "--port", type=int, default=None,
        help="IB Gateway port (default: auto by mode — paper=4002, live=4001)",
    )
    sched_parser.add_argument(
        "--model", default="claude-sonnet-4-5-20250929",
        help="Claude model to use for workflows",
    )
    sched_parser.add_argument(
        "--auto-approve", action="store_true",
        help="Auto-approve recommendations (skip human review gate)",
    )
    sched_parser.add_argument(
        "--confirm-live", action="store_true",
        help="Skip interactive live-mode confirmation (for systemd/headless use)",
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # Quiet noisy libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("yfinance").setLevel(logging.WARNING)

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    asyncio.run(_dispatch(args))


async def _init_engine(args, ib_client=None):
    """Initialize the workflow engine with agents and DB."""
    from agents.analyst import AnalystAgent
    from agents.critic import CriticAgent
    from agents.critic_edge import EdgeCriticAgent
    from agents.researcher import ResearcherAgent
    from agents.reviewer import ReviewerAgent
    from agents.risk_checker import RiskCheckerAgent
    from openclaw.engine import WorkflowEngine
    from openclaw.llm import LLMClient
    from openclaw.notify import MultiNotifier

    # DB: Postgres if URL provided, else in-memory
    db_url = getattr(args, "db_url", None)
    if db_url:
        from db.repositories import Database
        db = await Database.connect(db_url)
    else:
        from db.memory import MemoryDatabase
        db = MemoryDatabase()
        logger.info("Using in-memory database (no --db-url provided)")

    model = getattr(args, "model", "claude-sonnet-4-5-20250929")
    llm = LLMClient(model=model)
    notifier = MultiNotifier()  # Auto-detects Discord/Telegram from env vars

    engine = WorkflowEngine(db=db, llm=llm, notifier=notifier)

    # Register all agents
    engine.register_agent("researcher", ResearcherAgent(llm=llm, db=db))
    engine.register_agent("analyst", AnalystAgent(llm=llm, db=db))
    engine.register_agent("critic", CriticAgent(llm=llm, db=db))
    engine.register_agent("critic_edge", EdgeCriticAgent(llm=llm, db=db))
    engine.register_agent("risk_checker", RiskCheckerAgent(llm=llm, db=db, ib_client=ib_client))
    engine.register_agent("reviewer", ReviewerAgent(llm=llm, db=db))

    return engine


async def _init_db(args):
    """Initialize just the DB connection (no engine needed)."""
    db_url = getattr(args, "db_url", None)
    if not db_url:
        print("Error: --db-url required for this command")
        sys.exit(1)
    from db.repositories import Database
    return await Database.connect(db_url)


async def _dispatch(args):
    """Route CLI commands to handlers."""
    if args.command == "run":
        await _cmd_run(args)
    elif args.command == "research":
        await _cmd_research(args)
    elif args.command == "approve":
        await _cmd_approve(args)
    elif args.command == "position-manager":
        await _cmd_position_manager(args)
    elif args.command == "status":
        await _cmd_status(args)
    elif args.command == "watchlist":
        await _cmd_watchlist(args)
    elif args.command == "run-all":
        await _cmd_run_all(args)
    elif args.command == "scheduler":
        await _cmd_scheduler(args)


async def _cmd_run(args):
    """Run a named workflow."""
    from openclaw.workflows import get_workflow
    from schemas.research import ResearchRequest

    workflow = get_workflow(args.workflow)

    skip_verify = getattr(args, "skip_verify", False)
    if skip_verify:
        # Re-evaluation mode: skip risk check, relax scoring gates
        workflow.steps = [s for s in workflow.steps if s.id != "verify"]
        for step in workflow.steps:
            if step.id in ("evaluate", "critique", "critique_deep"):
                step.validate = lambda t: t.scores.overall >= 1.0

    engine = await _init_engine(args)

    # Build initial input based on workflow type
    if args.workflow == "trade-thesis":
        if not args.ticker:
            print("Error: --ticker required for trade-thesis workflow")
            sys.exit(1)
        direction = getattr(args, "direction", None)
        initial_input = ResearchRequest(
            ticker=args.ticker.upper(),
            direction_hint=direction,
        )
    else:
        print(f"Error: No input builder for workflow '{args.workflow}'")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  Workflow: {workflow.name}")
    print(f"  Input:    {initial_input.model_dump()}")
    print(f"  Steps:    {' → '.join(s.id for s in workflow.steps)}")
    print(f"{'='*60}\n")

    result = await engine.run(workflow, initial_input)

    if result is None:
        print("\nWorkflow did not produce a final result.")
        return

    # Persist research summary (valuable even if later gates fail)
    try:
        research_output = result.step_outputs.get("research")
        if research_output is not None:
            await engine.db.save_research_summary(
                run_id=result.run_id, ticker=args.ticker.upper(), mode="cli",
                summary=research_output.model_dump(),
                opportunity_score=research_output.opportunity_score,
            )
    except Exception:
        logger.warning("Failed to save research summary", exc_info=True)

    # Save thesis regardless of outcome
    await _save_thesis_early(engine, result)

    if result.aborted:
        print(f"\nWorkflow aborted at step '{result.abort_step}': {result.abort_error}")
        return

    print(f"\n{'='*60}")
    print("  RESULT")
    print(f"{'='*60}")
    print(json.dumps(result.final_output.model_dump(), indent=2, default=str))

    # If workflow produced an approved risk verification with a recommended contract,
    # save a TradeRecommendation to DB for manual approval.
    await _maybe_save_recommendation(engine, result, args)


async def _save_thesis_early(engine, result) -> int | None:
    """Save thesis to DB regardless of workflow outcome. Returns thesis_id or None."""
    from schemas.thesis import Thesis

    thesis = result.step_outputs.get("critique_deep") or result.step_outputs.get("critique") or result.step_outputs.get("evaluate")
    if not isinstance(thesis, Thesis):
        return None
    if not hasattr(engine.db, "save_thesis"):
        return None

    from openclaw.scheduler import _classify_thesis_outcome

    status, reason = _classify_thesis_outcome(result)
    try:
        thesis_id = await engine.db.save_thesis(
            result.run_id, thesis.model_dump(),
            status=status, rejection_reason=reason,
        )
        # Stash on result for _maybe_save_recommendation to use
        result._thesis_id = thesis_id
        return thesis_id
    except Exception:
        logger.exception("Failed to save thesis")
        return None


async def _get_equity(args):
    """Resolve account equity: CLI flag > IB paper query > default."""
    from decimal import Decimal

    equity_flag = getattr(args, "equity", None)
    if equity_flag is not None:
        return Decimal(str(equity_flag))

    # Default — position manager will re-check with real IB data before executing
    logger.info("No --equity specified, using default $200,000 for recommendation sizing")
    return Decimal("200000")


async def _maybe_save_recommendation(engine, result, args):
    """Save a TradeRecommendation if the workflow produced one."""
    from decimal import Decimal

    from schemas.risk import RiskVerification
    from schemas.thesis import Thesis

    # Need both the thesis (with contract) and the risk verification (approved)
    thesis = result.step_outputs.get("critique_deep") or result.step_outputs.get("critique") or result.step_outputs.get("evaluate")
    verification = result.step_outputs.get("verify")

    if not isinstance(thesis, Thesis) or not isinstance(verification, RiskVerification):
        return
    if not verification.approved:
        return
    if thesis.recommended_contract is None:
        print(
            "\nNo contract selected (CLI mode has no IB connection for contract selection).\n"
            "Use the scheduler or Discord bot with IB connected for automatic contract selection."
        )
        return

    # Check if we have a real DB (not in-memory)
    if not hasattr(engine.db, "save_thesis"):
        return

    # Use thesis_id from _save_thesis_early if available
    thesis_id = getattr(result, "_thesis_id", None)
    if thesis_id is None:
        return

    try:
        equity = await _get_equity(args)
        position_size_usd = verification.position_size_pct * equity / Decimal("100")

        # Build and save recommendation
        rec_data = {
            "contract": thesis.recommended_contract.model_dump(),
            "position_size_pct": str(verification.position_size_pct),
            "position_size_usd": str(position_size_usd),
            "exit_targets": ["+50% sell half", "+100% close"],
            "stop_loss": "-50% hard stop",
            "max_hold_days": 30,
            "risk_verification": verification.model_dump(),
        }
        rec_id = await engine.db.save_recommendation(thesis_id, result.run_id, rec_data)

        print(f"\nRecommendation #{rec_id} saved (status: pending_review).")
        pct = verification.position_size_pct
        print(f"  Equity: ${equity:,.0f} | Size: {pct}% = ${position_size_usd:,.0f}")
        print(f"  Run 'openclaw approve {rec_id} --db-url ...' to approve for execution.")
    except Exception:
        logger.exception("Failed to save recommendation")


async def _cmd_status(args):
    """Show current portfolio status from the database."""
    db_url = getattr(args, "db_url", None)
    if not db_url:
        print("No database connection — use --db-url")
        return

    from db.repositories import Database

    db = await Database.connect(db_url)
    try:
        positions = await db.get_open_positions()
        pending = await db.get_pending_recommendations()

        open_count = len(positions)
        total_exposure = sum(
            abs(float(p.get("cost_basis", 0))) for p in positions
        )
        total_pnl = sum(
            float(p.get("unrealized_pnl", 0)) for p in positions
        )

        print(f"\n{'='*50}")
        print("  OpenClaw Status")
        print(f"{'='*50}")
        print(f"  Open positions:          {open_count}")
        print(f"  Total exposure:          ${total_exposure:,.2f}")
        print(f"  Unrealized P&L:          ${total_pnl:+,.2f}")
        print(f"  Pending recommendations: {len(pending)}")
        print()
    finally:
        await db.close()


async def _cmd_research(args):
    """Run just the research pipeline for a ticker (no LLM, no workflow)."""
    from research.pipeline import ResearchPipeline

    pipeline = ResearchPipeline()
    ticker = args.ticker.upper()

    print(f"Gathering research data for {ticker}...\n")
    raw = await pipeline.gather(ticker)
    print(raw)


async def _cmd_approve(args):
    """Approve a pending trade recommendation."""
    db = await _init_db(args)

    try:
        await db.approve_recommendation(args.rec_id)
        print(f"Recommendation #{args.rec_id} approved.")
        print("The position manager will pick it up on the next poll cycle.")
    finally:
        await db.close()


async def _cmd_watchlist(args):
    """Manage the options trading watchlist."""
    db = await _init_db(args)

    try:
        if args.wl_command == "add":
            await db.add_to_watchlist(
                ticker=args.ticker.upper(),
                sector=args.sector,
                notes=None,
            )
            print(f"Added {args.ticker.upper()} ({args.sector}) to watchlist")

        elif args.wl_command == "show":
            watchlist = await db.get_watchlist()
            if not watchlist:
                print("Watchlist is empty")
            else:
                print(f"\nWatchlist ({len(watchlist)} tickers):")
                print("-" * 60)
                for item in watchlist:
                    ticker = item["ticker"]
                    sector = item.get("sector", "Unknown")
                    notes = item.get("notes", "")
                    note_str = f" — {notes}" if notes else ""
                    print(f"  {ticker:6s} {sector:20s}{note_str}")
                print()

        else:
            print("Usage: openclaw watchlist {add|show}")

    finally:
        await db.close()


def _resolve_port(args) -> int:
    """Resolve the IB Gateway port from explicit flag or mode default."""
    if args.port is not None:
        return args.port
    return 4002 if args.mode == "paper" else 4001


def _confirm_live_mode(port: int) -> None:
    """Require explicit confirmation before connecting to IB live gateway."""
    print(f"\n  WARNING: You are about to connect to IB LIVE gateway (port {port}).")
    print("  Real money orders will be placed.\n")
    answer = input("  Type 'YES' to confirm: ").strip()
    if answer != "YES":
        print("Aborted.")
        sys.exit(0)


def _build_ib_client(args):
    """Build the appropriate IB client based on --mode, --host, --port."""
    mode = args.mode

    if mode == "sim":
        from ib.paper import PaperClient
        print("Starting in SIM mode (local shim, no IB connection)")
        return PaperClient()

    from ib.client import IBClient, IBConfig
    host = args.host
    port = _resolve_port(args)

    if mode == "live" and not getattr(args, "confirm_live", False):
        _confirm_live_mode(port)

    label = "PAPER" if mode == "paper" else "LIVE"
    print(f"Starting in {label} mode (IB Gateway at {host}:{port})")
    return IBClient(config=IBConfig(host=host, port=port))


async def _cmd_position_manager(args):
    """Run the position manager service loop."""
    from ib.position_manager import PositionManager
    from ib.types import ManagerConfig
    from openclaw.notify import MultiNotifier

    db = await _init_db(args)
    notifier = MultiNotifier()
    config = ManagerConfig(poll_interval_secs=args.poll_interval)
    ib_client = _build_ib_client(args)

    manager = PositionManager(
        db=db, ib_client=ib_client, config=config, notifier=notifier,
        account_type=args.mode if args.mode != "sim" else "paper",
        sync_only=getattr(args, "sync_only", False),
    )

    try:
        await manager.run()
    except KeyboardInterrupt:
        print("\nPosition manager stopped.")
    finally:
        await db.close()


async def _cmd_run_all(args):
    """Run trade-thesis workflow for all watchlist tickers (one-shot)."""
    from decimal import Decimal

    from ib.client import IBClient, IBConfig
    from ib.contract_selector import ContractSelector
    from openclaw.workflows import get_workflow
    from schemas.research import ResearchRequest
    from schemas.risk import RiskVerification
    from schemas.thesis import Thesis

    db = await _init_db(args)
    port = _resolve_port(args)

    # Connect IB with custom client_id (avoid conflict with running scheduler)
    ib_client = IBClient(config=IBConfig(
        host=args.host, port=port, client_id=args.client_id,
    ))
    engine = await _init_engine(args, ib_client=ib_client)

    print(f"Connecting to IB Gateway (client_id={args.client_id})...")
    await ib_client.connect()
    print("Connected to IB Gateway.\n")

    # Get watchlist
    watchlist = await db.get_watchlist()
    tickers = [row["ticker"] for row in watchlist]
    print(f"Watchlist: {', '.join(tickers)} ({len(tickers)} tickers)\n")

    workflow = get_workflow("trade-thesis")
    results = {"passed": [], "aborted": [], "failed": []}

    for i, ticker in enumerate(tickers, 1):
        print(f"[{i}/{len(tickers)}] {ticker}")
        print(f"  Running workflow: research → evaluate → verify")

        try:
            result = await engine.run(workflow, ResearchRequest(ticker=ticker))
        except Exception as e:
            print(f"  FAILED: {e}")
            results["failed"].append(ticker)
            continue

        if result is None:
            print(f"  FAILED (no result)")
            results["failed"].append(ticker)
            continue

        # Save research summary
        try:
            research_output = result.step_outputs.get("research")
            if research_output is not None:
                await db.save_research_summary(
                    run_id=result.run_id, ticker=ticker, mode="run-all",
                    summary=research_output.model_dump(),
                    opportunity_score=research_output.opportunity_score,
                )
        except Exception:
            pass

        # Save thesis regardless of outcome
        thesis = result.step_outputs.get("critique_deep") or result.step_outputs.get("critique") or result.step_outputs.get("evaluate")
        thesis_id = None
        if isinstance(thesis, Thesis):
            from openclaw.scheduler import _classify_thesis_outcome
            status, reason = _classify_thesis_outcome(result)
            try:
                thesis_id = await db.save_thesis(
                    result.run_id, thesis.model_dump(),
                    status=status, rejection_reason=reason,
                )
            except Exception:
                pass

        if result.aborted:
            print(f"  ABORTED (did not pass gates)")
            results["aborted"].append(ticker)
            continue

        verification = result.step_outputs.get("verify")

        if (
            not isinstance(thesis, Thesis)
            or not isinstance(verification, RiskVerification)
            or not verification.approved
        ):
            print(f"  ABORTED (risk not approved)")
            results["aborted"].append(ticker)
            continue

        # Contract selection using real IB data
        if thesis.recommended_contract is None:
            try:
                selector = ContractSelector(ib_client)
                selected = await selector.select(thesis)
                if not selected:
                    print(f"  ABORTED (no suitable contract)")
                    results["aborted"].append(ticker)
                    continue
                thesis.recommended_contract = selected
            except Exception as e:
                print(f"  FAILED contract selection: {e}")
                results["failed"].append(ticker)
                continue

        if thesis_id is None:
            print(f"  FAILED (thesis not saved)")
            results["failed"].append(ticker)
            continue

        # Save recommendation
        try:
            account = await ib_client.account_summary()
            equity = account.net_liquidation
            position_size_usd = verification.position_size_pct * equity / Decimal("100")

            rec_data = {
                "contract": thesis.recommended_contract.model_dump(),
                "position_size_pct": str(verification.position_size_pct),
                "position_size_usd": str(position_size_usd),
                "exit_targets": ["+50% sell half", "+100% close"],
                "stop_loss": "-50% hard stop",
                "max_hold_days": 30,
                "risk_verification": verification.model_dump(),
            }
            rec_id = await db.save_recommendation(thesis_id, result.run_id, rec_data)

            contract = thesis.recommended_contract
            print(f"  PASSED: rec #{rec_id} — {contract}")
            print(f"    Size: {verification.position_size_pct}% = ${position_size_usd:,.0f}")

            if args.auto_approve:
                await db.approve_recommendation(rec_id)
                print(f"    Auto-approved — scheduler will execute on next tick")

            results["passed"].append(ticker)

        except Exception as e:
            print(f"  FAILED saving recommendation: {e}")
            results["failed"].append(ticker)

        print()

    # Disconnect IB
    await ib_client.disconnect()

    # Summary
    print(f"\n{'='*60}")
    print(f"  SUMMARY")
    print(f"{'='*60}")
    print(f"  Passed:  {len(results['passed'])} — {', '.join(results['passed']) or 'none'}")
    print(f"  Aborted: {len(results['aborted'])} — {', '.join(results['aborted']) or 'none'}")
    print(f"  Failed:  {len(results['failed'])} — {', '.join(results['failed']) or 'none'}")
    if results["passed"] and args.auto_approve:
        print(f"\n  Auto-approved recommendations will be executed by the scheduler's")
        print(f"  position manager on its next tick (every 30s during market hours).")
    print()

    await db.close()


async def _cmd_scheduler(args):
    """Start the cron scheduler daemon with workflows + position management."""
    from openclaw.notify import MultiNotifier
    from openclaw.scheduler import WorkflowScheduler

    db = await _init_db(args)
    notifier = MultiNotifier()
    auto_approve = getattr(args, "auto_approve", False)

    if args.mode == "dual":
        from ib.client import IBClient, IBConfig

        if not getattr(args, "confirm_live", False):
            _confirm_live_mode(4001)

        host = args.host
        ib_paper = IBClient(config=IBConfig(host=host, port=4002, client_id=100))
        ib_live = IBClient(config=IBConfig(host=host, port=4001, client_id=101))

        # Use paper client for thesis workflows (contract selection, etc.)
        engine = await _init_engine(args, ib_client=ib_paper)

        scheduler = WorkflowScheduler(
            engine=engine, db=db, notifier=notifier,
            auto_approve=auto_approve,
            ib_paper=ib_paper, ib_live=ib_live,
        )

        print("DUAL ACCOUNT mode:")
        print(f"  Paper: {host}:4002 (client_id=100)")
        print(f"  Live:  {host}:4001 (client_id=101)")
    else:
        ib_client = _build_ib_client(args)
        engine = await _init_engine(args, ib_client=ib_client)

        scheduler = WorkflowScheduler(
            engine=engine, db=db, ib_client=ib_client, notifier=notifier,
            auto_approve=auto_approve,
            account_type=args.mode if args.mode in ("paper", "live", "sim") else "paper",
        )

    print("Registered schedules:")
    print("  - 8:00 AM ET Mon-Fri: Pre-market research (trade-thesis for watchlist)")
    print("  - 9:35 AM ET Mon-Fri: Post-open regime check")
    print("  - 12:30 PM ET Mon-Fri: Midday position check")
    print("  - 4:30 PM ET Mon-Fri: Post-market position check")
    print("  - 10:00 AM ET Saturday: Weekly deep dive")
    if auto_approve:
        print("  AUTO-APPROVE: ON — recommendations will be executed without human review")
    print()

    try:
        await scheduler.start()
    except KeyboardInterrupt:
        print("\nScheduler stopped.")
    finally:
        await db.close()


if __name__ == "__main__":
    main()
