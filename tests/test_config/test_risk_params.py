"""
Risk params 및 티어 설정 테스트.
"""

from __future__ import annotations

import pytest

from config import risk_params as rp
from config.risk_params import get_current_tier, get_tier_name


def test_micro_tier_for_small_capital(micro_tier_capital: float):
    """자본 700 USDT(약 100만원) → MICRO 티어 반환."""
    tier = get_current_tier(micro_tier_capital)
    assert tier.max_leverage == 5
    assert tier.position_pct == 0.05
    assert tier.max_positions == 3


def test_tier_transitions():
    """자본 증가에 따른 티어 전환."""
    assert get_tier_name(500) == "MICRO"
    assert get_tier_name(700) == "MICRO"
    assert get_tier_name(15_000_000) == "SEED"
    assert get_tier_name(50_000_000) == "GROWTH"


def test_indicator_weights_sum():
    """INDICATOR_WEIGHTS 합이 정확히 1.0."""
    from config.indicators import INDICATOR_WEIGHTS

    total = sum(INDICATOR_WEIGHTS.values())
    assert abs(total - 1.0) < 0.001, f"Indicator weights sum = {total}, expected 1.0"
