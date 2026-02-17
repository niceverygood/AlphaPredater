"""
OrderManager 테스트 - SL 필수 및 긴급 청산 검증.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from tests.conftest import MockEventBus
from brain.models import TradeRecommendation, Direction
from executor.risk_engine import RiskEngine
from executor.order_manager import OrderManager

from tests.conftest import MockRedis, MockExchangeClient, sample_recommendation


# ============================================================
# Helpers
# ============================================================


def _valid_rec() -> TradeRecommendation:
    """통과하는 정상 추천."""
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


@patch("executor.order_manager.save_position", new_callable=AsyncMock)
@patch("executor.order_manager.log_system_event", new_callable=AsyncMock)
async def test_order_always_has_stop_loss(
    mock_log: AsyncMock,
    mock_save: AsyncMock,
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """모든 주문에 반드시 stop_loss가 설정되는지."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])
    mock_exchange_client._create_order_calls.clear()

    risk_engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    manager = OrderManager(
        exchange_client=mock_exchange_client,
        risk_engine=risk_engine,
        redis=mock_redis,
        event_bus=MockEventBus(),
    )

    rec = _valid_rec()
    result = await manager.execute_recommendation(rec)

    assert result.success is True
    stop_market_calls = [c for c in mock_exchange_client._create_order_calls if c.get("type") == "stop_market"]
    assert len(stop_market_calls) >= 1


@patch("executor.order_manager.save_position", new_callable=AsyncMock)
@patch("executor.order_manager.log_system_event", new_callable=AsyncMock)
async def test_emergency_close_on_sl_failure(
    mock_log: AsyncMock,
    mock_save: AsyncMock,
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """SL 설정 실패 시 포지션이 즉시 시장가 청산되는지."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])
    mock_exchange_client.set_sl_fails(True)
    mock_exchange_client._create_order_calls.clear()

    risk_engine = RiskEngine(exchange_client=mock_exchange_client, redis=mock_redis)
    manager = OrderManager(
        exchange_client=mock_exchange_client,
        risk_engine=risk_engine,
        redis=mock_redis,
        event_bus=MockEventBus(),
    )

    rec = _valid_rec()
    result = await manager.execute_recommendation(rec)

    assert result.success is False
    assert "stop loss" in result.reason.lower() or "emergency" in result.reason.lower()

    market_calls = [c for c in mock_exchange_client._create_order_calls if c.get("type") == "market"]
    assert len(market_calls) >= 1
