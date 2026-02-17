"""
텔레그램 봇을 통한 실시간 알림 & 수동 제어.

알림 종류:
- 🟢 NEW POSITION
- 🔴 STOP LOSS
- 🟡 TAKE PROFIT
- ⚠️ RISK ALERT
- 🔥 KILL SWITCH
- 📊 DAILY REPORT
- 🧠 BRAIN ANALYSIS

수동 명령어:
- /status, /positions, /pnl, /pause, /resume, /close, /closeall, /settings, /brain
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import orjson
import redis.asyncio as aioredis
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

from core.event_bus import EventBus
from core.logger import get_logger
from config.settings import TelegramSettings
from config.risk_params import RISK_PARAMS

logger = get_logger("dashboard.telegram_bot")


class TelegramBot:
    """
    Telegram bot for alerts and manual control.
    """

    def __init__(
        self,
        settings: TelegramSettings,
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._settings = settings
        self._redis = redis
        self._event_bus = event_bus
        self._app: Application | None = None
        self._chat_id = settings.chat_id

    async def start(self) -> None:
        """Initialize and start the Telegram bot."""
        if not self._settings.enabled or not self._settings.bot_token:
            logger.info("Telegram bot disabled or no token configured")
            return

        self._app = (
            Application.builder()
            .token(self._settings.bot_token)
            .build()
        )

        # Register command handlers
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(CommandHandler("positions", self._cmd_positions))
        self._app.add_handler(CommandHandler("pnl", self._cmd_pnl))
        self._app.add_handler(CommandHandler("pause", self._cmd_pause))
        self._app.add_handler(CommandHandler("resume", self._cmd_resume))
        self._app.add_handler(CommandHandler("close", self._cmd_close))
        self._app.add_handler(CommandHandler("closeall", self._cmd_closeall))
        self._app.add_handler(CommandHandler("settings", self._cmd_settings))
        self._app.add_handler(CommandHandler("brain", self._cmd_brain))
        self._app.add_handler(CommandHandler("help", self._cmd_help))

        # Subscribe to events for automatic alerts
        self._event_bus.subscribe("executor:order", self._on_order_event)
        self._event_bus.subscribe("risk:alert", self._on_risk_alert)
        self._event_bus.subscribe("risk:circuit_break", self._on_circuit_break)
        self._event_bus.subscribe("brain:recommendation", self._on_brain_recommendation)

        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling()

        logger.info("Telegram bot started")

    async def stop(self) -> None:
        """Stop the bot."""
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
        logger.info("Telegram bot stopped")

    # ============================================================
    # Alert Sending
    # ============================================================

    async def send_message(self, text: str, parse_mode: str = "HTML") -> None:
        """Send a message to the configured chat."""
        if not self._app or not self._chat_id:
            return
        try:
            await self._app.bot.send_message(
                chat_id=self._chat_id,
                text=text,
                parse_mode=parse_mode,
            )
        except Exception as e:
            logger.error(f"Failed to send Telegram message: {e}")

    async def send_new_position_alert(self, data: dict) -> None:
        """Send new position alert."""
        direction_emoji = "🟢" if data.get("direction") == "LONG" else "🔴"
        tp_list = data.get("take_profit", [0, 0, 0])

        entry = data.get("entry_price", 0)
        sl = data.get("stop_loss", 0)
        sl_pct = abs(entry - sl) / entry * 100 if entry else 0

        text = (
            f"{direction_emoji} <b>NEW {data.get('direction', '')} POSITION</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Symbol: <b>{data.get('symbol', '')}</b>\n"
            f"Entry: ${entry:,.2f}\n"
            f"Stop Loss: ${sl:,.2f} (-{sl_pct:.1f}%)\n"
        )

        if len(tp_list) >= 3:
            for i, tp in enumerate(tp_list):
                tp_pct = abs(tp - entry) / entry * 100 if entry else 0
                pct_size = [30, 30, 40][i]
                text += f"TP{i+1}: ${tp:,.2f} (+{tp_pct:.1f}%) [{pct_size}%]\n"

        text += (
            f"Leverage: {data.get('leverage', 0)}x\n"
            f"Confidence: {data.get('confidence', 0):.0%}\n"
            f"━━━━━━━━━━━━━━━━━"
        )

        await self.send_message(text)

    # ============================================================
    # Event Handlers
    # ============================================================

    async def _on_order_event(self, data: dict) -> None:
        """Handle order events."""
        action = data.get("action", "")
        if action == "new_position":
            await self.send_new_position_alert(data)

    async def _on_risk_alert(self, data: dict) -> None:
        """Handle risk alert events."""
        severity = data.get("severity", "info")
        title = data.get("title", "Risk Alert")
        message = data.get("message", "")

        emoji = {"info": "ℹ️", "warning": "⚠️", "critical": "🔴", "emergency": "🔥"}.get(
            severity, "⚠️"
        )

        text = f"{emoji} <b>{title}</b>\n\n{message}"
        await self.send_message(text)

    async def _on_circuit_break(self, data: dict) -> None:
        """Handle circuit breaker events."""
        text = (
            "🔥🔥🔥 <b>KILL SWITCH ACTIVATED</b> 🔥🔥🔥\n\n"
            "All positions have been liquidated.\n"
            "System is shutting down.\n"
            "Manual intervention required to restart."
        )
        await self.send_message(text)

    async def _on_brain_recommendation(self, data: dict) -> None:
        """Handle brain recommendation events."""
        count = data.get("count", 0)
        recs = data.get("recommendations", [])

        text = f"🧠 <b>BRAIN ANALYSIS</b>\n\n{count} recommendations:\n"
        for rec in recs:
            emoji = "🟢" if rec.get("direction") == "LONG" else "🔴"
            text += (
                f"{emoji} {rec.get('symbol')} "
                f"({rec.get('direction')}) "
                f"Confidence: {rec.get('confidence', 0):.0%}\n"
            )

        await self.send_message(text)

    # ============================================================
    # Command Handlers
    # ============================================================

    async def _cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /status command."""
        raw = await self._redis.get("system:status")
        if not raw:
            await update.message.reply_text("System status not available")
            return

        status = orjson.loads(raw)
        text = (
            "📊 <b>System Status</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Status: {status.get('status', 'unknown')}\n"
            f"Equity: ${status.get('total_equity', 0):,.2f}\n"
            f"Open Positions: {status.get('open_positions', 0)}\n"
            f"Tier: {status.get('current_tier', 'N/A')}\n"
            f"Daily P&L: {status.get('daily_pnl_pct', 0):.2%}\n"
            f"Max Drawdown: {status.get('max_drawdown_pct', 0):.2%}\n"
            f"━━━━━━━━━━━━━━━━━"
        )
        await update.message.reply_html(text)

    async def _cmd_positions(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /positions command."""
        keys = []
        cursor = 0
        while True:
            cursor, batch = await self._redis.scan(cursor, match="position:*", count=100)
            keys.extend(batch)
            if cursor == 0:
                break

        if not keys:
            await update.message.reply_text("No open positions")
            return

        text = "📈 <b>Open Positions</b>\n━━━━━━━━━━━━━━━━━\n"
        for key in keys:
            raw = await self._redis.get(key)
            if raw:
                pos = orjson.loads(raw)
                pnl_pct = pos.get("unrealized_pnl_pct", 0)
                emoji = "🟢" if pnl_pct >= 0 else "🔴"
                text += (
                    f"{emoji} {pos.get('symbol', 'N/A')}\n"
                    f"   {pos.get('direction', '')} @ {pos.get('entry_price', 0):.2f}\n"
                    f"   P&L: {pnl_pct:.2%} | Lev: {pos.get('leverage', 0)}x\n\n"
                )

        await update.message.reply_html(text)

    async def _cmd_pnl(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /pnl command."""
        daily = await self._redis.get("pnl:daily")
        monthly = await self._redis.get("pnl:monthly")

        daily_data = orjson.loads(daily) if daily else {"pnl": 0, "pnl_pct": 0}
        monthly_data = orjson.loads(monthly) if monthly else {"pnl": 0, "pnl_pct": 0}

        text = (
            "💰 <b>P&L Summary</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Today: ${daily_data.get('pnl', 0):,.2f} ({daily_data.get('pnl_pct', 0):.2%})\n"
            f"Month: ${monthly_data.get('pnl', 0):,.2f} ({monthly_data.get('pnl_pct', 0):.2%})\n"
            f"━━━━━━━━━━━━━━━━━"
        )
        await update.message.reply_html(text)

    async def _cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /pause command."""
        await self._redis.set(
            "risk:cooldown",
            orjson.dumps({"until": 9999999999, "reason": "manual_pause", "activated_at": 0}),
        )
        await update.message.reply_text("⏸ Trading paused. Use /resume to restart.")

    async def _cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /resume command."""
        await self._redis.delete("risk:cooldown")
        await update.message.reply_text("▶️ Trading resumed.")

    async def _cmd_close(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /close [symbol] command."""
        args = context.args
        if not args:
            await update.message.reply_text("Usage: /close BTCUSDT")
            return

        symbol = args[0].upper()
        # Publish close event for OrderManager to handle
        await self._event_bus.publish(
            "executor:command",
            {"action": "close_position", "symbol": symbol},
            source="telegram_bot",
        )
        await update.message.reply_text(f"🔄 Closing position: {symbol}")

    async def _cmd_closeall(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /closeall command."""
        await self._event_bus.publish(
            "executor:command",
            {"action": "close_all", "reason": "manual_telegram"},
            source="telegram_bot",
        )
        await update.message.reply_text("🔄 Closing ALL positions...")

    async def _cmd_settings(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /settings command."""
        text = (
            "⚙️ <b>Risk Parameters</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Max Position: {RISK_PARAMS['MAX_POSITION_SIZE_PCT']:.0%}\n"
            f"Max Leverage: {RISK_PARAMS['MAX_LEVERAGE']}x\n"
            f"Max Positions: {RISK_PARAMS['MAX_OPEN_POSITIONS']}\n"
            f"Stop Loss: {RISK_PARAMS['STOP_LOSS_PCT']:.0%}\n"
            f"Min R:R: 1:{RISK_PARAMS['MIN_RISK_REWARD']:.0f}\n"
            f"Daily Limit: {RISK_PARAMS['MAX_DAILY_LOSS_PCT']:.0%}\n"
            f"Monthly Limit: {RISK_PARAMS['MAX_MONTHLY_LOSS_PCT']:.0%}\n"
            f"Kill Switch: {RISK_PARAMS['KILL_SWITCH_PCT']:.0%}\n"
            f"━━━━━━━━━━━━━━━━━"
        )
        await update.message.reply_html(text)

    async def _cmd_brain(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /brain command."""
        raw = await self._redis.get("brain:latest_analysis")
        if not raw:
            await update.message.reply_text("No recent analysis available")
            return

        analysis = orjson.loads(raw)
        text = (
            "🧠 <b>Latest Brain Analysis</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"Time: {analysis.get('timestamp', 'N/A')}\n"
            f"Candidates: {analysis.get('candidates_count', 0)}\n"
            f"Recommendations: {analysis.get('recommendations_count', 0)}\n"
        )

        for rec in analysis.get("recommendations", []):
            emoji = "🟢" if rec.get("direction") == "LONG" else "🔴"
            text += (
                f"\n{emoji} #{rec.get('rank')} {rec.get('symbol')}\n"
                f"   {rec.get('direction')} @ ${rec.get('entry_price', 0):,.2f}\n"
                f"   Confidence: {rec.get('confidence', 0):.0%}\n"
            )

        await update.message.reply_html(text)

    async def _cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /help command."""
        text = (
            "🤖 <b>Alpha Predator Commands</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            "/status - System status\n"
            "/positions - Open positions\n"
            "/pnl - P&L summary\n"
            "/pause - Pause trading\n"
            "/resume - Resume trading\n"
            "/close [symbol] - Close position\n"
            "/closeall - Close all positions\n"
            "/settings - Risk parameters\n"
            "/brain - Latest analysis\n"
            "/help - This message\n"
            f"━━━━━━━━━━━━━━━━━"
        )
        await update.message.reply_html(text)
