-- Alpha Predator 테이블 (Supabase SQL Editor에서 실행)
-- Dashboard: https://supabase.com/dashboard → 프로젝트 → SQL Editor → New query

CREATE TABLE IF NOT EXISTS trades (
    id SERIAL PRIMARY KEY,
    symbol VARCHAR(20) NOT NULL,
    direction VARCHAR(5) NOT NULL,
    entry_price FLOAT NOT NULL,
    exit_price FLOAT,
    quantity FLOAT NOT NULL,
    leverage INTEGER NOT NULL,
    pnl FLOAT,
    pnl_pct FLOAT,
    entry_time TIMESTAMP DEFAULT NOW(),
    exit_time TIMESTAMP,
    exit_reason VARCHAR(20),
    brain_confidence FLOAT,
    signal_score FLOAT,
    tier VARCHAR(10)
);
CREATE INDEX IF NOT EXISTS ix_trades_symbol ON trades(symbol);

CREATE TABLE IF NOT EXISTS positions (
    id SERIAL PRIMARY KEY,
    symbol VARCHAR(20) UNIQUE NOT NULL,
    direction VARCHAR(5) NOT NULL,
    entry_price FLOAT NOT NULL,
    quantity FLOAT NOT NULL,
    leverage INTEGER NOT NULL,
    unrealized_pnl FLOAT DEFAULT 0.0,
    stop_loss FLOAT NOT NULL,
    take_profit FLOAT,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS daily_pnl (
    id SERIAL PRIMARY KEY,
    date DATE UNIQUE NOT NULL,
    starting_balance FLOAT NOT NULL,
    ending_balance FLOAT NOT NULL,
    realized_pnl FLOAT NOT NULL,
    trade_count INTEGER DEFAULT 0,
    win_count INTEGER DEFAULT 0,
    loss_count INTEGER DEFAULT 0,
    max_drawdown FLOAT DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS ix_daily_pnl_date ON daily_pnl(date);

CREATE TABLE IF NOT EXISTS system_events (
    id SERIAL PRIMARY KEY,
    event_type VARCHAR(50) NOT NULL,
    severity VARCHAR(10) NOT NULL,
    message TEXT NOT NULL,
    data JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_system_events_event_type ON system_events(event_type);
CREATE INDEX IF NOT EXISTS ix_system_events_created_at ON system_events(created_at);

CREATE TABLE IF NOT EXISTS brain_decisions (
    id SERIAL PRIMARY KEY,
    symbol VARCHAR(20) NOT NULL,
    gpt_report JSONB,
    gemini_validation JSONB,
    claude_strategy JSONB,
    final_action VARCHAR(10) NOT NULL,
    confidence FLOAT NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_brain_decisions_symbol ON brain_decisions(symbol);
