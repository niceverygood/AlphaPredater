"""
펀딩비 수집기.
각 거래소의 현재 및 예측 펀딩비를 수집하여 Redis에 저장합니다.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import ccxt.pro as ccxtpro
import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.exchanges import EXCHANGE_PRIORITY
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.funding_collector")


class FundingCollector:
    """Collects funding rates from all configured exchanges."""

    def __init__(
        self,
        exchanges: dict[str, Any],
        redis: aioredis.Redis,
        event_bus: EventBus,
        poll_interval: int = 60,
    ):
        self._exchanges = exchanges
        self._redis = redis
        self._event_bus = event_bus
        self._poll_interval = poll_interval
        self._running = False
        self._task: asyncio.Task | None = None

    async def start(self, symbols: list[str]) -> None:
        """Start funding rate collection loop."""
        self._running = True
        self._task = asyncio.create_task(self._collect_loop(symbols))
        logger.info(f"Funding collector started for {len(symbols)} symbols")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Funding collector stopped")

    async def _collect_loop(self, symbols: list[str]) -> None:
        """Main collection loop."""
        while self._running:
            try:
                await self._collect_all(symbols)
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Funding collection error: {e}", exc_info=True)
                await asyncio.sleep(self._poll_interval)

    async def _collect_all(self, symbols: list[str]) -> None:
        """Collect funding rates for all symbols from all exchanges."""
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
        """Collect funding rates from a single exchange."""
        try:
            for symbol in symbols:
                try:
                    funding = await exchange.fetch_funding_rate(symbol)
                    if not funding:
                        continue

                    data = {
                        "exchange": exchange_name,
                        "symbol": symbol,
                        "funding_rate": funding.get("fundingRate", 0),
                        "funding_timestamp": funding.get("fundingTimestamp"),
                        "next_funding_time": funding.get("nextFundingTimestamp"),
                        "mark_price": funding.get("markPrice"),
                        "index_price": funding.get("indexPrice"),
                        "collected_at": time.time(),
                    }

                    # Store in Redis
                    key = f"funding:{symbol}:{exchange_name}"
                    await self._redis.set(key, orjson.dumps(data), ex=3600)

                    # Store cross-exchange funding in sorted set
                    ts_key = f"funding_ts:{symbol}"
                    await self._redis.zadd(
                        ts_key,
                        {orjson.dumps(data): time.time()},
                    )
                    # Keep 7 days of funding history
                    cutoff = time.time() - 604800
                    await self._redis.zremrangebyscore(ts_key, 0, cutoff)

                    # Check for extreme funding rates
                    await self._check_extreme(symbol, data)

                except Exception as e:
                    logger.warning(f"Failed to get funding for {symbol} on {exchange_name}: {e}")
                    continue

        except Exception as e:
            logger.error(f"Exchange {exchange_name} funding collection failed: {e}")

    async def _check_extreme(self, symbol: str, data: dict) -> None:
        """Check if funding rate is at extreme levels and publish event."""
        rate = data.get("funding_rate", 0)
        if rate is None:
            return

        extreme_positive = INDICATOR_PARAMS["funding_extreme_positive"]
        extreme_negative = INDICATOR_PARAMS["funding_extreme_negative"]

        if rate >= extreme_positive or rate <= extreme_negative:
            direction = "positive" if rate > 0 else "negative"
            await self._event_bus.publish(
                "sentinel:funding_extreme",
                {
                    "symbol": symbol,
                    "exchange": data["exchange"],
                    "funding_rate": rate,
                    "direction": direction,
                    "severity": "extreme",
                    "timestamp": time.time(),
                },
                source="funding_collector",
            )
            logger.warning(f"Extreme funding rate for {symbol}: {rate:.4%} ({direction})")
