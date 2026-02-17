#!/usr/bin/env python3
"""Supabase pooler 리전 자동 탐색"""
import asyncio
import ssl
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REGIONS = ["ap-northeast-1", "ap-southeast-1", "us-east-1", "eu-west-1"]
PASSWORD = "Bottle1206%21%40%23"
# Session pooler: postgres.projectref / Transaction: postgres
USERS = ["postgres.hrabjugzqktotbwmoqss", "postgres"]

async def try_connect(region, user):
    import asyncpg
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    connstr = f"postgresql://{user}:{PASSWORD}@aws-0-{region}.pooler.supabase.com:5432/postgres"
    try:
        conn = await asyncpg.connect(connstr, ssl=ssl_ctx, timeout=5)
        await conn.execute("SELECT 1")
        await conn.close()
        return True, None
    except Exception as e:
        return False, str(e)

async def main():
    for user in USERS:
        for r in REGIONS:
            ok, err = await try_connect(r, user)
            if ok:
                print(f"✅ 성공! {r} / user={user}")
                print(f"\n.env에 추가:\nDATABASE_URL=postgresql+asyncpg://{user}:{PASSWORD}@aws-0-{r}.pooler.supabase.com:5432/postgres")
                return
            print(f"❌ {r} ({user}): {err}")
    print("\n모든 시도 실패. Supabase Dashboard에서:")
    print("  1. 프로젝트 Paused면 Restore 실행")
    print("  2. Settings → Database → Connect → URI 복사 후 .env에 붙여넣기 (postgres:// → postgresql+asyncpg://)")

if __name__ == "__main__":
    asyncio.run(main())
