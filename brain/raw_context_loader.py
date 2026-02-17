"""
AI-First: 원시 시장 데이터 수집기.
RSI, MACD 등 인간 지표 없이 가격/거래량/펀딩/OI 등 raw 데이터만 수집.
AI가 이 데이터를 보고 직접 사고하고 판단.
"""

from __future__ import annotations

import time
from typing import Any, Optional

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger
from brain.models import MarketContext
from config.exchanges import EXCHANGE_PRIORITY, EXCLUDED_SYMBOLS

logger = get_logger("brain.raw_context_loader")


class RawContextLoader:
    """
    Load raw market data from Redis (and optionally exchange) for AI-first analysis.
    No RSI, MACD, Bollinger Bands - only price, volume, funding, OI.
    """

    def __init__(
        self,
        redis: aioredis.Redis,
        exchange_client: Any | None = None,
        max_candidates: int = 20,
    ):
        self._redis = redis
        self._exchange = exchange_client
        self._max_candidates = max_candidates

    # 기본 심볼 (Redis에 price 없을 때 Exchange API로 직접 조회)
    _DEFAULT_SYMBOLS = [
        "BTC/USDT:USDT",
        "ETH/USDT:USDT",
        "SOL/USDT:USDT",
        "BNB/USDT:USDT",
        "XRP/USDT:USDT",
        "DOGE/USDT:USDT",
        "ADA/USDT:USDT",
        "AVAX/USDT:USDT",
        "LINK/USDT:USDT",
        "NEAR/USDT:USDT",
        "OP/USDT:USDT",
        "ARB/USDT:USDT",
        "SUI/USDT:USDT",
        "INJ/USDT:USDT",
        "APT/USDT:USDT",
    ]

    async def load_candidates(self) -> list[MarketContext]:
        """
        Load market context for symbols that have price data.
        Redis price:* 없으면 Exchange API로 ticker 직접 조회 (폴백).
        """
        symbols = await self._get_symbols_with_data()
        if not symbols and self._exchange and self._exchange.is_initialized:
            symbols = [s for s in self._DEFAULT_SYMBOLS if s not in EXCLUDED_SYMBOLS]
            logger.info(
                f"RawContextLoader: no price:* in Redis → using Exchange ticker for {len(symbols)} symbols"
            )
        elif not symbols:
            logger.info("RawContextLoader: no symbols with price data (Redis empty, no Exchange)")
            return []

        contexts: list[MarketContext] = []
        for symbol in symbols[: self._max_candidates]:
            ctx = await self._build_context(symbol)
            if ctx:
                contexts.append(ctx)

        # Sort by 24h volume (higher = more liquid, more interesting)
        contexts.sort(
            key=lambda c: (c.volume_24h, abs(c.price_change_24h_pct)),
            reverse=True,
        )
        return contexts[: self._max_candidates]

    async def _get_symbols_with_data(self) -> list[str]:
        """Get symbols that have price data in Redis."""
        try:
            keys = []
            cursor = 0
            while True:
                cursor, batch = await self._redis.scan(
                    cursor, match="price:*", count=200
                )
                keys.extend(batch)
                if cursor == 0:
                    break

            symbols = []
            for key in keys:
                # key is b'price:BTC/USDT:USDT' etc
                parts = key.decode().split(":", 1)
                if len(parts) == 2:
                    symbol = parts[1]
                    if symbol not in EXCLUDED_SYMBOLS:
                        symbols.append(symbol)

            return list(dict.fromkeys(symbols))  # dedupe preserving order
        except Exception as e:
            logger.error(f"Failed to get symbols: {e}")
            return []

    async def _build_context(self, symbol: str) -> MarketContext | None:
        """Build MarketContext from Redis + Exchange ticker. Exchange 없으면 Redis 필수."""
        price = 0.0
        price_change_24h = 0.0
        high_24h = 0.0
        low_24h = 0.0
        volume_24h = 0.0

        # 1) Redis price (있으면 사용)
        price_raw = await self._redis.get(f"price:{symbol}")
        if price_raw:
            data = orjson.loads(price_raw)
            price = float(data.get("price", 0) or 0)

        # 2) Exchange ticker (Redis 없거나 보강용) - 24h stats 포함
        if self._exchange and self._exchange.is_initialized:
            try:
                ticker = await self._exchange.fetch_ticker(symbol)
                if ticker:
                    price = float(
                        ticker.get("last") or ticker.get("close") or price
                    )
                    high_24h = float(ticker.get("high") or 0)
                    low_24h = float(ticker.get("low") or 0)
                    volume_24h = float(
                        ticker.get("baseVolume")
                        or ticker.get("volume")
                        or 0
                    )
                    change = ticker.get("percentage")
                    if change is not None:
                        price_change_24h = float(change)
                    elif ticker.get("open"):
                        try:
                            o = float(ticker["open"])
                            if o > 0:
                                price_change_24h = (
                                    (price - o) / o * 100
                                )
                        except (TypeError, ValueError):
                            pass
            except Exception as e:
                logger.debug(f"Ticker fetch failed for {symbol}: {e}")

        # 3) Redis만 있고 Exchange 없으면 price 필수
        if price <= 0:
            return None

        # 4) Funding rate (average across exchanges)
        funding_rate = await self._get_funding(symbol)

        # 5) Open interest (primary exchange)
        oi, oi_change = await self._get_oi(symbol)

        # Build raw summary text for AI
        raw_summary = self._build_raw_summary(
            symbol=symbol,
            price=price,
            price_change_24h=price_change_24h,
            high_24h=high_24h,
            low_24h=low_24h,
            volume_24h=volume_24h,
            funding_rate=funding_rate,
            oi=oi,
            oi_change=oi_change,
        )

        return MarketContext(
            symbol=symbol,
            price=price,
            price_change_24h_pct=price_change_24h,
            high_24h=high_24h,
            low_24h=low_24h,
            volume_24h=volume_24h,
            funding_rate=funding_rate,
            open_interest=oi if oi and oi > 0 else None,
            oi_change_pct=oi_change if oi_change is not None else None,
            raw_summary=raw_summary,
        )

    async def _get_funding(self, symbol: str) -> Optional[float]:
        """Get average funding rate across exchanges."""
        rates = []
        for ex in EXCHANGE_PRIORITY:
            raw = await self._redis.get(f"funding:{symbol}:{ex}")
            if raw:
                data = orjson.loads(raw)
                r = data.get("funding_rate")
                if r is not None:
                    rates.append(float(r))
        if not rates:
            return None
        return sum(rates) / len(rates)

    async def _get_oi(self, symbol: str) -> tuple[Optional[float], Optional[float]]:
        """Get OI from primary exchange, optionally OI change % from history."""
        oi_value = None
        for ex in EXCHANGE_PRIORITY:
            raw = await self._redis.get(f"oi:{symbol}:{ex}")
            if raw:
                data = orjson.loads(raw)
                oi_value = float(data.get("open_interest_value", 0) or 0)
                if oi_value > 0:
                    break
        if not oi_value or oi_value <= 0:
            return None, None

        # OI change from oi_ts (simplified - 4h ago vs now)
        oi_change = None
        try:
            ts_key = f"oi_ts:{symbol}"
            now = time.time()
            old = await self._redis.zrangebyscore(
                ts_key, now - 4 * 3600, now - 3.5 * 3600, start=0, num=1
            )
            if old:
                old_data = orjson.loads(old[0])
                old_oi = float(old_data.get("open_interest_value", 0) or 0)
                if old_oi > 0:
                    oi_change = (oi_value - old_oi) / old_oi * 100
        except Exception:
            pass

        return oi_value, oi_change

    def _build_raw_summary(
        self,
        symbol: str,
        price: float,
        price_change_24h: float,
        high_24h: float,
        low_24h: float,
        volume_24h: float,
        funding_rate: Optional[float],
        oi: Optional[float],
        oi_change: Optional[float],
    ) -> str:
        """Build human-readable summary for AI."""
        lines = [
            f"[{symbol}]",
            f"Price: ${price:,.2f}",
            f"24h change: {price_change_24h:+.2f}%",
        ]
        if high_24h > 0:
            lines.append(f"24h high: ${high_24h:,.2f}")
        if low_24h > 0:
            lines.append(f"24h low: ${low_24h:,.2f}")
        if volume_24h > 0:
            lines.append(f"24h volume: ${volume_24h:,.0f}")
        if funding_rate is not None:
            lines.append(f"Funding rate: {funding_rate:.4%}")
        if oi and oi > 0:
            s = f"Open interest: ${oi:,.0f}"
            if oi_change is not None:
                s += f" ({oi_change:+.1f}% vs 4h ago)"
            lines.append(s)
        return "\n".join(lines)
