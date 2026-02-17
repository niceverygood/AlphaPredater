"""
공통 fixture - Redis, Exchange, TradeRecommendation 등 Mock 제공.
실제 거래소/DB/Redis 연결 없이 테스트 가능.
"""

from __future__ import annotations

import time

import pytest

pytest_plugins = ("pytest_asyncio",)


def pytest_configure(config):
    config.addinivalue_line("markers", "asyncio: mark test as async")
from typing import Any

from brain.models import TradeRecommendation, Direction


# ============================================================
# Mock Redis (dict 기반)
# ============================================================


class MockRedis:
    """Dict 기반 비동기 Redis 모의. 실제 Redis 연결 없이 테스트."""

    def __init__(self):
        self._storage: dict[bytes | str, tuple[bytes, float | None]] = {}  # key -> (value, expiry_ts)
        self._ttl: dict[bytes | str, float] = {}  # key -> expire_at timestamp

    def _make_key(self, key: str | bytes) -> str:
        return key.decode() if isinstance(key, bytes) else key

    async def get(self, key: str | bytes) -> bytes | None:
        k = self._make_key(key)
        if k not in self._storage:
            return None
        val, expiry = self._storage[k]
        if expiry is not None and time.time() > expiry:
            del self._storage[k]
            if k in self._ttl:
                del self._ttl[k]
            return None
        return val

    async def set(self, key: str | bytes, value: str | bytes, ex: int | None = None) -> None:
        k = self._make_key(key)
        if isinstance(value, str):
            value = value.encode()
        expiry = time.time() + ex if ex else None
        self._storage[k] = (value, expiry)
        if ex:
            self._ttl[k] = time.time() + ex

    async def delete(self, key: str | bytes) -> None:
        k = self._make_key(key)
        self._storage.pop(k, None)
        self._ttl.pop(k, None)

    def clear(self) -> None:
        """테스트 간 상태 초기화."""
        self._storage.clear()
        self._ttl.clear()


# ============================================================
# Mock Exchange Client
# ============================================================


class MockExchangeClient:
    """가짜 잔고/포지션 반환. 실제 거래소 연결 없음."""

    def __init__(
        self,
        balance_total: float = 10_000.0,
        positions: list[dict] | None = None,
    ):
        self._balance_total = balance_total
        self._positions = positions or []
        self._create_order_calls: list[dict] = []
        self._sl_fails = False  # SL 설정 실패 시뮬레이션

    def set_balance(self, total: float) -> None:
        self._balance_total = total

    def set_positions(self, positions: list[dict]) -> None:
        self._positions = positions

    def set_sl_fails(self, fails: bool = True) -> None:
        self._sl_fails = fails

    async def get_balance(self) -> dict[str, Any]:
        return {"total": self._balance_total, "free": self._balance_total * 0.9, "used": self._balance_total * 0.1}

    async def get_positions(self) -> list[dict]:
        return list(self._positions)

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        pass

    async def create_order(
        self,
        symbol: str,
        side: str,
        type: str,
        amount: float,
        price: float | None = None,
        params: dict | None = None,
    ) -> dict:
        if self._sl_fails and type == "stop_market":
            raise RuntimeError("Stop loss placement failed (mock)")
        order = {"id": f"mock_{int(time.time() * 1000)}", "symbol": symbol, "side": side, "type": type}
        self._create_order_calls.append({"symbol": symbol, "side": side, "type": type})
        return order

    async def cancel_all_orders(self, symbol: str) -> None:
        pass


# ============================================================
# Fixtures
# ============================================================


@pytest.fixture
def mock_redis() -> MockRedis:
    """Dict 기반 모의 Redis. 테스트 간 격리."""
    return MockRedis()


@pytest.fixture
def mock_exchange_client() -> MockExchangeClient:
    """가짜 잔고(10000 USDT), 빈 포지션 반환."""
    return MockExchangeClient(balance_total=10_000.0, positions=[])


@pytest.fixture
def sample_recommendation() -> TradeRecommendation:
    """테스트용 TradeRecommendation - BTCUSDT Long, 신뢰도 0.8."""
    return TradeRecommendation(
        rank=1,
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=95_000.0,
        stop_loss=93_000.0,  # ~2.1% below
        take_profit=[96_500.0, 98_000.0, 100_000.0],
        leverage=5,
        position_size_pct=0.05,  # 5%
        confidence=0.8,
        reasoning="Test",
        counter_argument="Test counter",
        risk_reward_ratio=3.0,
        sector="Crypto",
    )


@pytest.fixture
def micro_tier_capital() -> float:
    """MICRO 티어 테스트용 자본 - 700 USDT (약 100만원)."""
    return 700.0


# ============================================================
# Mock EventBus (Redis 연결 없이 publish no-op)
# ============================================================


class MockEventBus:
    """Redis 연결 없이 이벤트 publish를 무시하는 Mock."""

    async def publish(self, channel: str, data: dict, source: str = "") -> None:
        pass

    def subscribe(self, channel: str, handler) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass


@pytest.fixture
def mock_event_bus() -> MockEventBus:
    """EventBus 대체 Mock. 실제 Redis Pub/Sub 연결 없음."""
    return MockEventBus()
