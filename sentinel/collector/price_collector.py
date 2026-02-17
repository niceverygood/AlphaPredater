"""
WebSocket 기반 실시간 가격/거래량/호가창 수집기.

- ccxt.pro의 watchTrades, watchOrderBook, watchTicker 사용
- Binance, Bybit, OKX 3개 거래소 동시 연결
- 1초 단위 OHLCV 캔들 자체 생성
- Redis에 실시간 저장 (TTL: 24시간)
- 이상 가격 감지 시 이벤트 발행
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import ccxt.pro as ccxtpro
import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.settings import AppSettings
from config.exchanges import (
    WS_CONFIG,
    EXCHANGE_PRIORITY,
    EXCLUDED_SYMBOLS,
    get_ccxt_options,
)

logger = get_logger("sentinel.price_collector")


class CandleBuilder:
    """Builds 1-second OHLCV candles from raw trades."""

    def __init__(self):
        self._current: dict[str, dict] = {}  # symbol -> current candle
        self._completed: list[dict] = []

    def add_trade(self, symbol: str, price: float, amount: float, timestamp: float) -> dict | None:
        """Add a trade and return completed candle if a new second started."""
        second = int(timestamp)

        if symbol not in self._current:
            self._current[symbol] = {
                "symbol": symbol,
                "timestamp": second,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": amount,
                "trades": 1,
            }
            return None

        candle = self._current[symbol]

        # New second → complete the old candle and start a new one
        if second > candle["timestamp"]:
            completed = candle.copy()
            self._current[symbol] = {
                "symbol": symbol,
                "timestamp": second,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": amount,
                "trades": 1,
            }
            return completed

        # Same second → update the current candle
        candle["high"] = max(candle["high"], price)
        candle["low"] = min(candle["low"], price)
        candle["close"] = price
        candle["volume"] += amount
        candle["trades"] += 1
        return None


class PriceCollector:
    """
    Real-time price, volume, and orderbook collector via WebSocket.

    Connects to multiple exchanges simultaneously and stores
    normalized data in Redis for downstream consumers.
    """

    def __init__(
        self,
        settings: AppSettings,
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._settings = settings
        self._redis = redis
        self._event_bus = event_bus
        self._exchanges: dict[str, Any] = {}
        self._candle_builder = CandleBuilder()
        self._running = False
        self._tasks: list[asyncio.Task] = []

        # Anomaly detection
        self._price_history: dict[str, list[float]] = defaultdict(list)
        self._anomaly_threshold = 0.05  # 5% price move in 1 second

    async def start(self, symbols: list[str] | None = None) -> None:
        """Start collecting data from all configured exchanges."""
        self._running = True
        await self._init_exchanges()

        if symbols is None:
            symbols = await self._discover_symbols()

        logger.info(f"Starting price collection for {len(symbols)} symbols")

        for exchange_name, exchange in self._exchanges.items():
            for symbol in symbols:
                # Launch trade and orderbook watchers
                self._tasks.append(
                    asyncio.create_task(
                        self._watch_trades(exchange_name, exchange, symbol),
                        name=f"trades:{exchange_name}:{symbol}",
                    )
                )
                self._tasks.append(
                    asyncio.create_task(
                        self._watch_orderbook(exchange_name, exchange, symbol),
                        name=f"orderbook:{exchange_name}:{symbol}",
                    )
                )

        logger.info(f"Launched {len(self._tasks)} WebSocket watchers")

    async def stop(self) -> None:
        """Stop all collectors and close connections."""
        self._running = False
        for task in self._tasks:
            task.cancel()

        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        for name, exchange in self._exchanges.items():
            try:
                await exchange.close()
            except Exception as e:
                logger.error(f"Error closing {name}: {e}")

        self._exchanges.clear()
        logger.info("Price collector stopped")

    async def _init_exchanges(self) -> None:
        """Initialize ccxt.pro exchange instances."""
        for name in EXCHANGE_PRIORITY:
            try:
                config = self._settings.exchange.get_exchange_config(name)
                if not config.api_key:
                    logger.warning(f"No API key for {name}, skipping")
                    continue

                exchange_class = getattr(ccxtpro, name)
                options = get_ccxt_options(name, config.testnet)

                exchange = exchange_class({
                    "apiKey": config.api_key,
                    "secret": config.secret,
                    "password": config.passphrase if name == "okx" else None,
                    **options,
                })

                self._exchanges[name] = exchange
                logger.info(f"Initialized {name} (testnet={config.testnet})")

            except Exception as e:
                logger.error(f"Failed to initialize {name}: {e}")

    async def _discover_symbols(self) -> list[str]:
        """Discover tradeable USDT perpetual symbols from primary exchange."""
        symbols = []
        primary = self._exchanges.get("binance")
        if not primary:
            primary = next(iter(self._exchanges.values()), None)
        if not primary:
            logger.error("No exchanges available for symbol discovery")
            return []

        try:
            await primary.load_markets()
            for symbol, market in primary.markets.items():
                if (
                    market.get("swap", False)
                    and market.get("linear", False)
                    and market.get("quote") == "USDT"
                    and market.get("active", True)
                    and symbol not in EXCLUDED_SYMBOLS
                ):
                    symbols.append(symbol)

            logger.info(f"Discovered {len(symbols)} USDT perpetual symbols")
        except Exception as e:
            logger.error(f"Symbol discovery failed: {e}")

        return symbols

    async def _watch_trades(
        self,
        exchange_name: str,
        exchange: Any,
        symbol: str,
    ) -> None:
        """Watch real-time trades for a symbol with auto-reconnect."""
        backoff = 1
        max_backoff = WS_CONFIG.get(exchange_name, {}).get("reconnect_delay_max", 60)

        while self._running:
            try:
                trades = await exchange.watch_trades(symbol)
                backoff = 1  # Reset on success

                for trade in trades:
                    price = float(trade["price"])
                    amount = float(trade["amount"])
                    ts = trade["timestamp"] / 1000.0  # ms to seconds

                    # Build 1-second candle
                    completed = self._candle_builder.add_trade(symbol, price, amount, ts)
                    if completed:
                        await self._store_candle(exchange_name, completed)

                    # Store latest price
                    await self._store_price(exchange_name, symbol, price, amount, ts)

                    # Anomaly detection
                    await self._detect_anomaly(symbol, price)

            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._running:
                    break
                logger.warning(
                    f"Trade watch error {exchange_name}:{symbol}: {e}. "
                    f"Reconnecting in {backoff}s"
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

    async def _watch_orderbook(
        self,
        exchange_name: str,
        exchange: Any,
        symbol: str,
    ) -> None:
        """Watch real-time orderbook for a symbol with auto-reconnect."""
        depth = WS_CONFIG.get(exchange_name, {}).get("orderbook_depth", 20)
        backoff = 1
        max_backoff = WS_CONFIG.get(exchange_name, {}).get("reconnect_delay_max", 60)

        while self._running:
            try:
                orderbook = await exchange.watch_order_book(symbol, limit=depth)
                backoff = 1

                await self._store_orderbook(exchange_name, symbol, orderbook)

            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._running:
                    break
                logger.warning(
                    f"Orderbook watch error {exchange_name}:{symbol}: {e}. "
                    f"Reconnecting in {backoff}s"
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

    async def _store_price(
        self,
        exchange: str,
        symbol: str,
        price: float,
        amount: float,
        timestamp: float,
    ) -> None:
        """Store latest price in Redis."""
        key = f"price:{symbol}"
        data = {
            "exchange": exchange,
            "symbol": symbol,
            "price": price,
            "amount": amount,
            "timestamp": timestamp,
            "stored_at": time.time(),
        }
        ttl = self._settings.database.redis_price_ttl
        await self._redis.set(key, orjson.dumps(data), ex=ttl)

        # Also append to time-series sorted set for historical queries
        ts_key = f"price_ts:{symbol}"
        await self._redis.zadd(ts_key, {orjson.dumps(data): timestamp})
        # Trim old entries (keep 24h of tick data at most)
        cutoff = time.time() - ttl
        await self._redis.zremrangebyscore(ts_key, 0, cutoff)

    async def _store_candle(self, exchange: str, candle: dict) -> None:
        """Store completed 1-second candle in Redis."""
        symbol = candle["symbol"]
        key = f"candle:1s:{symbol}"
        data = {**candle, "exchange": exchange}
        await self._redis.zadd(key, {orjson.dumps(data): candle["timestamp"]})

        # Keep only last 24 hours of 1s candles
        cutoff = time.time() - self._settings.database.redis_price_ttl
        await self._redis.zremrangebyscore(key, 0, cutoff)

    async def _store_orderbook(
        self,
        exchange: str,
        symbol: str,
        orderbook: dict,
    ) -> None:
        """Store orderbook snapshot in Redis."""
        key = f"orderbook:{symbol}"
        data = {
            "exchange": exchange,
            "symbol": symbol,
            "bids": orderbook.get("bids", [])[:20],
            "asks": orderbook.get("asks", [])[:20],
            "timestamp": orderbook.get("timestamp", time.time() * 1000) / 1000.0,
            "stored_at": time.time(),
        }
        await self._redis.set(
            key,
            orjson.dumps(data),
            ex=60,  # Orderbook snapshots are very short-lived
        )

    async def _detect_anomaly(self, symbol: str, price: float) -> None:
        """Detect anomalous price movements and publish alert."""
        history = self._price_history[symbol]
        history.append(price)

        # Keep only last 60 prices
        if len(history) > 60:
            self._price_history[symbol] = history[-60:]

        if len(history) < 2:
            return

        pct_change = abs(price - history[-2]) / history[-2]
        if pct_change >= self._anomaly_threshold:
            await self._event_bus.publish(
                "sentinel:anomaly",
                {
                    "symbol": symbol,
                    "price": price,
                    "prev_price": history[-2],
                    "pct_change": pct_change,
                    "direction": "up" if price > history[-2] else "down",
                    "timestamp": time.time(),
                },
                source="price_collector",
            )
            logger.warning(
                f"Price anomaly detected: {symbol} moved {pct_change:.2%} "
                f"({history[-2]} → {price})"
            )
