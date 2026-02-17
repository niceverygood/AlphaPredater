#!/usr/bin/env python3
"""
Supabase SQL Editor API로 테이블 생성 (대안)
Supabase Dashboard에서 connection string을 가져올 수 없을 때 사용.
참고: Supabase는 DDL을 REST API로 지원하지 않으므로, SQL 파일을 Dashboard SQL Editor에서 수동 실행해야 합니다.
"""
import sys
from pathlib import Path

def main():
    sql_path = Path(__file__).parent / "supabase_schema.sql"
    print("=" * 60)
    print("Supabase 테이블 생성 방법")
    print("=" * 60)
    print()
    print("1. https://supabase.com/dashboard 접속")
    print("2. 프로젝트 hrabjugzqktotbwmoqss 선택")
    print("3. 좌측 SQL Editor → New query")
    print("4. 아래 SQL 전체 복사 → 붙여넣기 → Run")
    print()
    print("-" * 60)
    print(sql_path.read_text(encoding="utf-8"))
    print("-" * 60)
    print()
    print("또는 터미널에서:")
    print(f"  cat {sql_path}")
    print()

if __name__ == "__main__":
    main()
