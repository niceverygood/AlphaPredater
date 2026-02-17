# Supabase DB 연결 (IPv4 환경)

## 현재 상태
- **Transaction pooler** (`db.xxx:6543`): IPv4 미지원 → 연결 불가
- **Shared Pooler** (Session mode): 프로젝트 리전에 따라 연결 가능

## 방법 1: Session pooler URI 복사 (권장)

1. [Supabase Dashboard](https://supabase.com/dashboard/project/hrabjugzqktotbwmoqss) → **Settings** → **Database**
2. **Connect** 버튼 클릭
3. **Method** 드롭다운에서 **"Session pooler"** 선택 (Transaction pooler 아님)
4. **URI** 복사 (예: `postgres://postgres.xxx:[YOUR-PASSWORD]@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres`)
5. `.env`의 `DATABASE_URL`에 붙여넣기
   - `postgres://` → `postgresql+asyncpg://` 로 변경
   - `[YOUR-PASSWORD]` → `Bottle1206%21%40%23` (이미 인코딩됨)

## 방법 2: SQL Editor에서 테이블 수동 생성

연결이 안 될 경우, Dashboard에서 직접 SQL 실행:

1. **SQL Editor** → **New query**
2. `scripts/supabase_schema.sql` 내용 복사 → 붙여넣기 → **Run**
3. `python main.py` 실행 (DB 연결 실패해도 Redis/대시보드는 동작)

## API 키 (이미 .env에 적용됨)
- anon, service_role 키 업데이트 완료
