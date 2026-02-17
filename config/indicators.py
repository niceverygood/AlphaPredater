"""
14개 시그널 지표 가중치 설정.
총합이 100%가 되어야 합니다.
"""

from __future__ import annotations

from typing import Final


# ============================================================
# INDICATOR WEIGHTS - Total must sum to 1.0 (100%)
# ============================================================

INDICATOR_WEIGHTS: Final[dict[str, float]] = {
    # Technical Analysis (40%)
    "rsi_divergence": 0.10,
    "macd_reversal": 0.08,
    "bb_squeeze": 0.07,
    "volume_profile": 0.10,
    "ema_cross": 0.05,

    # On-chain Analysis (22%)
    "whale_movement": 0.12,
    "exchange_netflow": 0.10,

    # Derivatives Analysis (26%)
    "funding_rate_extreme": 0.10,
    "oi_spike": 0.08,
    "liquidation_cascade": 0.08,

    # Sentiment Analysis (7%)
    "social_volume_spike": 0.04,
    "fear_greed_extreme": 0.03,

    # Market Structure (5%)
    "kimchi_premium": 0.03,
    "btc_dominance_shift": 0.02,
}

# Validation: weights must sum to 1.0
_total = sum(INDICATOR_WEIGHTS.values())
assert abs(_total - 1.0) < 1e-9, f"Indicator weights must sum to 1.0, got {_total}"

# ============================================================
# SIGNAL THRESHOLDS
# ============================================================

# Composite score threshold - only symbols scoring above this are sent to Brain
SIGNAL_THRESHOLD: Final[int] = 70  # out of 100

# Minimum individual indicator scores to be considered significant
INDICATOR_SIGNIFICANT_THRESHOLD: Final[int] = 60

# Maximum number of candidates to send to Brain
MAX_CANDIDATES: Final[int] = 20

# ============================================================
# INDICATOR-SPECIFIC PARAMETERS
# ============================================================

INDICATOR_PARAMS: Final[dict] = {
    # RSI
    "rsi_period": 14,
    "rsi_overbought": 70,
    "rsi_oversold": 30,
    "rsi_extreme_overbought": 80,
    "rsi_extreme_oversold": 20,

    # MACD
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal": 9,

    # Bollinger Bands
    "bb_period": 20,
    "bb_std": 2.0,
    "bb_squeeze_threshold": 0.02,  # Width percentage for squeeze detection

    # EMA
    "ema_short": 9,
    "ema_medium": 21,
    "ema_long": 55,
    "ema_trend": 200,

    # Volume Profile
    "vpvr_period": 100,  # bars
    "volume_spike_multiplier": 2.5,  # vs 20-period average

    # Funding Rate
    "funding_extreme_positive": 0.01,   # 1% = extreme positive
    "funding_extreme_negative": -0.01,  # -1% = extreme negative
    "funding_warning": 0.005,           # 0.5% = warning level

    # Open Interest
    "oi_spike_pct": 0.15,  # 15% change in 4h
    "oi_divergence_lookback": 24,  # hours

    # Liquidation
    "liquidation_cascade_threshold": 5_000_000,  # $5M in liquidations

    # Social
    "social_spike_multiplier": 3.0,  # vs 7-day average

    # Fear & Greed
    "fear_extreme": 20,    # Extreme fear
    "greed_extreme": 80,   # Extreme greed

    # Kimchi Premium
    "kimchi_premium_high": 0.05,   # 5% premium = warning
    "kimchi_premium_low": -0.03,   # -3% discount = opportunity

    # BTC Dominance
    "btc_dom_shift_threshold": 0.02,  # 2% shift in 24h
}
