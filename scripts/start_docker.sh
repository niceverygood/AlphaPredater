#!/bin/bash
# Alpha Predator Docker 전체 실행

set -e
cd "$(dirname "$0")/.."

echo "🐺 Alpha Predator Docker Starting..."
docker-compose build
docker-compose up -d
echo "⏳ 시작 대기 중..."
sleep 10

echo ""
echo "🔍 Health check..."
curl -sf http://localhost:8000/health 2>/dev/null | python3 -m json.tool || echo "⚠️ Health check 실패 (app 아직 시작 중일 수 있음)"

echo ""
echo "🚀 시스템 가동 완료!"
echo "📊 Grafana: http://localhost:3000 (admin/alpha_admin)"
echo "📈 Dashboard: http://localhost:8000"
echo "📉 Prometheus: http://localhost:9090"
