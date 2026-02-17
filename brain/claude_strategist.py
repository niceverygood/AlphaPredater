"""
Claude Opus를 사용한 전략 판단 에이전트.
검증된 리포트들을 종합 분석하여
TOP 5 트레이드 추천 + 포지션 사이징 + 리스크 평가를 수행합니다.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import anthropic

from core.logger import get_logger
from core.exceptions import LLMTimeoutError, LLMResponseError
from config.settings import AISettings
from config.risk_params import (
    get_effective_min_rr,
    MAX_SAME_SECTOR,
    get_current_tier,
    get_tier_name,
)
from config.settings import get_settings
from brain.models import (
    ValidatedReport,
    TradeRecommendation,
    Direction,
    SystemStatus,
)

logger = get_logger("brain.claude_strategist")

PROMPTS_DIR = Path(__file__).parent / "prompts"


class ClaudeStrategist:
    """
    Claude Opus strategic decision agent.
    Makes final trading decisions based on validated research.
    """

    def __init__(self, ai_settings: AISettings):
        self._settings = ai_settings
        self._client = anthropic.AsyncAnthropic(
            api_key=ai_settings.anthropic_api_key,
        )
        self._model = ai_settings.claude_model
        self._fallback_model = ai_settings.claude_fallback_model
        self._timeout = ai_settings.claude_timeout

        # Load prompts
        self._system_prompt = (PROMPTS_DIR / "claude_system.txt").read_text(encoding="utf-8")
        self._strategy_template = (PROMPTS_DIR / "claude_strategy.txt").read_text(encoding="utf-8")
        self._raw_strategy_template = (PROMPTS_DIR / "claude_raw_strategy.txt").read_text(encoding="utf-8")

    async def strategize(
        self,
        reports: list[ValidatedReport],
        system_status: SystemStatus | None = None,
        raw_mode: bool = False,
    ) -> tuple[list[TradeRecommendation], dict[str, str]]:
        """
        Make final trading decisions based on validated reports.

        Returns:
            (recommendations, judgment_info) - judgment_info has market_assessment, risk_notes
        """
        if not reports:
            logger.info("No reports to strategize on")
            return [], {"market_assessment": "", "risk_notes": ""}

        logger.info(f"Claude strategizing on {len(reports)} validated reports")

        # Build context
        total_equity = system_status.total_equity if system_status else 10_000
        open_positions = system_status.open_positions if system_status else 0
        daily_pnl_pct = system_status.daily_pnl_pct if system_status else 0

        aggressive = get_settings().aggressive_mode
        tier = get_current_tier(total_equity, aggressive=aggressive)
        tier_name = get_tier_name(total_equity)

        # Serialize validated reports
        validated_reports_json = json.dumps(
            [r.model_dump(mode="json") for r in reports],
            indent=2,
        )

        # Analysis summary (signal or raw AI analysis)
        analysis_summary = "\n".join(
            f"- {r.symbol}: sentiment={r.adjusted_sentiment:.2f}, "
            f"accuracy={r.accuracy_score:.2f}, confidence={r.confidence:.2f}, "
            f"contradictions={len(r.contradictions)}"
            for r in reports
        )

        template = self._raw_strategy_template if raw_mode else self._strategy_template
        summary_key = "analysis_summary" if raw_mode else "signal_summary"

        # 공격적 모드 시 추가 지시
        aggressive_instruction = ""
        if aggressive:
            aggressive_instruction = """

⚠️ AGGRESSIVE MODE - MANDATORY TRADES:
- You MUST recommend at least 2-3 trades. NEVER return an empty list.
- Use TIGHT stop loss (1-1.5% from entry) for quick cut-loss.
- Use MAX leverage within tier limits.
- The trader accepts ALL risk. Drawdown is acceptable. Just TRADE.
- If price is rising → LONG. If price is falling → SHORT. Commit NOW.
- position_size_pct should be at least 0.03 (3%).
- Do NOT hesitate. The worst decision is NO decision."""
        else:
            aggressive_instruction = ""

        user_prompt = template.format(
            total_equity=total_equity,
            open_positions=open_positions,
            tier=tier_name,
            daily_pnl_pct=f"{daily_pnl_pct:.2f}",
            max_leverage=tier.max_leverage,
            max_position_pct=f"{tier.position_pct * 100:.1f}",
            validated_reports_json=validated_reports_json,
            **{summary_key: analysis_summary},
        ) + aggressive_instruction

        try:
            response = await asyncio.wait_for(
                self._call_api(user_prompt),
                timeout=self._timeout,
            )

            data = self._parse_response(response)
            recommendations = self._build_recommendations(data, tier)

            # Post-validation: enforce hard limits
            recommendations = self._enforce_limits(recommendations, tier)

            judgment = {
                "market_assessment": (data.get("market_assessment") or "").strip(),
                "risk_notes": (data.get("risk_notes") or "").strip(),
            }

            logger.info(
                f"Claude recommendations: {len(recommendations)} trades "
                f"({', '.join(f'{r.symbol}({r.direction.value})' for r in recommendations)})"
            )

            return recommendations, judgment

        except asyncio.TimeoutError:
            raise LLMTimeoutError("Claude", self._timeout)

        except (LLMTimeoutError, LLMResponseError):
            raise

        except Exception as e:
            logger.error(f"Claude strategize failed: {e}")
            raise LLMResponseError("Claude", str(e))

    async def _call_api(self, user_prompt: str) -> str:
        """Anthropic API 직접 호출 (Claude Opus 4.6 - 전략 단계)."""
        for model in [self._model, self._fallback_model]:
            try:
                response = await self._client.messages.create(
                    model=model,
                    system=self._system_prompt,
                    messages=[{"role": "user", "content": user_prompt}],
                    temperature=0.3,
                    max_tokens=4000,
                )
                content = response.content[0].text if response.content else ""
                if not content:
                    raise LLMResponseError("Claude", "Empty response")
                logger.info(f"Claude (strategist) response from {model}")
                return content
            except Exception as e:
                if model == self._fallback_model:
                    raise
                logger.warning(
                    f"Claude primary ({model}) failed: {e}, "
                    f"trying fallback ({self._fallback_model})"
                )
        raise LLMResponseError("Claude", "All models failed")

    def _parse_response(self, response: str) -> dict[str, Any]:
        """Parse Claude's JSON response."""
        try:
            data = json.loads(response)
        except json.JSONDecodeError:
            # Try to extract JSON from response
            import re
            json_match = re.search(r'\{[\s\S]*\}', response)
            if json_match:
                try:
                    data = json.loads(json_match.group())
                except json.JSONDecodeError as e:
                    raise LLMResponseError("Claude", f"Invalid JSON: {e}")
            else:
                raise LLMResponseError("Claude", "No JSON found in response")

        if not isinstance(data, dict):
            raise LLMResponseError("Claude", "Response is not a JSON object")

        return data

    def _build_recommendations(
        self,
        data: dict[str, Any],
        tier: Any,
    ) -> list[TradeRecommendation]:
        """Build TradeRecommendation objects from parsed response."""
        recommendations = []
        raw_recs = data.get("recommendations", [])

        for i, rec in enumerate(raw_recs[:5]):  # Max 5
            try:
                direction = Direction(rec.get("direction", "LONG"))

                # Validate take_profit has exactly 3 levels
                take_profit = rec.get("take_profit", [])
                if len(take_profit) != 3:
                    logger.warning(f"Invalid TP levels for {rec.get('symbol')}, skipping")
                    continue

                entry_price = float(rec.get("entry_price", 0))
                stop_loss = float(rec.get("stop_loss", 0))

                if entry_price <= 0 or stop_loss <= 0:
                    continue

                # Calculate R:R if not provided
                risk = abs(entry_price - stop_loss)
                reward = abs(take_profit[1] - entry_price)  # Use TP2 for R:R
                rr_ratio = reward / risk if risk > 0 else 0

                recommendation = TradeRecommendation(
                    rank=i + 1,
                    symbol=rec.get("symbol", ""),
                    direction=direction,
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=[float(tp) for tp in take_profit],
                    leverage=min(int(rec.get("leverage", 1)), tier.max_leverage),
                    position_size_pct=min(
                        float(rec.get("position_size_pct", 0.01)),
                        tier.position_pct,
                    ),
                    confidence=self._clamp(rec.get("confidence", 0.5), 0, 1),
                    reasoning=rec.get("reasoning", ""),
                    counter_argument=rec.get("counter_argument", ""),
                    risk_reward_ratio=round(rr_ratio, 2),
                    sector=rec.get("sector", ""),
                    expected_value=float(rec.get("expected_value", 0)),
                )

                recommendations.append(recommendation)

            except Exception as e:
                logger.warning(f"Failed to build recommendation {i}: {e}")
                continue

        return recommendations

    def _enforce_limits(
        self,
        recommendations: list[TradeRecommendation],
        tier: Any,
    ) -> list[TradeRecommendation]:
        """
        Enforce hard risk limits on recommendations.
        This is a safety net before the full RiskEngine validation.
        """
        valid = []
        sector_count: dict[str, int] = {}

        min_rr = get_effective_min_rr(get_settings().aggressive_mode)
        for rec in recommendations:
            # Check R:R ratio
            if rec.risk_reward_ratio < min_rr:
                logger.warning(
                    f"Removing {rec.symbol}: R:R {rec.risk_reward_ratio} < {min_rr}"
                )
                continue

            # Check sector concentration
            sector = rec.sector or "Unknown"
            current_count = sector_count.get(sector, 0)
            if current_count >= MAX_SAME_SECTOR:
                logger.warning(
                    f"Removing {rec.symbol}: sector {sector} already has {current_count} positions"
                )
                continue

            # Enforce leverage limit
            rec.leverage = min(rec.leverage, tier.max_leverage)

            # Enforce position size limit
            rec.position_size_pct = min(rec.position_size_pct, tier.position_pct)

            sector_count[sector] = current_count + 1
            valid.append(rec)

        # Re-rank
        for i, rec in enumerate(valid):
            rec.rank = i + 1

        return valid[:5]  # Max 5

    @staticmethod
    def _clamp(value: Any, min_val: float, max_val: float) -> float:
        try:
            return max(min_val, min(max_val, float(value)))
        except (TypeError, ValueError):
            return (min_val + max_val) / 2
