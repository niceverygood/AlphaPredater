"""
파생상품 지표 계산.
펀딩비, 미결제약정(OI), 청산 지표.
"""

from __future__ import annotations

from typing import Any

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.indicators.derivatives")


async def score_funding_rate(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score funding rate signal (0-100).

    - Extreme positive funding → short signal (longs paying, crowded long)
    - Extreme negative funding → long signal (shorts paying, crowded short)
    """
    try:
        # Collect funding rates from all exchanges
        rates = []
        for exchange in ["binance", "bybit", "okx"]:
            key = f"funding:{symbol}:{exchange}"
            raw = await redis.get(key)
            if raw:
                data = orjson.loads(raw)
                rate = data.get("funding_rate")
                if rate is not None:
                    rates.append(float(rate))

        if not rates:
            return {"score": 50, "signal": "neutral", "funding_rate": None}

        avg_rate = sum(rates) / len(rates)
        extreme_positive = INDICATOR_PARAMS["funding_extreme_positive"]
        extreme_negative = INDICATOR_PARAMS["funding_extreme_negative"]
        warning_level = INDICATOR_PARAMS["funding_warning"]

        score = 50

        if avg_rate >= extreme_positive:
            score = 15  # Very bearish - extreme positive funding (short signal)
        elif avg_rate >= warning_level:
            score = 30  # Bearish - high positive funding
        elif avg_rate <= extreme_negative:
            score = 85  # Very bullish - extreme negative funding (long signal)
        elif avg_rate <= -warning_level:
            score = 70  # Bullish - high negative funding

        # Historical context: get 7-day funding history
        ts_key = f"funding_ts:{symbol}"
        history = await redis.zrangebyscore(ts_key, "-inf", "+inf")
        if history:
            hist_rates = []
            for raw_entry in history:
                try:
                    entry = orjson.loads(raw_entry)
                    r = entry.get("funding_rate")
                    if r is not None:
                        hist_rates.append(float(r))
                except (orjson.JSONDecodeError, KeyError):
                    continue

            if hist_rates:
                avg_hist = sum(hist_rates) / len(hist_rates)
                # Current rate significantly deviating from average
                if abs(avg_rate - avg_hist) > 0.005:
                    if avg_rate > avg_hist:
                        score = max(0, score - 10)
                    else:
                        score = min(100, score + 10)

        return {
            "score": max(0, min(100, score)),
            "funding_rate": avg_rate,
            "rates_by_exchange": dict(zip(["binance", "bybit", "okx"][:len(rates)], rates)),
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Funding rate scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_oi_spike(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score Open Interest spike signal (0-100).

    OI + Price:
    - OI up + Price up → new money entering longs (trend continuation)
    - OI up + Price down → new money entering shorts (downtrend)
    - OI down + Price up → shorts covering (weak rally)
    - OI down + Price down → longs liquidating (capitulation)
    """
    try:
        # Get current OI
        current_oi = None
        for exchange in ["binance", "bybit", "okx"]:
            key = f"oi:{symbol}:{exchange}"
            raw = await redis.get(key)
            if raw:
                data = orjson.loads(raw)
                current_oi = data.get("open_interest_value", 0)
                if current_oi:
                    break

        if not current_oi:
            return {"score": 50, "signal": "neutral", "oi_change": None}

        # Get historical OI
        ts_key = f"oi_ts:{symbol}"
        import time
        lookback = time.time() - (INDICATOR_PARAMS["oi_divergence_lookback"] * 3600)
        historical = await redis.zrangebyscore(ts_key, lookback, lookback + 3600)

        if not historical:
            return {"score": 50, "signal": "neutral", "current_oi": current_oi}

        old_data = orjson.loads(historical[0])
        old_oi = old_data.get("open_interest_value", 0)

        if old_oi <= 0:
            return {"score": 50, "signal": "neutral", "current_oi": current_oi}

        oi_change = (current_oi - old_oi) / old_oi

        # Get price change for same period
        price_key = f"price:{symbol}"
        price_raw = await redis.get(price_key)
        price_change = 0
        if price_raw:
            price_data = orjson.loads(price_raw)
            current_price = price_data.get("price", 0)
            # Approximate price change
            if current_price > 0:
                price_change = 0  # Would need historical price

        score = 50
        threshold = INDICATOR_PARAMS["oi_spike_pct"]

        if abs(oi_change) >= threshold:
            if oi_change > 0:
                score = 70  # OI spike up - new money entering
            else:
                score = 30  # OI dropping rapidly - positions closing

            # Extra weight for very large spikes
            if abs(oi_change) >= threshold * 2:
                if oi_change > 0:
                    score = min(100, score + 15)
                else:
                    score = max(0, score - 15)

        return {
            "score": max(0, min(100, score)),
            "current_oi": current_oi,
            "oi_change_pct": oi_change,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"OI spike scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_liquidation_cascade(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score liquidation cascade signal (0-100).

    Large liquidation events often signal price reversals.
    - Long liquidations at high volume → potential bottom
    - Short liquidations at high volume → potential top
    """
    try:
        import time

        key = f"liquidations:{symbol}"
        # Last 1 hour of liquidations
        recent = await redis.zrangebyscore(key, time.time() - 3600, time.time())

        if not recent:
            return {"score": 50, "signal": "neutral", "total_liquidations": 0}

        total_long_liqs = 0
        total_short_liqs = 0
        count = 0

        for raw in recent:
            try:
                liq = orjson.loads(raw)
                usd_value = liq.get("usd_value", 0)
                side = liq.get("side", "")

                if side == "buy":  # Long liquidation
                    total_long_liqs += usd_value
                elif side == "sell":  # Short liquidation
                    total_short_liqs += usd_value
                count += 1
            except (orjson.JSONDecodeError, KeyError):
                continue

        total = total_long_liqs + total_short_liqs
        threshold = INDICATOR_PARAMS["liquidation_cascade_threshold"]

        score = 50

        if total >= threshold:
            # Heavy liquidations = potential reversal
            if total_long_liqs > total_short_liqs * 2:
                score = 80  # Massive long liquidations → reversal up potential
            elif total_short_liqs > total_long_liqs * 2:
                score = 20  # Massive short liquidations → reversal down potential
            else:
                score = 60  # Mixed liquidations → volatility

            # Extra signal for very large cascades
            if total >= threshold * 3:
                score = 90 if score > 50 else 10

        return {
            "score": max(0, min(100, score)),
            "total_liquidations_usd": total,
            "long_liquidations_usd": total_long_liqs,
            "short_liquidations_usd": total_short_liqs,
            "event_count": count,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Liquidation cascade scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}
