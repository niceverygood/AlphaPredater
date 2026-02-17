#!/bin/bash
# Alpha Predator 로컬 실행
# Redis가 실행 중이어야 합니다 (docker compose up -d redis)

cd "$(dirname "$0")"

echo "Alpha Predator 시작 중..."
echo "  - Redis: 필수"
echo "  - PostgreSQL: 선택 (미실행 시 매매내역 비표시)"
echo ""

python3 main.py
