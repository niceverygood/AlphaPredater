"""
히스토리 데이터 다운로드 스크립트.
"""

import asyncio
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))

from backtest.data_loader import DataLoader
from core.logger import setup_logging, get_logger

logger = get_logger("scripts.download_history")

# Default symbols to download
SYMBOLS = [
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "SOL/USDT:USDT",
    "AVAX/USDT:USDT",
    "LINK/USDT:USDT",
    "AAVE/USDT:USDT",
    "UNI/USDT:USDT",
    "DOT/USDT:USDT",
    "NEAR/USDT:USDT",
    "ARB/USDT:USDT",
]


async def main():
    setup_logging("INFO")
    loader = DataLoader("binance")

    for symbol in SYMBOLS:
        try:
            logger.info(f"Downloading {symbol}...")
            df = await loader.load(
                symbol=symbol,
                timeframe="1h",
                start_date="2024-01-01",
                end_date="2025-12-31",
            )
            logger.info(f"  → {len(df)} candles downloaded")
        except Exception as e:
            logger.error(f"  → Failed: {e}")

    logger.info("Download complete!")


if __name__ == "__main__":
    asyncio.run(main())
