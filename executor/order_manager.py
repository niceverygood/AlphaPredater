"""
주문 생성/수정/취소를 담당하는 매니저.
모든 주문은 반드시 RiskEngine.validate_order()를 통과해야 합니다.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import orjson
import redis.asyncio as aioredis

import math

from core.event_bus import EventBus
from core.logger import get_logger
from core.exceptions import OrderRejectedError, KillSwitchActivatedError
from config.risk_params import TP_SPLIT_RATIOS, COOLDOWN_AFTER_STOPLOSS
from config.settings import get_settings
from config.risk_params import get_tier_name
from brain.models import TradeRecommendation, OrderResult, Direction
from executor.exchange_client import ExchangeClient
from executor.risk_engine import RiskEngine
from db.repository import save_position, save_trade, remove_position, log_system_event

logger = get_logger("executor.order_manager")


class OrderManager:
    """
    Order management system.
    ALL orders MUST pass through RiskEngine before execution.
    There is NO bypass mechanism by design.
    """

    def __init__(
        self,
        exchange_client: ExchangeClient,
        risk_engine: RiskEngine,
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._exchange = exchange_client
        self._risk = risk_engine
        self._redis = redis
        self._event_bus = event_bus

    async def execute_recommendation(
        self,
        rec: TradeRecommendation,
    ) -> OrderResult:
        """
        Execute a trade recommendation through the full pipeline:
        1. Risk validation (MANDATORY)
        2. Leverage setting
        3. Entry order
        4. Stop loss order (IMMEDIATE)
        5. Take profit orders (3 tiers)
        6. State management
        7. Notifications

        ⚠️ If step 4 (stop loss) fails after entry, the position will be
        closed immediately to prevent unprotected exposure.
        """
        symbol = rec.symbol
        log = logger.with_symbol(symbol)

        # ============================================================
        # Step 1: MANDATORY Risk Validation
        # ============================================================
        try:
            validation = await self._risk.validate_order(rec)
        except KillSwitchActivatedError as e:
            log.error(f"🔥 KILL SWITCH during validation: {e}")
            await self._event_bus.publish(
                "risk:circuit_break",
                {"type": "kill_switch", "symbol": symbol},
                source="order_manager",
            )
            return OrderResult(success=False, symbol=symbol, reason=str(e))

        if not validation.approved:
            direction_label = "매수" if rec.direction == Direction.LONG else "숏 진입"
            reason_preview = (rec.reasoning or "없음")[:80]
            logger.info(
                f"🤖 [매수/숏 보류] {symbol} - 사유: {validation.reason} | "
                f"AI 판단: {reason_preview}{'...' if len(rec.reasoning or '') > 80 else ''}"
            )
            log.warning(f"Order REJECTED: {validation.reason}")
            await self._log_rejection(rec, validation.reason)
            try:
                await log_system_event(
                    "order_rejected",
                    "warn",
                    f"Order rejected for {symbol}: {validation.reason}",
                    {"symbol": symbol, "reason": validation.reason},
                )
            except Exception:
                pass
            return OrderResult(success=False, symbol=symbol, reason=validation.reason)

        # Use adjusted order if available
        adjusted_rec = validation.adjusted_order or rec

        # ============================================================
        # Step 2: Set Leverage
        # ============================================================
        try:
            await self._exchange.set_leverage(symbol, adjusted_rec.leverage)
        except Exception as e:
            log.error(f"Failed to set leverage: {e}")
            return OrderResult(success=False, symbol=symbol, reason=f"Leverage setup failed: {e}")

        # ============================================================
        # Step 3: Entry Order
        # ============================================================
        entry_side = "buy" if adjusted_rec.direction == Direction.LONG else "sell"
        amount = await self._calculate_amount(adjusted_rec)

        if amount <= 0:
            return OrderResult(success=False, symbol=symbol, reason="Calculated amount is 0")

        try:
            entry_order = await self._exchange.create_order(
                symbol=symbol,
                side=entry_side,
                type="limit",
                amount=amount,
                price=adjusted_rec.entry_price,
            )
            entry_order_id = entry_order.get("id", "")
            log.info(f"Entry order placed: {entry_order_id}")

        except Exception as e:
            log.error(f"Entry order failed: {e}")
            return OrderResult(success=False, symbol=symbol, reason=f"Entry failed: {e}")

        # ============================================================
        # Step 4: IMMEDIATE Stop Loss (critical safety)
        # ============================================================
        sl_side = "sell" if adjusted_rec.direction == Direction.LONG else "buy"
        sl_order_id = ""

        try:
            sl_order = await self._exchange.create_order(
                symbol=symbol,
                side=sl_side,
                type="stop_market",
                amount=amount,
                params={"stopPrice": adjusted_rec.stop_loss},
            )
            sl_order_id = sl_order.get("id", "")
            log.info(f"Stop loss placed: {sl_order_id} @ {adjusted_rec.stop_loss}")

        except Exception as e:
            # ⚠️ CRITICAL: If SL fails, close the position immediately
            log.error(f"CRITICAL: Stop loss placement failed: {e}")
            log.error("Attempting emergency position close...")

            try:
                await self._exchange.create_order(
                    symbol=symbol,
                    side=sl_side,
                    type="market",
                    amount=amount,
                )
                log.warning("Emergency close successful")
            except Exception as close_error:
                log.error(f"EMERGENCY CLOSE FAILED: {close_error}")
                # This is the worst case - notify immediately
                await self._event_bus.publish(
                    "risk:alert",
                    {
                        "severity": "CRITICAL",
                        "message": f"Unprotected position on {symbol}! SL and emergency close both failed.",
                        "symbol": symbol,
                    },
                    source="order_manager",
                )

            return OrderResult(
                success=False,
                symbol=symbol,
                order_id=entry_order_id,
                reason=f"Stop loss failed, emergency closed: {e}",
            )

        # ============================================================
        # Step 5: Take Profit Orders (3 tiers)
        # ============================================================
        tp_order_ids = []

        for i, tp_price in enumerate(adjusted_rec.take_profit):
            tp_amount = amount * TP_SPLIT_RATIOS[i]

            try:
                tp_order = await self._exchange.create_order(
                    symbol=symbol,
                    side=sl_side,  # Same side as SL (exit direction)
                    type="take_profit_market",
                    amount=tp_amount,
                    params={"stopPrice": tp_price},
                )
                tp_order_ids.append(tp_order.get("id", ""))
                log.info(f"TP{i+1} placed @ {tp_price} (amount: {tp_amount:.4f})")

            except Exception as e:
                log.warning(f"TP{i+1} placement failed: {e}")
                # TP failure is not critical - the position is still protected by SL

        # ============================================================
        # Step 6: Store Position State in Redis
        # ============================================================
        position_data = {
            "symbol": symbol,
            "direction": adjusted_rec.direction.value,
            "entry_price": adjusted_rec.entry_price,
            "stop_loss": adjusted_rec.stop_loss,
            "take_profit": adjusted_rec.take_profit,
            "amount": amount,
            "leverage": adjusted_rec.leverage,
            "position_size_pct": adjusted_rec.position_size_pct,
            "sector": adjusted_rec.sector,
            "confidence": adjusted_rec.confidence,
            "entry_order_id": entry_order_id,
            "sl_order_id": sl_order_id,
            "tp_order_ids": tp_order_ids,
            "opened_at": time.time(),
        }

        await self._redis.set(
            f"position:{symbol}",
            orjson.dumps(position_data),
            ex=604800,  # 7 days
        )

        # Step 6b: Save to PostgreSQL
        try:
            await save_position({
                "symbol": symbol,
                "direction": adjusted_rec.direction.value,
                "entry_price": adjusted_rec.entry_price,
                "quantity": amount,
                "leverage": adjusted_rec.leverage,
                "unrealized_pnl": 0.0,
                "stop_loss": adjusted_rec.stop_loss,
                "take_profit": adjusted_rec.take_profit,
            })
        except Exception as e:
            log.warning(f"Failed to save position to DB: {e}")

        # ============================================================
        # Step 7: Publish Events
        # ============================================================
        await self._event_bus.publish(
            "executor:order",
            {
                "action": "new_position",
                "symbol": symbol,
                "direction": adjusted_rec.direction.value,
                "entry_price": adjusted_rec.entry_price,
                "stop_loss": adjusted_rec.stop_loss,
                "take_profit": adjusted_rec.take_profit,
                "leverage": adjusted_rec.leverage,
                "confidence": adjusted_rec.confidence,
            },
            source="order_manager",
        )

        try:
            await log_system_event(
                "new_position",
                "info",
                f"New {adjusted_rec.direction.value} position: {symbol} @ {adjusted_rec.entry_price}",
                {"symbol": symbol, "direction": adjusted_rec.direction.value, "entry_price": adjusted_rec.entry_price},
            )
        except Exception:
            pass

        direction_label = "매수(LONG)" if adjusted_rec.direction == Direction.LONG else "숏(SHORT)"
        logger.info(
            f"🤖 [매수/숏 실행] {symbol} {direction_label} @ {adjusted_rec.entry_price} - "
            f"AI 판단: {adjusted_rec.reasoning[:100]}{'...' if len(adjusted_rec.reasoning) > 100 else ''}"
        )
        log.info(
            f"✅ Position opened: {adjusted_rec.direction.value} "
            f"@ {adjusted_rec.entry_price} | SL: {adjusted_rec.stop_loss} | "
            f"Leverage: {adjusted_rec.leverage}x"
        )

        return OrderResult(
            success=True,
            order_id=entry_order_id,
            symbol=symbol,
            side=entry_side,
            amount=amount,
            price=adjusted_rec.entry_price,
            stop_loss_order_id=sl_order_id,
            take_profit_order_ids=tp_order_ids,
        )

    async def close_position(self, symbol: str, reason: str = "manual") -> OrderResult:
        """Close a specific position (market order)."""
        log = logger.with_symbol(symbol)

        try:
            # Get position data from Redis first (for trade record)
            redis_position_raw = await self._redis.get(f"position:{symbol}")
            redis_position = orjson.loads(redis_position_raw) if redis_position_raw else {}

            # Get position info from exchange
            positions = await self._exchange.get_positions()
            position = None
            for pos in positions:
                if pos.get("symbol") == symbol:
                    position = pos
                    break

            if not position:
                return OrderResult(
                    success=False, symbol=symbol, reason=f"No open position for {symbol}"
                )

            # Cancel all orders for this symbol
            await self._exchange.cancel_all_orders(symbol)

            # Close position with market order
            contracts = float(position.get("contracts", 0))
            side = position.get("side", "")
            entry_price = float(position.get("entryPrice", 0) or redis_position.get("entry_price", 0))
            direction = "long" if side == "long" else "short"

            close_side = "sell" if side == "long" else "buy"
            order = await self._exchange.create_order(
                symbol=symbol,
                side=close_side,
                type="market",
                amount=contracts,
            )

            # Get exit price from order if available
            exit_price = float(order.get("average", 0) or order.get("price", 0) or order.get("last", 0))
            if exit_price <= 0:
                exit_price = float(position.get("markPrice", 0) or entry_price)

            # Calculate P&L
            if direction == "long":
                pnl_pct = (exit_price - entry_price) / entry_price if entry_price else 0
            else:
                pnl_pct = (entry_price - exit_price) / entry_price if entry_price else 0
            pnl = contracts * exit_price * pnl_pct if exit_price else 0

            # Map reason to exit_reason
            exit_reason_map = {
                "stop_loss": "sl",
                "manual": "manual",
                "manual_telegram": "manual",
                "kill_switch": "kill_switch",
                "trailing": "trailing",
            }
            exit_reason = exit_reason_map.get(reason, "manual")

            # Save trade to PostgreSQL
            try:
                balance = await self._exchange.get_balance()
                tier = get_tier_name(balance.get("total", 0))
                await save_trade({
                    "symbol": symbol,
                    "direction": direction,
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                    "quantity": contracts,
                    "leverage": int(redis_position.get("leverage", 1)),
                    "pnl": pnl,
                    "pnl_pct": pnl_pct,
                    "entry_time": datetime.fromtimestamp(redis_position.get("opened_at", time.time()), tz=timezone.utc),
                    "exit_time": datetime.now(timezone.utc),
                    "exit_reason": exit_reason,
                    "brain_confidence": redis_position.get("confidence"),
                    "signal_score": None,
                    "tier": tier,
                })
                await remove_position(symbol)
            except Exception as e:
                log.warning(f"Failed to save trade to DB: {e}")

            # Clean up Redis
            await self._redis.delete(f"position:{symbol}")

            # Log system event
            try:
                await log_system_event(
                    "position_closed",
                    "info",
                    f"Position closed: {symbol} ({reason}) P&L: {pnl:.2f} ({pnl_pct:.2%})",
                    {"symbol": symbol, "reason": reason, "pnl": pnl, "pnl_pct": pnl_pct},
                )
            except Exception:
                pass

            # Publish event
            await self._event_bus.publish(
                "executor:position",
                {"action": "closed", "symbol": symbol, "reason": reason},
                source="order_manager",
            )

            reason_ko = {"stop_loss": "손절", "manual": "수동", "manual_telegram": "텔레그램", "kill_switch": "킬스위치", "trailing": "트레일링"}.get(reason, reason)
            logger.info(
                f"🤖 [매도/청산] {symbol} - 사유: {reason_ko} | "
                f"P&L: {pnl:+.2f} USDT ({pnl_pct:+.2%})"
            )
            log.info(f"Position closed ({reason})")

            # Activate cooldown if closed due to stop loss
            if reason == "stop_loss":
                await self._risk.activate_cooldown(
                    COOLDOWN_AFTER_STOPLOSS,
                    f"Stop loss hit on {symbol}",
                )

            return OrderResult(
                success=True,
                order_id=order.get("id", ""),
                symbol=symbol,
                side=close_side,
                amount=contracts,
            )

        except Exception as e:
            log.error(f"Failed to close position: {e}")
            return OrderResult(success=False, symbol=symbol, reason=str(e))

    async def close_all_positions(self, reason: str = "manual") -> list[OrderResult]:
        """Close all open positions."""
        logger.warning(f"⚠️ Closing ALL positions: {reason}")

        positions = await self._exchange.get_positions()
        results = []

        for pos in positions:
            symbol = pos.get("symbol", "")
            if symbol:
                result = await self.close_position(symbol, reason)
                results.append(result)

        return results

    async def _calculate_amount(self, rec: TradeRecommendation) -> float:
        """Calculate order amount based on position size percentage.
        Ensures minimum notional (e.g. Binance $100) so small orders still execute."""
        try:
            balance = await self._exchange.get_balance()
            total_capital = balance.get("total", 0)

            if total_capital <= 0:
                logger.error("Cannot calculate amount: zero balance")
                return 0

            # Position value = capital * position_size_pct * leverage
            position_value = total_capital * rec.position_size_pct * rec.leverage
            amount = position_value / rec.entry_price if rec.entry_price > 0 else 0

            # Ensure minimum notional (Binance Futures: $100) for entry AND TP/SL splits
            min_notional = get_settings().exchange.min_notional_usdt
            if min_notional > 0 and rec.entry_price > 0:
                min_split = min(TP_SPLIT_RATIOS)
                min_amount_for_splits = min_notional / (min_split * rec.entry_price)
                min_amount_for_entry = min_notional / rec.entry_price
                amount = max(amount, min_amount_for_entry, min_amount_for_splits)
                # Round up to 0.001 step (Binance BTC) - fine for most symbols
                amount = math.ceil(amount * 1000) / 1000

            return round(amount, 6)

        except Exception as e:
            logger.error(f"Amount calculation failed: {e}")
            return 0

    async def _log_rejection(self, rec: TradeRecommendation, reason: str) -> None:
        """Log order rejection for audit."""
        data = {
            "symbol": rec.symbol,
            "direction": rec.direction.value,
            "reason": reason,
            "timestamp": time.time(),
        }
        key = f"audit:order_rejected:{int(time.time() * 1000)}"
        await self._redis.set(key, orjson.dumps(data), ex=604800)
