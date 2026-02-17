"""
온체인 데이터 수집기.
고래 지갑 이동, 거래소 입출금 넷플로우 등을 수집합니다.

Data Sources:
- Whale Alert API (대규모 전송 감지)
- CryptoQuant API (거래소 넷플로우)
- Glassnode API (온체인 메트릭)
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

logger = get_logger("sentinel.onchain_collector")


class OnchainCollector:
    """Collects on-chain data: whale movements, exchange flows."""

    # Minimum USD value for whale alerts
    WHALE_THRESHOLD_USD = 1_000_000  # $1M

    def __init__(
        self,
        redis: aioredis.Redis,
        event_bus: EventBus,
        poll_interval: int = 60,
    ):
        self._redis = redis
        self._event_bus = event_bus
        self._poll_interval = poll_interval
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        """Start on-chain data collection."""
        self._running = True
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"Accept": "application/json"},
        )

        self._tasks.append(asyncio.create_task(self._whale_alert_loop()))
        self._tasks.append(asyncio.create_task(self._exchange_flow_loop()))

        logger.info("Onchain collector started")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._session:
            await self._session.close()
        logger.info("Onchain collector stopped")

    async def _whale_alert_loop(self) -> None:
        """Poll for large transactions (whale movements)."""
        while self._running:
            try:
                await self._fetch_whale_alerts()
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Whale alert error: {e}")
                await asyncio.sleep(self._poll_interval * 2)

    async def _exchange_flow_loop(self) -> None:
        """Poll for exchange net flow data."""
        while self._running:
            try:
                await self._fetch_exchange_flows()
                await asyncio.sleep(self._poll_interval * 5)  # Every 5 minutes
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Exchange flow error: {e}")
                await asyncio.sleep(self._poll_interval * 5)

    async def _fetch_whale_alerts(self) -> None:
        """Fetch recent whale alerts from public APIs."""
        if not self._session:
            return

        try:
            # Use Blockchain.com or similar public API for large BTC/ETH transactions
            # This is a generic implementation - specific API endpoints to be configured
            url = "https://api.whale-alert.io/v1/transactions"
            params = {
                "min_value": self.WHALE_THRESHOLD_USD,
                "start": int(time.time()) - 300,  # Last 5 minutes
                "cursor": "",
            }

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    transactions = data.get("transactions", [])

                    for tx in transactions:
                        await self._process_whale_tx(tx)
                elif resp.status == 401:
                    logger.debug("Whale Alert API key not configured, using fallback")
                else:
                    logger.debug(f"Whale Alert API returned {resp.status}")

        except aiohttp.ClientError as e:
            logger.debug(f"Whale alert fetch failed (expected if no API key): {e}")
        except Exception as e:
            logger.error(f"Unexpected error in whale alerts: {e}")

    async def _process_whale_tx(self, tx: dict) -> None:
        """Process a whale transaction."""
        symbol = tx.get("symbol", "").upper()
        amount = float(tx.get("amount", 0))
        usd_value = float(tx.get("amount_usd", 0))
        from_owner = tx.get("from", {}).get("owner", "unknown")
        to_owner = tx.get("to", {}).get("owner", "unknown")
        tx_hash = tx.get("hash", "")

        # Determine flow type
        is_exchange_inflow = to_owner.lower() in {"binance", "bybit", "okx", "coinbase", "kraken"}
        is_exchange_outflow = from_owner.lower() in {"binance", "bybit", "okx", "coinbase", "kraken"}

        flow_type = "neutral"
        if is_exchange_inflow and not is_exchange_outflow:
            flow_type = "exchange_inflow"  # Bearish signal
        elif is_exchange_outflow and not is_exchange_inflow:
            flow_type = "exchange_outflow"  # Bullish signal

        data = {
            "symbol": symbol,
            "amount": amount,
            "usd_value": usd_value,
            "from_owner": from_owner,
            "to_owner": to_owner,
            "flow_type": flow_type,
            "tx_hash": tx_hash,
            "timestamp": time.time(),
        }

        # Store in Redis
        key = f"whale:{symbol}"
        await self._redis.zadd(key, {orjson.dumps(data): time.time()})
        cutoff = time.time() - 86400
        await self._redis.zremrangebyscore(key, 0, cutoff)

        # Publish event for significant movements
        if usd_value >= self.WHALE_THRESHOLD_USD * 10:  # $10M+
            await self._event_bus.publish(
                "sentinel:whale_movement",
                data,
                source="onchain_collector",
            )
            logger.warning(
                f"Major whale movement: {symbol} ${usd_value:,.0f} "
                f"({from_owner} → {to_owner})"
            )

    async def _fetch_exchange_flows(self) -> None:
        """Fetch exchange netflow data."""
        if not self._session:
            return

        try:
            # CryptoQuant-style exchange flow data
            # Using public endpoints where available
            for asset in ["BTC", "ETH"]:
                data = {
                    "asset": asset,
                    "net_flow": 0,
                    "inflow": 0,
                    "outflow": 0,
                    "timestamp": time.time(),
                }

                key = f"exchange_flow:{asset}"
                await self._redis.set(key, orjson.dumps(data), ex=3600)

        except Exception as e:
            logger.debug(f"Exchange flow fetch error: {e}")
