#!/usr/bin/env python3
"""
Alpha Predator 대시보드만 단독 실행.
Redis에서 데이터를 읽어 표시. 거래소 연결도 포함.
"""

import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uvicorn
import redis.asyncio as aioredis
from dotenv import load_dotenv

load_dotenv()


async def main():
    from config.settings import get_settings
    from dashboard.api import create_app
    from executor.exchange_client import ExchangeClient

    settings = get_settings()

    # Redis 연결
    redis_client = aioredis.from_url(
        settings.database.redis_url,
        decode_responses=False,
    )
    await redis_client.ping()
    print("✅ Redis 연결 완료")

    # 거래소 연결 (잔고/포지션 표시용)
    exchange = ExchangeClient(settings.exchange)
    try:
        await exchange.initialize()
        print("✅ 거래소 연결 완료")
    except Exception as e:
        print(f"⚠️ 거래소 연결 실패: {e}")
        exchange = None

    # 대시보드 앱 생성
    app = create_app(redis_client, exchange)


    port = int(os.getenv("DASHBOARD_PORT", "2345"))
    print(f"🐺 Alpha Predator 대시보드: http://localhost:{port}")
    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning")
    server = uvicorn.Server(config)
    await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
