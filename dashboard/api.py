"""
FastAPI 모니터링 대시보드 엔드포인트.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import orjson
import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from core.logger import get_logger

logger = get_logger("dashboard.api")

DASHBOARD_DIR = Path(__file__).parent


def create_app(
    redis: aioredis.Redis,
    exchange_client: Any | None = None,
) -> FastAPI:
    """Create FastAPI application."""
    app = FastAPI(
        title="Alpha Predator Dashboard",
        description="AI-Powered Crypto Futures Trading System",
        version="1.0.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/", response_class=HTMLResponse)
    async def dashboard_page():
        """브라우저 대시보드 홈."""
        html_path = DASHBOARD_DIR / "index.html"
        if html_path.exists():
            return html_path.read_text(encoding="utf-8")
        return _fallback_dashboard_html()

    @app.get("/health")
    async def health_check():
        return {"status": "ok", "service": "alpha-predator"}

    @app.post("/api/trading/start")
    async def start_trading():
        """AI 트레이더 시작."""
        import subprocess, time as _t
        # 기존 프로세스 확인
        pid_raw = await redis.get("trading:pid")
        if pid_raw:
            pid = int(pid_raw)
            try:
                import os
                os.kill(pid, 0)  # 프로세스 존재 확인
                return {"status": "already_running", "pid": pid}
            except OSError:
                pass  # 프로세스 없음

        import os
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.Popen(
            ["python3", "-u", os.path.join(project_root, "scripts", "ai_trader.py")],
            cwd=project_root,
            stdout=open("/tmp/ai_trader.log", "a"),
            stderr=subprocess.STDOUT,
        )
        await redis.set("trading:pid", str(proc.pid), ex=86400)
        await redis.set("trading:started_at", str(_t.time()), ex=86400)
        await redis.set("trading:status", "running", ex=86400)
        return {"status": "started", "pid": proc.pid}

    @app.post("/api/trading/stop")
    async def stop_trading():
        """AI 트레이더 중지."""
        import os, signal
        pid_raw = await redis.get("trading:pid")
        if not pid_raw:
            return {"status": "not_running"}
        pid = int(pid_raw)
        try:
            os.kill(pid, signal.SIGTERM)
            await redis.set("trading:status", "stopped", ex=86400)
            await redis.delete("trading:pid")
            return {"status": "stopped", "pid": pid}
        except OSError:
            await redis.delete("trading:pid")
            await redis.set("trading:status", "stopped", ex=86400)
            return {"status": "not_running"}

    @app.get("/api/trading/status")
    async def trading_status():
        """AI 트레이더 상태."""
        import time as _t
        status = (await redis.get("trading:status") or b"stopped").decode()
        pid_raw = await redis.get("trading:pid")
        started_raw = await redis.get("trading:started_at")

        # 프로세스 생존 확인
        alive = False
        pid = 0
        if pid_raw:
            pid = int(pid_raw)
            try:
                import os
                os.kill(pid, 0)
                alive = True
            except OSError:
                alive = False
                await redis.set("trading:status", "stopped", ex=86400)
                status = "stopped"

        elapsed = 0
        if started_raw and alive:
            elapsed = int(_t.time() - float(started_raw))

        return {
            "status": "running" if alive else "stopped",
            "pid": pid if alive else 0,
            "elapsed_seconds": elapsed,
        }

    @app.get("/api/status")
    async def get_status():
        """Get system status."""
        raw = await redis.get("system:status")
        if not raw:
            return {"status": "unknown"}
        return orjson.loads(raw)

    @app.get("/api/positions")
    async def get_positions():
        """Get all open positions."""
        positions = []
        cursor = 0
        while True:
            cursor, keys = await redis.scan(cursor, match="position:*", count=100)
            for key in keys:
                raw = await redis.get(key)
                if raw:
                    positions.append(orjson.loads(raw))
            if cursor == 0:
                break
        return {"positions": positions, "count": len(positions)}

    @app.get("/api/pnl")
    async def get_pnl():
        """Get P&L summary."""
        daily = await redis.get("pnl:daily")
        monthly = await redis.get("pnl:monthly")
        drawdown = await redis.get("pnl:drawdown")

        return {
            "daily": orjson.loads(daily) if daily else {"pnl": 0, "pnl_pct": 0},
            "monthly": orjson.loads(monthly) if monthly else {"pnl": 0, "pnl_pct": 0},
            "drawdown": orjson.loads(drawdown) if drawdown else {"drawdown_pct": 0},
        }

    @app.get("/api/brain/latest")
    async def get_latest_analysis():
        """Get latest Brain analysis."""
        raw = await redis.get("brain:latest_analysis")
        if not raw:
            raise HTTPException(status_code=404, detail="No analysis available")
        return orjson.loads(raw)

    @app.get("/api/brain/logs")
    async def get_brain_logs():
        """Get recent AI decision logs (대시보드용)."""
        entries = []
        try:
            raw_list = await redis.lrange("brain:recent_logs", 0, 49)
            for raw in raw_list:
                try:
                    entries.append(orjson.loads(raw))
                except Exception:
                    pass
        except Exception:
            pass
        return {"logs": entries, "count": len(entries)}

    @app.get("/api/brain/status")
    async def get_brain_status():
        """Get Brain run status: last run time, interval, next run ETA."""
        from config.settings import get_settings
        import time

        raw = await redis.get("brain:latest_analysis")
        last_run_at_raw = await redis.get("brain:last_run_at")
        interval = get_settings().brain_interval_active

        last_run = None
        if raw:
            data = orjson.loads(raw)
            last_run = data.get("timestamp")
        if not last_run and last_run_at_raw:
            try:
                ts = float(last_run_at_raw)
                from datetime import datetime, timezone
                last_run = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
            except (ValueError, TypeError):
                pass

        return {
            "last_run": last_run,
            "interval_seconds": interval,
        }

    @app.get("/api/signals/{symbol}")
    async def get_signal(symbol: str):
        """Get signal score for a symbol."""
        raw = await redis.get(f"signal:{symbol}")
        if not raw:
            raise HTTPException(status_code=404, detail=f"No signal for {symbol}")
        return orjson.loads(raw)

    @app.get("/api/risk/params")
    async def get_risk_params():
        """Get current risk parameters."""
        from config.risk_params import RISK_PARAMS
        return RISK_PARAMS

    @app.get("/api/strategy")
    async def get_strategy():
        """매매 전략 요약 (대시보드용)."""
        from config.risk_params import (
            STOP_LOSS_PCT,
            MIN_RISK_REWARD,
            TP_SPLIT_RATIOS,
            MAX_POSITION_SIZE_PCT,
            MAX_LEVERAGE,
            MAX_OPEN_POSITIONS,
            MAX_SAME_SECTOR,
            TRAILING_STOP_ACTIVATION,
            TRAILING_STOP_LOCK_PCT,
        )
        return {
            "진입_조건": {
                "시그널_임계값": "55점 이상 (설정 가능)",
                "AI_분석": "GPT → Gemini → Claude 3단계 검증",
                "최소_위험대비수익": f"1:{int(MIN_RISK_REWARD)}",
            },
            "포지션_관리": {
                "최대_포지션수": MAX_OPEN_POSITIONS,
                "포지션당_최대_비중": f"{MAX_POSITION_SIZE_PCT*100:.0f}%",
                "동일_섹터_최대": MAX_SAME_SECTOR,
                "최대_레버리지": f"{MAX_LEVERAGE}x",
            },
            "손절_익절": {
                "손절": f"{STOP_LOSS_PCT*100:.0f}%",
                "익절_분할": [f"TP1 {TP_SPLIT_RATIOS[0]*100:.0f}%", f"TP2 {TP_SPLIT_RATIOS[1]*100:.0f}%", f"TP3 {TP_SPLIT_RATIOS[2]*100:.0f}%"],
                "TP1_목표": "~6% 수익", "TP2_목표": "~12% 수익", "TP3_목표": "~20% 수익",
            },
            "트레일링_스탑": {
                "활성화": f"수익 {TRAILING_STOP_ACTIVATION}x (손절폭 대비)",
                "잠금_비율": f"수익의 {TRAILING_STOP_LOCK_PCT*100:.0f}%",
            },
            "공격_모드": {
                "회로차단": "비활성화 (제한 없음)",
                "손절_후_대기": "30초",
                "레버리지": "최대 10x",
                "전략": "AI가 3분마다 자율 판단, 수익 극대화",
            },
        }

    @app.get("/api/audit/recent")
    async def get_recent_audit():
        """Get recent audit log entries."""
        entries = []
        cursor = 0
        while True:
            cursor, keys = await redis.scan(cursor, match="audit:*", count=100)
            for key in keys:
                raw = await redis.get(key)
                if raw:
                    entries.append(orjson.loads(raw))
            if cursor == 0:
                break

        entries.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
        return {"entries": entries[:50]}

    @app.get("/api/signals")
    async def get_all_signals():
        """Get all signal scores."""
        signals = []
        cursor = 0
        while True:
            cursor, keys = await redis.scan(cursor, match="signal:*", count=100)
            for key in keys:
                raw = await redis.get(key)
                if raw:
                    signals.append(orjson.loads(raw))
            if cursor == 0:
                break
        signals.sort(key=lambda x: x.get("composite_score", 0), reverse=True)
        return {"signals": signals, "count": len(signals)}

    @app.get("/api/account")
    async def get_account():
        """Get account balance and positions from exchange."""
        if not exchange_client:
            return {"error": "거래소 연결 없음", "balance": {}, "positions": []}
        try:
            balance = await exchange_client.get_balance()
            positions = await exchange_client.get_positions()
            return {
                "balance": {
                    "total": balance.get("total", 0),
                    "free": balance.get("free", 0),
                    "used": balance.get("used", 0),
                    "by_exchange": balance.get("by_exchange", {}),
                },
                "positions": positions,
            }
        except Exception as e:
            return {"error": str(e), "balance": {}, "positions": []}

    @app.get("/api/trades")
    async def get_trades():
        """Get recent trade history from Redis + DB."""
        trades = []

        # 1) Redis에서 활성/최근 매매 조회
        try:
            cursor = 0
            while True:
                cursor, keys = await redis.scan(cursor, match="trade:*", count=100)
                for key in keys:
                    raw = await redis.get(key)
                    if raw:
                        t = orjson.loads(raw)
                        trades.append({
                            "id": t.get("order_id", ""),
                            "symbol": t.get("symbol", ""),
                            "direction": t.get("direction", ""),
                            "entry_price": t.get("entry_price", 0),
                            "exit_price": t.get("exit_price"),
                            "quantity": t.get("quantity", 0),
                            "leverage": t.get("leverage", 1),
                            "pnl": t.get("pnl"),
                            "pnl_pct": t.get("pnl_pct"),
                            "entry_time": t.get("entry_time"),
                            "exit_time": t.get("exit_time"),
                            "exit_reason": t.get("exit_reason"),
                            "status": t.get("status", "OPEN"),
                            "stop_loss": t.get("stop_loss"),
                        })
                if cursor == 0:
                    break
        except Exception as e:
            logger.warning(f"Redis trade scan failed: {e}")

        # 2) DB에서 과거 매매 조회 (Redis에 없는 것만)
        try:
            from db.repository import get_recent_trades
            db_trades = await get_recent_trades(50)
            redis_ids = {t["id"] for t in trades}
            for t in db_trades:
                tid = str(t.id)
                if tid not in redis_ids:
                    trades.append({
                        "id": tid,
                        "symbol": t.symbol,
                        "direction": t.direction,
                        "entry_price": t.entry_price,
                        "exit_price": t.exit_price,
                        "quantity": t.quantity,
                        "leverage": t.leverage,
                        "pnl": t.pnl,
                        "pnl_pct": t.pnl_pct,
                        "entry_time": t.entry_time.isoformat() if t.entry_time else None,
                        "exit_time": t.exit_time.isoformat() if t.exit_time else None,
                        "exit_reason": t.exit_reason,
                    })
        except Exception:
            pass  # DB 없어도 Redis 데이터로 표시

        # 시간순 정렬 (최신 먼저)
        trades.sort(key=lambda x: x.get("entry_time") or "", reverse=True)
        return {"trades": trades, "count": len(trades)}

    @app.get("/api/pnl/cumulative")
    async def get_cumulative_pnl():
        """기간별 누적 손익 계산 (Redis trade 데이터 기반)."""
        from datetime import datetime, timezone, timedelta

        trades = []
        cursor = 0
        while True:
            cursor, keys = await redis.scan(cursor, match="trade:*", count=200)
            for key in keys:
                raw = await redis.get(key)
                if raw:
                    t = orjson.loads(raw)
                    if t.get("status") == "CLOSED" and t.get("pnl") is not None:
                        trades.append(t)
            if cursor == 0:
                break

        # 시간순 정렬
        trades.sort(key=lambda x: x.get("exit_time") or x.get("entry_time") or "")

        now = datetime.now(timezone.utc)

        def filter_trades(since: datetime):
            result = []
            for t in trades:
                ts = t.get("exit_time") or t.get("entry_time") or ""
                if ts and ts >= since.isoformat():
                    result.append(t)
            return result

        def calc_stats(filtered):
            if not filtered:
                return {"pnl": 0, "pnl_pct": 0, "trades": 0, "wins": 0, "losses": 0, "win_rate": 0, "best": 0, "worst": 0, "avg": 0}
            total_pnl = sum(t.get("pnl", 0) or 0 for t in filtered)
            wins = sum(1 for t in filtered if (t.get("pnl") or 0) > 0)
            losses = len(filtered) - wins
            pnls = [t.get("pnl", 0) or 0 for t in filtered]
            return {
                "pnl": round(total_pnl, 2),
                "trades": len(filtered),
                "wins": wins,
                "losses": losses,
                "win_rate": round(wins / len(filtered) * 100, 1) if filtered else 0,
                "best": round(max(pnls), 2) if pnls else 0,
                "worst": round(min(pnls), 2) if pnls else 0,
                "avg": round(total_pnl / len(filtered), 2) if filtered else 0,
            }

        # 거래별 누적 P&L 시계열
        cumulative = []
        running = 0
        for t in trades:
            running += (t.get("pnl") or 0)
            cumulative.append({
                "time": (t.get("exit_time") or t.get("entry_time") or "")[:19],
                "pnl": round(running, 2),
                "symbol": (t.get("symbol") or "").replace("/USDT:USDT", ""),
                "trade_pnl": round(t.get("pnl") or 0, 2),
            })

        # 시간 단위 필터 함수
        def chart_for(filtered):
            """필터된 거래의 누적 차트."""
            c = []
            r = 0
            for t in filtered:
                r += (t.get("pnl") or 0)
                c.append({
                    "time": (t.get("exit_time") or t.get("entry_time") or "")[:19],
                    "pnl": round(r, 2),
                    "symbol": (t.get("symbol") or "").replace("/USDT:USDT", ""),
                    "trade_pnl": round(t.get("pnl") or 0, 2),
                })
            return c

        h1 = filter_trades(now - timedelta(hours=1))
        h3 = filter_trades(now - timedelta(hours=3))
        h6 = filter_trades(now - timedelta(hours=6))
        h12 = filter_trades(now - timedelta(hours=12))
        h24 = filter_trades(now - timedelta(hours=24))
        today_trades = filter_trades(now.replace(hour=0, minute=0, second=0))
        week_trades = filter_trades(now - timedelta(days=7))
        month_trades = filter_trades(now - timedelta(days=30))

        return {
            "h1": calc_stats(h1),
            "h3": calc_stats(h3),
            "h6": calc_stats(h6),
            "h12": calc_stats(h12),
            "h24": calc_stats(h24),
            "today": calc_stats(today_trades),
            "week": calc_stats(week_trades),
            "month": calc_stats(month_trades),
            "all_time": calc_stats(trades),
            "cumulative_chart": cumulative,
            "chart_h1": chart_for(h1),
            "chart_h3": chart_for(h3),
            "chart_h6": chart_for(h6),
            "chart_h12": chart_for(h12),
            "chart_h24": chart_for(h24),
            "chart_today": chart_for(today_trades),
            "chart_week": chart_for(week_trades),
            "chart_month": chart_for(month_trades),
            "total_trades": len(trades),
        }

    @app.get("/api/strategy/history")
    async def get_strategy_history():
        """전략 변경 히스토리."""
        current_raw = await redis.get("strategy:current")
        history_raw = await redis.lrange("strategy:history", 0, 49)

        current = orjson.loads(current_raw) if current_raw else None
        history = []
        for raw in history_raw:
            try:
                history.append(orjson.loads(raw))
            except Exception:
                pass

        return {
            "current": current,
            "history": history,
            "count": len(history),
        }

    @app.get("/api/ai/reasoning")
    async def get_ai_reasoning():
        """Get AI decision reasoning (GPT→Gemini→Claude)."""
        raw = await redis.get("brain:latest_analysis")
        if not raw:
            return {
                "timestamp": None,
                "recommendations_count": 0,
                "reasoning": [],
                "message": "분석 대기 중 (Brain 시작 후 1분마다 실행)",
                "candidates_count": 0,
                "mode": "unknown",
                "market_assessment": "",
                "risk_notes": "",
            }
        data = orjson.loads(raw)
        recs = data.get("recommendations", [])
        reasoning_list = []
        for r in recs:
            reasoning_list.append({
                "symbol": r.get("symbol"),
                "direction": r.get("direction"),
                "entry_price": r.get("entry_price"),
                "confidence": r.get("confidence"),
                "reasoning": r.get("reasoning", ""),
                "counter_argument": r.get("counter_argument", ""),
                "risk_reward": r.get("risk_reward_ratio"),
            })
        return {
            "timestamp": data.get("timestamp"),
            "recommendations_count": len(recs),
            "reasoning": reasoning_list,
            "message": data.get("message") or "",
            "candidates_count": data.get("candidates_count", 0),
            "mode": data.get("mode", "signal"),
            "market_assessment": data.get("market_assessment", ""),
            "risk_notes": data.get("risk_notes", ""),
        }

    @app.get("/api/brain/diagnostic")
    async def get_brain_diagnostic():
        """진단: Redis 저장 내용 확인."""
        raw = await redis.get("brain:latest_analysis")
        logs_raw = await redis.lrange("brain:recent_logs", 0, 9)
        price_keys = []
        cursor = 0
        while True:
            cursor, batch = await redis.scan(cursor, match="price:*", count=50)
            price_keys.extend([k.decode() if isinstance(k, bytes) else k for k in batch])
            if cursor == 0:
                break
        analysis = orjson.loads(raw) if raw else None
        logs = []
        for r in logs_raw or []:
            try:
                logs.append(orjson.loads(r))
            except Exception:
                pass
        return {
            "brain_latest_exists": raw is not None,
            "analysis_summary": {
                "mode": analysis.get("mode") if analysis else None,
                "candidates_count": analysis.get("candidates_count", 0) if analysis else 0,
                "recommendations_count": analysis.get("recommendations_count", 0) if analysis else 0,
                "message": analysis.get("message", "")[:100] if analysis else "",
            } if analysis else None,
            "recent_logs_count": len(logs),
            "price_keys_count": len(price_keys),
            "sample_price_keys": price_keys[:5],
        }

    return app


def _fallback_dashboard_html() -> str:
    """API만 있을 때 기본 대시보드 HTML."""
    return """
<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Alpha Predator</title>
    <style>
        * { box-sizing: border-box; }
        body { font-family: 'SF Mono', Consolas, monospace; background: #0a0a0f; color: #e0e0e0; margin: 0; padding: 20px; }
        h1 { color: #00d4aa; font-size: 1.8rem; }
        .card { background: #14141f; border: 1px solid #2a2a3a; border-radius: 8px; padding: 16px; margin-bottom: 16px; }
        .grid { display: grid; gap: 16px; }
        @media (min-width: 768px) { .grid { grid-template-columns: repeat(2, 1fr); } }
        pre { overflow-x: auto; font-size: 12px; }
        .ok { color: #00d4aa; } .warn { color: #ffb347; } .err { color: #ff6b6b; }
        a { color: #00d4aa; }
        #refresh { margin: 10px 0; padding: 8px 16px; cursor: pointer; background: #00d4aa; color: #0a0a0f; border: none; border-radius: 4px; }
    </style>
</head>
<body>
    <h1>🐺 Alpha Predator Dashboard</h1>
    <button id="refresh">새로고침</button>
    <div class="grid">
        <div class="card">
            <h3>시스템 상태</h3>
            <pre id="status">로딩 중...</pre>
        </div>
        <div class="card">
            <h3>포지션</h3>
            <pre id="positions">로딩 중...</pre>
        </div>
        <div class="card">
            <h3>P&L</h3>
            <pre id="pnl">로딩 중...</pre>
        </div>
        <div class="card">
            <h3>Brain 분석 (최신)</h3>
            <pre id="brain">로딩 중...</pre>
        </div>
        <div class="card" style="grid-column: 1 / -1;">
            <h3>시그널 (상위 10개)</h3>
            <pre id="signals">로딩 중...</pre>
        </div>
    </div>
    <script>
        async function load() {
            for (const [id, url] of [
                ['status', '/api/status'],
                ['positions', '/api/positions'],
                ['pnl', '/api/pnl'],
                ['brain', '/api/brain/latest'],
                ['signals', '/api/signals']
            ]) {
                const el = document.getElementById(id);
                try {
                    const r = await fetch(url);
                    const data = r.ok ? await r.json() : null;
                    if (!r.ok) {
                        if (id === 'brain') el.textContent = '분석 결과 없음 (후보 종목 발생 시 표시)';
                        else el.textContent = '로드 실패: ' + r.status;
                        continue;
                    }
                    if (id === 'signals') {
                        el.textContent = JSON.stringify(data?.signals?.slice(0, 10) || [], null, 2);
                    } else {
                        el.textContent = JSON.stringify(data, null, 2);
                    }
                } catch (e) {
                    el.textContent = '오류: ' + e.message;
                }
            }
        }
        document.getElementById('refresh').onclick = load;
        load();
        setInterval(load, 10000);
    </script>
</body>
</html>
"""
