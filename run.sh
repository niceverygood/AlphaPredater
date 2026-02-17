#!/bin/bash
# Alpha Predator 실행 스크립트
# 사용법: ./run.sh  또는  bash run.sh

cd "$(dirname "$0")"

# 가상환경 활성화
if [ -d ".venv" ]; then
    source .venv/bin/activate
else
    echo "❌ .venv 폴더가 없습니다. python -m venv .venv && pip install -r requirements.txt"
    exit 1
fi

# Redis 확인
if ! redis-cli ping >/dev/null 2>&1; then
    echo "⚠️  Redis가 실행 중이 아닙니다. redis-server를 먼저 실행하세요."
    echo "   macOS: brew services start redis"
    exit 1
fi

# 검증 모드 (인자가 있으면)
if [ "$1" = "verify" ] || [ "$1" = "검증" ]; then
    echo "🔍 검증 파이프라인 실행 (백테스트 → 테스트넷 → 실거래 가이드)"
    python scripts/verify_pipeline.py
    exit $?
fi

echo "🚀 Alpha Predator 시작..."
python main.py
