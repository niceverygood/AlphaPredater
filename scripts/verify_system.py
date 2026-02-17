#!/usr/bin/env python3
"""
Alpha Predator 시스템 검증 스크립트.
바이낸스 testnet에서 전체 파이프라인을 단계별로 테스트합니다.
.env에 BINANCE_TESTNET=true가 설정되어 있어야 합니다.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Ensure project root is in path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

# Load .env before any imports that use it
from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

RESULTS: dict[str, tuple[bool, str]] = {}


def report(step: str, ok: bool, msg: str = "") -> None:
    """Record step result and print."""
    RESULTS[step] = (ok, msg)
    icon = "✅" if ok else "❌"
    print(f"  {icon} {step}: {msg}")


async def step1_env() -> None:
    """단계 1: 환경 설정 로드."""
    try:
        from config.settings import get_settings
        settings = get_settings()

        # Exchange API keys (exchange 단계에서 필요)
        exchange_ok = (
            settings.exchange.binance_api_key
            and settings.exchange.binance_api_key != "your_binance_api_key"
            and settings.exchange.binance_secret
            and settings.exchange.binance_secret != "your_binance_secret"
        )
        # Redis/Database (기본값 있으면 OK)
        redis_ok = bool(settings.database.redis_url)
        db_ok = bool(settings.database.database_url)

        if not redis_ok or not db_ok:
            report(
                "Step 1: 환경 설정",
                False,
                "REDIS_URL 또는 DATABASE_URL 비어 있음",
            )
            return

        testnet = settings.exchange.binance_testnet
        exch_note = "API 키 설정됨" if exchange_ok else "API 키 미설정 (Step 4,7 건너뜀)"
        report(
            "Step 1: 환경 설정",
            True,
            f"로드 완료 (BINANCE_TESTNET={testnet}, {exch_note})",
        )
    except Exception as e:
        report("Step 1: 환경 설정", False, f"오류: {e}\n  → .env 파일 존재 확인 및 config.settings 유효성 검사")


async def step2_redis() -> None:
    """단계 2: Redis 연결."""
    try:
        from config.settings import get_settings
        import redis.asyncio as aioredis

        redis_url = get_settings().database.redis_url
        redis = aioredis.from_url(redis_url, decode_responses=False)
        await redis.ping()

        test_key = "verify_system:test"
        await redis.set(test_key, b"ok", ex=10)
        val = await redis.get(test_key)
        await redis.delete(test_key)
        await redis.aclose()

        if val != b"ok":
            raise ValueError("SET/GET 검증 실패")

        report("Step 2: Redis", True, "연결 및 SET/GET 검증 성공")
    except Exception as e:
        report(
            "Step 2: Redis",
            False,
            f"오류: {e}\n  → Redis 실행 확인: docker-compose up -d redis 또는 redis-server",
        )


async def step3_postgres() -> None:
    """단계 3: PostgreSQL 연결."""
    try:
        from db.base import init_db
        from sqlalchemy import text

        await init_db()

        from db.base import _engine
        async with _engine.connect() as conn:
            result = await conn.execute(text("SELECT 1"))
            result.scalar()

        report("Step 3: PostgreSQL", True, "연결 및 테이블 확인 완료")
    except Exception as e:
        report(
            "Step 3: PostgreSQL",
            False,
            f"오류: {e}\n  → PostgreSQL 실행 확인: docker-compose up -d postgres",
        )


async def step4_binance() -> None:
    """단계 4: 바이낸스 Testnet 연결."""
    try:
        from config.settings import get_settings
        from config.exchanges import get_ccxt_options
        import ccxt.pro as ccxtpro

        settings = get_settings()
        config = settings.exchange.get_exchange_config("binance")
        if not config.api_key or config.api_key == "your_binance_api_key":
            report("Step 4: 바이낸스 Testnet", False, "API 키 미설정")
            return

        options = get_ccxt_options("binance", config.testnet)
        exchange = ccxtpro.binance({
            "apiKey": config.api_key,
            "secret": config.secret,
            **options,
        })
        await exchange.load_markets()

        balance = await exchange.fetch_balance()
        usdt = balance.get("USDT", {})
        total = usdt.get("total", 0) or 0

        ticker = await exchange.fetch_ticker("BTC/USDT:USDT")
        btc_price = ticker.get("last", 0) or ticker.get("close", 0)

        await exchange.close()

        report(
            "Step 4: 바이낸스 Testnet",
            True,
            f"USDT 잔고: {total:.2f} | BTCUSDT: ${btc_price:,.0f}",
        )
    except Exception as e:
        report(
            "Step 4: 바이낸스 Testnet",
            False,
            f"오류: {e}\n  → 바이낸스 Futures Testnet API 키 발급: https://testnet.binancefuture.com",
        )


async def step5_signal() -> None:
    """단계 5: 시그널 엔진 (간소화 테스트)."""
    try:
        from config.settings import get_settings
        from config.exchanges import get_ccxt_options
        import ccxt
        import numpy as np

        settings = get_settings()
        config = settings.exchange.get_exchange_config("binance")

        exchange = ccxt.binance({
            "apiKey": config.api_key,
            "secret": config.secret,
            "options": {"defaultType": "swap", "sandboxMode": config.testnet},
        })

        ohlcv = exchange.fetch_ohlcv("BTC/USDT:USDT", "1h", limit=100)
        if len(ohlcv) < 30:
            report("Step 5: 시그널 엔진", False, f"OHLCV 데이터 부족: {len(ohlcv)}개")
            return

        closes = np.array([c[4] for c in ohlcv])
        from sentinel.indicators.technical import calculate_rsi, calculate_macd

        rsi = calculate_rsi(closes)
        macd_line, signal_line, hist = calculate_macd(closes)

        rsi_last = float(rsi[-1]) if len(rsi) > 0 and not np.isnan(rsi[-1]) else 0
        report(
            "Step 5: 시그널 엔진",
            True,
            f"OHLCV {len(ohlcv)}개 | RSI(마지막): {rsi_last:.1f} | MACD 계산 완료",
        )
    except Exception as e:
        report(
            "Step 5: 시그널 엔진",
            False,
            f"오류: {e}\n  → ccxt, numpy 설치 및 데이터 수집 확인",
        )


async def step6_risk_engine() -> None:
    """단계 6: 리스크 엔진."""
    try:
        from config.settings import get_settings
        import redis.asyncio as aioredis

        settings = get_settings()
        config = settings.exchange.get_exchange_config("binance")
        if not config.api_key or config.api_key == "your_binance_api_key":
            report("Step 6: 리스크 엔진", False, "바이낸스 API 키 미설정 - 건너뜀")
            return

        from executor.exchange_client import ExchangeClient
        from executor.risk_engine import RiskEngine
        from brain.models import TradeRecommendation, Direction

        redis_url = settings.database.redis_url
        redis = aioredis.from_url(redis_url, decode_responses=False)

        exchange_client = ExchangeClient(settings.exchange)
        await exchange_client.initialize()

        engine = RiskEngine(exchange_client=exchange_client, redis=redis)

        # 가짜 정상 추천
        valid_rec = TradeRecommendation(
            rank=1,
            symbol="BTCUSDT",
            direction=Direction.LONG,
            entry_price=95000,
            stop_loss=93000,
            take_profit=[96500, 98000, 100000],
            leverage=5,
            position_size_pct=0.05,
            confidence=0.8,
            reasoning="Verify",
            counter_argument="Test",
            risk_reward_ratio=3.0,
            sector="Crypto",
        )
        validation = await engine.validate_order(valid_rec)
        passed = validation.approved

        # 과도한 레버리지 → 거부 확인
        bad_rec = TradeRecommendation.model_construct(
            rank=1,
            symbol="BTCUSDT",
            direction=Direction.LONG,
            entry_price=95000,
            stop_loss=93000,
            take_profit=[96500, 98000, 100000],
            leverage=20,
            position_size_pct=0.05,
            confidence=0.8,
            reasoning="",
            counter_argument="",
            risk_reward_ratio=3.0,
            sector="Crypto",
        )
        bad_validation = await engine.validate_order(bad_rec)
        rejected = not bad_validation.approved

        await exchange_client.close()
        await redis.aclose()

        if passed and rejected:
            report(
                "Step 6: 리스크 엔진",
                True,
                "정상 주문 통과 ✓ | 과도한 레버리지 거부 ✓",
            )
        else:
            report(
                "Step 6: 리스크 엔진",
                False,
                f"정상 통과={passed} | 과도 레버 거부={rejected}",
            )
    except Exception as e:
        report(
            "Step 6: 리스크 엔진",
            False,
            f"오류: {e}\n  → 거래소 연결 및 잔고 확인",
        )


async def step7_order() -> None:
    """단계 7: 주문 실행 (소액 테스트)."""
    try:
        from config.settings import get_settings
        from config.exchanges import get_ccxt_options
        import ccxt.pro as ccxtpro

        settings = get_settings()
        config = settings.exchange.get_exchange_config("binance")
        if not config.api_key or config.api_key == "your_binance_api_key":
            report("Step 7: 주문 실행", False, "API 키 미설정 - 건너뜀")
            return

        options = get_ccxt_options("binance", config.testnet)
        exchange = ccxtpro.binance({
            "apiKey": config.api_key,
            "secret": config.secret,
            **options,
        })
        await exchange.load_markets()

        symbol = "BTC/USDT:USDT"
        ticker = await exchange.fetch_ticker(symbol)
        price = ticker.get("last") or ticker.get("close") or 70000
        market = exchange.market(symbol)
        step = 0.001
        for f in market.get("info", {}).get("filters", []):
            if f.get("filterType") in ("LOT_SIZE", "MARKET_LOT_SIZE"):
                step = float(f.get("stepSize", "0.001"))
                break
        min_notional = 100
        amount = max(float(market.get("limits", {}).get("amount", {}).get("min", 0.001)), min_notional / price)
        import math
        amount = math.ceil(amount / step) * step

        # 시장가 롱
        order = await exchange.create_order(
            symbol=symbol,
            type="market",
            side="buy",
            amount=amount,
        )
        order_id = order.get("id", "")

        # 포지션 확인
        await asyncio.sleep(1)
        balance = await exchange.fetch_balance()
        positions = await exchange.fetch_positions([symbol])

        # 시장가 청산
        close_order = await exchange.create_order(
            symbol=symbol,
            type="market",
            side="sell",
            amount=amount,
        )
        await exchange.close()

        report(
            "Step 7: 주문 실행",
            True,
            f"진입 #{order_id} → 청산 #{close_order.get('id')} 완료",
        )
    except Exception as e:
        report(
            "Step 7: 주문 실행",
            False,
            f"오류: {e}\n  → Testnet 잔고 확인, 최소 수량 0.001 BTC",
        )


async def step8_telegram() -> None:
    """단계 8: 텔레그램 알림."""
    try:
        from config.settings import get_settings
        from telegram import Bot

        settings = get_settings()
        token = settings.telegram.bot_token
        chat_id = settings.telegram.chat_id

        if not token or token == "your_telegram_bot_token":
            report("Step 8: 텔레그램", False, "TELEGRAM_BOT_TOKEN 미설정 - 건너뜀")
            return
        if not chat_id or chat_id == "your_telegram_chat_id":
            report("Step 8: 텔레그램", False, "TELEGRAM_CHAT_ID 미설정 - 건너뜀")
            return

        bot = Bot(token=token)
        await bot.send_message(
            chat_id=chat_id,
            text="🔧 Alpha Predator 시스템 검증 완료!",
        )

        report("Step 8: 텔레그램", True, "테스트 메시지 전송 성공")
    except Exception as e:
        report(
            "Step 8: 텔레그램",
            False,
            f"오류: {e}\n  → @BotFather 로 봇 생성, TELEGRAM_CHAT_ID 설정",
        )


async def main() -> None:
    print("\n" + "=" * 60)
    print("  🐺 Alpha Predator 시스템 검증")
    print("=" * 60 + "\n")

    steps = [
        ("Step 1: 환경 설정", step1_env),
        ("Step 2: Redis", step2_redis),
        ("Step 3: PostgreSQL", step3_postgres),
        ("Step 4: 바이낸스 Testnet", step4_binance),
        ("Step 5: 시그널 엔진", step5_signal),
        ("Step 6: 리스크 엔진", step6_risk_engine),
        ("Step 7: 주문 실행", step7_order),
        ("Step 8: 텔레그램", step8_telegram),
    ]

    for name, fn in steps:
        try:
            await fn()
        except Exception as e:
            report(name, False, str(e))
        print()

    # 요약
    print("=" * 60)
    print("  📊 최종 요약")
    print("=" * 60)
    passed = sum(1 for ok, _ in RESULTS.values() if ok)
    total = len(RESULTS)
    pct = (passed / total * 100) if total else 0
    for name, (ok, msg) in RESULTS.items():
        icon = "✅" if ok else "❌"
        print(f"  {icon} {name}")
    print()
    print(f"  통과율: {passed}/{total} ({pct:.0f}%)")
    print("=" * 60 + "\n")

    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    asyncio.run(main())
