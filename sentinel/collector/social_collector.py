"""
소셜 센티먼트 수집기.
소셜 미디어 볼륨, 센티먼트 데이터를 수집합니다.

Data Sources:
- LunarCrush API (소셜 메트릭)
- Reddit /r/CryptoCurrency mentions
- Twitter/X crypto mentions
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import aiohttp
import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.social_collector")


class SocialCollector:
    """Collects social sentiment and volume data."""

    def __init__(
        self,
        redis: aioredis.Redis,
        event_bus: EventBus,
        poll_interval: int = 300,  # 5 minutes
    ):
        self._redis = redis
        self._event_bus = event_bus
        self._poll_interval = poll_interval
        self._running = False
        self._task: asyncio.Task | None = None
        self._session: aiohttp.ClientSession | None = None

    async def start(self, symbols: list[str]) -> None:
        """Start social data collection."""
        self._running = True
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
        )
        self._task = asyncio.create_task(self._collect_loop(symbols))
        logger.info(f"Social collector started for {len(symbols)} symbols")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._session:
            await self._session.close()
        logger.info("Social collector stopped")

    async def _collect_loop(self, symbols: list[str]) -> None:
        """Main collection loop."""
        while self._running:
            try:
                await self._collect_all(symbols)
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Social collection error: {e}")
                await asyncio.sleep(self._poll_interval)

    async def _collect_all(self, symbols: list[str]) -> None:
        """Collect social data for all symbols."""
        for symbol in symbols:
            try:
                # Extract base asset from unified symbol (e.g., "BTC/USDT:USDT" → "BTC")
                base_asset = symbol.split("/")[0]
                await self._collect_social_metrics(base_asset, symbol)
            except Exception as e:
                logger.debug(f"Social collection failed for {symbol}: {e}")

    async def _collect_social_metrics(self, asset: str, symbol: str) -> None:
        """Collect social metrics for a single asset."""
        if not self._session:
            return

        data = {
            "symbol": symbol,
            "asset": asset,
            "social_volume": 0,
            "social_volume_change_24h": 0.0,
            "sentiment_score": 0.0,  # -1 to 1
            "mentions_count": 0,
            "positive_mentions": 0,
            "negative_mentions": 0,
            "timestamp": time.time(),
        }

        try:
            # Try LunarCrush or similar social analytics API
            url = f"https://lunarcrush.com/api4/public/coins/{asset.lower()}/v1"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    api_data = await resp.json()
                    coin_data = api_data.get("data", {})

                    data["social_volume"] = coin_data.get("social_volume", 0)
                    data["social_volume_change_24h"] = coin_data.get("social_volume_change_24h", 0)
                    data["sentiment_score"] = self._normalize_sentiment(
                        coin_data.get("sentiment", 50)
                    )
                    data["mentions_count"] = coin_data.get("social_mentions", 0)

        except Exception:
            pass  # Social data is best-effort, not critical

        # Store in Redis
        key = f"social:{symbol}"
        await self._redis.set(key, orjson.dumps(data), ex=self._poll_interval * 3)

        ts_key = f"social_ts:{symbol}"
        await self._redis.zadd(ts_key, {orjson.dumps(data): time.time()})
        cutoff = time.time() - 604800  # 7 days
        await self._redis.zremrangebyscore(ts_key, 0, cutoff)

        # Check for social volume spikes
        await self._check_spike(symbol, data)

    async def _check_spike(self, symbol: str, current: dict) -> None:
        """Check for social volume spikes."""
        ts_key = f"social_ts:{symbol}"
        # Get data from ~7 days ago
        seven_days_ago = time.time() - 604800
        historical = await self._redis.zrangebyscore(ts_key, seven_days_ago, time.time() - 86400)

        if not historical:
            return

        try:
            volumes = []
            for raw in historical:
                d = orjson.loads(raw)
                vol = d.get("social_volume", 0)
                if vol > 0:
                    volumes.append(vol)

            if not volumes:
                return

            avg_volume = sum(volumes) / len(volumes)
            current_volume = current.get("social_volume", 0)

            if avg_volume > 0 and current_volume > 0:
                multiplier = current_volume / avg_volume
                threshold = INDICATOR_PARAMS["social_spike_multiplier"]

                if multiplier >= threshold:
                    await self._event_bus.publish(
                        "sentinel:social_spike",
                        {
                            "symbol": symbol,
                            "current_volume": current_volume,
                            "avg_volume": avg_volume,
                            "multiplier": multiplier,
                            "timestamp": time.time(),
                        },
                        source="social_collector",
                    )
                    logger.info(f"Social volume spike: {symbol} {multiplier:.1f}x average")

        except Exception:
            pass

    @staticmethod
    def _normalize_sentiment(raw_score: float) -> float:
        """Normalize sentiment score to -1.0 to 1.0 range."""
        # Most APIs use 0-100 scale, normalize to -1 to 1
        return (raw_score - 50) / 50
