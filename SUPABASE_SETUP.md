# Supabase 연결 가이드

## 1. 프로젝트 상태 확인

[Supabase Dashboard](https://supabase.com/dashboard) → 프로젝트 `hrabjugzqktotbwmoqss` 선택

- **Paused** 상태면 → **Restore project** 클릭 (무료 플랜은 1주일 미사용 시 일시중지됨)

## 2. Connection String 확인

1. **Settings** → **Database** → **Connect** 버튼 클릭
2. **Method**에서 **"Session pooler"** 선택 (Transaction pooler는 IPv4 미지원)
3. **URI** 복사 후 `.env`의 `DATABASE_URL`에 붙여넣기
   - `postgres://` → `postgresql+asyncpg://` 로 변경
   - 비밀번호 특수문자: `!`→`%21`, `@`→`%40`, `#`→`%23`

## 3. 테이블 생성

**방법 A: 스크립트 (연결 성공 시)**
```bash
python scripts/init_supabase_db.py
```

**방법 B: 수동 (연결 실패 시)**
1. Dashboard → **SQL Editor** → **New query**
2. `scripts/supabase_schema.sql` 내용 복사 → 붙여넣기 → **Run**

## 4. 시스템 실행

```bash
python main.py
```
