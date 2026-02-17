"""
히스토리 데이터 로더.
거래소 API 또는 로컬 파일에서 과거 OHLCV 데이터를 로드합니다.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import ccxt
import numpy as np
import pandas as pd

from core.logger import get_logger

logger = get_logger("backtest.data_loader")

DATA_DIR = Path(__file__).parent.parent / "data"


class DataLoader:
    """Loads historical OHLCV data for backtesting."""

    def __init__(self, exchange_name: str = "binance"):
        self._exchange_name = exchange_name
        self._exchange = getattr(ccxt, exchange_name)({
            "enableRateLimit": True,
            "options": {"defaultType": "swap"},
        })

    async def load(
        self,
        symbol: str,
        timeframe: str = "1h",
        start_date: str = "2024-01-01",
        end_date: str = "2025-01-01",
    ) -> pd.DataFrame:
        """
        Load OHLCV data, preferring local cache then fetching from exchange.

        Returns:
            DataFrame with columns: timestamp, open, high, low, close, volume
        """
        # Try local cache first
        cache_path = self._get_cache_path(symbol, timeframe, start_date, end_date)
        if cache_path.exists():
            logger.info(f"Loading cached data: {cache_path}")
            return pd.read_parquet(cache_path)

        # Fetch from exchange
        logger.info(f"Fetching {symbol} {timeframe} from {start_date} to {end_date}")
        df = await self._fetch_from_exchange(symbol, timeframe, start_date, end_date)

        # Cache locally
        if not df.empty:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(cache_path)
            logger.info(f"Cached {len(df)} candles to {cache_path}")

        return df

    async def _fetch_from_exchange(
        self,
        symbol: str,
        timeframe: str,
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        """Fetch OHLCV data from exchange API."""
        since = int(datetime.strptime(start_date, "%Y-%m-%d").timestamp() * 1000)
        end_ts = int(datetime.strptime(end_date, "%Y-%m-%d").timestamp() * 1000)

        all_candles = []
        current = since

        await asyncio.to_thread(self._exchange.load_markets)

        while current < end_ts:
            try:
                candles = await asyncio.to_thread(
                    self._exchange.fetch_ohlcv,
                    symbol, timeframe, current, 1000
                )

                if not candles:
                    break

                all_candles.extend(candles)
                current = candles[-1][0] + 1

                # Rate limit
                await asyncio.sleep(0.1)

            except Exception as e:
                logger.error(f"Fetch error at {current}: {e}")
                await asyncio.sleep(1)
                continue

        if not all_candles:
            return pd.DataFrame()

        df = pd.DataFrame(
            all_candles,
            columns=["timestamp", "open", "high", "low", "close", "volume"],
        )
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df = df[df["timestamp"] <= pd.Timestamp(end_date)]
        df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)

        return df

    def _get_cache_path(
        self,
        symbol: str,
        timeframe: str,
        start_date: str,
        end_date: str,
    ) -> Path:
        """Get cache file path for a specific data request."""
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        filename = f"{safe_symbol}_{timeframe}_{start_date}_{end_date}.parquet"
        return DATA_DIR / self._exchange_name / filename
