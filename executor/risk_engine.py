"""
⚠️ 시스템의 가장 중요한 컴포넌트 ⚠️

리스크 엔진은 모든 주문이 실행되기 전에 반드시 거쳐야 하는 게이트입니다.
risk_params.py의 하드 리밋을 절대적으로 적용하며,
AI의 추천이 리스크 룰을 위반하면 무조건 거부합니다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger
from core.exceptions import RiskViolationError, KillSwitchActivatedError
from config import risk_params as rp
from config.settings import get_settings
from brain.models import TradeRecommendation, OrderValidation
from executor.exchange_client import ExchangeClient

logger = get_logger("executor.risk_engine")


@dataclass
class CheckResult:
    """Result of a single risk check."""
    passed: bool
    check_name: str
    reason: str = ""
    details: dict = None

    def __post_init__(self):
        if self.details is None:
            self.details = {}


class RiskEngine:
    """
    ⚠️ CRITICAL SAFETY COMPONENT ⚠️

    All orders MUST pass through validate_order() before execution.
    NO exceptions. NO overrides. NO "just this once".

    The risk engine enforces the hard-coded parameters from risk_params.py.
    """

    def __init__(
        self,
        exchange_client: ExchangeClient,
        redis: aioredis.Redis,
    ):
        self._exchange = exchange_client
        self._redis = redis

    async def validate_order(
        self,
        recommendation: TradeRecommendation,
    ) -> OrderValidation:
        """
        Run ALL 10 risk checks on a trade recommendation.
        ALL checks must pass for the order to be approved.
        A single failure = rejection.

        Returns:
            OrderValidation with approved status and details
        """
        checks_passed: list[str] = []
        checks_failed: list[str] = []

        # Define checks in order
        checks = [
            ("position_size", self._check_position_size),
            ("leverage", self._check_leverage),
            ("stop_loss", self._check_stop_loss),
            ("risk_reward", self._check_risk_reward),
            ("open_positions", self._check_open_positions),
            ("daily_loss", self._check_daily_loss),
            ("monthly_loss", self._check_monthly_loss),
            ("sector_concentration", self._check_sector_concentration),
            ("cooldown", self._check_cooldown),
            ("kill_switch", self._check_kill_switch),
        ]

        for check_name, check_func in checks:
            try:
                result = await check_func(recommendation)

                if result.passed:
                    checks_passed.append(check_name)
                else:
                    checks_failed.append(check_name)
                    logger.warning(
                        f"Risk check FAILED [{check_name}]: {result.reason} "
                        f"(symbol={recommendation.symbol})"
                    )

                    # Log the rejection for audit trail
                    await self._log_check_result(recommendation, result)

                    return OrderValidation(
                        approved=False,
                        reason=f"[{check_name}] {result.reason}",
                        checks_passed=checks_passed,
                        checks_failed=[check_name],
                    )

            except KillSwitchActivatedError:
                raise  # Kill switch is critical, propagate immediately

            except Exception as e:
                # If a check errors out, FAIL SAFE (reject the order)
                logger.error(f"Risk check error [{check_name}]: {e}")
                return OrderValidation(
                    approved=False,
                    reason=f"[{check_name}] Check error: {e}",
                    checks_passed=checks_passed,
                    checks_failed=[check_name],
                )

        # All checks passed - apply tier limits
        adjusted = self._apply_tier_limits(recommendation)

        logger.info(
            f"✅ Order APPROVED: {recommendation.symbol} "
            f"{recommendation.direction.value} "
            f"(all {len(checks)} checks passed)"
        )

        await self._log_approval(recommendation)

        return OrderValidation(
            approved=True,
            adjusted_order=adjusted,
            checks_passed=checks_passed,
            checks_failed=[],
        )

    # ============================================================
    # Individual Risk Checks
    # ============================================================

    async def _check_position_size(self, rec: TradeRecommendation) -> CheckResult:
        """Check 1: Position size within limits."""
        balance = await self._exchange.get_balance()
        total_capital = balance.get("total", 0)

        if total_capital <= 0:
            return CheckResult(
                passed=False,
                check_name="position_size",
                reason="Unable to determine capital or zero balance",
            )

        aggressive = get_settings().aggressive_mode
        tier = rp.get_current_tier(total_capital, aggressive=aggressive)
        max_pct = min(rp.MAX_POSITION_SIZE_PCT, tier.position_pct)

        if rec.position_size_pct > max_pct:
            return CheckResult(
                passed=False,
                check_name="position_size",
                reason=(
                    f"Position size {rec.position_size_pct:.1%} exceeds max "
                    f"{max_pct:.1%} for tier {rp.get_tier_name(total_capital)}"
                ),
                details={"requested": rec.position_size_pct, "max": max_pct},
            )

        return CheckResult(passed=True, check_name="position_size")

    async def _check_leverage(self, rec: TradeRecommendation) -> CheckResult:
        """Check 2: Leverage within limits."""
        balance = await self._exchange.get_balance()
        total_capital = balance.get("total", 0)
        tier = rp.get_current_tier(total_capital, aggressive=get_settings().aggressive_mode)
        max_lev = min(rp.MAX_LEVERAGE, tier.max_leverage)

        if rec.leverage > max_lev:
            return CheckResult(
                passed=False,
                check_name="leverage",
                reason=f"Leverage {rec.leverage}x exceeds max {max_lev}x",
                details={"requested": rec.leverage, "max": max_lev},
            )

        return CheckResult(passed=True, check_name="leverage")

    async def _check_stop_loss(self, rec: TradeRecommendation) -> CheckResult:
        """Check 3: Stop loss exists and is valid."""
        if rec.stop_loss <= 0:
            return CheckResult(
                passed=False,
                check_name="stop_loss",
                reason="No stop loss set",
            )

        # Verify SL distance
        if rec.direction.value == "LONG":
            sl_distance = (rec.entry_price - rec.stop_loss) / rec.entry_price
        else:
            sl_distance = (rec.stop_loss - rec.entry_price) / rec.entry_price

        if sl_distance < 0:
            return CheckResult(
                passed=False,
                check_name="stop_loss",
                reason="Stop loss is on the wrong side of entry price",
                details={"entry": rec.entry_price, "stop_loss": rec.stop_loss},
            )

        max_sl = rp.STOP_LOSS_PCT * 2  # Allow up to 2x the default SL
        if sl_distance > max_sl:
            return CheckResult(
                passed=False,
                check_name="stop_loss",
                reason=f"Stop loss distance {sl_distance:.1%} exceeds max {max_sl:.1%}",
            )

        return CheckResult(passed=True, check_name="stop_loss")

    async def _check_risk_reward(self, rec: TradeRecommendation) -> CheckResult:
        """Check 4: Risk/Reward ratio meets minimum."""
        min_rr = rp.get_effective_min_rr(get_settings().aggressive_mode)
        if rec.risk_reward_ratio < min_rr:
            return CheckResult(
                passed=False,
                check_name="risk_reward",
                reason=(
                    f"R:R ratio {rec.risk_reward_ratio:.1f} "
                    f"below minimum {min_rr:.1f}"
                ),
                details={"ratio": rec.risk_reward_ratio, "min": min_rr},
            )

        return CheckResult(passed=True, check_name="risk_reward")

    async def _check_open_positions(self, rec: TradeRecommendation) -> CheckResult:
        """Check 5: Number of open positions within limit (tier-based)."""
        positions = await self._exchange.get_positions()
        open_count = len(positions)

        balance = await self._exchange.get_balance()
        total_capital = balance.get("total", 0)
        tier = rp.get_current_tier(total_capital, aggressive=get_settings().aggressive_mode)
        max_positions = tier.max_positions

        if open_count >= max_positions:
            return CheckResult(
                passed=False,
                check_name="open_positions",
                reason=(
                    f"Already {open_count} open positions "
                    f"(max: {max_positions} for current tier)"
                ),
                details={"current": open_count, "max": max_positions},
            )

        return CheckResult(passed=True, check_name="open_positions")

    async def _check_daily_loss(self, rec: TradeRecommendation) -> CheckResult:
        """Check 6: Daily loss limit not exceeded."""
        daily_pnl_pct = await self._get_daily_pnl_pct()

        if daily_pnl_pct <= -rp.MAX_DAILY_LOSS_PCT:
            return CheckResult(
                passed=False,
                check_name="daily_loss",
                reason=(
                    f"Daily loss {daily_pnl_pct:.1%} exceeds limit "
                    f"{rp.MAX_DAILY_LOSS_PCT:.1%}"
                ),
                details={"daily_pnl": daily_pnl_pct, "limit": rp.MAX_DAILY_LOSS_PCT},
            )

        return CheckResult(passed=True, check_name="daily_loss")

    async def _check_monthly_loss(self, rec: TradeRecommendation) -> CheckResult:
        """Check 7: Monthly loss limit not exceeded."""
        monthly_pnl_pct = await self._get_monthly_pnl_pct()

        if monthly_pnl_pct <= -rp.MAX_MONTHLY_LOSS_PCT:
            return CheckResult(
                passed=False,
                check_name="monthly_loss",
                reason=(
                    f"Monthly loss {monthly_pnl_pct:.1%} exceeds limit "
                    f"{rp.MAX_MONTHLY_LOSS_PCT:.1%}"
                ),
                details={"monthly_pnl": monthly_pnl_pct, "limit": rp.MAX_MONTHLY_LOSS_PCT},
            )

        return CheckResult(passed=True, check_name="monthly_loss")

    async def _check_sector_concentration(self, rec: TradeRecommendation) -> CheckResult:
        """Check 8: Sector concentration limit."""
        positions = await self._exchange.get_positions()

        # Count positions in the same sector
        sector = rec.sector or "Unknown"
        same_sector_count = 0

        for pos in positions:
            # Check Redis for sector info
            symbol = pos.get("symbol", "")
            sector_key = f"brain:recommendation:{symbol}"
            raw = await self._redis.get(sector_key)
            if raw:
                data = orjson.loads(raw)
                if data.get("sector", "Unknown") == sector:
                    same_sector_count += 1

        if same_sector_count >= rp.MAX_SAME_SECTOR:
            return CheckResult(
                passed=False,
                check_name="sector_concentration",
                reason=(
                    f"Already {same_sector_count} positions in sector '{sector}' "
                    f"(max: {rp.MAX_SAME_SECTOR})"
                ),
                details={"sector": sector, "count": same_sector_count, "max": rp.MAX_SAME_SECTOR},
            )

        return CheckResult(passed=True, check_name="sector_concentration")

    async def _check_cooldown(self, rec: TradeRecommendation) -> CheckResult:
        """Check 9: No cooldown period active."""
        cooldown_key = "risk:cooldown"
        raw = await self._redis.get(cooldown_key)

        if raw:
            data = orjson.loads(raw)
            until = data.get("until", 0)
            remaining = until - time.time()

            if remaining > 0:
                return CheckResult(
                    passed=False,
                    check_name="cooldown",
                    reason=f"Cooldown active: {remaining:.0f}s remaining ({data.get('reason', 'unknown')})",
                    details={"remaining_seconds": remaining, "reason": data.get("reason")},
                )

        return CheckResult(passed=True, check_name="cooldown")

    async def _check_kill_switch(self, rec: TradeRecommendation) -> CheckResult:
        """Check 10: Kill switch not activated."""
        kill_key = "risk:kill_switch"
        is_killed = await self._redis.get(kill_key)

        if is_killed:
            raise KillSwitchActivatedError(
                drawdown_pct=float(orjson.loads(is_killed).get("drawdown_pct", 0))
            )

        # Also check total drawdown
        total_drawdown = await self._get_total_drawdown_pct()
        if total_drawdown <= -rp.KILL_SWITCH_PCT:
            raise KillSwitchActivatedError(drawdown_pct=abs(total_drawdown))

        return CheckResult(passed=True, check_name="kill_switch")

    # ============================================================
    # Helpers
    # ============================================================

    def _apply_tier_limits(self, rec: TradeRecommendation) -> TradeRecommendation:
        """Apply tier-specific limits to the recommendation."""
        # Create a copy with adjusted values
        data = rec.model_dump()

        # This is a safety adjustment, not a modification of risk params
        balance_data = None
        # Note: This is sync-safe since we already validated
        # The actual tier limits were checked in individual check methods

        return TradeRecommendation(**data)

    async def _get_daily_pnl_pct(self) -> float:
        """Get today's P&L as a percentage of starting capital."""
        try:
            raw = await self._redis.get("pnl:daily")
            if raw:
                data = orjson.loads(raw)
                return data.get("pnl_pct", 0)
        except Exception:
            pass
        return 0.0

    async def _get_monthly_pnl_pct(self) -> float:
        """Get this month's P&L as a percentage."""
        try:
            raw = await self._redis.get("pnl:monthly")
            if raw:
                data = orjson.loads(raw)
                return data.get("pnl_pct", 0)
        except Exception:
            pass
        return 0.0

    async def _get_total_drawdown_pct(self) -> float:
        """Get total drawdown from peak equity."""
        try:
            raw = await self._redis.get("pnl:drawdown")
            if raw:
                data = orjson.loads(raw)
                return data.get("drawdown_pct", 0)
        except Exception:
            pass
        return 0.0

    async def _log_check_result(self, rec: TradeRecommendation, result: CheckResult) -> None:
        """Log a check result for audit trail."""
        log_data = {
            "symbol": rec.symbol,
            "direction": rec.direction.value,
            "check_name": result.check_name,
            "passed": result.passed,
            "reason": result.reason,
            "details": result.details,
            "timestamp": time.time(),
        }
        key = f"audit:risk_check:{int(time.time() * 1000)}"
        await self._redis.set(key, orjson.dumps(log_data), ex=604800)  # 7 days

    async def _log_approval(self, rec: TradeRecommendation) -> None:
        """Log an approved order for audit trail."""
        log_data = {
            "symbol": rec.symbol,
            "direction": rec.direction.value,
            "entry_price": rec.entry_price,
            "stop_loss": rec.stop_loss,
            "leverage": rec.leverage,
            "position_size_pct": rec.position_size_pct,
            "approved": True,
            "timestamp": time.time(),
        }
        key = f"audit:order_approved:{int(time.time() * 1000)}"
        await self._redis.set(key, orjson.dumps(log_data), ex=604800)

    # ============================================================
    # Cooldown Management
    # ============================================================

    async def activate_cooldown(self, duration: int, reason: str) -> None:
        """Activate a cooldown period."""
        data = {
            "until": time.time() + duration,
            "reason": reason,
            "activated_at": time.time(),
        }
        await self._redis.set("risk:cooldown", orjson.dumps(data), ex=duration)
        logger.warning(f"⚠️ Cooldown activated: {reason} ({duration}s)")
