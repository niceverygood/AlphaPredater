"""
RiskEngine.validate_order() 테스트 - 시스템의 가장 중요한 리스크 게이트.
"""

from __future__ import annotations

import time

import orjson
import pytest

from brain.models import TradeRecommendation, Direction
from executor.risk_engine import RiskEngine

from tests.conftest import MockRedis, MockExchangeClient


# ============================================================
# Helpers
# ============================================================


def _valid_rec() -> TradeRecommendation:
    """통과해야 하는 정상 추천."""
    return TradeRecommendation(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=93_000.0,
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=5,
        position_size_pct=0.05,
        confidence=0.8,
        reasoning="Test",
        counter_argument="Counter",
        risk_reward_ratio=3.0,
        sector="Crypto",
    )


# ============================================================
# Tests
# ============================================================


async def test_valid_order_passes(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """MICRO 티어에서 정상적인 소규모 주문이 통과하는지."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    rec = _valid_rec()

    result = await engine.validate_order(rec)

    assert result.approved is True
    assert result.adjusted_order is not None
    assert len(result.checks_failed) == 0


async def test_oversized_position_rejected(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """포지션이 자본의 5% 초과하면 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    rec = TradeRecommendation.model_construct(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=93_000.0,
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=5,
        position_size_pct=0.15,  # 15% - MICRO 5% 초과
        confidence=0.8,
        reasoning="",
        counter_argument="",
        risk_reward_ratio=3.0,
        sector="Crypto",
    )

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "position_size" in str(result.checks_failed)
    assert "5%" in result.reason or "exceeds" in result.reason.lower()


async def test_excessive_leverage_rejected(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """MICRO 티어 레버리지 한도(5x) 초과하면 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    rec = TradeRecommendation.model_construct(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=93_000.0,
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=20,
        position_size_pct=0.05,
        confidence=0.8,
        reasoning="",
        counter_argument="",
        risk_reward_ratio=3.0,
        sector="Crypto",
    )

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "leverage" in str(result.checks_failed)
    assert "20" in result.reason or "exceeds" in result.reason.lower()


async def test_max_positions_rejected(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """MICRO 티어 최대 3개 포지션 초과 시 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([
        {"symbol": "ETHUSDT", "contracts": 0.1, "side": "long"},
        {"symbol": "SOLUSDT", "contracts": 10, "side": "long"},
        {"symbol": "DOGEUSDT", "contracts": 1000, "side": "short"},
    ])

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    rec = _valid_rec()

    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "open_positions" in str(result.checks_failed)
    assert "3" in result.reason or "max" in result.reason.lower()


async def test_daily_loss_circuit_breaker(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """일일 손실 10% 넘으면 거래 정지 (서킷 브레이커)."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    # 오늘 -72 USDT 손실 (700의 10.3%)
    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": -72, "pnl_pct": -0.103}),
        ex=86400,
    )

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    rec = _valid_rec()

    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "daily_loss" in str(result.checks_failed)
    assert "10" in result.reason or "limit" in result.reason.lower()


async def test_cooldown_blocks_order(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """손절 후 30분 쿨다운 동안 신규 주문 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    cooldown_data = {
        "until": time.time() + 1800,
        "reason": "stop_loss",
        "activated_at": time.time(),
    }
    await mock_redis.set("risk:cooldown", orjson.dumps(cooldown_data), ex=1800)

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    rec = _valid_rec()

    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "cooldown" in str(result.checks_failed)


async def test_no_stop_loss_rejected(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """stop_loss가 없는 주문은 무조건 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    rec = TradeRecommendation.model_construct(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=0,
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=5,
        position_size_pct=0.05,
        confidence=0.8,
        reasoning="",
        counter_argument="",
        risk_reward_ratio=3.0,
        sector="Crypto",
    )

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "stop_loss" in str(result.checks_failed)
    assert "stop loss" in result.reason.lower() or "no stop" in result.reason.lower()


async def test_insufficient_risk_reward_rejected(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """R:R이 3.0 미만이면 거부."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    rec = TradeRecommendation.model_construct(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=93_000.0,
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=5,
        position_size_pct=0.05,
        confidence=0.8,
        reasoning="",
        counter_argument="",
        risk_reward_ratio=2.0,
        sector="Crypto",
    )

    engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    result = await engine.validate_order(rec)

    assert result.approved is False
    assert "risk_reward" in str(result.checks_failed)
    assert "3" in result.reason
