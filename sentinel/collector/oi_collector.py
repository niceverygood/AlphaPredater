"""
미결제약정(Open Interest) 수집기.
각 거래소의 OI 데이터를 수집하여 Redis에 저장합니다.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.oi_collector")


class OICollector:
    """Collects Open Interest data from exchanges."""

    def __init__(
        self,
        exchanges: dict[str, Any],
        redis: aioredis.Redis,
        event_bus: EventBus,
        poll_interval: int = 30,
    ):
        self._exchanges = exchanges
        self._redis = redis
        self._event_bus = event_bus
        self._poll_interval = poll_interval
        self._running = False
        self._task: asyncio.Task | None = None

    async def start(self, symbols: list[str]) -> None:
        """Start OI collection loop."""
        self._running = True
        self._task = asyncio.create_task(self._collect_loop(symbols))
        logger.info(f"OI collector started for {len(symbols)} symbols")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("OI collector stopped")

    async def _collect_loop(self, symbols: list[str]) -> None:
        """Main collection loop."""
        while self._running:
            try:
                await self._collect_all(symbols)
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"OI collection error: {e}", exc_info=True)
                await asyncio.sleep(self._poll_interval)

    async def _collect_all(self, symbols: list[str]) -> None:
        """Collect OI for all symbols from all exchanges."""
        tasks = []
        for exchange_name, exchange in self._exchanges.items():
            tasks.append(self._collect_from_exchange(exchange_name, exchange, symbols))
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _collect_from_exchange(
        self,
        exchange_name: str,
        exchange: Any,
        symbols: list[str],
    ) -> None:
        """Collect OI from a single exchange."""
        for symbol in symbols:
            try:
                # ccxt unified method for open interest
                oi_data = await exchange.fetch_open_interest(symbol)
                if not oi_data:
                    continue

                data = {
                    "exchange": exchange_name,
                    "symbol": symbol,
                    "open_interest": oi_data.get("openInterestAmount", 0),
                    "open_interest_value": oi_data.get("openInterestValue", 0),
                    "timestamp": oi_data.get("timestamp", time.time() * 1000) / 1000.0,
                    "collected_at": time.time(),
                }

                # Store current OI
                key = f"oi:{symbol}:{exchange_name}"
                await self._redis.set(key, orjson.dumps(data), ex=3600)

                # Time-series for OI changes
                ts_key = f"oi_ts:{symbol}"
                await self._redis.zadd(ts_key, {orjson.dumps(data): time.time()})
                cutoff = time.time() - 604800  # 7 days
                await self._redis.zremrangebyscore(ts_key, 0, cutoff)

                # Check for OI spikes
                await self._check_spike(symbol, data)

            except Exception as e:
                logger.warning(f"Failed to get OI for {symbol} on {exchange_name}: {e}")

    async def _check_spike(self, symbol: str, current: dict) -> None:
        """Check for OI spikes (rapid increase/decrease)."""
        ts_key = f"oi_ts:{symbol}"
        # Look at 4h ago
        lookback = time.time() - (4 * 3600)
        historical = await self._redis.zrangebyscore(ts_key, lookback, lookback + 300)

        if not historical:
            return

        try:
            old_data = orjson.loads(historical[0])
            old_oi = old_data.get("open_interest_value", 0)
            new_oi = current.get("open_interest_value", 0)

            if old_oi <= 0:
                return

            change_pct = (new_oi - old_oi) / old_oi
            threshold = INDICATOR_PARAMS["oi_spike_pct"]

            if abs(change_pct) >= threshold:
                await self._event_bus.publish(
                    "sentinel:oi_spike",
                    {
                        "symbol": symbol,
                        "change_pct": change_pct,
                        "old_oi": old_oi,
                        "new_oi": new_oi,
                        "direction": "increase" if change_pct > 0 else "decrease",
                        "timestamp": time.time(),
                    },
                    source="oi_collector",
                )
                logger.warning(f"OI spike for {symbol}: {change_pct:.2%}")

        except (orjson.JSONDecodeError, IndexError, KeyError):
            pass
