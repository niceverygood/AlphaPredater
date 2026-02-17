"""
온체인 지표 계산.
고래 이동, 거래소 넷플로우.
"""

from __future__ import annotations

import time
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger

logger = get_logger("sentinel.indicators.onchain")


async def score_whale_movement(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score whale movement signal (0-100).

    - Whale inflow to exchanges → bearish (potential selling)
    - Whale outflow from exchanges → bullish (accumulation)
    """
    try:
        base_asset = symbol.split("/")[0]
        key = f"whale:{base_asset}"

        # Last 24 hours of whale transactions
        recent = await redis.zrangebyscore(key, time.time() - 86400, time.time())

        if not recent:
            return {"score": 50, "signal": "neutral", "whale_events": 0}

        total_inflow = 0
        total_outflow = 0
        total_neutral = 0
        events = []

        for raw in recent:
            try:
                tx = orjson.loads(raw)
                usd_value = tx.get("usd_value", 0)
                flow_type = tx.get("flow_type", "neutral")

                if flow_type == "exchange_inflow":
                    total_inflow += usd_value
                elif flow_type == "exchange_outflow":
                    total_outflow += usd_value
                else:
                    total_neutral += usd_value

                events.append(tx)
            except (orjson.JSONDecodeError, KeyError):
                continue

        net_flow = total_outflow - total_inflow  # Positive = bullish
        total_flow = total_inflow + total_outflow

        score = 50

        if total_flow > 0:
            flow_ratio = net_flow / total_flow  # -1 to 1

            # Strong outflow (bullish)
            if flow_ratio > 0.5:
                score = 80
            elif flow_ratio > 0.2:
                score = 65
            # Strong inflow (bearish)
            elif flow_ratio < -0.5:
                score = 20
            elif flow_ratio < -0.2:
                score = 35

            # Extra weight for very large flows
            if total_flow > 50_000_000:  # $50M+
                if net_flow > 0:
                    score = min(100, score + 10)
                else:
                    score = max(0, score - 10)

        return {
            "score": max(0, min(100, score)),
            "net_flow_usd": net_flow,
            "total_inflow_usd": total_inflow,
            "total_outflow_usd": total_outflow,
            "whale_events": len(events),
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Whale movement scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}


async def score_exchange_netflow(symbol: str, redis: aioredis.Redis) -> dict[str, Any]:
    """
    Score exchange netflow signal (0-100).

    - Positive netflow (inflows > outflows) → bearish
    - Negative netflow (outflows > inflows) → bullish
    """
    try:
        base_asset = symbol.split("/")[0]
        key = f"exchange_flow:{base_asset}"

        raw = await redis.get(key)
        if not raw:
            return {"score": 50, "signal": "neutral", "net_flow": None}

        data = orjson.loads(raw)
        net_flow = data.get("net_flow", 0)
        inflow = data.get("inflow", 0)
        outflow = data.get("outflow", 0)

        score = 50
        total = abs(inflow) + abs(outflow)

        if total > 0:
            ratio = net_flow / total
            if ratio < -0.3:
                score = 75  # Strong outflow (bullish)
            elif ratio < -0.1:
                score = 60
            elif ratio > 0.3:
                score = 25  # Strong inflow (bearish)
            elif ratio > 0.1:
                score = 40

        return {
            "score": max(0, min(100, score)),
            "net_flow": net_flow,
            "inflow": inflow,
            "outflow": outflow,
            "signal": "bullish" if score > 60 else "bearish" if score < 40 else "neutral",
        }

    except Exception as e:
        logger.error(f"Exchange netflow scoring error for {symbol}: {e}")
        return {"score": 50, "signal": "neutral", "error": str(e)}
