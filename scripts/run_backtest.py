"""
백테스트 실행 스크립트.
"""

import asyncio
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))

from backtest.engine import BacktestEngine, BacktestConfig
from backtest.data_loader import DataLoader
from backtest.reporter import BacktestReporter
from core.logger import setup_logging, get_logger

logger = get_logger("scripts.run_backtest")


async def main():
    setup_logging("INFO")

    config = BacktestConfig(
        initial_capital=10_000,
        commission_pct=0.0004,
        slippage_pct=0.001,
        max_leverage=10,
    )

    engine = BacktestEngine(config)
    loader = DataLoader("binance")

    # Load historical data
    symbols = ["BTC/USDT:USDT", "ETH/USDT:USDT"]
    ohlcv_data = {}

    for symbol in symbols:
        try:
            df = await loader.load(symbol, "1h", "2024-01-01", "2025-01-01")
            if not df.empty:
                ohlcv_data[symbol] = df.values.tolist()
                logger.info(f"Loaded {len(df)} candles for {symbol}")
        except Exception as e:
            logger.error(f"Failed to load {symbol}: {e}")

    # Example signals (would come from SignalEngine in production)
    signals = []

    if not signals:
        logger.info("No signals provided - run with actual signal data for real backtest")
        return

    # Run backtest
    result = await engine.run(ohlcv_data, signals)

    # Generate report
    reporter = BacktestReporter()
    text_report = reporter.generate_text_report(result)
    print(text_report)


if __name__ == "__main__":
    asyncio.run(main())
