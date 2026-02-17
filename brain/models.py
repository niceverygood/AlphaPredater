"""
Pydantic 모델 정의.
분석 결과, 시그널 스코어, 트레이드 추천 등의 스키마.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class Direction(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalStrength(str, Enum):
    STRONG_BULLISH = "strong_bullish"
    BULLISH = "bullish"
    NEUTRAL = "neutral"
    BEARISH = "bearish"
    STRONG_BEARISH = "strong_bearish"


# ============================================================
# Sentinel Layer Models
# ============================================================

class SignalScore(BaseModel):
    """Output of the SignalEngine for a single symbol."""
    symbol: str
    composite_score: float = Field(ge=0, le=100)
    individual_scores: dict[str, float]  # indicator_name → score (0-100)
    direction: Direction
    confidence: float = Field(ge=0.0, le=1.0)
    signal_strength: SignalStrength = SignalStrength.NEUTRAL
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    raw_data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("composite_score")
    @classmethod
    def validate_score(cls, v: float) -> float:
        return round(v, 2)

    @property
    def is_above_threshold(self) -> bool:
        from config.settings import get_settings
        threshold = get_settings().signal_threshold
        return self.composite_score >= threshold


# ============================================================
# AI-First: Raw Market Context (인간 지표 없이 AI가 직접 판단)
# ============================================================

class MarketContext(BaseModel):
    """
    원시 시장 데이터. RSI, MACD 등 인간이 만든 지표 없음.
    AI가 이 데이터를 보고 직접 사고하고 판단.
    """
    symbol: str
    price: float = 0
    price_change_24h_pct: float = 0
    high_24h: float = 0
    low_24h: float = 0
    volume_24h: float = 0
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    oi_change_pct: Optional[float] = None
    raw_summary: str = ""  # AI 전달용 요약 텍스트


# ============================================================
# Brain Layer Models - GPT
# ============================================================

class GPTReport(BaseModel):
    """GPT-4o analysis report for a single asset."""
    symbol: str
    news_summary: str = ""
    sentiment_score: float = Field(default=0.0, ge=-1.0, le=1.0)
    upcoming_catalysts: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    sector: str = ""
    competitive_position: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    raw_response: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ============================================================
# Brain Layer Models - Gemini
# ============================================================

class VerificationItem(BaseModel):
    """Single verification result."""
    claim: str
    verified: bool
    evidence: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ValidatedReport(BaseModel):
    """Gemini 2.0 Flash validated report."""
    symbol: str
    original_report: GPTReport
    verification_results: list[VerificationItem] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    accuracy_score: float = Field(default=0.5, ge=0.0, le=1.0)
    adjusted_sentiment: float = Field(default=0.0, ge=-1.0, le=1.0)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    historical_analogues: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ============================================================
# Brain Layer Models - Claude (Final Recommendation)
# ============================================================

class TradeRecommendation(BaseModel):
    """Final trade recommendation from Claude Opus."""
    rank: int = Field(ge=1, le=5)
    symbol: str
    direction: Direction
    entry_price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: list[float] = Field(min_length=3, max_length=3)
    leverage: int = Field(ge=1, le=10)
    position_size_pct: float = Field(gt=0, le=0.05)
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = ""
    counter_argument: str = ""
    risk_reward_ratio: float = Field(ge=0)
    sector: str = ""
    expected_value: float = 0.0
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("take_profit")
    @classmethod
    def validate_take_profit(cls, v: list[float]) -> list[float]:
        if len(v) != 3:
            raise ValueError("Exactly 3 take profit levels required")
        return v

    @field_validator("risk_reward_ratio")
    @classmethod
    def validate_rr(cls, v: float) -> float:
        return round(v, 2)


# ============================================================
# Executor Layer Models
# ============================================================

class OrderValidation(BaseModel):
    """Result of risk engine validation."""
    approved: bool
    reason: str = ""
    adjusted_order: Optional[TradeRecommendation] = None
    checks_passed: list[str] = Field(default_factory=list)
    checks_failed: list[str] = Field(default_factory=list)


class OrderResult(BaseModel):
    """Result of order execution."""
    success: bool
    order_id: str = ""
    symbol: str = ""
    side: str = ""
    amount: float = 0
    price: float = 0
    stop_loss_order_id: str = ""
    take_profit_order_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PositionInfo(BaseModel):
    """Active position information."""
    symbol: str
    direction: Direction
    entry_price: float
    current_price: float = 0
    amount: float = 0
    leverage: int = 1
    unrealized_pnl: float = 0
    unrealized_pnl_pct: float = 0
    stop_loss: float = 0
    take_profit_levels: list[float] = Field(default_factory=list)
    sector: str = ""
    opened_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SystemStatus(BaseModel):
    """Overall system status."""
    class Status(str, Enum):
        RUNNING = "running"
        PAUSED = "paused"
        HALTED = "halted"
        KILLED = "killed"
    status: Status = Status.RUNNING
    open_positions: int = 0
    total_equity: float = 0
    daily_pnl: float = 0
    daily_pnl_pct: float = 0
    weekly_pnl_pct: float = 0
    monthly_pnl_pct: float = 0
    max_drawdown_pct: float = 0
    current_tier: str = ""
    cooldown_until: Optional[datetime] = None
    last_analysis: Optional[datetime] = None
    uptime_seconds: float = 0