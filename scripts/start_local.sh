#!/bin/bash
# Alpha Predator 로컬 개발 실행 스크립트

set -e
cd "$(dirname "$0")/.."

echo "🐺 Alpha Predator Starting..."

# 1. Redis, PostgreSQL 시작
echo "📦 Redis, PostgreSQL 시작..."
docker-compose up -d redis postgres 2>/dev/null || true
echo "⏳ DB 시작 대기 중..."
sleep 5

# 2. DB 마이그레이션
echo "📊 DB 테이블 생성..."
python -c "
import asyncio
from db.base import init_db
asyncio.run(init_db())
print('DB 초기화 완료')
" 2>/dev/null || {
    echo "⚠️ DB 초기화 실패 (PostgreSQL 미실행 시 정상). 계속 진행..."
}

# 3. import 검증
echo "🔍 모듈 검증..."
python scripts/verify_imports.py 2>/dev/null || {
    echo "⚠️ Import 검증 실패. main.py 실행 시도..."
}

# 4. 시스템 실행
echo "🚀 시스템 시작!"
exec python main.py
