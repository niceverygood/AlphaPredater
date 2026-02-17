"""
백테스트용 시그널 생성기.
기술적 지표만 사용 (Redis 의존 지표는 50으로 대체).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from config.indicators import INDICATOR_WEIGHTS
from sentinel.indicators.technical import (
    score_rsi_divergence,
    score_macd_reversal,
    score_bb_squeeze,
    calculate_ema_cross,
    calculate_volume_profile,
)


def generate_signals_from_ohlcv(
    symbol: str,
    df: pd.DataFrame,
    threshold: float = 55,
) -> list[dict]:
    """
    OHLCV DataFrame에서 매매 시그널 생성.
    기술적 지표 5개 + 나머지 9개는 50(중립) 가정.
    """
    signals = []
    closes = df["close"].values
    volumes = df["volume"].values if "volume" in df.columns else np.ones(len(df))

    if len(closes) < 100:
        return signals

    # 기술 지표 가중치 합 (0.40)
    tech_weights_sum = sum(
        INDICATOR_WEIGHTS[k] for k in [
            "rsi_divergence", "macd_reversal", "bb_squeeze",
            "ema_cross", "volume_profile"
        ] if k in INDICATOR_WEIGHTS
    )
    other_weight = 1.0 - tech_weights_sum  # 0.60 → 50점 기여 = 30

    lookback = 24  # 24봉마다 시그널 체크 (중복 진입 방지)
    for i in range(100, len(closes) - 1, lookback):
        window_c = closes[i - 99 : i + 1]
        window_v = volumes[i - 99 : i + 1] if len(volumes) >= i + 1 else np.ones(len(window_c))

        scores = {}

        try:
            rsi_result = score_rsi_divergence(window_c)
            scores["rsi_divergence"] = rsi_result["score"]
        except Exception:
            scores["rsi_divergence"] = 50

        try:
            macd_result = score_macd_reversal(window_c)
            scores["macd_reversal"] = macd_result["score"]
        except Exception:
            scores["macd_reversal"] = 50

        try:
            bb_result = score_bb_squeeze(window_c)
            scores["bb_squeeze"] = bb_result["score"]
        except Exception:
            scores["bb_squeeze"] = 50

        try:
            ema_result = calculate_ema_cross(window_c)
            scores["ema_cross"] = ema_result["score"]
        except Exception:
            scores["ema_cross"] = 50

        try:
            if len(window_v) >= 30:
                vp_result = calculate_volume_profile(window_c, window_v)
                scores["volume_profile"] = vp_result["score"]
            else:
                scores["volume_profile"] = 50
        except Exception:
            scores["volume_profile"] = 50

        # 나머지 9개 지표 = 50
        for k in INDICATOR_WEIGHTS:
            if k not in scores:
                scores[k] = 50

        composite = sum(scores[k] * INDICATOR_WEIGHTS.get(k, 0) for k in scores)
        composite = round(composite, 2)

        if composite < threshold:
            continue

        entry_price = float(closes[i])
        direction = "LONG" if composite >= 50 else "SHORT"
        sl_pct = 0.02

        if direction == "LONG":
            stop_loss = entry_price * (1 - sl_pct)
            tp1 = entry_price * 1.06
            tp2 = entry_price * 1.12
            tp3 = entry_price * 1.20
        else:
            stop_loss = entry_price * (1 + sl_pct)
            tp1 = entry_price * 0.94
            tp2 = entry_price * 0.88
            tp3 = entry_price * 0.80

        ts = df.iloc[i]["timestamp"]
        ts_unix = int(ts.timestamp()) if hasattr(ts, "timestamp") else int(pd.Timestamp(ts).timestamp())

        signals.append({
            "timestamp": ts_unix,
            "symbol": symbol,
            "direction": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": [tp1, tp2, tp3],
            "leverage": 3,
            "position_size_pct": 0.03,
            "score": composite,
        })

    return signals
