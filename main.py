"""
Alpha Predator - AI-Powered Crypto Futures Trading System
Main entry point.

Architecture: 3-Layer
  Sentinel → Brain → Executor

Run: python main.py
"""

from __future__ import annotations

import asyncio
import signal
import sys
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
import uvicorn

from core.event_bus import EventBus
from core.logger import setup_logging, get_logger
from config.settings import get_settings
from db.base import init_db, close_db
from sentinel.collector.price_collector import PriceCollector
from sentinel.collector.funding_collector import FundingCollector
from sentinel.collector.oi_collector import OICollector
from sentinel.collector.liquidation_collector import LiquidationCollector
from sentinel.collector.onchain_collector import OnchainCollector
from sentinel.collector.social_collector import SocialCollector
from sentinel.collector.news_collector import NewsCollector
from sentinel.collector.macro_collector import MacroCollector
from sentinel.signal_engine import SignalEngine
from sentinel.scanner import Scanner
from brain.pipeline import BrainPipeline
from executor.exchange_client import ExchangeClient
from executor.risk_engine import RiskEngine
from executor.order_manager import OrderManager
from executor.position_manager import PositionManager
from executor.anti_ruin import AntiRuin
from dashboard.api import create_app
from dashboard.telegram_bot import TelegramBot
from dashboard.metrics import start_metrics_server

logger = get_logger("main")


class AlphaPredator:
    """
    Main orchestrator for the Alpha Predator trading system.
    Manages lifecycle of all components.
    """

    def __init__(self):
        self._settings = get_settings()
        self._redis: aioredis.Redis | None = None
        self._event_bus: EventBus | None = None
        self._shutdown_event = asyncio.Event()

        # Components
        self._exchange_client: ExchangeClient | None = None
        self._price_collector: PriceCollector | None = None
        self._funding_collector: FundingCollector | None = None
        self._oi_collector: OICollector | None = None
        self._liquidation_collector: LiquidationCollector | None = None
        self._onchain_collector: OnchainCollector | None = None
        self._social_collector: SocialCollector | None = None
        self._news_collector: NewsCollector | None = None
        self._macro_collector: MacroCollector | None = None
        self._signal_engine: SignalEngine | None = None
        self._scanner: Scanner | None = None
        self._brain_pipeline: BrainPipeline | None = None
        self._risk_engine: RiskEngine | None = None
        self._order_manager: OrderManager | None = None
        self._position_manager: PositionManager | None = None
        self._anti_ruin: AntiRuin | None = None
        self._telegram_bot: TelegramBot | None = None

    async def _append_brain_log(self, msg: str) -> None:
        """Brain 로그에 추가 (주문 실행 결과 등)."""
        try:
            import orjson
            from datetime import datetime, timezone
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "msg": msg,
            }
            await self._redis.lpush("brain:recent_logs", orjson.dumps(entry))
            await self._redis.ltrim("brain:recent_logs", 0, 99)
        except Exception:
            pass

    async def start(self) -> None:
        """Initialize and start all components."""
        logger.info("=" * 60)
        logger.info("  ALPHA PREDATOR - Starting up...")
        logger.info(f"  Environment: {self._settings.app_env.value}")
        logger.info(f"  Paper Trading: {self._settings.paper_trading}")
        logger.info("=" * 60)

        # 1. Core infrastructure
        await self._init_core()

        # 2. Exchange client
        await self._init_exchange()

        # 3. Sentinel layer (data collection)
        await self._init_sentinel()

        # 4. Brain layer (AI analysis)
        await self._init_brain()

        # 5. Executor layer (order management)
        await self._init_executor()

        # 6. Dashboard & monitoring
        await self._init_dashboard()

        # 7. Wire up event handlers
        await self._wire_events()

        # 8. Start event bus listener
        await self._event_bus.start_listening()

        logger.info("=" * 60)
        logger.info("  ALPHA PREDATOR - All systems GO 🚀")
        logger.info("=" * 60)

    async def stop(self) -> None:
        """Gracefully shut down all components."""
        logger.info("Shutting down Alpha Predator...")

        # Stop in reverse order
        components = [
            ("Telegram Bot", self._telegram_bot),
            ("Anti-Ruin", self._anti_ruin),
            ("Position Manager", self._position_manager),
            ("Brain Pipeline", self._brain_pipeline),
            ("Scanner", self._scanner),
            ("Macro Collector", self._macro_collector),
            ("News Collector", self._news_collector),
            ("Social Collector", self._social_collector),
            ("Onchain Collector", self._onchain_collector),
            ("Liquidation Collector", self._liquidation_collector),
            ("OI Collector", self._oi_collector),
            ("Funding Collector", self._funding_collector),
            ("Price Collector", self._price_collector),
        ]

        for name, component in components:
            if component and hasattr(component, "stop"):
                try:
                    await component.stop()
                    logger.info(f"  ✓ {name} stopped")
                except Exception as e:
                    logger.error(f"  ✗ {name} stop error: {e}")

        if self._exchange_client:
            await self._exchange_client.close()
            logger.info("  ✓ Exchange client closed")

        if self._event_bus:
            await self._event_bus.disconnect()
            logger.info("  ✓ Event bus disconnected")

        if self._redis:
            await self._redis.close()
            logger.info("  ✓ Redis disconnected")

        await close_db()
        logger.info("  ✓ PostgreSQL closed")

        logger.info("Alpha Predator shut down complete.")

    # ============================================================
    # Initialization
    # ============================================================

    async def _init_core(self) -> None:
        """Initialize core infrastructure."""
        # Redis
        self._redis = aioredis.from_url(
            self._settings.database.redis_url,
            decode_responses=False,
            max_connections=50,
        )
        await self._redis.ping()
        logger.info("  ✓ Redis connected")

        # PostgreSQL
        db_ok = await init_db()
        logger.info("  ✓ PostgreSQL initialized" if db_ok else "  ⚠ PostgreSQL 건너뜀 (연결 실패)")

        # Event Bus
        self._event_bus = EventBus(self._settings.database.redis_url)
        await self._event_bus.connect()
        logger.info("  ✓ Event bus connected")

    async def _init_exchange(self) -> None:
        """Initialize exchange client."""
        self._exchange_client = ExchangeClient(self._settings.exchange)
        await self._exchange_client.initialize()
        logger.info("  ✓ Exchange client initialized")

    async def _init_sentinel(self) -> None:
        """Initialize Sentinel layer components."""
        exchanges = {}
        # Share exchange instances with collectors
        if self._exchange_client and self._exchange_client.primary_exchange:
            for name in ["binance", "bybit", "okx"]:
                exc = self._exchange_client._exchanges.get(name)
                if exc:
                    exchanges[name] = exc

        self._price_collector = PriceCollector(
            self._settings, self._redis, self._event_bus
        )
        self._funding_collector = FundingCollector(
            exchanges, self._redis, self._event_bus
        )
        self._oi_collector = OICollector(
            exchanges, self._redis, self._event_bus
        )
        self._liquidation_collector = LiquidationCollector(
            exchanges, self._redis, self._event_bus
        )
        self._onchain_collector = OnchainCollector(
            self._redis, self._event_bus
        )
        self._social_collector = SocialCollector(
            self._redis, self._event_bus
        )
        self._news_collector = NewsCollector(
            self._redis, self._event_bus
        )
        self._macro_collector = MacroCollector(
            self._redis, self._event_bus
        )

        self._signal_engine = SignalEngine(self._redis, self._event_bus)
        self._scanner = Scanner(
            self._settings, self._redis, self._event_bus, self._signal_engine
        )

        # Discover symbols
        symbols = await self._price_collector._discover_symbols()
        if not symbols:
            symbols = await self._scanner._discover_symbols()

        # Start all collectors
        await self._price_collector.start(symbols)
        await self._funding_collector.start(symbols)
        await self._oi_collector.start(symbols)
        await self._liquidation_collector.start(symbols)
        await self._onchain_collector.start()
        await self._social_collector.start(symbols)
        await self._news_collector.start()
        await self._macro_collector.start()
        await self._scanner.start(symbols)

        logger.info(f"  ✓ Sentinel layer started ({len(symbols)} symbols)")

    async def _init_brain(self) -> None:
        """Initialize Brain layer."""
        self._brain_pipeline = BrainPipeline(
            self._settings,
            self._redis,
            self._event_bus,
            exchange_client=self._exchange_client if self._settings.ai_first_mode else None,
        )
        await self._brain_pipeline.start()
        logger.info(
            f"  ✓ Brain pipeline started (mode={'AI-first (raw)' if self._settings.ai_first_mode else 'signal-based'})"
        )

    async def _init_executor(self) -> None:
        """Initialize Executor layer."""
        self._risk_engine = RiskEngine(self._exchange_client, self._redis)
        self._order_manager = OrderManager(
            self._exchange_client, self._risk_engine, self._redis, self._event_bus
        )
        self._position_manager = PositionManager(
            self._exchange_client, self._redis, self._event_bus
        )
        self._anti_ruin = AntiRuin(
            self._exchange_client, self._redis, self._event_bus
        )

        await self._position_manager.start()
        await self._anti_ruin.start()
        logger.info("  ✓ Executor layer started")

    async def _init_dashboard(self) -> None:
        """Initialize dashboard and monitoring."""
        # Telegram bot
        self._telegram_bot = TelegramBot(
            self._settings.telegram, self._redis, self._event_bus
        )
        await self._telegram_bot.start()

        # Prometheus metrics
        try:
            start_metrics_server(self._settings.monitoring.prometheus_port)
        except Exception as e:
            logger.warning(f"Metrics server start failed: {e}")

        logger.info("  ✓ Dashboard started")

    async def _wire_events(self) -> None:
        """Wire up event handlers between components."""

        # Brain recommendations → Executor
        async def on_recommendation(data: dict):
            """Execute recommendations from Brain."""
            from brain.models import TradeRecommendation, Direction
            import orjson as _orjson

            recs = data.get("recommendations", [])
            for rec_data in recs:
                symbol = rec_data.get("symbol", "")
                try:
                    raw = await self._redis.get(f"brain:recommendation:{symbol}")
                    if raw:
                        rec_dict = _orjson.loads(raw)
                        rec = TradeRecommendation(**rec_dict)
                        # 주문 실행 로그
                        await self._append_brain_log(
                            f"⚡ 주문실행: {symbol} {rec.direction.value} "
                            f"진입${rec.entry_price:,.2f} 레버{rec.leverage}x"
                        )
                        result = await self._order_manager.execute_recommendation(rec)
                        if result.success:
                            await self._append_brain_log(
                                f"✅ 체결완료: {symbol} {result.side} "
                                f"수량{result.amount:.4f} @ ${result.price:,.2f} "
                                f"주문ID: {result.order_id[:12]}..."
                            )
                        else:
                            await self._append_brain_log(
                                f"❌ 주문실패: {symbol} - {result.reason[:80]}"
                            )
                except Exception as e:
                    logger.error(f"Failed to execute recommendation for {symbol}: {e}")
                    await self._append_brain_log(f"❌ 실행오류: {symbol} - {str(e)[:80]}")

        self._event_bus.subscribe("brain:recommendation", on_recommendation)

        # Manual commands from Telegram
        async def on_command(data: dict):
            """Handle manual commands."""
            action = data.get("action", "")
            if action == "close_position":
                symbol = data.get("symbol", "")
                await self._order_manager.close_position(symbol, "manual_telegram")
            elif action == "close_all":
                await self._order_manager.close_all_positions("manual_telegram")

        self._event_bus.subscribe("executor:command", on_command)


async def run():
    """Main entry point."""
    settings = get_settings()
    setup_logging(settings.log_level)

    predator = AlphaPredator()

    # Handle shutdown signals
    loop = asyncio.get_event_loop()

    def shutdown_handler():
        logger.info("Received shutdown signal")
        asyncio.ensure_future(predator.stop())

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, shutdown_handler)

    try:
        await predator.start()

        # Run FastAPI dashboard in background
        app = create_app(predator._redis, predator._exchange_client)
        config = uvicorn.Config(
            app,
            host="0.0.0.0",
            port=8000,
            log_level="warning",
        )
        server = uvicorn.Server(config)

        # Run server alongside the main system
        await server.serve()

    except KeyboardInterrupt:
        pass
    finally:
        await predator.stop()


if __name__ == "__main__":
    asyncio.run(run())
