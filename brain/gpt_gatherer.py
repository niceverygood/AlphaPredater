"""
GPT-4o를 사용한 정보 수집 & 요약 에이전트.
각 후보 자산에 대한 최신 뉴스, 소셜 동향, 카탈리스트를 수집하고
구조화된 JSON 리포트로 정리합니다.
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
from brain.models import GPTReport, SignalScore, MarketContext

logger = get_logger("brain.gpt_gatherer")

PROMPTS_DIR = Path(__file__).parent / "prompts"


class GPTGatherer:
    """
    GPT-4o information gathering agent.
    Collects and structures market data for each candidate asset.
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
        self._system_prompt = (PROMPTS_DIR / "gpt_system.txt").read_text(encoding="utf-8")
        self._analysis_template = (PROMPTS_DIR / "gpt_analysis.txt").read_text(encoding="utf-8")
        self._raw_analysis_template = (PROMPTS_DIR / "gpt_raw_analysis.txt").read_text(encoding="utf-8")

    async def analyze_raw(self, context: MarketContext) -> GPTReport:
        """
        Analyze using ONLY raw market data - no RSI, MACD, etc.
        AI thinks and judges independently.
        """
        logger.info(f"GPT analyzing {context.symbol} (raw data, no indicators)")

        user_prompt = self._raw_analysis_template.format(
            symbol=context.symbol,
            raw_summary=context.raw_summary or self._format_raw_context(context),
        )

        try:
            response = await asyncio.wait_for(
                self._call_api(user_prompt),
                timeout=self._timeout,
            )
            report_data = self._parse_response(response, context.symbol)

            report = GPTReport(
                symbol=context.symbol,
                news_summary=report_data.get("news_summary", ""),
                sentiment_score=self._clamp(report_data.get("sentiment_score", 0), -1, 1),
                upcoming_catalysts=report_data.get("upcoming_catalysts", []),
                red_flags=report_data.get("red_flags", []),
                sector=report_data.get("sector", "Unknown"),
                competitive_position=report_data.get("competitive_position", ""),
                confidence=self._clamp(report_data.get("confidence", 0.5), 0, 1),
                raw_response=report_data,
            )

            logger.info(
                f"GPT raw report for {context.symbol}: "
                f"sentiment={report.sentiment_score:.2f}, "
                f"raw_interpretation present"
            )
            return report

        except asyncio.TimeoutError:
            raise LLMTimeoutError("GPT", self._timeout)
        except (LLMTimeoutError, LLMResponseError):
            raise
        except Exception as e:
            logger.error(f"GPT raw analysis failed for {context.symbol}: {e}")
            raise LLMResponseError("GPT", str(e))

    @staticmethod
    def _format_raw_context(ctx: MarketContext) -> str:
        """Fallback formatting if raw_summary is empty."""
        parts = [
            f"[{ctx.symbol}] Price: ${ctx.price:,.2f}",
            f"24h change: {ctx.price_change_24h_pct:+.2f}%",
        ]
        if ctx.high_24h > 0:
            parts.append(f"24h high: ${ctx.high_24h:,.2f}")
        if ctx.low_24h > 0:
            parts.append(f"24h low: ${ctx.low_24h:,.2f}")
        if ctx.volume_24h > 0:
            parts.append(f"24h volume: ${ctx.volume_24h:,.0f}")
        if ctx.funding_rate is not None:
            parts.append(f"Funding: {ctx.funding_rate:.4%}")
        if ctx.open_interest and ctx.open_interest > 0:
            parts.append(f"OI: ${ctx.open_interest:,.0f}")
        return "\n".join(parts)

    async def analyze(self, candidate: SignalScore) -> GPTReport:
        """
        Analyze a candidate asset and produce a structured report.

        Args:
            candidate: Signal score from Sentinel layer

        Returns:
            GPTReport with gathered information

        Raises:
            LLMTimeoutError: If API call exceeds timeout
            LLMResponseError: If response is not valid JSON
        """
        logger.info(f"GPT analyzing {candidate.symbol} (score: {candidate.composite_score})")

        # Build analysis prompt
        indicator_details = "\n".join(
            f"- {name}: {score:.0f}/100"
            for name, score in candidate.individual_scores.items()
        )

        user_prompt = self._analysis_template.format(
            symbol=candidate.symbol,
            composite_score=candidate.composite_score,
            direction=candidate.direction.value,
            confidence=f"{candidate.confidence:.2f}",
            indicator_details=indicator_details,
        )

        try:
            response = await asyncio.wait_for(
                self._call_api(user_prompt),
                timeout=self._timeout,
            )

            # Parse JSON response
            report_data = self._parse_response(response, candidate.symbol)

            report = GPTReport(
                symbol=candidate.symbol,
                news_summary=report_data.get("news_summary", ""),
                sentiment_score=self._clamp(report_data.get("sentiment_score", 0), -1, 1),
                upcoming_catalysts=report_data.get("upcoming_catalysts", []),
                red_flags=report_data.get("red_flags", []),
                sector=report_data.get("sector", "Unknown"),
                competitive_position=report_data.get("competitive_position", ""),
                confidence=self._clamp(report_data.get("confidence", 0.5), 0, 1),
                raw_response=report_data,
            )

            logger.info(
                f"GPT report for {candidate.symbol}: "
                f"sentiment={report.sentiment_score:.2f}, "
                f"catalysts={len(report.upcoming_catalysts)}, "
                f"red_flags={len(report.red_flags)}"
            )

            return report

        except asyncio.TimeoutError:
            raise LLMTimeoutError("GPT", self._timeout)

        except (LLMTimeoutError, LLMResponseError):
            raise

        except Exception as e:
            logger.error(f"GPT analysis failed for {candidate.symbol}: {e}")
            raise LLMResponseError("GPT", str(e))

    async def _call_api(self, user_prompt: str) -> str:
        """Anthropic API 직접 호출 (Claude Opus 4.6)."""
        for model in [self._model, self._fallback_model]:
            try:
                response = await self._client.messages.create(
                    model=model,
                    system=self._system_prompt,
                    messages=[{"role": "user", "content": user_prompt}],
                    temperature=0.3,
                    max_tokens=2000,
                )
                content = response.content[0].text if response.content else ""
                if not content:
                    raise LLMResponseError("Claude", "Empty response")
                logger.info(f"Claude (gatherer) response from {model}")
                return content
            except Exception as e:
                if model == self._fallback_model:
                    raise
                logger.warning(
                    f"Claude primary ({model}) failed: {e}, "
                    f"trying fallback ({self._fallback_model})"
                )
        raise LLMResponseError("Claude", "All models failed")

    def _parse_response(self, response: str, symbol: str) -> dict[str, Any]:
        """Parse and validate the JSON response."""
        try:
            data = json.loads(response)
        except json.JSONDecodeError as e:
            raise LLMResponseError("GPT", f"Invalid JSON: {e}")

        # Basic validation
        if not isinstance(data, dict):
            raise LLMResponseError("GPT", "Response is not a JSON object")

        # Ensure symbol matches
        data["symbol"] = symbol

        return data

    @staticmethod
    def _clamp(value: float, min_val: float, max_val: float) -> float:
        """Clamp a value to a range."""
        try:
            return max(min_val, min(max_val, float(value)))
        except (TypeError, ValueError):
            return (min_val + max_val) / 2
