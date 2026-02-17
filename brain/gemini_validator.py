"""
Gemini를 사용한 교차 검증 에이전트.
GPT가 수집한 정보를 독립적으로 검증하고,
데이터 간 모순을 식별하며, 통계적 신뢰도를 산출합니다.
OpenRouter를 통해 google/gemini-3-pro-preview 사용.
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
from brain.models import GPTReport, ValidatedReport, VerificationItem, SignalScore

logger = get_logger("brain.gemini_validator")

PROMPTS_DIR = Path(__file__).parent / "prompts"


class GeminiValidator:
    """
    Gemini cross-validation agent (via OpenRouter).
    Independently verifies GPT reports and flags contradictions.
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
        self._system_prompt = (PROMPTS_DIR / "gemini_system.txt").read_text(encoding="utf-8")
        self._validate_template = (PROMPTS_DIR / "gemini_validate.txt").read_text(encoding="utf-8")
        self._validate_raw_template = (PROMPTS_DIR / "gemini_validate_raw.txt").read_text(encoding="utf-8")

    async def validate(
        self,
        gpt_report: GPTReport,
        signal: SignalScore | None = None,
    ) -> ValidatedReport:
        """
        Cross-validate a GPT report.

        Args:
            gpt_report: The GPT analysis report to validate
            signal: Optional signal score for additional context

        Returns:
            ValidatedReport with verification results

        Raises:
            LLMTimeoutError: If API call exceeds timeout
            LLMResponseError: If response is not valid JSON
        """
        logger.info(f"Gemini validating report for {gpt_report.symbol}")

        # Build validation prompt
        gpt_report_json = json.dumps(gpt_report.model_dump(mode="json"), indent=2)

        if signal is None:
            # AI-first: no signal data, use raw validation template
            user_prompt = self._validate_raw_template.format(
                symbol=gpt_report.symbol,
                gpt_report_json=gpt_report_json,
            )
        else:
            composite_score = signal.composite_score
            direction = signal.direction.value
            indicator_scores = json.dumps(signal.individual_scores, indent=2)
            user_prompt = self._validate_template.format(
                symbol=gpt_report.symbol,
                gpt_report_json=gpt_report_json,
                composite_score=composite_score,
                direction=direction,
                indicator_scores=indicator_scores,
            )

        try:
            response = await asyncio.wait_for(
                self._call_api(user_prompt),
                timeout=self._timeout,
            )

            # Parse response
            data = self._parse_response(response, gpt_report.symbol)

            # Build verification items
            verification_results = []
            for item in data.get("verification_results", []):
                verification_results.append(VerificationItem(
                    claim=item.get("claim", ""),
                    verified=item.get("verified", False),
                    evidence=item.get("evidence", ""),
                    confidence=self._clamp(item.get("confidence", 0.5), 0, 1),
                ))

            report = ValidatedReport(
                symbol=gpt_report.symbol,
                original_report=gpt_report,
                verification_results=verification_results,
                contradictions=data.get("contradictions", []),
                accuracy_score=self._clamp(data.get("accuracy_score", 0.5), 0, 1),
                adjusted_sentiment=self._clamp(data.get("adjusted_sentiment", 0), -1, 1),
                confidence=self._clamp(data.get("confidence", 0.5), 0, 1),
                historical_analogues=data.get("historical_analogues", []),
            )

            verified_count = sum(1 for v in verification_results if v.verified)
            total_count = len(verification_results)

            logger.info(
                f"Gemini validation for {gpt_report.symbol}: "
                f"accuracy={report.accuracy_score:.2f}, "
                f"verified={verified_count}/{total_count}, "
                f"contradictions={len(report.contradictions)}"
            )

            return report

        except asyncio.TimeoutError:
            raise LLMTimeoutError("Gemini", self._timeout)

        except (LLMTimeoutError, LLMResponseError):
            raise

        except Exception as e:
            logger.error(f"Gemini validation failed for {gpt_report.symbol}: {e}")
            raise LLMResponseError("Gemini", str(e))

    async def _call_api(self, prompt: str) -> str:
        """Anthropic API 직접 호출 (Claude Opus 4.6 - 검증 단계)."""
        for model in [self._model, self._fallback_model]:
            try:
                response = await self._client.messages.create(
                    model=model,
                    system=self._system_prompt,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.2,
                    max_tokens=2000,
                )
                content = response.content[0].text if response.content else ""
                if not content:
                    raise LLMResponseError("Claude", "Empty response")
                logger.info(f"Claude (validator) response from {model}")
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
            # Try to extract JSON from response if it's wrapped in markdown
            import re
            json_match = re.search(r'\{[\s\S]*\}', response)
            if json_match:
                try:
                    data = json.loads(json_match.group())
                except json.JSONDecodeError:
                    raise LLMResponseError("Gemini", f"Invalid JSON: {e}")
            else:
                raise LLMResponseError("Gemini", f"Invalid JSON: {e}")

        if not isinstance(data, dict):
            raise LLMResponseError("Gemini", "Response is not a JSON object")

        data["symbol"] = symbol
        return data

    @staticmethod
    def _clamp(value: float, min_val: float, max_val: float) -> float:
        try:
            return max(min_val, min(max_val, float(value)))
        except (TypeError, ValueError):
            return (min_val + max_val) / 2
