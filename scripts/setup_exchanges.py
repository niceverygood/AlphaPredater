"""
거래소 초기 설정 스크립트.
API 키 검증, 마켓 로드, 레버리지 모드 설정.
"""

import asyncio
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))

from config.settings import get_settings
from executor.exchange_client import ExchangeClient
from core.logger import setup_logging, get_logger

logger = get_logger("scripts.setup_exchanges")


async def main():
    setup_logging("INFO")
    settings = get_settings()

    logger.info("Initializing exchanges...")
    client = ExchangeClient(settings.exchange)
    await client.initialize()

    # Get balance from each exchange
    balance = await client.get_balance()
    logger.info(f"Total balance: ${balance['total']:,.2f}")

    for name, data in balance.get("by_exchange", {}).items():
        logger.info(f"  {name}: ${data['total']:,.2f} (free: ${data['free']:,.2f})")

    # Test ticker fetch
    try:
        ticker = await client.fetch_ticker("BTC/USDT:USDT")
        logger.info(f"BTC/USDT price: ${ticker.get('last', 0):,.2f}")
    except Exception as e:
        logger.warning(f"Ticker fetch failed: {e}")

    await client.close()
    logger.info("Exchange setup complete!")


if __name__ == "__main__":
    asyncio.run(main())
