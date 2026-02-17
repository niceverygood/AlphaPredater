"""
센티먼트 지표 계산.
소셜 볼륨 스파이크, 공포탐욕 지수.
"""

from __future__ import annotations

from typing import Any

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger
from config.indicators import INDICATOR_PARAMS

logger = get_logger("sentinel.indicators.sentiment")


async def score_social_volume_spike(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score social volume spike signal (0-100).

    Unusual social media activity often precedes price moves.
    - Spike + positive sentiment → bullish
    - Spike + negative sentiment → bearish
    - Spike + neutral → volatility expected
    """
    try:
        key = f"social:{symbol}"
        raw = await redis.get(key)

        if not raw:
            return {"score": 50, "signal": "neutral", "social_volume": None}

        data = orjson.loads(raw)
        volume = data.get("social_volume", 0)
        volume_change = data.get("social_volume_change_24h", 0)
        sentiment = data.get("sentiment_score", 0)

        score = 50
        threshold = INDICATOR_PARAMS["social_spike_multiplier"]

        # Volume spike detection
        if volume_change >= threshold:
            if sentiment > 0.3:
                score = 75  # Bullish spike
            elif sentiment < -0.3:
                score = 25  # Bearish spike
            else:
                score = 60  # Volatility expected

        elif volume_change >= threshold * 0.5:
            if sentiment > 0.3:
                score = 60
            elif sentiment < -0.3:
                score = 35

        return {
            "score": max(0, min(100, score)),
            "social_volume": volume,
            "volume_change_24h": volume_change,
            "sentiment": sentiment,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Social volume scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_fear_greed(redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score Fear & Greed Index signal (0-100).

    Contrarian indicator:
    - Extreme Fear → opportunity to buy (high score)
    - Extreme Greed → caution / sell signal (low score)
    """
    try:
        raw = await redis.get("macro:fear_greed")

        if not raw:
            return {"score": 50, "signal": "neutral", "fear_greed_value": None}

        data = orjson.loads(raw)
        value = data.get("value", 50)
        classification = data.get("classification", "Neutral")

        fear_extreme = INDICATOR_PARAMS["fear_extreme"]
        greed_extreme = INDICATOR_PARAMS["greed_extreme"]

        # Contrarian scoring: extreme fear = buy opportunity
        score = 50

        if value <= fear_extreme:
            score = 90  # Extreme fear → strong buy signal
        elif value <= 30:
            score = 70  # Fear → buy signal
        elif value >= greed_extreme:
            score = 10  # Extreme greed → strong sell signal
        elif value >= 70:
            score = 30  # Greed → sell signal
        else:
            score = 50  # Neutral

        # Check trend: was fear increasing or decreasing?
        history = data.get("history", [])
        if len(history) >= 3:
            values = [h["value"] for h in history[:3]]
            if values[0] < values[1] < values[2]:
                # Fear decreasing → sentiment improving
                score = min(100, score + 5)
            elif values[0] > values[1] > values[2]:
                # Greed decreasing → sentiment worsening
                score = max(0, score - 5)

        return {
            "score": max(0, min(100, score)),
            "fear_greed_value": value,
            "classification": classification,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Fear & Greed scoring error: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_kimchi_premium(redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score Kimchi Premium signal (0-100).

    - High premium → retail FOMO (bearish contrarian signal)
    - Negative premium → Korean market discounting (potential opportunity)
    """
    try:
        raw = await redis.get("macro:kimchi_premium")

        if not raw:
            return {"score": 50, "signal": "neutral", "premium": None}

        data = orjson.loads(raw)
        premium = data.get("premium", 0)

        high_threshold = INDICATOR_PARAMS["kimchi_premium_high"]
        low_threshold = INDICATOR_PARAMS["kimchi_premium_low"]

        score = 50

        if premium >= high_threshold:
            score = 20  # High premium → retail FOMO → bearish
        elif premium >= high_threshold * 0.5:
            score = 35
        elif premium <= low_threshold:
            score = 80  # Negative premium → opportunity
        elif premium <= low_threshold * 0.5:
            score = 65

        return {
            "score": max(0, min(100, score)),
            "premium": premium,
            "binance_price": data.get("binance_price_usd"),
            "upbit_price_usd": data.get("upbit_price_usd"),
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Kimchi premium scoring error: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_btc_dominance_shift(redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score BTC dominance shift signal (0-100).

    - BTC dominance rising → altcoins underperforming (bearish for alts)
    - BTC dominance falling → alt season potential (bullish for alts)
    """
    try:
        raw = await redis.get("macro:btc_dominance")

        if not raw:
            return {"score": 50, "signal": "neutral", "btc_dominance": None}

        data = orjson.loads(raw)
        btc_dom = data.get("btc_dominance", 0)

        # Check historical dominance for shift detection
        ts_key = "macro:btc_dominance_ts"
        import time
        day_ago = time.time() - 86400
        historical = await redis.zrangebyscore(ts_key, day_ago, day_ago + 3600)

        score = 50
        dom_shift = 0

        if historical:
            try:
                old_data = orjson.loads(historical[0])
                old_dom = old_data.get("btc_dominance", 0)
                if old_dom > 0:
                    dom_shift = (btc_dom - old_dom) / 100  # percentage point change

                    threshold = INDICATOR_PARAMS["btc_dom_shift_threshold"]

                    if dom_shift >= threshold:
                        score = 30  # BTC dominance rising → bearish for alts
                    elif dom_shift <= -threshold:
                        score = 70  # BTC dominance falling → bullish for alts
            except (orjson.JSONDecodeError, KeyError):
                pass

        return {
            "score": max(0, min(100, score)),
            "btc_dominance": btc_dom,
            "dominance_shift_24h": dom_shift,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"BTC dominance scoring error: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}
