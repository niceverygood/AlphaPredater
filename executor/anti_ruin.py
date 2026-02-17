"""
Anti-Ruin Protocol: 연패/드로다운 상황에서 시스템을 보호하는 프로토콜.

드로다운 대응 매트릭스:
- 5% 일일 손실 → position_size를 50%로 축소
- 10% 일일 손실 → 24시간 거래 정지
- 15% 주간 손실 → 레버리지 3x로 제한
- 25% 월간 손실 → 72시간 전체 정지 + 모든 포지션 정리
- 40% 총 손실 → KILL SWITCH: 전체 청산, 시스템 종료
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from core.exceptions import KillSwitchActivatedError
from config.risk_params import (
    MAX_DAILY_LOSS_PCT,
    MAX_WEEKLY_LOSS_PCT,
    MAX_MONTHLY_LOSS_PCT,
    KILL_SWITCH_PCT,
    COOLDOWN_AFTER_DAILY_HALT,
    COOLDOWN_AFTER_MONTHLY_HALT,
)
from brain.models import SystemStatus
from executor.exchange_client import ExchangeClient

logger = get_logger("executor.anti_ruin")


class AntiRuin:
    """
    Anti-Ruin Protocol: Protects the system from catastrophic losses.
    Monitors drawdowns and takes automatic protective actions.
    """

    def __init__(
        self,
        exchange_client: ExchangeClient,
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._exchange = exchange_client
        self._redis = redis
        self._event_bus = event_bus
        self._running = False
        self._task: asyncio.Task | None = None
        self._check_interval = 10  # Check every 10 seconds

    async def start(self) -> None:
        """Start the Anti-Ruin monitoring loop."""
        self._running = True
        self._task = asyncio.create_task(self._monitor_loop())
        logger.info("Anti-Ruin Protocol activated")

    async def stop(self) -> None:
        """Stop monitoring."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Anti-Ruin Protocol deactivated")

    async def _monitor_loop(self) -> None:
        """Main monitoring loop."""
        while self._running:
            try:
                status = await self.check_status()
                await self._evaluate_and_act(status)
                await asyncio.sleep(self._check_interval)
            except KillSwitchActivatedError:
                await self._kill_switch()
                break
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Anti-Ruin monitor error: {e}", exc_info=True)
                await asyncio.sleep(self._check_interval)

    async def check_status(self) -> SystemStatus:
        """Calculate current system status and drawdown levels."""
        try:
            balance = await self._exchange.get_balance()
            total_equity = balance.get("total", 0)
            positions = await self._exchange.get_positions()

            # Get P&L data from Redis
            daily_pnl = await self._get_pnl("daily")
            weekly_pnl = await self._get_pnl("weekly")
            monthly_pnl = await self._get_pnl("monthly")
            max_drawdown = await self._get_max_drawdown()

            # Get current tier
            from config.risk_params import get_tier_name
            tier = get_tier_name(total_equity)

            status = SystemStatus(
                open_positions=len(positions),
                total_equity=total_equity,
                daily_pnl=daily_pnl.get("pnl", 0),
                daily_pnl_pct=daily_pnl.get("pnl_pct", 0),
                weekly_pnl_pct=weekly_pnl.get("pnl_pct", 0),
                monthly_pnl_pct=monthly_pnl.get("pnl_pct", 0),
                max_drawdown_pct=max_drawdown,
                current_tier=tier,
            )

            # Store status in Redis
            await self._redis.set(
                "system:status",
                orjson.dumps(status.model_dump(mode="json")),
                ex=60,
            )

            return status

        except Exception as e:
            logger.error(f"Status check failed: {e}")
            return SystemStatus()

    async def _evaluate_and_act(self, status: SystemStatus) -> None:
        """Evaluate drawdown levels and take appropriate action."""

        # Level 1: 5% daily loss → Reduce position size by 50%
        if status.daily_pnl_pct <= -0.05 and status.daily_pnl_pct > -MAX_DAILY_LOSS_PCT:
            await self._reduce_position_size(0.5)
            await self._alert(
                "⚠️ RISK ALERT: Daily loss 5%",
                f"Position sizes reduced to 50%. Daily P&L: {status.daily_pnl_pct:.1%}",
                severity="warning",
            )

        # Level 2: 10% daily loss → 24h trading halt
        if status.daily_pnl_pct <= -MAX_DAILY_LOSS_PCT:
            await self._halt_trading(COOLDOWN_AFTER_DAILY_HALT, "daily_loss_limit")
            await self._alert(
                "🔴 TRADING HALTED: Daily loss limit hit",
                f"Trading suspended for 24 hours. Daily P&L: {status.daily_pnl_pct:.1%}",
                severity="critical",
            )

        # Level 3: 15% weekly loss → Leverage cap at 3x
        if status.weekly_pnl_pct <= -MAX_WEEKLY_LOSS_PCT:
            await self._reduce_leverage(3)
            await self._alert(
                "🔴 LEVERAGE REDUCED: Weekly loss limit",
                f"Max leverage capped at 3x. Weekly P&L: {status.weekly_pnl_pct:.1%}",
                severity="critical",
            )

        # Level 4: 25% monthly loss → 72h halt + close all
        if status.monthly_pnl_pct <= -MAX_MONTHLY_LOSS_PCT:
            await self._close_all_positions("monthly_loss_limit")
            await self._halt_trading(COOLDOWN_AFTER_MONTHLY_HALT, "monthly_loss_limit")
            await self._alert(
                "🔴🔴 EMERGENCY: Monthly loss limit hit",
                f"ALL positions closed. Trading suspended for 72 hours. "
                f"Monthly P&L: {status.monthly_pnl_pct:.1%}",
                severity="emergency",
            )

        # Level 5: 40% total drawdown → KILL SWITCH
        if status.max_drawdown_pct >= KILL_SWITCH_PCT:
            raise KillSwitchActivatedError(drawdown_pct=status.max_drawdown_pct)

    # ============================================================
    # Protective Actions
    # ============================================================

    async def _reduce_position_size(self, multiplier: float) -> None:
        """Reduce maximum position size by multiplier."""
        data = {
            "position_size_multiplier": multiplier,
            "activated_at": time.time(),
            "expires_at": time.time() + 86400,  # 24h
        }
        await self._redis.set("risk:position_size_override", orjson.dumps(data), ex=86400)
        logger.warning(f"Position size reduced to {multiplier:.0%} of normal")

    async def _halt_trading(self, duration_seconds: int, reason: str) -> None:
        """Halt all new trading for specified duration."""
        data = {
            "until": time.time() + duration_seconds,
            "reason": reason,
            "activated_at": time.time(),
        }
        await self._redis.set("risk:cooldown", orjson.dumps(data), ex=duration_seconds)
        logger.warning(f"⚠️ Trading HALTED for {duration_seconds}s: {reason}")

    async def _reduce_leverage(self, max_leverage: int) -> None:
        """Cap maximum leverage."""
        data = {
            "max_leverage": max_leverage,
            "activated_at": time.time(),
            "expires_at": time.time() + 604800,  # 7 days
        }
        await self._redis.set("risk:leverage_override", orjson.dumps(data), ex=604800)
        logger.warning(f"Maximum leverage capped at {max_leverage}x")

    async def _close_all_positions(self, reason: str) -> None:
        """Close all open positions."""
        logger.warning(f"🔴 Closing ALL positions: {reason}")

        positions = await self._exchange.get_positions()
        for pos in positions:
            symbol = pos.get("symbol", "")
            contracts = float(pos.get("contracts", 0) or 0)
            side = pos.get("side", "")

            if contracts > 0 and symbol:
                try:
                    close_side = "sell" if side == "long" else "buy"
                    await self._exchange.cancel_all_orders(symbol)
                    await self._exchange.create_order(
                        symbol=symbol,
                        side=close_side,
                        type="market",
                        amount=contracts,
                    )
                    logger.info(f"Closed {symbol}")
                except Exception as e:
                    logger.error(f"Failed to close {symbol}: {e}")

    async def _kill_switch(self) -> None:
        """
        🔥 KILL SWITCH: Nuclear option.
        1. Close ALL positions at market price
        2. Cancel ALL pending orders
        3. Mark system as KILLED
        4. Send emergency alert
        5. Stop the process
        """
        logger.error("🔥🔥🔥 KILL SWITCH ACTIVATED 🔥🔥🔥")

        # 1. Close all positions
        await self._close_all_positions("KILL_SWITCH")

        # 2. Mark system as killed
        kill_data = {
            "status": "KILLED",
            "activated_at": time.time(),
            "reason": "Total drawdown exceeded kill switch threshold",
        }
        await self._redis.set("risk:kill_switch", orjson.dumps(kill_data))
        await self._redis.set(
            "system:status",
            orjson.dumps({"status": "killed"}),
        )

        # 3. Send emergency alert
        await self._alert(
            "🔥🔥🔥 KILL SWITCH ACTIVATED 🔥🔥🔥",
            "ALL positions liquidated. System shutting down. "
            "Manual intervention required to restart.",
            severity="emergency",
        )

        # 4. Publish kill event
        await self._event_bus.publish(
            "risk:circuit_break",
            {"type": "kill_switch", "timestamp": time.time()},
            source="anti_ruin",
        )

        logger.error("System marked as KILLED. Manual restart required.")

    # ============================================================
    # Kelly Criterion Position Sizing
    # ============================================================

    @staticmethod
    def calculate_kelly(
        win_rate: float,
        avg_win: float,
        avg_loss: float,
    ) -> float:
        """
        Calculate Kelly Criterion optimal position size.
        Uses Half-Kelly for conservative sizing.

        f* = (p * b - q) / b
        where: p = win_rate, q = 1 - p, b = avg_win / avg_loss

        Returns:
            Optimal fraction of capital (0 = don't bet)
        """
        if avg_loss <= 0 or win_rate <= 0 or win_rate >= 1:
            return 0.0

        b = avg_win / avg_loss  # Win/loss ratio
        p = win_rate
        q = 1 - win_rate

        kelly = (p * b - q) / b

        # Half-Kelly for conservative sizing
        half_kelly = max(0.0, kelly * 0.5)

        return round(half_kelly, 4)

    # ============================================================
    # Helpers
    # ============================================================

    async def _get_pnl(self, period: str) -> dict:
        """Get P&L data from Redis."""
        try:
            raw = await self._redis.get(f"pnl:{period}")
            if raw:
                return orjson.loads(raw)
        except Exception:
            pass
        return {"pnl": 0, "pnl_pct": 0}

    async def _get_max_drawdown(self) -> float:
        """Get maximum drawdown from peak."""
        try:
            raw = await self._redis.get("pnl:drawdown")
            if raw:
                data = orjson.loads(raw)
                return abs(data.get("drawdown_pct", 0))
        except Exception:
            pass
        return 0.0

    async def _alert(self, title: str, message: str, severity: str = "info") -> None:
        """Send alert via event bus (consumed by Telegram bot)."""
        await self._event_bus.publish(
            "risk:alert",
            {
                "title": title,
                "message": message,
                "severity": severity,
                "timestamp": time.time(),
            },
            source="anti_ruin",
        )
