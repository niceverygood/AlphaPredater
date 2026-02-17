"""
청산 데이터 수집기.
실시간 청산 이벤트를 수집하여 대규모 청산 캐스케이드를 감지합니다.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.liquidation_collector")


class LiquidationCollector:
    """Collects real-time liquidation events and detects cascades."""

    def __init__(
        self,
        exchanges: dict[str, Any],
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._exchanges = exchanges
        self._redis = redis
        self._event_bus = event_bus
        self._running = False
        self._tasks: list[asyncio.Task] = []

        # Cascade detection: track liquidation volumes in rolling windows
        self._liq_volumes: dict[str, list[tuple[float, float]]] = defaultdict(list)  # symbol -> [(timestamp, usd_value)]

    async def start(self, symbols: list[str]) -> None:
        """Start liquidation collection."""
        self._running = True

        for exchange_name, exchange in self._exchanges.items():
            self._tasks.append(
                asyncio.create_task(
                    self._watch_liquidations(exchange_name, exchange, symbols),
                    name=f"liquidations:{exchange_name}",
                )
            )

        # Background cascade checker
        self._tasks.append(
            asyncio.create_task(self._cascade_checker(symbols))
        )

        logger.info(f"Liquidation collector started for {len(symbols)} symbols")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("Liquidation collector stopped")

    async def _watch_liquidations(
        self,
        exchange_name: str,
        exchange: Any,
        symbols: list[str],
    ) -> None:
        """Watch liquidation events from an exchange via WebSocket."""
        backoff = 1

        while self._running:
            try:
                # Use ccxt's watchLiquidations if available
                if hasattr(exchange, "watch_liquidations"):
                    for symbol in symbols:
                        try:
                            liquidations = await exchange.watch_liquidations(symbol)
                            backoff = 1

                            for liq in liquidations:
                                await self._process_liquidation(exchange_name, liq)
                        except Exception:
                            continue
                else:
                    # Fallback: poll liquidation endpoint periodically
                    await self._poll_liquidations(exchange_name, exchange, symbols)
                    await asyncio.sleep(5)

            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._running:
                    break
                logger.warning(f"Liquidation watch error {exchange_name}: {e}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _poll_liquidations(
        self,
        exchange_name: str,
        exchange: Any,
        symbols: list[str],
    ) -> None:
        """Poll for recent liquidations (fallback method)."""
        for symbol in symbols:
            try:
                if hasattr(exchange, "fetch_liquidations"):
                    liquidations = await exchange.fetch_liquidations(symbol, limit=50)
                    for liq in liquidations:
                        await self._process_liquidation(exchange_name, liq)
            except Exception:
                continue

    async def _process_liquidation(self, exchange_name: str, liq: dict) -> None:
        """Process a single liquidation event."""
        symbol = liq.get("symbol", "")
        price = float(liq.get("price", 0))
        amount = float(liq.get("amount", 0))
        side = liq.get("side", "")
        timestamp = liq.get("timestamp", time.time() * 1000) / 1000.0
        usd_value = price * amount

        data = {
            "exchange": exchange_name,
            "symbol": symbol,
            "side": side,
            "price": price,
            "amount": amount,
            "usd_value": usd_value,
            "timestamp": timestamp,
        }

        # Store in Redis
        key = f"liquidations:{symbol}"
        await self._redis.zadd(key, {orjson.dumps(data): timestamp})
        # Keep 24 hours
        cutoff = time.time() - 86400
        await self._redis.zremrangebyscore(key, 0, cutoff)

        # Track for cascade detection
        self._liq_volumes[symbol].append((timestamp, usd_value))

    async def _cascade_checker(self, symbols: list[str]) -> None:
        """Periodically check for liquidation cascades."""
        threshold = INDICATOR_PARAMS["liquidation_cascade_threshold"]

        while self._running:
            try:
                now = time.time()
                window = 300  # 5-minute rolling window

                for symbol in symbols:
                    volumes = self._liq_volumes.get(symbol, [])
                    # Filter to window
                    recent = [(t, v) for t, v in volumes if now - t <= window]
                    self._liq_volumes[symbol] = recent

                    total_volume = sum(v for _, v in recent)

                    if total_volume >= threshold:
                        long_liqs = sum(v for _, v in recent if v > 0)
                        short_liqs = sum(v for _, v in recent if v < 0)

                        await self._event_bus.publish(
                            "sentinel:liquidation_cascade",
                            {
                                "symbol": symbol,
                                "total_volume_usd": total_volume,
                                "long_liquidations_usd": long_liqs,
                                "short_liquidations_usd": abs(short_liqs),
                                "window_seconds": window,
                                "event_count": len(recent),
                                "timestamp": now,
                            },
                            source="liquidation_collector",
                        )
                        logger.warning(
                            f"Liquidation cascade detected: {symbol} "
                            f"${total_volume:,.0f} in {window}s"
                        )

                await asyncio.sleep(10)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cascade checker error: {e}")
                await asyncio.sleep(10)
