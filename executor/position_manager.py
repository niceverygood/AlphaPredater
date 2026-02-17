"""
포지션 모니터링 & 관리.
오픈 포지션의 실시간 추적, 트레일링 스탑 관리, P&L 계산.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.risk_params import (
    TRAILING_STOP_ACTIVATION,
    TRAILING_STOP_LOCK_PCT,
)
from brain.models import Direction
from executor.exchange_client import ExchangeClient

logger = get_logger("executor.position_manager")


class PositionManager:
    """
    Monitors and manages open positions.
    Handles trailing stops, P&L tracking, and position lifecycle.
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
        self._check_interval = 5  # Check every 5 seconds

    async def start(self) -> None:
        """Start position monitoring."""
        self._running = True
        self._task = asyncio.create_task(self._monitor_loop())
        logger.info("Position manager started")

    async def stop(self) -> None:
        """Stop monitoring."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Position manager stopped")

    async def _monitor_loop(self) -> None:
        """Main monitoring loop."""
        while self._running:
            try:
                positions = await self._exchange.get_positions()
                for pos in positions:
                    await self._check_position(pos)

                # Update aggregate P&L
                await self._update_pnl(positions)

                await asyncio.sleep(self._check_interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Position monitor error: {e}", exc_info=True)
                await asyncio.sleep(self._check_interval)

    async def _check_position(self, position: dict) -> None:
        """Check a single position for trailing stop activation."""
        symbol = position.get("symbol", "")
        if not symbol:
            return

        # Get stored position data
        raw = await self._redis.get(f"position:{symbol}")
        if not raw:
            return

        pos_data = orjson.loads(raw)
        entry_price = pos_data.get("entry_price", 0)
        direction = pos_data.get("direction", "LONG")

        if entry_price <= 0:
            return

        # Get current price
        current_price = float(position.get("markPrice", 0) or position.get("entryPrice", 0))
        if current_price <= 0:
            return

        # Calculate unrealized P&L
        if direction == "LONG":
            pnl_pct = (current_price - entry_price) / entry_price
        else:
            pnl_pct = (entry_price - current_price) / entry_price

        # Update position data with current state
        pos_data["current_price"] = current_price
        pos_data["unrealized_pnl_pct"] = pnl_pct
        pos_data["last_checked"] = time.time()
        await self._redis.set(
            f"position:{symbol}",
            orjson.dumps(pos_data),
            ex=604800,
        )

        # Check trailing stop activation
        sl_pct = abs(entry_price - pos_data.get("stop_loss", 0)) / entry_price
        risk_multiple = pnl_pct / sl_pct if sl_pct > 0 else 0

        if risk_multiple >= TRAILING_STOP_ACTIVATION:
            await self._manage_trailing_stop(symbol, pos_data, current_price, pnl_pct)

    async def _manage_trailing_stop(
        self,
        symbol: str,
        pos_data: dict,
        current_price: float,
        pnl_pct: float,
    ) -> None:
        """Manage trailing stop for a profitable position."""
        direction = pos_data.get("direction", "LONG")
        entry_price = pos_data.get("entry_price", 0)

        # Calculate trailing stop level: lock in X% of unrealized profit
        profit_to_lock = pnl_pct * TRAILING_STOP_LOCK_PCT

        if direction == "LONG":
            new_sl = entry_price * (1 + profit_to_lock)
        else:
            new_sl = entry_price * (1 - profit_to_lock)

        current_sl = pos_data.get("trailing_stop", pos_data.get("stop_loss", 0))

        # Only move stop in favorable direction
        should_update = False
        if direction == "LONG" and new_sl > current_sl:
            should_update = True
        elif direction == "SHORT" and new_sl < current_sl:
            should_update = True

        if should_update:
            pos_data["trailing_stop"] = new_sl
            await self._redis.set(
                f"position:{symbol}",
                orjson.dumps(pos_data),
                ex=604800,
            )

            # Update the stop order on exchange
            try:
                # Cancel old stop order
                old_sl_id = pos_data.get("sl_order_id")
                if old_sl_id:
                    try:
                        await self._exchange.cancel_order(old_sl_id, symbol)
                    except Exception:
                        pass

                # Place new trailing stop
                amount = pos_data.get("amount", 0)
                sl_side = "sell" if direction == "LONG" else "buy"

                new_order = await self._exchange.create_order(
                    symbol=symbol,
                    side=sl_side,
                    type="stop_market",
                    amount=amount,
                    params={"stopPrice": new_sl},
                )

                pos_data["sl_order_id"] = new_order.get("id", "")
                await self._redis.set(
                    f"position:{symbol}",
                    orjson.dumps(pos_data),
                    ex=604800,
                )

                logger.info(
                    f"Trailing stop updated for {symbol}: "
                    f"{current_sl:.2f} → {new_sl:.2f} (P&L: {pnl_pct:.1%})"
                )

            except Exception as e:
                logger.error(f"Failed to update trailing stop for {symbol}: {e}")

    async def _update_pnl(self, positions: list[dict]) -> None:
        """Update aggregate P&L metrics in Redis."""
        try:
            total_unrealized = 0
            for pos in positions:
                unrealized = float(pos.get("unrealizedPnl", 0) or 0)
                total_unrealized += unrealized

            balance = await self._exchange.get_balance()
            total_equity = balance.get("total", 0)

            # Daily P&L
            daily_start = await self._get_daily_start_equity()
            if daily_start > 0:
                daily_pnl = total_equity - daily_start
                daily_pnl_pct = daily_pnl / daily_start
                await self._redis.set(
                    "pnl:daily",
                    orjson.dumps({"pnl": daily_pnl, "pnl_pct": daily_pnl_pct}),
                    ex=86400,
                )

            # Monthly P&L
            monthly_start = await self._get_monthly_start_equity()
            if monthly_start > 0:
                monthly_pnl = total_equity - monthly_start
                monthly_pnl_pct = monthly_pnl / monthly_start
                await self._redis.set(
                    "pnl:monthly",
                    orjson.dumps({"pnl": monthly_pnl, "pnl_pct": monthly_pnl_pct}),
                    ex=2592000,
                )

            # Max drawdown
            peak = await self._get_peak_equity()
            if peak > 0 and total_equity < peak:
                drawdown_pct = (peak - total_equity) / peak
                await self._redis.set(
                    "pnl:drawdown",
                    orjson.dumps({"drawdown_pct": drawdown_pct, "peak": peak}),
                    ex=2592000,
                )
            elif total_equity > peak:
                await self._redis.set(
                    "pnl:peak_equity",
                    orjson.dumps({"equity": total_equity, "timestamp": time.time()}),
                )

        except Exception as e:
            logger.error(f"P&L update error: {e}")

    async def _get_daily_start_equity(self) -> float:
        """Get equity at the start of today."""
        raw = await self._redis.get("pnl:daily_start")
        if raw:
            data = orjson.loads(raw)
            return data.get("equity", 0)
        return 0

    async def _get_monthly_start_equity(self) -> float:
        """Get equity at the start of this month."""
        raw = await self._redis.get("pnl:monthly_start")
        if raw:
            data = orjson.loads(raw)
            return data.get("equity", 0)
        return 0

    async def _get_peak_equity(self) -> float:
        """Get all-time peak equity."""
        raw = await self._redis.get("pnl:peak_equity")
        if raw:
            data = orjson.loads(raw)
            return data.get("equity", 0)
        return 0
