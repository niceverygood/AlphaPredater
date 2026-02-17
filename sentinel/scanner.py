"""
전체 종목 스캔 + 후보 필터링.
주기적으로 전체 종목을 스캔하고 Brain에 전달할 후보를 선정합니다.
"""

from __future__ import annotations

import asyncio
from typing import Any

import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.settings import AppSettings
from config.exchanges import EXCLUDED_SYMBOLS
from brain.models import SignalScore
from sentinel.signal_engine import SignalEngine

logger = get_logger("sentinel.scanner")


class Scanner:
    """
    Market scanner that periodically scans all symbols
    and feeds candidates to the Brain pipeline.
    """

    def __init__(
        self,
        settings: AppSettings,
        redis: aioredis.Redis,
        event_bus: EventBus,
        signal_engine: SignalEngine,
    ):
        self._settings = settings
        self._redis = redis
        self._event_bus = event_bus
        self._signal_engine = signal_engine
        self._running = False
        self._task: asyncio.Task | None = None
        self._symbols: list[str] = []

    async def start(self, symbols: list[str] | None = None) -> None:
        """Start the scanner loop."""
        self._running = True

        if symbols:
            self._symbols = symbols
        else:
            self._symbols = await self._discover_symbols()

        logger.info(f"Scanner starting with {len(self._symbols)} symbols")
        self._task = asyncio.create_task(self._scan_loop())

    async def stop(self) -> None:
        """Stop the scanner."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Scanner stopped")

    async def _scan_loop(self) -> None:
        """Main scanning loop with adaptive interval."""
        scan_count = 0
        while self._running:
            try:
                scan_count += 1
                # 초기 5분간은 60초 주기로 스캔 (시그널 빠른 적재)
                interval = 60 if scan_count <= 5 else await self._get_scan_interval()

                # Run full scan
                candidates = await self._signal_engine.scan_all(self._symbols)

                if candidates:
                    # Publish candidates to Brain via event bus
                    await self._event_bus.publish(
                        "sentinel:candidates",
                        {
                            "count": len(candidates),
                            "symbols": [c.symbol for c in candidates],
                            "scores": {c.symbol: c.composite_score for c in candidates},
                            "directions": {c.symbol: c.direction.value for c in candidates},
                        },
                        source="scanner",
                    )

                    logger.info(
                        f"Published {len(candidates)} candidates: "
                        f"{', '.join(f'{c.symbol}({c.composite_score:.0f})' for c in candidates[:5])}"
                    )

                await asyncio.sleep(interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scan loop error: {e}", exc_info=True)
                await asyncio.sleep(60)

    async def _get_scan_interval(self) -> int:
        """Determine scan interval based on market conditions."""
        try:
            # Check recent volatility/signal activity
            # If many signals are firing, scan more frequently
            active_signals = 0
            for symbol in self._symbols[:20]:  # Check top 20 symbols
                key = f"signal:{symbol}"
                raw = await self._redis.get(key)
                if raw:
                    active_signals += 1

            if active_signals >= 10:
                return self._settings.scan_interval_active  # 60s
            else:
                return self._settings.scan_interval_quiet  # 300s

        except Exception:
            return self._settings.scan_interval_quiet

    async def _discover_symbols(self) -> list[str]:
        """Discover tradeable symbols (cached in Redis)."""
        # Try cache first
        cached = await self._redis.get("scanner:symbols")
        if cached:
            import orjson
            return orjson.loads(cached)

        # Fallback: return commonly traded USDT perpetuals
        default_symbols = [
            "BTC/USDT:USDT", "ETH/USDT:USDT", "BNB/USDT:USDT",
            "SOL/USDT:USDT", "XRP/USDT:USDT", "ADA/USDT:USDT",
            "AVAX/USDT:USDT", "DOT/USDT:USDT", "LINK/USDT:USDT",
            "MATIC/USDT:USDT", "UNI/USDT:USDT", "AAVE/USDT:USDT",
            "DOGE/USDT:USDT", "NEAR/USDT:USDT", "OP/USDT:USDT",
            "ARB/USDT:USDT", "FIL/USDT:USDT", "APT/USDT:USDT",
            "INJ/USDT:USDT", "SUI/USDT:USDT",
        ]
        return [s for s in default_symbols if s not in EXCLUDED_SYMBOLS]

    async def force_scan(self) -> list[SignalScore]:
        """Force an immediate scan (used by API/dashboard)."""
        return await self._signal_engine.scan_all(self._symbols)
