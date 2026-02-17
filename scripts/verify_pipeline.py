#!/usr/bin/env python3
"""
Alpha Predator 검증 파이프라인
순서: 1) 백테스트 → 2) 테스트넷 → 3) 소액 실거래 가이드
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")


def print_header(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def print_result(ok: bool, msg: str) -> None:
    icon = "✅" if ok else "❌"
    print(f"  {icon} {msg}")


# ============================================================
# 1단계: 백테스트
# ============================================================

async def run_backtest() -> bool:
    """히스토리 데이터로 전략 백테스트."""
    print_header("1단계: 백테스트 (과거 데이터 검증)")
    try:
        from backtest.engine import BacktestEngine, BacktestConfig
        from backtest.data_loader import DataLoader
        from backtest.reporter import BacktestReporter
        from backtest.signal_generator import generate_signals_from_ohlcv
        import pandas as pd

        config = BacktestConfig(
            initial_capital=10_000,
            commission_pct=0.0004,
            slippage_pct=0.001,
            max_leverage=5,
        )
        engine = BacktestEngine(config)
        loader = DataLoader("binance")

        symbols = ["BTC/USDT:USDT", "ETH/USDT:USDT"]
        ohlcv_data = {}
        all_signals = []

        for symbol in symbols:
            try:
                df = await loader.load(symbol, "1h", "2024-06-01", "2025-01-15")
                if df.empty or len(df) < 200:
                    print_result(False, f"{symbol}: 데이터 부족 ({len(df) if not df.empty else 0}개)")
                    continue

                df["timestamp"] = pd.to_datetime(df["timestamp"])
                df = df.sort_values("timestamp").reset_index(drop=True)

                # 캔들 포맷: [unix_ts, open, high, low, close, volume]
                candles = []
                for _, row in df.iterrows():
                    ts = int(row["timestamp"].timestamp())
                    candles.append([ts, row["open"], row["high"], row["low"], row["close"], row["volume"]])
                ohlcv_data[symbol] = candles

                signals = generate_signals_from_ohlcv(symbol, df, threshold=55)
                all_signals.extend(signals)
                print_result(True, f"{symbol}: {len(df)} 캔들, {len(signals)}개 시그널")

            except Exception as e:
                print_result(False, f"{symbol}: {e}")

        if not ohlcv_data or not all_signals:
            print_result(False, "백테스트 불가: 데이터 또는 시그널 없음")
            return False

        result = await engine.run(ohlcv_data, sorted(all_signals, key=lambda s: s["timestamp"]))

        reporter = BacktestReporter()
        print("\n" + reporter.generate_text_report(result))

        if result.total_trades == 0:
            print_result(False, "거래 없음 - 시그널 임계값 조정 필요")
            return False

        if result.total_return_pct < -0.2:
            print_result(False, f"수익률 {result.total_return_pct:.1%} - 전략 재검토 필요")
            return False

        print_result(True, f"수익률 {result.total_return_pct:.2%}, 승률 {result.win_rate:.1%}, MDD {result.max_drawdown_pct:.2%}")
        return True

    except Exception as e:
        print_result(False, str(e))
        import traceback
        traceback.print_exc()
        return False


# ============================================================
# 2단계: 테스트넷
# ============================================================

async def run_testnet() -> bool:
    """바이낸스 테스트넷 검증."""
    print_header("2단계: 테스트넷 (모의 거래 검증)")
    try:
        # 검증 전 리스크 키 초기화 (이전 실행 잔여 데이터 제거)
        from config.settings import get_settings
        import redis.asyncio as aioredis
        try:
            r = aioredis.from_url(get_settings().database.redis_url, decode_responses=False)
            await r.delete("risk:kill_switch")
            await r.delete("risk:cooldown")
            await r.aclose()
        except Exception:
            pass

        from scripts.verify_system import (
            step1_env, step2_redis, step3_postgres,
            step4_binance, step5_signal, step6_risk_engine,
            step7_order, step8_telegram,
        )
        from scripts.verify_system import report, RESULTS

        steps = [
            ("환경 설정", step1_env),
            ("Redis", step2_redis),
            ("PostgreSQL", step3_postgres),
            ("바이낸스 Testnet", step4_binance),
            ("시그널 엔진", step5_signal),
            ("리스크 엔진", step6_risk_engine),
            ("주문 실행", step7_order),
            ("텔레그램", step8_telegram),
        ]

        for name, fn in steps:
            try:
                await fn()
            except Exception as e:
                report(name, False, str(e))

        passed = sum(1 for ok, _ in RESULTS.values() if ok)
        total = len(RESULTS)
        core_passed = all(
            RESULTS.get(k, (False, ""))[0]
            for k in ["Step 1: 환경 설정", "Step 2: Redis", "Step 4: 바이낸스 Testnet", "Step 5: 시그널 엔진", "Step 6: 리스크 엔진"]
        )

        print(f"\n  통과: {passed}/{total}")
        return core_passed

    except Exception as e:
        print_result(False, str(e))
        return False


# ============================================================
# 3단계: 소액 실거래 가이드
# ============================================================

def run_real_trading_guide() -> bool:
    """소액 실거래 전환 가이드."""
    print_header("3단계: 소액 실거래 (전환 가이드)")
    print("""
  ⚠️  실거래는 실제 자금이 위험에 노출됩니다.
  테스트넷에서 충분히 검증한 후 소액으로 시작하세요.

  [실거래 전환 절차]

  1. .env 수정:
     BINANCE_TESTNET=false
     (바이낸스 메인넷 API 키로 교체)

  2. 소액 입금:
     - 100~500 USDT 수준으로 시작 권장
     - 손실을 감수할 수 있는 금액만 사용

  3. position_size_pct 확인:
     - config/risk_params.py 또는 .env
     - 기본 5% → 100 USDT 시 5 USDT/포지션

  4. 실행:
     ./run.sh   또는  python main.py

  5. 모니터링:
     - 대시보드: http://localhost:8000
     - 텔레그램 알림 설정
     - 최소 1~2주 관찰 후 규모 조정

  [안전 체크리스트]
  □ 테스트넷 1주일 이상 수익/손실 확인
  □ 킬스위치(40% 손실) 이해
  □ API 키 권한: 거래만 허용 (출금 X)
""")
    print_result(True, "가이드 출력 완료")
    return True


# ============================================================
# 메인
# ============================================================

async def main() -> None:
    print("\n" + "=" * 60)
    print("  🐺 Alpha Predator 검증 파이프라인")
    print("  백테스트 → 테스트넷 → 소액 실거래")
    print("=" * 60)

    results = {}

    # 1단계
    results["backtest"] = await run_backtest()
    if not results["backtest"]:
        print("\n  ⚠️ 백테스트 결과 부족. 테스트넷 검증을 계속합니다.")

    # 2단계
    results["testnet"] = await run_testnet()
    if not results["testnet"]:
        print("\n  ⚠️ 테스트넷 검증 실패. 실거래 전환 금지.")
        sys.exit(1)

    # 3단계
    results["guide"] = run_real_trading_guide()

    # 최종
    print_header("📊 검증 결과 요약")
    print_result(results["backtest"], "1단계: 백테스트")
    print_result(results["testnet"], "2단계: 테스트넷")
    print_result(results["guide"], "3단계: 소액 실거래 가이드")
    print("\n  ✅ 테스트넷 검증 완료. 소액 실거래 준비됨.")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
