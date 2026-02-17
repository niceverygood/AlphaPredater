#!/usr/bin/env python3
"""
Supabase PostgreSQL DB 초기화 - 테이블 생성
.env의 DATABASE_URL이 Supabase를 가리키고, YOUR_PASSWORD가 실제 비밀번호로 교체되어 있어야 합니다.

실행: python scripts/init_supabase_db.py
"""
import asyncio
import sys
from pathlib import Path

# 프로젝트 루트 추가
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def main():
    from db.base import init_db

    print("Supabase DB 연결 및 테이블 생성 중...")
    ok = await init_db()
    if ok:
        print("✅ 성공: trades, positions, daily_pnl, system_events, brain_decisions 테이블 생성됨")
    else:
        print("❌ 실패: .env의 DATABASE_URL을 확인하세요.")
        print("   Supabase Dashboard → Settings → Database → Connection string에서 비밀번호 확인")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
