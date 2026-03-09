"""Interactive Discord bot with approve/reject/details buttons."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from decimal import Decimal
from typing import Any

import discord
from discord import ButtonStyle, Interaction
from discord.ui import Button, View

logger = logging.getLogger(__name__)


class ApprovalView(View):
    """Interactive buttons for trade recommendation approval."""

    def __init__(self, rec_id: int, db_url: str, position_manager: Any = None):
        super().__init__(timeout=None)  # Buttons never expire
        self.rec_id = rec_id
        self.db_url = db_url
        self.position_manager = position_manager

    @discord.ui.button(label="Approve", style=ButtonStyle.success, emoji="✅")
    async def approve_button(self, interaction: Interaction, button: Button):
        """Handle approve button click — approve and execute immediately."""
        await interaction.response.defer()

        try:
            # Update database
            from db.repositories import Database

            db = await Database.connect(self.db_url)
            try:
                await db.approve_recommendation(self.rec_id)
                rec = await db.get_recommendation(self.rec_id)
            finally:
                await db.close()

            # Update message
            embed = interaction.message.embeds[0]
            embed.color = discord.Color.green()
            embed.add_field(
                name="Status",
                value=f"✅ Approved by {interaction.user.mention} at <t:{int(interaction.created_at.timestamp())}:t>",
                inline=False,
            )

            # Disable all buttons
            for child in self.children:
                child.disabled = True

            await interaction.message.edit(embed=embed, view=self)

            # Execute immediately via position manager
            if self.position_manager and rec:
                await interaction.followup.send(
                    f"✅ Recommendation #{self.rec_id} approved! Executing now...",
                    ephemeral=True,
                )
                try:
                    await self.position_manager._execute_recommendation(rec)
                    await interaction.channel.send(
                        f"✅ Recommendation #{self.rec_id} executed."
                    )
                except Exception as e:
                    logger.exception("Immediate execution failed for rec %d", self.rec_id)
                    await interaction.channel.send(
                        f"⚠️ Recommendation #{self.rec_id} approved but execution failed: {e}"
                    )
            else:
                await interaction.followup.send(
                    f"✅ Recommendation #{self.rec_id} approved! "
                    f"Position manager will execute on next tick.",
                    ephemeral=True,
                )

        except Exception as e:
            logger.exception("Failed to approve recommendation")
            await interaction.followup.send(
                f"❌ Failed to approve: {e}", ephemeral=True
            )

    @discord.ui.button(label="Reject", style=ButtonStyle.danger, emoji="❌")
    async def reject_button(self, interaction: Interaction, button: Button):
        """Handle reject button click."""
        await interaction.response.defer()

        try:
            # Update database
            from db.repositories import Database

            db = await Database.connect(self.db_url)
            try:
                await db.reject_recommendation(self.rec_id)
            finally:
                await db.close()

            # Update message
            embed = interaction.message.embeds[0]
            embed.color = discord.Color.red()
            embed.add_field(
                name="Status",
                value=f"❌ Rejected by {interaction.user.mention} at <t:{int(interaction.created_at.timestamp())}:t>",
                inline=False,
            )

            # Disable all buttons
            for child in self.children:
                child.disabled = True

            await interaction.message.edit(embed=embed, view=self)
            await interaction.followup.send(
                f"❌ Recommendation #{self.rec_id} rejected.", ephemeral=True
            )

        except Exception as e:
            logger.exception("Failed to reject recommendation")
            await interaction.followup.send(
                f"❌ Failed to reject: {e}", ephemeral=True
            )

    @discord.ui.button(label="Details", style=ButtonStyle.primary, emoji="📋")
    async def details_button(self, interaction: Interaction, button: Button):
        """Handle details button click."""
        await interaction.response.defer(ephemeral=True)

        try:
            # Fetch full recommendation from database
            from db.repositories import Database

            db = await Database.connect(self.db_url)
            try:
                rec = await db.get_recommendation(self.rec_id)
            finally:
                await db.close()

            if not rec:
                await interaction.followup.send(
                    f"❌ Recommendation #{self.rec_id} not found.", ephemeral=True
                )
                return

            # Build detailed embed
            details_embed = discord.Embed(
                title=f"📋 Recommendation #{self.rec_id} — Full Details",
                color=discord.Color.blue(),
            )

            # Thesis details
            thesis = rec.get("thesis", {})
            details_embed.add_field(
                name="Thesis",
                value=thesis.get("description", "N/A")[:1024],
                inline=False,
            )

            # Supporting evidence
            evidence = thesis.get("supporting_evidence", [])
            if evidence:
                details_embed.add_field(
                    name="Supporting Evidence",
                    value="\n".join(f"• {e}" for e in evidence[:5])[:1024],
                    inline=False,
                )

            # Risks
            risks = thesis.get("risks", [])
            if risks:
                details_embed.add_field(
                    name="Risks",
                    value="\n".join(f"• {r}" for r in risks[:5])[:1024],
                    inline=False,
                )

            # Risk verification
            risk_check = rec.get("risk_verification", {})
            details_embed.add_field(
                name="Risk Management",
                value=(
                    f"Position Size: {risk_check.get('position_size_pct', '?')}% of account\n"
                    f"Max Loss: {risk_check.get('max_loss_usd', '?')}\n"
                    f"Approved: {risk_check.get('approved', False)}"
                ),
                inline=False,
            )

            # Exit plan
            exit_targets = rec.get("exit_targets", [])
            stop_loss = rec.get("stop_loss", "N/A")
            details_embed.add_field(
                name="Exit Plan",
                value=(
                    f"Targets: {', '.join(exit_targets)}\n"
                    f"Stop Loss: {stop_loss}"
                ),
                inline=False,
            )

            await interaction.followup.send(embed=details_embed, ephemeral=True)

        except Exception as e:
            logger.exception("Failed to fetch recommendation details")
            await interaction.followup.send(
                f"❌ Failed to load details: {e}", ephemeral=True
            )


class DiscordBot:
    """Full Discord bot with interactive buttons."""

    def __init__(
        self,
        bot_token: str | None = None,
        channel_id: int | None = None,
        db_url: str | None = None,
    ):
        self.bot_token = bot_token or os.environ.get("DISCORD_BOT_TOKEN", "")
        channel_id_str = channel_id or os.environ.get("DISCORD_CHANNEL_ID", "")
        self.db_url = db_url or os.environ.get("DATABASE_URL", "")

        # Parse channel ID (skip if empty or comment)
        self.channel_id = None
        if channel_id_str and not channel_id_str.strip().startswith("#"):
            try:
                self.channel_id = int(channel_id_str.strip())
            except ValueError:
                logger.warning(f"Invalid DISCORD_CHANNEL_ID: {channel_id_str}")

        # Discord client — need message_content intent for ! commands
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True  # Required for guild.me to resolve
        self.client = discord.Client(intents=intents)

        # Track if bot is ready
        self._ready = asyncio.Event()
        self._channel = None

        # Dependencies wired in later via set_context()
        self._db = None
        self._engine = None
        self._position_manager = None
        self._auto_approve = False

        # Register event handlers
        @self.client.event
        async def on_ready():
            logger.info(f"Discord bot connected as {self.client.user}")
            self._ready.set()

        @self.client.event
        async def on_message(message):
            if message.author == self.client.user:
                return
            if not message.content.startswith("!"):
                return

            parts = message.content.strip().split()
            cmd = parts[0].lower()
            args = parts[1:]

            handlers = {
                "!status": self._cmd_status,
                "!watchlist": self._cmd_watchlist,
                "!analyze": self._cmd_analyze,
                "!portfolio": self._cmd_portfolio,
                "!tick": self._cmd_tick,
                "!test-trade": self._cmd_test_trade,
                "!help": self._cmd_help,
            }
            handler = handlers.get(cmd)
            if handler:
                try:
                    await handler(message.channel, args)
                except Exception as e:
                    logger.exception("Command %s failed", cmd)
                    await message.channel.send(f"Error running `{cmd}`: {e}")

    def set_context(
        self,
        db: Any = None,
        engine: Any = None,
        position_manager: Any = None,
        auto_approve: bool | None = None,
    ) -> None:
        """Wire in database, workflow engine, and position manager after init."""
        if db is not None:
            self._db = db
        if engine is not None:
            self._engine = engine
        if position_manager is not None:
            self._position_manager = position_manager
        if auto_approve is not None:
            self._auto_approve = auto_approve

    async def start_background(self):
        """Start the Discord bot in the background."""
        if not self.bot_token:
            logger.warning("DISCORD_BOT_TOKEN not set — bot will not start")
            return

        # Start bot in background task
        asyncio.create_task(self.client.start(self.bot_token))

        # Wait for ready
        await asyncio.wait_for(self._ready.wait(), timeout=30.0)

    async def get_channel(self) -> discord.TextChannel:
        """Get the target channel (auto-detect if not specified)."""
        if self._channel:
            return self._channel

        if self.channel_id:
            self._channel = self.client.get_channel(self.channel_id)
            # Fallback to fetch if cache miss
            if self._channel is None:
                try:
                    self._channel = await self.client.fetch_channel(self.channel_id)
                except Exception:
                    logger.warning("Could not fetch channel ID %s", self.channel_id)

        if not self._channel:
            # Auto-detect: use first text channel bot can access.
            # Try cached guilds first, then fetch from API as fallback.
            guilds = self.client.guilds
            if not guilds:
                try:
                    guilds = [g async for g in self.client.fetch_guilds()]
                    logger.info("Fetched %d guild(s) from API", len(guilds))
                except Exception:
                    logger.exception("Failed to fetch guilds from API")
                    guilds = []

            for guild in guilds:
                # Ensure we have the full guild object with channels
                try:
                    full_guild = self.client.get_guild(guild.id)
                    if full_guild is None:
                        full_guild = await self.client.fetch_guild(guild.id)
                    channels = full_guild.text_channels
                except Exception:
                    logger.warning("Could not fetch guild %s, skipping", guild.id)
                    continue

                for channel in channels:
                    # Try permission check, but fall back to just picking
                    # the first text channel if guild.me is unavailable
                    me = full_guild.me
                    if me is not None:
                        perms = channel.permissions_for(me)
                        if not perms.send_messages:
                            continue
                    self._channel = channel
                    logger.info(
                        "Auto-detected channel: %s (ID: %s) in guild: %s",
                        channel.name, channel.id, full_guild.name,
                    )
                    break
                if self._channel:
                    break

        if not self._channel:
            raise ValueError("No Discord channel available")

        return self._channel

    async def send(self, message: str) -> None:
        """Send a plain text message."""
        if not self.bot_token:
            logger.warning("Discord bot not configured — message not sent")
            return

        try:
            channel = await self.get_channel()
            await channel.send(message)
        except Exception as e:
            logger.error("Failed to send Discord message: %s", e)

    async def send_embed(
        self,
        title: str,
        description: str,
        fields: list[dict],
        color: int = 0x5865F2,
        view: View | None = None,
    ) -> None:
        """Send a rich embed."""
        if not self.bot_token:
            logger.warning("Discord bot not configured — embed not sent")
            return

        try:
            channel = await self.get_channel()
            embed = discord.Embed(title=title, description=description[:4096] if description else description, color=color)

            for field in fields:
                value = field["value"]
                if len(value) > 1024:
                    value = value[:1021] + "..."
                embed.add_field(
                    name=field["name"][:256],
                    value=value,
                    inline=field.get("inline", False),
                )

            await channel.send(embed=embed, view=view)
        except Exception as e:
            logger.error("Failed to send Discord embed: %s", e)

    async def send_recommendation(self, recommendation: dict) -> None:
        """Send trade recommendation with interactive buttons."""
        ticker = recommendation.get("ticker", "?")
        direction = recommendation.get("direction", "?")
        contract = recommendation.get("contract", "?")
        size_usd = recommendation.get("position_size_usd", "?")
        score = recommendation.get("overall_score", "?")
        rec_id = recommendation.get("id", 0)

        # Determine color based on direction
        color = (
            discord.Color.green()
            if direction == "bullish"
            else discord.Color.red()
            if direction == "bearish"
            else discord.Color.gold()
        )

        fields = [
            {"name": "Ticker", "value": f"`{ticker}`", "inline": True},
            {"name": "Direction", "value": direction.capitalize(), "inline": True},
            {"name": "Score", "value": f"{score}/10", "inline": True},
            {"name": "Contract", "value": f"`{contract}`", "inline": False},
            {"name": "Position Size", "value": f"${size_usd}", "inline": True},
        ]

        # Create interactive buttons (pass position manager for immediate execution)
        view = ApprovalView(rec_id=rec_id, db_url=self.db_url, position_manager=self._position_manager)

        await self.send_embed(
            title="🎯 New Trade Recommendation",
            description=f"Recommendation #{rec_id} is ready for review.",
            fields=fields,
            color=color.value,
            view=view,
        )

    async def escalate(
        self,
        workflow_name: str,
        step_id: str,
        context: dict,
        error: str | None = None,
    ) -> None:
        """Escalate a workflow failure."""
        fields = [
            {"name": "Workflow", "value": f"`{workflow_name}`", "inline": True},
            {"name": "Failed Step", "value": f"`{step_id}`", "inline": True},
            {"name": "Error", "value": error or "Validation gate failed", "inline": False},
        ]

        context_str = json.dumps(context, indent=2, default=str)[:500]
        fields.append({"name": "Context", "value": f"```json\n{context_str}\n```", "inline": False})

        await self.send_embed(
            title="⚠️ Workflow Escalation",
            description="A workflow step requires human intervention.",
            fields=fields,
            color=discord.Color.orange().value,
        )

    async def send_battle_plan(self, plan: dict) -> None:
        """Send weekly battle plan."""
        macro = plan.get("macro_view", "N/A")
        focus_tickers = plan.get("focus_tickers", [])
        top_ideas = plan.get("top_ideas", [])

        fields = [
            {"name": "Macro View", "value": macro, "inline": False},
            {"name": "Focus Tickers", "value": ", ".join(f"`{t}`" for t in focus_tickers), "inline": False},
            {"name": "Top Ideas", "value": f"{len(top_ideas)} trade ideas identified", "inline": False},
        ]

        await self.send_embed(
            title="📊 Weekly Battle Plan",
            description="Analysis complete for the week ahead.",
            fields=fields,
            color=discord.Color.blue().value,
        )

    async def send_position_update(self, position: dict, action: str) -> None:
        """Send position management update."""
        ticker = position.get("ticker", "?")
        contract = position.get("contract", "?")
        pnl = position.get("pnl", 0)
        pnl_pct = position.get("pnl_pct", 0)

        if action == "ENTRY":
            color = discord.Color.blue()
            title = "📥 Position Entry"
        elif action == "EXIT":
            color = discord.Color.green() if pnl > 0 else discord.Color.red()
            title = "📤 Position Exit"
        else:
            color = discord.Color.gold()
            title = "🔄 Position Adjustment"

        fields = [
            {"name": "Ticker", "value": f"`{ticker}`", "inline": True},
            {"name": "Contract", "value": f"`{contract}`", "inline": True},
            {"name": "Action", "value": action, "inline": True},
        ]

        if action == "EXIT":
            fields.append({"name": "P&L", "value": f"${pnl:.2f} ({pnl_pct:+.1f}%)", "inline": False})

        await self.send_embed(
            title=title,
            description=f"Position update for {ticker}",
            fields=fields,
            color=color.value,
        )

    # --- Chat commands ---

    async def _cmd_help(self, channel, args: list[str]) -> None:
        embed = discord.Embed(
            title="OpenClaw Commands",
            description="Available chat commands:",
            color=discord.Color.blue(),
        )
        for name, desc in [
            ("`!status`", "Open positions, pending recommendations, next jobs"),
            ("`!watchlist`", "Current watchlist tickers"),
            ("`!analyze <TICKER>`", "Run on-demand trade thesis (~2 min)"),
            ("`!portfolio`", "Account summary, exposure, recent P&L"),
            ("`!tick`", "Force a position manager tick now"),
            ("`!test-trade <TICKER>`", "Insert a mock recommendation for E2E testing"),
            ("`!help`", "Show this message"),
        ]:
            embed.add_field(name=name, value=desc, inline=False)
        await channel.send(embed=embed)

    async def _cmd_status(self, channel, args: list[str]) -> None:
        if not self._db:
            await channel.send("Database not connected.")
            return

        positions = await self._db.get_open_positions(account_type="live")
        pending = await self._db.get_pending_recommendations()
        approved = await self._db.get_approved_recommendations()

        embed = discord.Embed(title="System Status", color=discord.Color.blue())

        if positions:
            lines = []
            for p in positions[:10]:
                pnl = p.get("unrealized_pnl", 0)
                pnl_str = f"+${pnl}" if pnl >= 0 else f"-${abs(pnl)}"
                lines.append(
                    f"`{p['ticker']}` {p.get('right', '?')}"
                    f" ${p.get('strike', '?')} {p.get('expiry', '?')}"
                    f" — {pnl_str}"
                )
            embed.add_field(
                name=f"Open Positions ({len(positions)})",
                value="\n".join(lines),
                inline=False,
            )
        else:
            embed.add_field(name="Open Positions", value="None", inline=False)

        if pending:
            lines = [
                f"#{r.get('id', '?')} `{r.get('ticker', '?')}`"
                f" {r.get('right', '?')} ${r.get('strike', '?')}"
                for r in pending[:5]
            ]
            embed.add_field(
                name=f"Pending Review ({len(pending)})",
                value="\n".join(lines),
                inline=False,
            )
        else:
            embed.add_field(name="Pending Review", value="None", inline=False)

        if approved:
            lines = [
                f"#{r.get('id', '?')} `{r.get('ticker', '?')}`"
                for r in approved[:5]
            ]
            embed.add_field(
                name=f"Approved / Awaiting Exec ({len(approved)})",
                value="\n".join(lines),
                inline=False,
            )

        embed.add_field(
            name="Scheduled Jobs",
            value=(
                "Pre-market research: **8:00 AM ET** Mon-Fri\n"
                "Midday position check: **12:30 PM ET** Mon-Fri\n"
                "Post-market check: **4:30 PM ET** Mon-Fri\n"
                "Weekly deep dive: **10:00 AM ET** Saturday"
            ),
            inline=False,
        )

        await channel.send(embed=embed)

    async def _cmd_watchlist(self, channel, args: list[str]) -> None:
        if not self._db:
            await channel.send("Database not connected.")
            return

        watchlist = await self._db.get_watchlist()
        embed = discord.Embed(title="Watchlist", color=discord.Color.blue())

        if watchlist:
            lines = []
            for w in watchlist:
                notes = w.get("notes") or ""
                sector = w.get("sector", "")
                line = f"`{w['ticker']}`"
                if sector:
                    line += f" — {sector}"
                if notes:
                    line += f" ({notes})"
                lines.append(line)
            embed.description = "\n".join(lines)
        else:
            embed.description = "Watchlist is empty."

        await channel.send(embed=embed)

    async def _cmd_analyze(self, channel, args: list[str]) -> None:
        if not self._db or not self._engine:
            await channel.send("Engine not connected. Cannot run analysis.")
            return
        if not args:
            await channel.send("Usage: `!analyze <TICKER>`")
            return

        ticker = args[0].upper()

        # Check for open live positions — route to position-review if found
        try:
            open_positions = await self._db.get_open_positions_for_ticker(ticker, account_type="live")
        except Exception:
            logger.warning("Failed to check positions for %s", ticker)
            open_positions = []

        if open_positions:
            n = len(open_positions)
            await channel.send(
                f"Found **{n}** open position(s) for **{ticker}** — running position review..."
            )
            asyncio.create_task(self._run_position_review_from_analyze(channel, ticker, open_positions))
        else:
            await channel.send(f"Analyzing **{ticker}**... this may take ~2 minutes.")
            asyncio.create_task(self._run_analyze(channel, ticker))

    async def _run_analyze(self, channel, ticker: str) -> None:
        try:
            from decimal import Decimal

            from openclaw.workflows import get_workflow
            from schemas.research import ResearchRequest
            from schemas.risk import RiskVerification
            from schemas.thesis import Thesis

            workflow = get_workflow("trade-thesis")
            result = await self._engine.run(workflow, ResearchRequest(ticker=ticker))

            if result is None:
                await channel.send(f"Analysis for **{ticker}** — workflow produced no result.")
                return

            # Prefer critic-adjusted thesis over raw analyst thesis
            thesis = result.step_outputs.get("critique_deep") or result.step_outputs.get("critique") or result.step_outputs.get("evaluate")

            # Save thesis regardless of outcome
            thesis_id = None
            if isinstance(thesis, Thesis) and self._db:
                from openclaw.scheduler import _classify_thesis_outcome
                status, reason = _classify_thesis_outcome(result)
                try:
                    thesis_id = await self._db.save_thesis(
                        result.run_id, thesis.model_dump(),
                        status=status, rejection_reason=reason,
                    )
                except Exception:
                    logger.exception("Failed to save thesis for %s", ticker)

            if not isinstance(thesis, Thesis):
                await channel.send(f"Analysis for **{ticker}** — did not pass evaluation gate.")
                return

            verification = result.step_outputs.get("verify")

            # Programmatic contract selection using real IB data
            if (
                not result.aborted
                and isinstance(verification, RiskVerification)
                and verification.approved
                and self._position_manager
                and thesis.recommended_contract is None
            ):
                try:
                    from ib.contract_selector import ContractSelector

                    selector = ContractSelector(self._position_manager.ib)
                    selected = await selector.select(thesis)
                    if selected:
                        thesis.recommended_contract = selected
                    else:
                        logger.info("ContractSelector found no suitable contract for %s", ticker)
                except Exception as e:
                    logger.warning("Contract selection failed for %s: %s", ticker, e)

            # Show analysis embed
            color = (
                discord.Color.green() if thesis.direction == "bullish"
                else discord.Color.red() if thesis.direction == "bearish"
                else discord.Color.gold()
            )
            embed = discord.Embed(title=f"Analysis: {ticker}", color=color)
            embed.add_field(name="Direction", value=thesis.direction.capitalize(), inline=True)
            embed.add_field(name="Score", value=f"{thesis.scores.overall}/10", inline=True)
            if result.aborted:
                embed.add_field(name="Status", value=f"Filtered ({result.abort_step})", inline=True)
            if thesis.recommended_contract:
                embed.add_field(name="Contract", value=str(thesis.recommended_contract), inline=False)
            if thesis.thesis_text:
                embed.add_field(name="Thesis", value=thesis.thesis_text[:1024], inline=False)
            await channel.send(embed=embed)

            if result.aborted:
                return

            # Save recommendation if all gates passed
            if (
                not isinstance(verification, RiskVerification)
                or not verification.approved
                or thesis.recommended_contract is None
                or thesis_id is None
            ):
                return

            rec_id = await self._save_recommendation_with_id(
                result, thesis, verification, ticker, thesis_id
            )
            if rec_id is None:
                return

            # Auto-approve or show buttons
            if self._auto_approve:
                await self._auto_approve_rec(channel, rec_id, ticker)
            else:
                await self.send_recommendation({
                    "id": rec_id,
                    "ticker": ticker,
                    "direction": thesis.direction,
                    "contract": str(thesis.recommended_contract),
                    "position_size_usd": str(
                        verification.position_size_pct * Decimal("2000")
                    ),
                    "overall_score": thesis.scores.overall,
                })

        except Exception as e:
            logger.exception("!analyze failed for %s", ticker)
            await channel.send(f"Analysis for **{ticker}** failed: {e}")

    async def _run_position_review_from_analyze(
        self, channel, ticker: str, positions: list[dict]
    ) -> None:
        """Run position-review workflow triggered by !analyze when open positions exist."""
        try:
            import datetime as _dt
            import zoneinfo

            from agents.reviewer import ReviewerAgent
            from openclaw.workflows import get_workflow
            from schemas.research import ResearchRequest
            from schemas.review import PositionReview

            ET = zoneinfo.ZoneInfo("America/New_York")
            workflow = get_workflow("position-review")

            for pos in positions:
                position_id = pos.get("id")
                if position_id is None:
                    logger.error("Position missing 'id' field: %s", pos)
                    continue

                reviewer = ReviewerAgent(llm=self._engine.llm, db=self._db)
                reviewer.set_review_context(pos)
                original_reviewer = self._engine.agents.get("reviewer")
                self._engine.agents["reviewer"] = reviewer

                try:
                    result = await self._engine.run(
                        workflow, ResearchRequest(ticker=ticker, mode="manual")
                    )
                except Exception:
                    logger.exception("Position-review failed for %s #%s", ticker, position_id)
                    await channel.send(f"Review failed for **{ticker}** position #{position_id}.")
                    continue
                finally:
                    if original_reviewer is not None:
                        self._engine.agents["reviewer"] = original_reviewer
                    else:
                        self._engine.agents.pop("reviewer", None)

                if result is None:
                    await channel.send(f"Review aborted for **{ticker}** position #{position_id}.")
                    continue

                # Save research summary
                try:
                    research_output = result.step_outputs.get("research")
                    if research_output is not None:
                        await self._db.save_research_summary(
                            run_id=result.run_id, ticker=ticker, mode="position_review",
                            summary=research_output.model_dump(),
                            opportunity_score=research_output.opportunity_score,
                        )
                except Exception:
                    logger.warning("Failed to save research summary for %s review", ticker, exc_info=True)

                review_output = result.step_outputs.get("review")
                if not isinstance(review_output, PositionReview):
                    await channel.send(f"No review output for **{ticker}** position #{position_id}.")
                    continue

                # Save review
                review_id = None
                try:
                    review_id = await self._db.save_position_review(
                        run_id=result.run_id,
                        position_id=position_id,
                        review_type="manual",
                        review_data=review_output.model_dump(),
                    )
                except Exception:
                    logger.exception("Failed to save review for %s #%s", ticker, position_id)

                # Show review embed
                action = review_output.recommended_action
                urgent = action in ("close", "reduce")
                color = (
                    discord.Color.red() if urgent
                    else discord.Color.green() if action == "hold"
                    else discord.Color.gold()
                )
                embed = discord.Embed(
                    title=f"{'URGENT ' if urgent else ''}Position Review: {ticker} #{position_id}",
                    color=color,
                )
                embed.add_field(name="Action", value=action.upper(), inline=True)
                embed.add_field(name="Thesis Valid", value=str(review_output.thesis_still_valid), inline=True)
                pnl_pct = review_output.pnl_pct or 0.0
                embed.add_field(name="P&L", value=f"{pnl_pct:+.1f}%", inline=True)
                embed.add_field(name="Reasoning", value=review_output.reasoning[:1024], inline=False)
                await channel.send(embed=embed)

                # Auto-execute if not hold
                if self._position_manager and action != "hold" and review_id:
                    # Defer "add" to market hours
                    now_et = _dt.datetime.now(ET)
                    market_open = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
                    if action == "add" and now_et < market_open:
                        logger.info("Deferring add for %s #%s until market open", ticker, position_id)
                        await channel.send(
                            f"Deferring **add** for **{ticker}** #{position_id} until market open."
                        )
                        try:
                            await self._db.update_review_execution(review_id, "deferred")
                        except Exception:
                            logger.exception("Failed to update review execution for #%s", review_id)
                    else:
                        try:
                            from ib.types import OptionsPosition as _OP

                            fresh_pos = await self._db.get_position_by_id(position_id)
                            if fresh_pos and fresh_pos.get("status") == "open":
                                pos_obj = _OP(**fresh_pos)
                                exec_status, exec_qty, exec_pnl = await self._position_manager.execute_review(
                                    review_output.model_dump(), pos_obj
                                )
                                await channel.send(
                                    f"Executed **{action}** for **{ticker}** #{position_id}: "
                                    f"status={exec_status}, qty={exec_qty}"
                                )
                            else:
                                exec_status, exec_qty, exec_pnl = "skipped", 0, None
                                await channel.send(
                                    f"Position #{position_id} no longer open — skipped execution."
                                )
                        except Exception:
                            logger.exception("Failed to execute review for %s #%s", ticker, position_id)
                            exec_status, exec_qty, exec_pnl = "failed", 0, None
                            await channel.send(f"Execution failed for **{ticker}** #{position_id}.")

                        try:
                            await self._db.update_review_execution(
                                review_id, exec_status, exec_qty, exec_pnl,
                            )
                        except Exception:
                            logger.exception("Failed to update review execution for #%s", review_id)
                elif review_id:
                    try:
                        await self._db.update_review_execution(review_id, "skipped")
                    except Exception:
                        logger.exception("Failed to update review execution for #%s", review_id)

        except Exception as e:
            logger.exception("Position review via !analyze failed for %s", ticker)
            await channel.send(f"Position review for **{ticker}** failed: {e}")

    async def _save_recommendation_with_id(
        self, result, thesis, verification, ticker: str, thesis_id: int
    ) -> int | None:
        """Save a recommendation to DB using a pre-saved thesis_id. Returns rec_id or None."""
        from decimal import Decimal

        try:
            # Get equity from IB if position manager is available
            equity = Decimal("200000")
            if self._position_manager:
                try:
                    import asyncio
                    account = await asyncio.wait_for(
                        self._position_manager.ib.account_summary(), timeout=10.0
                    )
                    equity = account.net_liquidation
                except Exception as e:
                    logger.warning("IB account_summary failed, using default: %s", e)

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
            rec_id = await self._db.save_recommendation(thesis_id, result.run_id, rec_data)
            logger.info("Recommendation #%d saved for %s (size: $%s)", rec_id, ticker, position_size_usd)
            return rec_id
        except Exception:
            logger.exception("Failed to save recommendation for %s", ticker)
            return None

    async def _auto_approve_rec(self, channel, rec_id: int, ticker: str) -> None:
        """Auto-approve a recommendation and trigger execution."""
        try:
            await self._db.approve_recommendation(rec_id)
            logger.info("Auto-approved recommendation #%d for %s", rec_id, ticker)
            await channel.send(
                f"Auto-approved recommendation **#{rec_id}** for **{ticker}** — executing now..."
            )

            if self._position_manager:
                rec = await self._db.get_recommendation(rec_id)
                if rec:
                    await self._position_manager._execute_recommendation(rec)
                    await channel.send(f"Recommendation **#{rec_id}** executed.")
        except Exception as e:
            logger.exception("Failed to auto-approve recommendation #%d", rec_id)
            await channel.send(f"Auto-approve failed for #{rec_id}: {e}")

    async def _cmd_portfolio(self, channel, args: list[str]) -> None:
        if not self._db:
            await channel.send("Database not connected.")
            return

        positions = await self._db.get_open_positions(account_type="live")
        exposure = await self._db.get_total_options_exposure(account_type="live")
        realized_pnl = await self._db.get_total_realized_pnl(account_type="live")
        closed_count = await self._db.get_closed_positions_count(account_type="live")

        embed = discord.Embed(title="Portfolio Summary", color=discord.Color.blue())

        # IB account data (if position manager is connected)
        if self._position_manager:
            try:
                account = await self._position_manager.ib.account_summary()
                embed.add_field(
                    name="Net Liquidation",
                    value=f"${account.net_liquidation:,.2f}",
                    inline=True,
                )
                embed.add_field(
                    name="Buying Power",
                    value=f"${account.buying_power:,.2f}",
                    inline=True,
                )
                embed.add_field(
                    name="Available Funds",
                    value=f"${account.available_funds:,.2f}",
                    inline=True,
                )
            except Exception as e:
                logger.warning("Failed to fetch IB account summary: %s", e)
                embed.add_field(
                    name="IB Account", value="Unavailable", inline=False,
                )

        embed.add_field(name="Options Exposure", value=f"${exposure:,.2f}", inline=True)
        embed.add_field(name="Open Positions", value=str(len(positions)), inline=True)

        total_unrealized = sum(float(p.get("unrealized_pnl", 0) or 0) for p in positions)
        ur_prefix = "+" if total_unrealized >= 0 else ""
        embed.add_field(
            name="Unrealized P&L",
            value=f"{ur_prefix}${total_unrealized:,.2f}",
            inline=True,
        )

        r_prefix = "+" if realized_pnl >= 0 else ""
        embed.add_field(
            name="Realized P&L",
            value=f"{r_prefix}${realized_pnl:,.2f} ({closed_count} closed)",
            inline=True,
        )

        total_pnl = total_unrealized + float(realized_pnl)
        t_prefix = "+" if total_pnl >= 0 else ""
        color = discord.Color.green() if total_pnl >= 0 else discord.Color.red()
        embed.color = color
        embed.add_field(
            name="Total P&L",
            value=f"**{t_prefix}${total_pnl:,.2f}**",
            inline=True,
        )

        if positions:
            lines = []
            for p in positions[:15]:
                pnl = float(p.get("unrealized_pnl", 0) or 0)
                pnl_str = f"+${pnl:,.2f}" if pnl >= 0 else f"-${abs(pnl):,.2f}"
                cost = float(p.get("cost_basis", 0) or 0)
                lines.append(
                    f"`{p['ticker']}` {p.get('right', '?')}"
                    f" ${p.get('strike', '?')} {p.get('expiry', '?')}"
                    f" | cost ${cost:,.0f} | P&L {pnl_str}"
                )
            embed.add_field(name="Positions", value="\n".join(lines), inline=False)

        await channel.send(embed=embed)

    async def _cmd_tick(self, channel, args: list[str]) -> None:
        if not self._position_manager:
            await channel.send("Position manager not connected.")
            return

        await channel.send("Running position manager tick...")
        try:
            await self._position_manager._tick()
            await channel.send("Position tick complete.")
        except Exception as e:
            logger.exception("!tick failed")
            await channel.send(f"Position tick failed: {e}")

    async def _cmd_test_trade(self, channel, args: list[str]) -> None:
        """Insert a recommendation using real market data for E2E testing."""
        if not self._db:
            await channel.send("Database not connected.")
            return
        if not self._position_manager:
            await channel.send("Position manager not connected — cannot query market data.")
            return

        import datetime as dt
        from schemas.thesis import ContractSpec

        ticker = args[0].upper() if args else "AAPL"
        ib = self._position_manager.ib

        await channel.send(f"Fetching live market data for **{ticker}**...")

        try:
            # 1. Get current stock price
            stock_price = await ib.get_stock_price(ticker)

            # 2. Find option expiry ~30 days out
            expirations = await ib.get_option_expirations(ticker)
            target_date = dt.date.today() + dt.timedelta(days=30)
            expiry = min(expirations, key=lambda d: abs((d - target_date).days))

            # 3. Pick ATM strike (round to nearest $5)
            strike = round(float(stock_price) / 5) * 5
            strike_dec = Decimal(str(strike))

            # 4. Get real option quote
            spec = ContractSpec(
                ticker=ticker,
                right="call",
                strike=strike_dec,
                expiry=expiry,
                entry_price_low=Decimal("0"),
                entry_price_high=Decimal("999"),
            )
            quote = await ib.get_option_quote(spec)

            entry_low = quote.bid if quote.bid > 0 else quote.mid * Decimal("0.95")
            entry_high = quote.ask if quote.ask > 0 else quote.mid * Decimal("1.05")

            price_per_contract = quote.mid * 100  # Options multiplier

            await channel.send(
                f"**{ticker}** stock @ ${stock_price:.2f} | "
                f"C{strike} exp {expiry} — "
                f"bid ${quote.bid:.2f} / ask ${quote.ask:.2f} / mid ${quote.mid:.2f} | "
                f"IV {quote.iv:.1%} delta {quote.delta:.2f}\n"
                f"**1 contract = ${price_per_contract:.2f}**"
            )

            # 5. Size: 1 contract for test trades (paper accounts have inflated equity)
            position_size_usd = price_per_contract

            # 6. Create workflow run + thesis + recommendation with real data
            run_id = await self._db.create_workflow_run(
                "test-trade", "manual", {"ticker": ticker}
            )

            thesis_id = await self._db.save_thesis(run_id, {
                "ticker": ticker,
                "direction": "bullish",
                "thesis_text": f"E2E test trade for {ticker} @ ${stock_price:.2f}",
                "catalyst": json.dumps({"type": "other", "description": "Manual E2E test"}),
                "scores": {"overall": 7, "information_edge": 7, "volatility_pricing": 7,
                           "technical_alignment": 7, "catalyst_clarity": 7, "risk_reward_ratio": 2.0},
                "supporting_evidence": [f"Stock price: ${stock_price:.2f}"],
                "risks": ["This is a test trade"],
            }, status="approved")

            rec_data = {
                "contract": {
                    "ticker": ticker,
                    "right": "call",
                    "strike": str(strike),
                    "expiry": expiry.isoformat(),
                    "entry_price_low": str(entry_low),
                    "entry_price_high": str(entry_high),
                },
                "position_size_pct": "2.0",
                "position_size_usd": str(position_size_usd),
                "exit_targets": ["+50% sell half", "+100% close"],
                "stop_loss": "-50% hard stop",
                "max_hold_days": 30,
                "risk_verification": {"approved": True, "position_size_pct": 2.0,
                                      "max_loss_usd": float(position_size_usd)},
            }
            rec_id = await self._db.save_recommendation(thesis_id, run_id, rec_data)

            # 7. Send approval embed
            await self.send_recommendation({
                "id": rec_id,
                "ticker": ticker,
                "direction": "bullish",
                "contract": f"{ticker} C{strike} {expiry}",
                "position_size_usd": str(position_size_usd),
                "overall_score": 7,
            })

            await channel.send(
                "Click **Approve** above to execute immediately via IB Gateway."
            )

        except Exception as e:
            logger.exception("!test-trade failed")
            await channel.send(f"Failed to create test trade: {e}")

    async def close(self):
        """Shutdown the Discord bot."""
        if self.client:
            await self.client.close()
