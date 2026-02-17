"""
⚠️ 절대 수정 불가 리스크 파라미터 ⚠️

이 값들은 하드코딩되며, AI나 코드 로직에 의해 override될 수 없습니다.
변경하려면 반드시 이 파일을 직접 수정해야 합니다.

WARNING: Do NOT modify these values programmatically.
         Do NOT create any mechanism to bypass these limits.
         Any trade that violates these params MUST be rejected.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class TierConfig:
    """Capital tier configuration (immutable)."""
    min_capital: float
    max_capital: float
    max_leverage: int
    position_pct: float
    max_positions: int = 5  # 기본값 5


# ============================================================
# ⚠️  HARD-CODED RISK PARAMETERS - DO NOT OVERRIDE  ⚠️
# ============================================================

# --- Position Management ---
MAX_POSITION_SIZE_PCT: Final[float] = 0.05       # 전체 자본의 5% (1 포지션당)
MAX_LEVERAGE: Final[int] = 20                      # 절대 최대 레버리지
MAX_OPEN_POSITIONS: Final[int] = 5                 # 동시 오픈 포지션 수 (기본값, 티어별 max_positions 사용)
MAX_SAME_SECTOR: Final[int] = 2                    # 같은 섹터 최대 포지션

# --- Stop Loss / Take Profit ---
STOP_LOSS_PCT: Final[float] = 0.02                # 2% 손절 (포지션 대비, 기본)
STOP_LOSS_PCT_AGGRESSIVE: Final[float] = 0.015    # 공격적: 1.5% 타이트 손절
MIN_RISK_REWARD: Final[float] = 3.0               # 최소 R:R 비율 1:3 (기본)
MIN_RISK_REWARD_AGGRESSIVE: Final[float] = 0.8   # 공격적 모드: 거의 제한 없음
TRAILING_STOP_ACTIVATION: Final[float] = 2.0      # 2x 수익 시 트레일링 스탑 활성화
TRAILING_STOP_LOCK_PCT: Final[float] = 0.50       # 수익의 50% 잠금

# --- Circuit Breakers (비활성화 - 공격적 모드) ---
MAX_DAILY_LOSS_PCT: Final[float] = 1.0            # 100% (사실상 비활성화)
MAX_WEEKLY_LOSS_PCT: Final[float] = 1.0           # 100% (사실상 비활성화)
MAX_MONTHLY_LOSS_PCT: Final[float] = 1.0          # 100% (사실상 비활성화)
KILL_SWITCH_PCT: Final[float] = 1.0               # 100% (사실상 비활성화)

# --- Cooldown Periods (seconds) ---
COOLDOWN_AFTER_STOPLOSS: Final[int] = 30           # 손절 후 30초 쿨다운
COOLDOWN_AFTER_DAILY_HALT: Final[int] = 0          # 비활성화
COOLDOWN_AFTER_MONTHLY_HALT: Final[int] = 0        # 비활성화

# --- Capital Tiers ---
TIERS: Final[dict[str, TierConfig]] = {
    "MICRO": TierConfig(
        min_capital=0,
        max_capital=10_000_000,
        max_leverage=20,
        position_pct=0.05,
        max_positions=5,
    ),
    "SEED": TierConfig(
        min_capital=10_000_000,
        max_capital=30_000_000,
        max_leverage=5,
        position_pct=0.03,
        max_positions=5,
    ),
    "GROWTH": TierConfig(
        min_capital=30_000_000,
        max_capital=100_000_000,
        max_leverage=10,
        position_pct=0.05,
        max_positions=5,
    ),
    "SCALE": TierConfig(
        min_capital=100_000_000,
        max_capital=500_000_000,
        max_leverage=7,
        position_pct=0.03,
        max_positions=5,
    ),
    "HARVEST": TierConfig(
        min_capital=500_000_000,
        max_capital=float("inf"),
        max_leverage=5,
        position_pct=0.02,
        max_positions=5,
    ),
}

# --- Take Profit Split Ratios ---
TP_SPLIT_RATIOS: Final[list[float]] = [0.30, 0.30, 0.40]  # TP1: 30%, TP2: 30%, TP3: 40%


def get_current_tier(capital: float, aggressive: bool = False) -> TierConfig:
    """Get the tier configuration for the given capital amount."""
    base = TIERS["MICRO"]  # 소액은 MICRO
    for tier_name, tier_config in TIERS.items():
        if tier_config.min_capital <= capital < tier_config.max_capital:
            base = tier_config
            break
    else:
        base = TIERS["HARVEST"]
    # 공격적 모드: 레버리지·포지션 비중 상향
    if aggressive and capital < 100_000:
        return TierConfig(
            min_capital=base.min_capital,
            max_capital=base.max_capital,
            max_leverage=min(20, base.max_leverage + 5),
            position_pct=min(0.10, base.position_pct + 0.05),
            max_positions=base.max_positions,
        )
    return base


def get_effective_min_rr(aggressive: bool = False) -> float:
    """공격적 모드에서 R:R 완화."""
    if aggressive:
        return MIN_RISK_REWARD_AGGRESSIVE
    return MIN_RISK_REWARD


def get_tier_name(capital: float) -> str:
    """Get the tier name for the given capital amount."""
    for tier_name, tier_config in TIERS.items():
        if tier_config.min_capital <= capital < tier_config.max_capital:
            return tier_name
    return "HARVEST"


# Compile all params into a dict for easy access
RISK_PARAMS: Final[dict] = {
    "MAX_POSITION_SIZE_PCT": MAX_POSITION_SIZE_PCT,
    "MAX_LEVERAGE": MAX_LEVERAGE,
    "MAX_OPEN_POSITIONS": MAX_OPEN_POSITIONS,
    "MAX_SAME_SECTOR": MAX_SAME_SECTOR,
    "STOP_LOSS_PCT": STOP_LOSS_PCT,
    "MIN_RISK_REWARD": MIN_RISK_REWARD,
    "TRAILING_STOP_ACTIVATION": TRAILING_STOP_ACTIVATION,
    "TRAILING_STOP_LOCK_PCT": TRAILING_STOP_LOCK_PCT,
    "MAX_DAILY_LOSS_PCT": MAX_DAILY_LOSS_PCT,
    "MAX_WEEKLY_LOSS_PCT": MAX_WEEKLY_LOSS_PCT,
    "MAX_MONTHLY_LOSS_PCT": MAX_MONTHLY_LOSS_PCT,
    "KILL_SWITCH_PCT": KILL_SWITCH_PCT,
    "COOLDOWN_AFTER_STOPLOSS": COOLDOWN_AFTER_STOPLOSS,
    "COOLDOWN_AFTER_DAILY_HALT": COOLDOWN_AFTER_DAILY_HALT,
    "COOLDOWN_AFTER_MONTHLY_HALT": COOLDOWN_AFTER_MONTHLY_HALT,
    "TP_SPLIT_RATIOS": TP_SPLIT_RATIOS,
}
