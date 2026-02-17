"""
매크로 지표 수집기.
공포탐욕지수, 김치프리미엄, BTC 도미넌스 등을 수집합니다.

Data Sources:
- Alternative.me Fear & Greed Index
- CoinGecko BTC Dominance
- Upbit vs Binance price diff (Kimchi Premium)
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

logger = get_logger("sentinel.macro_collector")


class MacroCollector:
    """Collects macro-level market indicators."""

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
        self._tasks: list[asyncio.Task] = []
        self._session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        """Start macro data collection."""
        self._running = True
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
        )

        self._tasks.append(asyncio.create_task(self._fear_greed_loop()))
        self._tasks.append(asyncio.create_task(self._btc_dominance_loop()))
        self._tasks.append(asyncio.create_task(self._kimchi_premium_loop()))

        logger.info("Macro collector started")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._session:
            await self._session.close()
        logger.info("Macro collector stopped")

    # -------------------------------------------------------
    # Fear & Greed Index
    # -------------------------------------------------------

    async def _fear_greed_loop(self) -> None:
        """Collect Fear & Greed Index periodically."""
        while self._running:
            try:
                await self._fetch_fear_greed()
                await asyncio.sleep(self._poll_interval * 12)  # Every 60 min (updates daily)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Fear & Greed collection error: {e}")
                await asyncio.sleep(self._poll_interval * 12)

    async def _fetch_fear_greed(self) -> None:
        """Fetch Fear & Greed Index from Alternative.me."""
        if not self._session:
            return

        try:
            url = "https://api.alternative.me/fng/?limit=7&format=json"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    result = await resp.json()
                    entries = result.get("data", [])

                    if entries:
                        current = entries[0]
                        value = int(current.get("value", 50))
                        classification = current.get("value_classification", "Neutral")

                        data = {
                            "value": value,
                            "classification": classification,
                            "timestamp": int(current.get("timestamp", time.time())),
                            "history": [
                                {"value": int(e["value"]), "timestamp": int(e["timestamp"])}
                                for e in entries[:7]
                            ],
                            "collected_at": time.time(),
                        }

                        await self._redis.set("macro:fear_greed", orjson.dumps(data), ex=7200)

                        # Time-series
                        ts_key = "macro:fear_greed_ts"
                        await self._redis.zadd(ts_key, {orjson.dumps(data): time.time()})
                        cutoff = time.time() - 2592000  # 30 days
                        await self._redis.zremrangebyscore(ts_key, 0, cutoff)

                        # Check extremes
                        fear_extreme = INDICATOR_PARAMS["fear_extreme"]
                        greed_extreme = INDICATOR_PARAMS["greed_extreme"]

                        if value <= fear_extreme or value >= greed_extreme:
                            direction = "extreme_fear" if value <= fear_extreme else "extreme_greed"
                            await self._event_bus.publish(
                                "sentinel:fear_greed_extreme",
                                {"value": value, "direction": direction, **data},
                                source="macro_collector",
                            )
                            logger.info(f"Fear & Greed extreme: {value} ({classification})")

        except Exception as e:
            logger.debug(f"Fear & Greed fetch error: {e}")

    # -------------------------------------------------------
    # BTC Dominance
    # -------------------------------------------------------

    async def _btc_dominance_loop(self) -> None:
        """Collect BTC dominance periodically."""
        while self._running:
            try:
                await self._fetch_btc_dominance()
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"BTC dominance collection error: {e}")
                await asyncio.sleep(self._poll_interval)

    async def _fetch_btc_dominance(self) -> None:
        """Fetch BTC dominance from CoinGecko."""
        if not self._session:
            return

        try:
            url = "https://api.coingecko.com/api/v3/global"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    result = await resp.json()
                    market_data = result.get("data", {})

                    btc_dom = market_data.get("market_cap_percentage", {}).get("btc", 0)
                    total_mcap = market_data.get("total_market_cap", {}).get("usd", 0)
                    total_volume = market_data.get("total_volume", {}).get("usd", 0)

                    data = {
                        "btc_dominance": btc_dom,
                        "total_market_cap_usd": total_mcap,
                        "total_volume_24h_usd": total_volume,
                        "eth_dominance": market_data.get("market_cap_percentage", {}).get("eth", 0),
                        "timestamp": time.time(),
                    }

                    await self._redis.set("macro:btc_dominance", orjson.dumps(data), ex=600)

                    ts_key = "macro:btc_dominance_ts"
                    await self._redis.zadd(ts_key, {orjson.dumps(data): time.time()})
                    cutoff = time.time() - 2592000
                    await self._redis.zremrangebyscore(ts_key, 0, cutoff)

        except Exception as e:
            logger.debug(f"BTC dominance fetch error: {e}")

    # -------------------------------------------------------
    # Kimchi Premium
    # -------------------------------------------------------

    async def _kimchi_premium_loop(self) -> None:
        """Calculate Kimchi Premium periodically."""
        while self._running:
            try:
                await self._calculate_kimchi_premium()
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Kimchi premium calculation error: {e}")
                await asyncio.sleep(self._poll_interval)

    async def _calculate_kimchi_premium(self) -> None:
        """Calculate Kimchi Premium from Upbit vs Binance BTC price."""
        if not self._session:
            return

        try:
            # Fetch USD/KRW exchange rate
            usd_krw = await self._get_usd_krw_rate()
            if not usd_krw:
                return

            # Fetch Binance BTC/USDT price
            binance_url = "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"
            upbit_url = "https://api.upbit.com/v1/ticker?markets=KRW-BTC"

            async with self._session.get(binance_url) as resp1, \
                       self._session.get(upbit_url) as resp2:

                if resp1.status == 200 and resp2.status == 200:
                    binance_data = await resp1.json()
                    upbit_data = await resp2.json()

                    binance_price = float(binance_data.get("price", 0))
                    upbit_price = float(upbit_data[0].get("trade_price", 0)) if upbit_data else 0

                    if binance_price > 0 and upbit_price > 0 and usd_krw > 0:
                        upbit_usd = upbit_price / usd_krw
                        premium = (upbit_usd - binance_price) / binance_price

                        data = {
                            "premium": premium,
                            "binance_price_usd": binance_price,
                            "upbit_price_krw": upbit_price,
                            "upbit_price_usd": upbit_usd,
                            "usd_krw": usd_krw,
                            "timestamp": time.time(),
                        }

                        await self._redis.set("macro:kimchi_premium", orjson.dumps(data), ex=600)

                        ts_key = "macro:kimchi_premium_ts"
                        await self._redis.zadd(ts_key, {orjson.dumps(data): time.time()})
                        cutoff = time.time() - 2592000
                        await self._redis.zremrangebyscore(ts_key, 0, cutoff)

                        # Check extremes
                        high = INDICATOR_PARAMS["kimchi_premium_high"]
                        low = INDICATOR_PARAMS["kimchi_premium_low"]

                        if premium >= high or premium <= low:
                            await self._event_bus.publish(
                                "sentinel:kimchi_premium_extreme",
                                data,
                                source="macro_collector",
                            )
                            logger.info(f"Kimchi premium extreme: {premium:.2%}")

        except Exception as e:
            logger.debug(f"Kimchi premium calculation error: {e}")

    async def _get_usd_krw_rate(self) -> float | None:
        """Get current USD/KRW exchange rate."""
        if not self._session:
            return None

        try:
            # Try cached value first
            cached = await self._redis.get("macro:usd_krw")
            if cached:
                data = orjson.loads(cached)
                if time.time() - data.get("timestamp", 0) < 3600:  # 1 hour cache
                    return data.get("rate")

            # Fetch from API
            url = "https://api.exchangerate-api.com/v4/latest/USD"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    rate = data.get("rates", {}).get("KRW")
                    if rate:
                        await self._redis.set(
                            "macro:usd_krw",
                            orjson.dumps({"rate": rate, "timestamp": time.time()}),
                            ex=3600,
                        )
                        return rate
        except Exception:
            pass

        return None
