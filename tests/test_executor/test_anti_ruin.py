"""
Anti-Ruin Protocol 테스트 - 드로다운 시 보호 조치 검증.
"""

from __future__ import annotations

import orjson
import pytest

from core.exceptions import KillSwitchActivatedError
from executor.anti_ruin import AntiRuin

from tests.conftest import MockRedis, MockExchangeClient


# ============================================================
# Helpers
# ============================================================


def _make_anti_ruin(
    redis: MockRedis,
    exchange: MockExchangeClient,
    event_bus=None,
) -> AntiRuin:
    from tests.conftest import MockEventBus
    bus = event_bus or MockEventBus()
    return AntiRuin(exchange_client=exchange, redis=redis, event_bus=bus)


# ============================================================
# Tests
# ============================================================


async def test_normal_status(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """드로다운 5% 미만 → NORMAL 상태, 아무 조치 없음."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=86400,
    )
    await mock_redis.set(
        "pnl:weekly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=604800,
    )
    await mock_redis.set(
        "pnl:monthly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=2592000,
    )
    await mock_redis.set(
        "pnl:drawdown",
        orjson.dumps({"drawdown_pct": -0.02}),
        ex=86400,
    )

    anti_ruin = _make_anti_ruin(mock_redis, mock_exchange_client)
    status = await anti_ruin.check_status()
    await anti_ruin._evaluate_and_act(status)

    raw = await mock_redis.get("risk:position_size_override")
    assert raw is None
    raw = await mock_redis.get("risk:cooldown")
    assert raw is None


async def test_caution_on_5pct_drawdown(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """드로다운 5% → CAUTION, 포지션 크기 50% 축소."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": -35, "pnl_pct": -0.05}),
        ex=86400,
    )
    await mock_redis.set(
        "pnl:weekly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=604800,
    )
    await mock_redis.set(
        "pnl:monthly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=2592000,
    )
    await mock_redis.set(
        "pnl:drawdown",
        orjson.dumps({"drawdown_pct": -0.05}),
        ex=86400,
    )

    anti_ruin = _make_anti_ruin(mock_redis, mock_exchange_client)
    status = await anti_ruin.check_status()
    await anti_ruin._evaluate_and_act(status)

    raw = await mock_redis.get("risk:position_size_override")
    assert raw is not None
    data = orjson.loads(raw)
    assert data.get("position_size_multiplier") == 0.5


async def test_danger_on_10pct_drawdown(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """드로다운 10% → DANGER, 24시간 거래 정지."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([])

    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": -70, "pnl_pct": -0.10}),
        ex=86400,
    )
    await mock_redis.set(
        "pnl:weekly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=604800,
    )
    await mock_redis.set(
        "pnl:monthly",
        orjson.dumps({"pnl": 0, "pnl_pct": 0}),
        ex=2592000,
    )
    await mock_redis.set(
        "pnl:drawdown",
        orjson.dumps({"drawdown_pct": -0.10}),
        ex=86400,
    )

    anti_ruin = _make_anti_ruin(mock_redis, mock_exchange_client)
    status = await anti_ruin.check_status()
    await anti_ruin._evaluate_and_act(status)

    raw = await mock_redis.get("risk:cooldown")
    assert raw is not None
    data = orjson.loads(raw)
    assert "daily_loss_limit" in data.get("reason", "")


async def test_critical_on_25pct_drawdown(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """드로다운 25% → CRITICAL, 72시간 정지 + 모든 포지션 청산."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([
        {"symbol": "BTCUSDT", "contracts": 0.01, "side": "long"},
    ])

    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": -70, "pnl_pct": -0.10}),
        ex=86400,
    )
    await mock_redis.set(
        "pnl:weekly",
        orjson.dumps({"pnl": -105, "pnl_pct": -0.15}),
        ex=604800,
    )
    await mock_redis.set(
        "pnl:monthly",
        orjson.dumps({"pnl": -175, "pnl_pct": -0.25}),
        ex=2592000,
    )
    await mock_redis.set(
        "pnl:drawdown",
        orjson.dumps({"drawdown_pct": -0.25}),
        ex=86400,
    )

    anti_ruin = _make_anti_ruin(mock_redis, mock_exchange_client)
    status = await anti_ruin.check_status()
    await anti_ruin._evaluate_and_act(status)

    raw = await mock_redis.get("risk:cooldown")
    assert raw is not None
    data = orjson.loads(raw)
    assert "monthly_loss_limit" in data.get("reason", "")

    assert len(mock_exchange_client._create_order_calls) >= 1


async def test_kill_switch_on_40pct_drawdown(
    mock_redis: MockRedis,
    mock_exchange_client: MockExchangeClient,
    micro_tier_capital: float,
):
    """드로다운 40% → KILL SWITCH: 모든 포지션 즉시 청산 + 시스템 종료."""
    mock_exchange_client.set_balance(micro_tier_capital)
    mock_exchange_client.set_positions([
        {"symbol": "BTCUSDT", "contracts": 0.01, "side": "long"},
        {"symbol": "ETHUSDT", "contracts": 0.1, "side": "short"},
    ])

    await mock_redis.set(
        "pnl:daily",
        orjson.dumps({"pnl": -280, "pnl_pct": -0.40}),
        ex=86400,
    )
    await mock_redis.set(
        "pnl:weekly",
        orjson.dumps({"pnl": -280, "pnl_pct": -0.40}),
        ex=604800,
    )
    await mock_redis.set(
        "pnl:monthly",
        orjson.dumps({"pnl": -280, "pnl_pct": -0.40}),
        ex=2592000,
    )
    await mock_redis.set(
        "pnl:drawdown",
        orjson.dumps({"drawdown_pct": -0.40}),
        ex=86400,
    )

    anti_ruin = _make_anti_ruin(mock_redis, mock_exchange_client)
    status = await anti_ruin.check_status()

    with pytest.raises(KillSwitchActivatedError) as exc_info:
        await anti_ruin._evaluate_and_act(status)

    assert exc_info.value.details.get("drawdown_pct", 0) >= 0.40

    await anti_ruin._kill_switch()

    raw = await mock_redis.get("risk:kill_switch")
    assert raw is not None
    data = orjson.loads(raw)
    assert data.get("status") == "KILLED"

    assert len(mock_exchange_client._create_order_calls) >= 2
