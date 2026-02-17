"""
기술적 분석 지표 계산.
RSI, MACD, Bollinger Bands, EMA Cross, Volume Profile.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.indicators.technical")


def calculate_rsi(closes: np.ndarray, period: int | None = None) -> np.ndarray:
    """Calculate Relative Strength Index."""
    period = period or INDICATOR_PARAMS["rsi_period"]
    if len(closes) < period + 1:
        return np.array([])

    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)

    avg_gain = np.zeros(len(deltas))
    avg_loss = np.zeros(len(deltas))

    avg_gain[period - 1] = np.mean(gains[:period])
    avg_loss[period - 1] = np.mean(losses[:period])

    for i in range(period, len(deltas)):
        avg_gain[i] = (avg_gain[i - 1] * (period - 1) + gains[i]) / period
        avg_loss[i] = (avg_loss[i - 1] * (period - 1) + losses[i]) / period

    rs = np.divide(avg_gain, avg_loss, out=np.zeros_like(avg_gain), where=avg_loss != 0)
    rsi = 100 - (100 / (1 + rs))
    rsi[:period - 1] = np.nan
    return rsi


def calculate_macd(
    closes: np.ndarray,
    fast: int | None = None,
    slow: int | None = None,
    signal: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Calculate MACD, Signal Line, and Histogram."""
    fast = fast or INDICATOR_PARAMS["macd_fast"]
    slow = slow or INDICATOR_PARAMS["macd_slow"]
    signal = signal or INDICATOR_PARAMS["macd_signal"]

    if len(closes) < slow + signal:
        return np.array([]), np.array([]), np.array([])

    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)
    macd_line = ema_fast - ema_slow
    signal_line = _ema(macd_line, signal)
    histogram = macd_line - signal_line

    return macd_line, signal_line, histogram


def calculate_bollinger_bands(
    closes: np.ndarray,
    period: int | None = None,
    std_dev: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Calculate Bollinger Bands (upper, middle, lower, width)."""
    period = period or INDICATOR_PARAMS["bb_period"]
    std_dev = std_dev or INDICATOR_PARAMS["bb_std"]

    if len(closes) < period:
        return np.array([]), np.array([]), np.array([]), np.array([])

    middle = np.full(len(closes), np.nan)
    upper = np.full(len(closes), np.nan)
    lower = np.full(len(closes), np.nan)
    width = np.full(len(closes), np.nan)

    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1 : i + 1]
        sma = np.mean(window)
        std = np.std(window)

        middle[i] = sma
        upper[i] = sma + std_dev * std
        lower[i] = sma - std_dev * std
        width[i] = (upper[i] - lower[i]) / middle[i] if middle[i] != 0 else 0

    return upper, middle, lower, width


def calculate_ema_cross(closes: np.ndarray) -> dict[str, Any]:
    """Calculate EMA cross signals."""
    short_period = INDICATOR_PARAMS["ema_short"]
    medium_period = INDICATOR_PARAMS["ema_medium"]
    long_period = INDICATOR_PARAMS["ema_long"]
    trend_period = INDICATOR_PARAMS["ema_trend"]

    if len(closes) < trend_period:
        return {"signal": "neutral", "score": 50}

    ema_short = _ema(closes, short_period)
    ema_medium = _ema(closes, medium_period)
    ema_long = _ema(closes, long_period)
    ema_trend = _ema(closes, trend_period)

    latest_price = closes[-1]
    result = {
        "ema_short": float(ema_short[-1]),
        "ema_medium": float(ema_medium[-1]),
        "ema_long": float(ema_long[-1]),
        "ema_trend": float(ema_trend[-1]),
        "price_above_trend": bool(latest_price > ema_trend[-1]),
    }

    # Scoring
    score = 50
    # Short > Medium > Long = bullish alignment
    if ema_short[-1] > ema_medium[-1] > ema_long[-1]:
        score += 20
    elif ema_short[-1] < ema_medium[-1] < ema_long[-1]:
        score -= 20

    # Price above/below 200 EMA trend
    if latest_price > ema_trend[-1]:
        score += 15
    else:
        score -= 15

    # Recent cross detection
    if len(ema_short) >= 2 and len(ema_medium) >= 2:
        prev_diff = ema_short[-2] - ema_medium[-2]
        curr_diff = ema_short[-1] - ema_medium[-1]
        if prev_diff < 0 and curr_diff > 0:
            score += 15  # Golden cross
            result["cross"] = "golden"
        elif prev_diff > 0 and curr_diff < 0:
            score -= 15  # Death cross
            result["cross"] = "death"

    result["score"] = max(0, min(100, score))
    result["signal"] = "bullish" if score > 60 else "bearish" if score < 40 else "neutral"
    return result


def calculate_volume_profile(
    closes: np.ndarray,
    volumes: np.ndarray,
    period: int | None = None,
) -> dict[str, Any]:
    """Calculate Volume Profile / VPVR analysis."""
    period = period or INDICATOR_PARAMS["vpvr_period"]

    if len(closes) < period or len(volumes) < period:
        return {"score": 50, "signal": "neutral"}

    recent_closes = closes[-period:]
    recent_volumes = volumes[-period:]

    # Price bins for volume profile
    price_min = float(np.min(recent_closes))
    price_max = float(np.max(recent_closes))
    num_bins = 20
    bins = np.linspace(price_min, price_max, num_bins + 1)

    volume_at_price = np.zeros(num_bins)
    for i in range(len(recent_closes)):
        bin_idx = min(np.searchsorted(bins, recent_closes[i]) - 1, num_bins - 1)
        bin_idx = max(0, bin_idx)
        volume_at_price[bin_idx] += recent_volumes[i]

    # Point of Control (highest volume price level)
    poc_idx = int(np.argmax(volume_at_price))
    poc_price = (bins[poc_idx] + bins[poc_idx + 1]) / 2

    # Value Area (70% of total volume)
    total_vol = np.sum(volume_at_price)
    sorted_indices = np.argsort(volume_at_price)[::-1]
    cumulative = 0
    value_area_indices = []
    for idx in sorted_indices:
        cumulative += volume_at_price[idx]
        value_area_indices.append(idx)
        if cumulative >= total_vol * 0.70:
            break

    va_min = min(value_area_indices)
    va_max = max(value_area_indices)
    value_area_low = float(bins[va_min])
    value_area_high = float(bins[va_max + 1])

    current_price = float(closes[-1])

    # Volume spike detection
    avg_volume = float(np.mean(volumes[-20:])) if len(volumes) >= 20 else float(np.mean(volumes))
    current_volume = float(volumes[-1])
    volume_multiplier = current_volume / avg_volume if avg_volume > 0 else 1

    score = 50
    # Price at POC = support/resistance, more significant
    if abs(current_price - poc_price) / poc_price < 0.01:
        score += 10

    # Volume spike
    if volume_multiplier >= INDICATOR_PARAMS["volume_spike_multiplier"]:
        score += 20

    # Price above/below value area
    if current_price > value_area_high:
        score += 10  # Breakout above
    elif current_price < value_area_low:
        score -= 10  # Breakdown below

    return {
        "poc_price": poc_price,
        "value_area_high": value_area_high,
        "value_area_low": value_area_low,
        "volume_multiplier": volume_multiplier,
        "score": max(0, min(100, score)),
        "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
    }


def score_rsi_divergence(
    closes: np.ndarray,
    rsi_values: np.ndarray | None = None,
) -> dict[str, Any]:
    """Score RSI divergence signal (0-100)."""
    if rsi_values is None:
        rsi_values = calculate_rsi(closes)

    if len(rsi_values) < 20 or np.all(np.isnan(rsi_values[-20:])):
        return {"score": 50, "signal": "neutral", "divergence": "none"}

    latest_rsi = float(rsi_values[~np.isnan(rsi_values)][-1])
    score = 50

    # Extreme RSI levels
    if latest_rsi <= INDICATOR_PARAMS["rsi_extreme_oversold"]:
        score = 85  # Strong buy signal
    elif latest_rsi <= INDICATOR_PARAMS["rsi_oversold"]:
        score = 70
    elif latest_rsi >= INDICATOR_PARAMS["rsi_extreme_overbought"]:
        score = 15  # Strong sell signal
    elif latest_rsi >= INDICATOR_PARAMS["rsi_overbought"]:
        score = 30

    # Simple divergence detection (price making new low but RSI making higher low)
    divergence = "none"
    lookback = min(20, len(closes), len(rsi_values))
    valid_rsi = rsi_values[~np.isnan(rsi_values)]

    if len(valid_rsi) >= lookback and len(closes) >= lookback:
        price_trend = closes[-1] < closes[-lookback]
        rsi_trend = valid_rsi[-1] > valid_rsi[-lookback]

        if price_trend and rsi_trend:
            divergence = "bullish"
            score = min(100, score + 20)
        elif not price_trend and not rsi_trend:
            divergence = "bearish"
            score = max(0, score - 20)

    return {
        "score": max(0, min(100, score)),
        "rsi": latest_rsi,
        "divergence": divergence,
        "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
    }


def score_macd_reversal(closes: np.ndarray) -> dict[str, Any]:
    """Score MACD reversal signal (0-100)."""
    macd_line, signal_line, histogram = calculate_macd(closes)

    if len(histogram) < 3:
        return {"score": 50, "signal": "neutral"}

    score = 50
    hist = histogram[~np.isnan(histogram)]
    if len(hist) < 3:
        return {"score": 50, "signal": "neutral"}

    # MACD cross
    if hist[-1] > 0 and hist[-2] <= 0:
        score += 25  # Bullish cross
    elif hist[-1] < 0 and hist[-2] >= 0:
        score -= 25  # Bearish cross

    # Histogram momentum
    if len(hist) >= 3:
        if hist[-1] > hist[-2] > hist[-3] and hist[-1] > 0:
            score += 10  # Increasing bullish momentum
        elif hist[-1] < hist[-2] < hist[-3] and hist[-1] < 0:
            score -= 10  # Increasing bearish momentum

    return {
        "score": max(0, min(100, score)),
        "macd": float(macd_line[-1]) if len(macd_line) > 0 else 0,
        "signal_line": float(signal_line[-1]) if len(signal_line) > 0 else 0,
        "histogram": float(hist[-1]),
        "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
    }


def score_bb_squeeze(closes: np.ndarray) -> dict[str, Any]:
    """Score Bollinger Band squeeze signal (0-100)."""
    upper, middle, lower, width = calculate_bollinger_bands(closes)

    if len(width) < 20 or np.all(np.isnan(width[-20:])):
        return {"score": 50, "signal": "neutral"}

    valid_width = width[~np.isnan(width)]
    if len(valid_width) < 20:
        return {"score": 50, "signal": "neutral"}

    current_width = float(valid_width[-1])
    avg_width = float(np.mean(valid_width[-20:]))
    squeeze_threshold = INDICATOR_PARAMS["bb_squeeze_threshold"]

    score = 50

    # Squeeze detection (narrowing bands)
    if current_width <= squeeze_threshold:
        score += 30  # Squeeze = volatility expansion imminent

    # Width relative to average
    if avg_width > 0:
        width_ratio = current_width / avg_width
        if width_ratio < 0.5:
            score += 20  # Very tight squeeze
        elif width_ratio < 0.75:
            score += 10

    # Price position within bands
    current_price = float(closes[-1])
    valid_upper = upper[~np.isnan(upper)]
    valid_lower = lower[~np.isnan(lower)]
    valid_middle = middle[~np.isnan(middle)]

    if len(valid_upper) > 0 and len(valid_lower) > 0 and len(valid_middle) > 0:
        band_range = valid_upper[-1] - valid_lower[-1]
        if band_range > 0:
            position = (current_price - valid_lower[-1]) / band_range
            if position > 0.95:
                score -= 10  # At upper band (potential reversal down)
            elif position < 0.05:
                score += 10  # At lower band (potential reversal up)

    return {
        "score": max(0, min(100, score)),
        "current_width": current_width,
        "avg_width": avg_width,
        "is_squeeze": current_width <= squeeze_threshold,
        "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
    }


def _ema(data: np.ndarray, period: int) -> np.ndarray:
    """Calculate Exponential Moving Average."""
    if len(data) < period:
        return np.full(len(data), np.nan)

    ema = np.full(len(data), np.nan)
    multiplier = 2.0 / (period + 1)
    ema[period - 1] = np.mean(data[:period])

    for i in range(period, len(data)):
        ema[i] = (data[i] - ema[i - 1]) * multiplier + ema[i - 1]

    return ema
