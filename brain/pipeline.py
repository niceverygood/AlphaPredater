"""
Multi-LLM 파이프라인 오케스트레이터.
OpenRouter를 통해 GPT → Gemini → Claude 순서로 분석을 수행합니다.

실행 주기: 15분 (활성 시장) / 60분 (저변동성 시장)
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger
from core.exceptions import (
    BrainError,
    LLMTimeoutError,
    LLMResponseError,
    AllLLMsFailedError,
)
from config.settings import AppSettings
from brain.models import (
    SignalScore,
    MarketContext,
    GPTReport,
    ValidatedReport,
    TradeRecommendation,
    SystemStatus,
)
from brain.gpt_gatherer import GPTGatherer
from brain.gemini_validator import GeminiValidator
from brain.claude_strategist import ClaudeStrategist
from brain.raw_context_loader import RawContextLoader

logger = get_logger("brain.pipeline")


class BrainPipeline:
    """
    Multi-LLM analysis pipeline orchestrator.
    Sequences GPT → Gemini → Claude with fallback handling.
    """

    def __init__(
        self,
        settings: AppSettings,
        redis: aioredis.Redis,
        event_bus: EventBus,
        exchange_client: Any | None = None,
    ):
        self._settings = settings
        self._redis = redis
        self._event_bus = event_bus
        self._exchange_client = exchange_client

        # Initialize LLM agents
        self._gpt = GPTGatherer(settings.ai)
        self._gemini = GeminiValidator(settings.ai)
        self._claude = ClaudeStrategist(settings.ai)

        # AI-first: raw context loader (no RSI, MACD, etc.)
        self._raw_loader: RawContextLoader | None = None
        if settings.ai_first_mode:
            self._raw_loader = RawContextLoader(
                redis=redis,
                exchange_client=exchange_client,
                max_candidates=20,
            )

        self._running = False
        self._task: asyncio.Task | None = None
        self._last_analysis: datetime | None = None

    async def start(self) -> None:
        """Start the analysis pipeline loop."""
        self._running = True
        # 즉시 대시보드용 초기 상태 저장 (시작 확인용)
        await self._store_bootstrap()
        await self._append_log("🤖 Brain 파이프라인 시작 (" + ("AI-first" if self._raw_loader else "Signal") + " 모드)")
        self._task = asyncio.create_task(self._pipeline_loop())
        logger.info(f"Brain pipeline started ({self._settings.brain_interval_active}초 주기)")

    async def stop(self) -> None:
        """Stop the pipeline."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Brain pipeline stopped")

    async def _pipeline_loop(self) -> None:
        """Main pipeline loop - listens for candidates from Sentinel."""
        while self._running:
            try:
                # Record run time for dashboard
                await self._redis.set("brain:last_run_at", str(time.time()), ex=86400)
                logger.info("🤖 [AI 분석] 1분 주기 분석 시작...")
                await self._append_log("🤖 AI 분석 시작...")

                # Wait for candidates: AI-first (raw) or Signal-based
                if self._raw_loader:
                    candidates = await self._raw_loader.load_candidates()
                else:
                    candidates = await self._get_candidates()

                if candidates:
                    syms = [getattr(c, "symbol", str(c)) for c in candidates[:5]]
                    await self._append_log(
                        f"후보 {len(candidates)}건 로드 ({'AI-first' if self._raw_loader else 'Signal'}) → "
                        f"{', '.join(syms)}{'...' if len(candidates) > 5 else ''}"
                    )
                    recommendations, judgment = await self.analyze(candidates)
                    if recommendations:
                        await self._log_ai_decisions(recommendations, "진입_추천")
                        for r in recommendations:
                            direction_kr = "🟢 매수(LONG)" if r.direction.value == "LONG" else "🔴 숏(SHORT)"
                            await self._append_log(
                                f"━━━ {direction_kr} {r.symbol} ━━━"
                            )
                            await self._append_log(
                                f"  진입: ${r.entry_price:,.2f} | 손절: ${r.stop_loss:,.2f} | "
                                f"레버리지: {r.leverage}x | 신뢰도: {r.confidence:.0%}"
                            )
                            await self._append_log(
                                f"  TP1: ${r.take_profit[0]:,.2f} / TP2: ${r.take_profit[1]:,.2f} / TP3: ${r.take_profit[2]:,.2f}"
                            )
                            await self._append_log(
                                f"  판단근거: {(r.reasoning or '없음')[:120]}"
                            )
                            if r.counter_argument:
                                await self._append_log(
                                    f"  리스크: {r.counter_argument[:100]}"
                                )
                        await self._append_log(f"⚡ 총 {len(recommendations)}건 주문 실행 중...")
                        await self._publish_recommendations(recommendations)
                    else:
                        # 후보 있지만 AI가 매수/매도 추천 안 함
                        logger.info(
                            f"🤖 [AI 분석] 매수/매도 보류: 후보 {len(candidates)}건 분석 완료, "
                            f"하지만 진입 추천 없음 (리스크/기회 부족 등)"
                        )
                        await self._append_log(
                            f"후보 {len(candidates)}건 분석 → 진입 추천 없음 (리스크/기회 부족)"
                        )
                        await self._store_empty_analysis(
                            candidates_count=len(candidates),
                            message=f"후보 {len(candidates)}건 분석 완료, 진입 추천 없음",
                            judgment=judgment,
                        )
                else:
                    # 후보 없음
                    if self._raw_loader:
                        logger.info(
                            "🤖 [AI 분석] 매수/매도 보류: 후보 종목 없음 "
                            "(가격 데이터 없음, Collector 대기 중)"
                        )
                        await self._append_log("후보 없음 (가격 데이터 대기)")
                    else:
                        thresh = self._settings.signal_threshold
                        logger.info(
                            f"🤖 [AI 분석] 매수/매도 보류: 후보 종목 없음 "
                            f"(시그널 스코어 {thresh} 미만, Scanner 대기 중)"
                        )
                        await self._append_log(f"후보 없음 (시그널 {thresh} 미만)")
                    await self._store_empty_analysis()

                # Adaptive interval (기본 5분)
                interval = self._get_interval()
                await asyncio.sleep(interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Pipeline loop error: {e}", exc_info=True)
                await self._append_log(f"오류: {str(e)[:100]}")
                await self._store_empty_analysis()
                await asyncio.sleep(60)

    async def analyze(
        self,
        candidates: list[SignalScore] | list[MarketContext],
        system_status: SystemStatus | None = None,
    ) -> tuple[list[TradeRecommendation], dict[str, str]]:
        """
        Run the full analysis pipeline:
        GPT (OpenRouter) → Gemini (OpenRouter) → Claude (OpenRouter)

        Returns (recommendations, judgment) where judgment has market_assessment, risk_notes.
        """
        raw_mode = len(candidates) > 0 and isinstance(candidates[0], MarketContext)
        mode_label = "raw (AI-first)" if raw_mode else "signal-based"
        logger.info(f"Analyzing {len(candidates)} candidates ({mode_label})")

        gpt_errors = []
        gemini_errors = []
        claude_errors = []

        # -------------------------------------------------------
        # Stage 1: GPT-4o Information Gathering (parallel)
        # -------------------------------------------------------
        gpt_reports: list[GPTReport] = []
        try:
            if raw_mode:
                gpt_results = await asyncio.gather(
                    *[self._gpt.analyze_raw(c) for c in candidates],
                    return_exceptions=True,
                )
            else:
                gpt_results = await asyncio.gather(
                    *[self._gpt.analyze(c) for c in candidates],
                    return_exceptions=True,
                )

            for result in gpt_results:
                if isinstance(result, GPTReport):
                    gpt_reports.append(result)
                elif isinstance(result, Exception):
                    gpt_errors.append(str(result))
                    logger.warning(f"GPT analysis failed for one candidate: {result}")

        except Exception as e:
            gpt_errors.append(str(e))
            logger.error(f"GPT stage completely failed: {e}")

        # If GPT completely failed, return empty or use fallback
        _empty_j = {"market_assessment": "", "risk_notes": ""}
        if not gpt_reports:
            if gpt_errors:
                logger.warning("All GPT analyses failed, entering fallback mode")
                fb = await self._fallback_mode(candidates)
                return fb, {"market_assessment": "GPT 실패로 폴백 모드", "risk_notes": ""}
            return [], _empty_j

        # -------------------------------------------------------
        # Stage 2: Gemini 2.0 Cross-Validation (parallel)
        # -------------------------------------------------------
        validated_reports: list[ValidatedReport] = []
        try:
            # For raw mode: no signal; for signal mode: map symbol → SignalScore
            signal_map = (
                {} if raw_mode else {c.symbol: c for c in candidates}
            )

            gemini_results = await asyncio.gather(
                *[
                    self._gemini.validate(
                        report,
                        signal_map.get(report.symbol) if not raw_mode else None,
                    )
                    for report in gpt_reports
                ],
                return_exceptions=True,
            )

            for i, result in enumerate(gemini_results):
                if isinstance(result, ValidatedReport):
                    validated_reports.append(result)
                elif isinstance(result, Exception):
                    gemini_errors.append(str(result))
                    # Fallback: create unvalidated report with reduced confidence
                    if i < len(gpt_reports):
                        fallback_report = ValidatedReport(
                            symbol=gpt_reports[i].symbol,
                            original_report=gpt_reports[i],
                            accuracy_score=0.5,
                            adjusted_sentiment=gpt_reports[i].sentiment_score,
                            confidence=max(0, gpt_reports[i].confidence - 0.20),
                        )
                        validated_reports.append(fallback_report)
                        logger.warning(
                            f"Gemini failed for {gpt_reports[i].symbol}, "
                            f"using unvalidated report (confidence -20%)"
                        )

        except Exception as e:
            gemini_errors.append(str(e))
            logger.error(f"Gemini stage completely failed: {e}")
            # Use GPT reports directly with reduced confidence
            for report in gpt_reports:
                validated_reports.append(ValidatedReport(
                    symbol=report.symbol,
                    original_report=report,
                    accuracy_score=0.5,
                    adjusted_sentiment=report.sentiment_score,
                    confidence=max(0, report.confidence - 0.20),
                ))

        if not validated_reports:
            if raw_mode:
                return [], {"market_assessment": "검증 보고서 없음", "risk_notes": ""}
            fb = await self._fallback_mode(candidates)
            return fb, {"market_assessment": "Gemini 검증 실패 → 폴백", "risk_notes": ""}

        # -------------------------------------------------------
        # GPT/Gemini 판단 요약 로그
        # -------------------------------------------------------
        for r in validated_reports[:5]:
            orig = r.original_report
            raw_interp = (orig.raw_response or {}).get("raw_interpretation", "")
            summary = f"{r.symbol} 감성{r.adjusted_sentiment:+.2f} 신뢰{r.confidence:.1f}"
            if raw_interp:
                summary += f" | {raw_interp[:80]}{'...' if len(raw_interp) > 80 else ''}"
            await self._append_log(f"[GPT→Gemini] {summary}")

        # -------------------------------------------------------
        # Stage 3: Claude Opus Strategic Decision
        # -------------------------------------------------------
        recommendations: list[TradeRecommendation] = []
        judgment: dict[str, str] = {}
        try:
            recommendations, judgment = await self._claude.strategize(
                validated_reports,
                system_status,
                raw_mode=raw_mode,
            )
        except Exception as e:
            claude_errors.append(str(e))
            logger.error(f"Claude stage failed: {e}")

            # Check if 2+ LLMs failed → full fallback (signal mode only)
            failures = sum(1 for errs in [gpt_errors, gemini_errors, claude_errors] if errs)
            if failures >= 2:
                logger.error("2+ LLMs failed, entering full fallback mode")
                if raw_mode:
                    return [], {"market_assessment": "2+ LLM 실패", "risk_notes": str(e)[:100]}
                fb = await self._fallback_mode(candidates)
                return fb, {"market_assessment": "2+ LLM 실패 → 폴백", "risk_notes": ""}

        # -------------------------------------------------------
        # Claude 판단 근거 로그
        # -------------------------------------------------------
        if judgment.get("market_assessment"):
            await self._append_log(f"[Claude 시장평가] {judgment['market_assessment'][:150]}{'...' if len(judgment.get('market_assessment', '')) > 150 else ''}")
        if judgment.get("risk_notes"):
            await self._append_log(f"[Claude 리스크] {judgment['risk_notes'][:150]}{'...' if len(judgment.get('risk_notes', '')) > 150 else ''}")

        # -------------------------------------------------------
        # Store results in Redis
        # -------------------------------------------------------
        await self._store_analysis_results(
            candidates, gpt_reports, validated_reports, recommendations, raw_mode, judgment
        )

        self._last_analysis = datetime.now(timezone.utc)

        return recommendations, judgment

    async def _fallback_mode(
        self,
        candidates: list[SignalScore],
    ) -> list[TradeRecommendation]:
        """
        Fallback mode when LLMs are unavailable.
        Uses only Sentinel signal scores with HALVED position sizes.
        """
        logger.warning("⚠️ FALLBACK MODE: Using Sentinel scores only, position size halved")

        recommendations = []
        for i, candidate in enumerate(candidates[:3]):  # Max 3 in fallback
            if candidate.composite_score < 80:  # Higher threshold in fallback
                continue

            # Simple entry/SL/TP calculation based on current price
            price_key = f"price:{candidate.symbol}"
            price_raw = await self._redis.get(price_key)
            if not price_raw:
                continue

            price_data = orjson.loads(price_raw)
            entry_price = price_data.get("price", 0)
            if entry_price <= 0:
                continue

            sl_pct = 0.02  # 2% stop loss
            if candidate.direction.value == "LONG":
                stop_loss = entry_price * (1 - sl_pct)
                tp1 = entry_price * 1.06
                tp2 = entry_price * 1.12
                tp3 = entry_price * 1.20
            else:
                stop_loss = entry_price * (1 + sl_pct)
                tp1 = entry_price * 0.94
                tp2 = entry_price * 0.88
                tp3 = entry_price * 0.80

            risk = abs(entry_price - stop_loss)
            reward = abs(tp2 - entry_price)
            rr = reward / risk if risk > 0 else 0

            recommendations.append(TradeRecommendation(
                rank=i + 1,
                symbol=candidate.symbol,
                direction=candidate.direction,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=[tp1, tp2, tp3],
                leverage=3,  # Conservative in fallback
                position_size_pct=0.015,  # Half the normal minimum
                confidence=candidate.confidence * 0.5,
                reasoning=f"FALLBACK MODE: Sentinel score {candidate.composite_score:.0f}/100",
                counter_argument="LLM validation unavailable - high uncertainty",
                risk_reward_ratio=round(rr, 2),
                sector="Unknown",
            ))

        logger.warning(f"Fallback mode produced {len(recommendations)} recommendations")
        return recommendations

    async def _get_candidates(self) -> list[SignalScore]:
        """Get candidates from Redis (set by Scanner).
        임계값 이상이 없으면 상위 3종목이라도 반환해 AI가 분석하도록 함."""
        try:
            keys = []
            cursor = 0
            while True:
                cursor, batch = await self._redis.scan(
                    cursor, match="signal:*", count=100
                )
                keys.extend(batch)
                if cursor == 0:
                    break

            all_signals = []
            for key in keys:
                raw = await self._redis.get(key)
                if raw:
                    data = orjson.loads(raw)
                    try:
                        signal = SignalScore(**data)
                        all_signals.append(signal)
                    except Exception:
                        continue

            all_signals.sort(key=lambda s: s.composite_score, reverse=True)

            # 1) 임계값 이상 후보
            candidates = [s for s in all_signals if s.is_above_threshold]
            if candidates:
                return candidates[:20]

            # 2) 없으면 상위 3종목이라도 사용 (스코어 부족해도 AI 분석 트리거)
            if all_signals:
                fallback = all_signals[:3]
                logger.info(
                    f"🤖 [AI 분석] 임계값({self._settings.signal_threshold}) 이상 후보 없음 → "
                    f"상위 3종목 강제 분석: {', '.join(s.symbol for s in fallback)}"
                )
                return fallback

            return []

        except Exception as e:
            logger.error(f"Failed to get candidates: {e}")
            return []

    def _log_ai_decisions(
        self,
        recommendations: list[TradeRecommendation],
        action_prefix: str,
    ) -> None:
        """매수/매도 추천 시 AI 판단 이유를 로그로 출력."""
        for r in recommendations:
            direction_label = "매수(LONG)" if r.direction.value == "LONG" else "숏(SHORT)"
            logger.info(
                f"🤖 [AI 추천] {r.symbol} {direction_label} @ {r.entry_price:.2f} - "
                f"이유: {r.reasoning[:120]}{'...' if len(r.reasoning) > 120 else ''}"
            )
            if r.counter_argument:
                logger.info(
                    f"   └ 반대론: {r.counter_argument[:80]}{'...' if len(r.counter_argument) > 80 else ''}"
                )

    async def _store_bootstrap(self) -> None:
        """시작 시 대시보드에 표시할 초기 상태 저장. 기존 추천이 있으면 덮어쓰지 않음."""
        try:
            # 기존에 추천이 있으면 덮어쓰지 않음
            existing = await self._redis.get("brain:latest_analysis")
            if existing:
                data = orjson.loads(existing)
                if data.get("recommendations_count", 0) > 0:
                    logger.info("Bootstrap: 기존 추천 데이터 보존")
                    return

            mode = "AI-first (raw)" if self._raw_loader else "signal-based"
            analysis = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "mode": "ai_first" if self._raw_loader else "signal",
                "candidates_count": 0,
                "recommendations_count": 0,
                "recommendations": [],
                "message": f"Brain 시작됨 ({mode}). {self._settings.brain_interval_active}초마다 시장 스캔 후 AI 분석 수행",
            }
            await self._redis.set(
                "brain:latest_analysis",
                orjson.dumps(analysis),
                ex=self._settings.database.redis_analysis_ttl,
            )
        except Exception as e:
            logger.warning(f"Bootstrap store failed: {e}")

    async def _append_log(self, msg: str) -> None:
        """AI 로그를 Redis 리스트에 추가 (대시보드 표시용)."""
        try:
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "msg": msg,
            }
            key = "brain:recent_logs"
            await self._redis.lpush(key, orjson.dumps(entry))
            await self._redis.ltrim(key, 0, 49)  # 최근 50건
        except Exception:
            pass

    async def _store_empty_analysis(
        self,
        candidates_count: int = 0,
        message: str | None = None,
        judgment: dict[str, str] | None = None,
    ) -> None:
        """Store empty/reduced analysis result. 기존 추천이 있으면 덮어쓰지 않음."""
        try:
            # 기존에 추천이 있으면 빈 결과로 덮어쓰지 않음
            existing = await self._redis.get("brain:latest_analysis")
            if existing:
                data = orjson.loads(existing)
                if data.get("recommendations_count", 0) > 0:
                    return  # 기존 추천 보존

            judgment = judgment or {}
            if message is None:
                message = (
                    "후보 종목 없음 (가격 데이터 대기 중)"
                    if self._raw_loader
                    else f"후보 종목 없음 (시그널 스코어 {self._settings.signal_threshold} 미만)"
                )
            analysis = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "mode": "ai_first" if self._raw_loader else "signal",
                "candidates_count": candidates_count,
                "recommendations_count": 0,
                "recommendations": [],
                "message": message,
                "market_assessment": judgment.get("market_assessment", ""),
                "risk_notes": judgment.get("risk_notes", ""),
            }
            await self._redis.set(
                "brain:latest_analysis",
                orjson.dumps(analysis),
                ex=self._settings.database.redis_analysis_ttl,
            )
        except Exception as e:
            logger.error(f"Failed to store empty analysis: {e}")

    async def _store_analysis_results(
        self,
        candidates: list[SignalScore] | list[MarketContext],
        gpt_reports: list[GPTReport],
        validated_reports: list[ValidatedReport],
        recommendations: list[TradeRecommendation],
        raw_mode: bool = False,
        judgment: dict[str, str] | None = None,
    ) -> None:
        """Store all analysis results in Redis for dashboard/audit."""
        try:
            judgment = judgment or {}
            msg = (
                f"후보 {len(candidates)}건 분석, 추천 {len(recommendations)}건"
                if recommendations
                else f"후보 {len(candidates)}건 분석 완료, 진입 추천 없음"
            )
            analysis = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "mode": "ai_first" if raw_mode else "signal",
                "candidates_count": len(candidates),
                "gpt_reports_count": len(gpt_reports),
                "validated_reports_count": len(validated_reports),
                "recommendations_count": len(recommendations),
                "recommendations": [r.model_dump(mode="json") for r in recommendations],
                "message": msg,
                "market_assessment": judgment.get("market_assessment", ""),
                "risk_notes": judgment.get("risk_notes", ""),
            }

            await self._redis.set(
                "brain:latest_analysis",
                orjson.dumps(analysis),
                ex=self._settings.database.redis_analysis_ttl,
            )

            # Store individual recommendations
            for rec in recommendations:
                key = f"brain:recommendation:{rec.symbol}"
                await self._redis.set(
                    key,
                    orjson.dumps(rec.model_dump(mode="json")),
                    ex=self._settings.database.redis_analysis_ttl,
                )

        except Exception as e:
            logger.error(f"Failed to store analysis results: {e}")

    async def _publish_recommendations(
        self,
        recommendations: list[TradeRecommendation],
    ) -> None:
        """Publish recommendations to event bus."""
        await self._event_bus.publish(
            "brain:recommendation",
            {
                "count": len(recommendations),
                "recommendations": [
                    {
                        "rank": r.rank,
                        "symbol": r.symbol,
                        "direction": r.direction.value,
                        "confidence": r.confidence,
                    }
                    for r in recommendations
                ],
            },
            source="brain_pipeline",
        )

    def _get_interval(self) -> int:
        """Get analysis interval based on market activity."""
        # TODO: Implement dynamic interval based on volatility
        return self._settings.brain_interval_active
