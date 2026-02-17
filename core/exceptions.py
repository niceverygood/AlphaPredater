"""
커스텀 예외 클래스.
모든 Alpha Predator 예외는 AlphaPredatorError를 상속합니다.
"""

from __future__ import annotations


class AlphaPredatorError(Exception):
    """Base exception for all Alpha Predator errors."""

    def __init__(self, message: str, details: dict | None = None):
        self.message = message
        self.details = details or {}
        super().__init__(self.message)

    def to_dict(self) -> dict:
        return {
            "error_type": self.__class__.__name__,
            "message": self.message,
            "details": self.details,
        }


# ============================================================
# Exchange Errors
# ============================================================

class ExchangeError(AlphaPredatorError):
    """Exchange-related errors (connectivity, API, etc.)."""
    pass


class ExchangeConnectionError(ExchangeError):
    """Failed to connect to exchange."""
    pass


class ExchangeRateLimitError(ExchangeError):
    """Rate limit exceeded."""
    pass


class InsufficientBalanceError(ExchangeError):
    """Insufficient balance for the requested operation."""
    pass


# ============================================================
# Risk Management Errors
# ============================================================

class RiskViolationError(AlphaPredatorError):
    """⚠️ Risk rule violation - order MUST be rejected."""

    def __init__(self, message: str, check_name: str, details: dict | None = None):
        self.check_name = check_name
        super().__init__(message, details)

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["check_name"] = self.check_name
        return d


class KillSwitchActivatedError(RiskViolationError):
    """⚠️ Kill switch activated - system must shut down."""

    def __init__(self, drawdown_pct: float):
        super().__init__(
            message=f"KILL SWITCH ACTIVATED: Total drawdown {drawdown_pct:.1%} exceeds limit",
            check_name="kill_switch",
            details={"drawdown_pct": drawdown_pct},
        )


class DailyLossLimitError(RiskViolationError):
    """Daily loss limit exceeded."""

    def __init__(self, loss_pct: float, limit_pct: float):
        super().__init__(
            message=f"Daily loss {loss_pct:.1%} exceeds limit {limit_pct:.1%}",
            check_name="daily_loss_limit",
            details={"loss_pct": loss_pct, "limit_pct": limit_pct},
        )


class CooldownActiveError(RiskViolationError):
    """Cooldown period is active - no new positions allowed."""

    def __init__(self, remaining_seconds: int, reason: str):
        super().__init__(
            message=f"Cooldown active ({reason}): {remaining_seconds}s remaining",
            check_name="cooldown",
            details={"remaining_seconds": remaining_seconds, "reason": reason},
        )


# ============================================================
# Signal & Analysis Errors
# ============================================================

class SignalError(AlphaPredatorError):
    """Signal calculation or processing error."""
    pass


class InsufficientDataError(SignalError):
    """Not enough data to calculate indicator."""
    pass


# ============================================================
# Brain / LLM Errors
# ============================================================

class BrainError(AlphaPredatorError):
    """Brain pipeline error."""
    pass


class LLMTimeoutError(BrainError):
    """LLM API call timed out."""

    def __init__(self, provider: str, timeout: int):
        super().__init__(
            message=f"{provider} API timed out after {timeout}s",
            details={"provider": provider, "timeout": timeout},
        )


class LLMResponseError(BrainError):
    """LLM returned invalid/unparseable response."""

    def __init__(self, provider: str, reason: str):
        super().__init__(
            message=f"{provider} returned invalid response: {reason}",
            details={"provider": provider, "reason": reason},
        )


class AllLLMsFailedError(BrainError):
    """All LLM providers failed - entering fallback mode."""

    def __init__(self, errors: list[str]):
        super().__init__(
            message="All LLM providers failed, entering fallback mode",
            details={"errors": errors},
        )


# ============================================================
# Order Errors
# ============================================================

class OrderError(AlphaPredatorError):
    """Order execution error."""
    pass


class OrderRejectedError(OrderError):
    """Order rejected by risk engine or exchange."""

    def __init__(self, symbol: str, reason: str):
        super().__init__(
            message=f"Order for {symbol} rejected: {reason}",
            details={"symbol": symbol, "reason": reason},
        )


class PositionNotFoundError(OrderError):
    """Attempted to modify a non-existent position."""

    def __init__(self, symbol: str):
        super().__init__(
            message=f"Position not found for {symbol}",
            details={"symbol": symbol},
        )


# ============================================================
# Data Collection Errors
# ============================================================

class CollectorError(AlphaPredatorError):
    """Data collection error."""
    pass


class WebSocketError(CollectorError):
    """WebSocket connection error."""
    pass


class DataValidationError(CollectorError):
    """Collected data failed validation."""
    pass
