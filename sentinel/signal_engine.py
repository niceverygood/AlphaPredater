"""
14개 지표를 종합하여 시그널 스코어를 산출하는 엔진.

각 지표는 0~100 사이의 개별 점수를 반환합니다.
가중 평균으로 최종 스코어를 계산하고,
임계값(기본 70) 이상인 종목을 Brain으로 전달합니다.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np
import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from config.indicators import (
    INDICATOR_WEIGHTS,
    SIGNAL_THRESHOLD,
    MAX_CANDIDATES,
)
from brain.models import Direction, SignalScore, SignalStrength
from sentinel.indicators.technical import (
    calculate_rsi,
    score_rsi_divergence,
    score_macd_reversal,
    score_bb_squeeze,
    calculate_ema_cross,
    calculate_volume_profile,
)
from sentinel.indicators.derivatives import (
    score_funding_rate,
    score_oi_spike,
    score_liquidation_cascade,
)
from sentinel.indicators.onchain import (
    score_whale_movement,
    score_exchange_netflow,
)
from sentinel.indicators.sentiment import (
    score_social_volume_spike,
    score_fear_greed,
    score_kimchi_premium,
    score_btc_dominance_shift,
)

logger = get_logger("sentinel.signal_engine")


class SignalEngine:
    """
    Composite signal scoring engine.
    Combines 14 indicators with weighted average to produce actionable signals.
    """

    def __init__(
        self,
        redis: aioredis.Redis,
        event_bus: EventBus,
    ):
        self._redis = redis
        self._event_bus = event_bus
        self._weights = INDICATOR_WEIGHTS
        self._threshold = SIGNAL_THRESHOLD

    async def calculate_score(self, symbol: str) -> SignalScore:
        """
        Calculate composite signal score for a single symbol.
        Runs all 14 indicator calculations and computes weighted average.
        """
        individual_scores: dict[str, float] = {}
        individual_details: dict[str, Any] = {}

        # -------------------------------------------------------
        # 1. Technical Indicators (require OHLCV data from Redis)
        # -------------------------------------------------------
        ohlcv = await self._load_ohlcv(symbol)
        closes = ohlcv.get("closes", np.array([]))
        volumes = ohlcv.get("volumes", np.array([]))

        if len(closes) >= 30:
            # RSI Divergence
            rsi_result = score_rsi_divergence(closes)
            individual_scores["rsi_divergence"] = rsi_result["score"]
            individual_details["rsi_divergence"] = rsi_result

            # MACD Reversal
            macd_result = score_macd_reversal(closes)
            individual_scores["macd_reversal"] = macd_result["score"]
            individual_details["macd_reversal"] = macd_result

            # Bollinger Band Squeeze
            bb_result = score_bb_squeeze(closes)
            individual_scores["bb_squeeze"] = bb_result["score"]
            individual_details["bb_squeeze"] = bb_result

            # EMA Cross
            ema_result = calculate_ema_cross(closes)
            individual_scores["ema_cross"] = ema_result["score"]
            individual_details["ema_cross"] = ema_result

            # Volume Profile
            if len(volumes) >= 30:
                vp_result = calculate_volume_profile(closes, volumes)
                individual_scores["volume_profile"] = vp_result["score"]
                individual_details["volume_profile"] = vp_result
        else:
            logger.debug(f"Insufficient OHLCV data for {symbol}: {len(closes)} candles")
            for ind in ["rsi_divergence", "macd_reversal", "bb_squeeze", "ema_cross", "volume_profile"]:
                individual_scores[ind] = 50  # Default neutral

        # -------------------------------------------------------
        # 2. Derivatives Indicators (from Redis)
        # -------------------------------------------------------
        funding_result, oi_result, liq_result = await asyncio.gather(
            score_funding_rate(symbol, self._redis),
            score_oi_spike(symbol, self._redis),
            score_liquidation_cascade(symbol, self._redis),
        )

        individual_scores["funding_rate_extreme"] = funding_result["score"]
        individual_details["funding_rate_extreme"] = funding_result

        individual_scores["oi_spike"] = oi_result["score"]
        individual_details["oi_spike"] = oi_result

        individual_scores["liquidation_cascade"] = liq_result["score"]
        individual_details["liquidation_cascade"] = liq_result

        # -------------------------------------------------------
        # 3. On-chain Indicators (from Redis)
        # -------------------------------------------------------
        whale_result, netflow_result = await asyncio.gather(
            score_whale_movement(symbol, self._redis),
            score_exchange_netflow(symbol, self._redis),
        )

        individual_scores["whale_movement"] = whale_result["score"]
        individual_details["whale_movement"] = whale_result

        individual_scores["exchange_netflow"] = netflow_result["score"]
        individual_details["exchange_netflow"] = netflow_result

        # -------------------------------------------------------
        # 4. Sentiment Indicators (from Redis - market-wide)
        # -------------------------------------------------------
        social_result, fg_result, kimchi_result, btcdom_result = await asyncio.gather(
            score_social_volume_spike(symbol, self._redis),
            score_fear_greed(self._redis),
            score_kimchi_premium(self._redis),
            score_btc_dominance_shift(self._redis),
        )

        individual_scores["social_volume_spike"] = social_result["score"]
        individual_details["social_volume_spike"] = social_result

        individual_scores["fear_greed_extreme"] = fg_result["score"]
        individual_details["fear_greed_extreme"] = fg_result

        individual_scores["kimchi_premium"] = kimchi_result["score"]
        individual_details["kimchi_premium"] = kimchi_result

        individual_scores["btc_dominance_shift"] = btcdom_result["score"]
        individual_details["btc_dominance_shift"] = btcdom_result

        # -------------------------------------------------------
        # 5. Compute Weighted Composite Score
        # -------------------------------------------------------
        composite_score = 0.0
        for indicator, weight in self._weights.items():
            score = individual_scores.get(indicator, 50)
            composite_score += score * weight

        # -------------------------------------------------------
        # 6. Determine Direction & Strength
        # -------------------------------------------------------
        if composite_score >= 80:
            direction = Direction.LONG
            strength = SignalStrength.STRONG_BULLISH
        elif composite_score >= 60:
            direction = Direction.LONG
            strength = SignalStrength.BULLISH
        elif composite_score <= 20:
            direction = Direction.SHORT
            strength = SignalStrength.STRONG_BEARISH
        elif composite_score <= 40:
            direction = Direction.SHORT
            strength = SignalStrength.BEARISH
        else:
            # For neutral zone, check which side is stronger
            bullish_count = sum(1 for s in individual_scores.values() if s > 60)
            bearish_count = sum(1 for s in individual_scores.values() if s < 40)
            direction = Direction.LONG if bullish_count >= bearish_count else Direction.SHORT
            strength = SignalStrength.NEUTRAL

        # Confidence: how aligned are the indicators?
        scores_array = np.array(list(individual_scores.values()))
        confidence = 1.0 - (np.std(scores_array) / 50.0)  # Lower std = higher confidence
        confidence = max(0.0, min(1.0, confidence))

        signal = SignalScore(
            symbol=symbol,
            composite_score=composite_score,
            individual_scores=individual_scores,
            direction=direction,
            confidence=confidence,
            signal_strength=strength,
            raw_data=individual_details,
        )

        # Store in Redis
        await self._store_signal(signal)

        return signal

    async def scan_all(self, symbols: list[str]) -> list[SignalScore]:
        """
        Scan all target symbols and return those above threshold.
        Returns max MAX_CANDIDATES sorted by composite score descending.
        """
        logger.info(f"Scanning {len(symbols)} symbols...")
        start = time.time()

        # Calculate scores in parallel (batched to avoid overwhelming Redis)
        batch_size = 10
        all_scores: list[SignalScore] = []

        for i in range(0, len(symbols), batch_size):
            batch = symbols[i : i + batch_size]
            results = await asyncio.gather(
                *[self.calculate_score(s) for s in batch],
                return_exceptions=True,
            )

            for result in results:
                if isinstance(result, SignalScore):
                    all_scores.append(result)
                elif isinstance(result, Exception):
                    logger.warning(f"Score calculation failed: {result}")

        # Filter above threshold
        candidates = [s for s in all_scores if s.is_above_threshold]

        # Sort by composite score descending
        candidates.sort(key=lambda s: s.composite_score, reverse=True)

        # Limit to MAX_CANDIDATES
        candidates = candidates[:MAX_CANDIDATES]

        elapsed = time.time() - start
        logger.info(
            f"Scan complete: {len(candidates)}/{len(symbols)} above threshold "
            f"({elapsed:.1f}s)"
        )

        # Publish scan results
        if candidates:
            await self._event_bus.publish(
                "sentinel:signal",
                {
                    "candidates_count": len(candidates),
                    "top_symbol": candidates[0].symbol,
                    "top_score": candidates[0].composite_score,
                    "scan_duration": elapsed,
                },
                source="signal_engine",
            )

        return candidates

    async def _load_ohlcv(self, symbol: str) -> dict[str, np.ndarray]:
        """Load OHLCV data from Redis candle time-series."""
        try:
            key = f"candle:1s:{symbol}"
            # Get last 500 one-second candles and aggregate into 1-minute candles
            raw_candles = await self._redis.zrangebyscore(
                key, time.time() - 86400, time.time()
            )

            if not raw_candles:
                # Try fetching from price time-series as fallback
                return {"closes": np.array([]), "volumes": np.array([])}

            opens, highs, lows, closes, volumes = [], [], [], [], []
            for raw in raw_candles:
                try:
                    candle = orjson.loads(raw)
                    opens.append(candle.get("open", 0))
                    highs.append(candle.get("high", 0))
                    lows.append(candle.get("low", 0))
                    closes.append(candle.get("close", 0))
                    volumes.append(candle.get("volume", 0))
                except (orjson.JSONDecodeError, KeyError):
                    continue

            return {
                "opens": np.array(opens, dtype=float),
                "highs": np.array(highs, dtype=float),
                "lows": np.array(lows, dtype=float),
                "closes": np.array(closes, dtype=float),
                "volumes": np.array(volumes, dtype=float),
            }

        except Exception as e:
            logger.error(f"Failed to load OHLCV for {symbol}: {e}")
            return {"closes": np.array([]), "volumes": np.array([])}

    async def _store_signal(self, signal: SignalScore) -> None:
        """Store signal score in Redis."""
        key = f"signal:{signal.symbol}"
        data = signal.model_dump(mode="json")
        await self._redis.set(
            key,
            orjson.dumps(data),
            ex=3600,  # 1 hour TTL
        )
