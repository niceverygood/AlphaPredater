#!/usr/bin/env python3
"""
🐺 Alpha Predator - AI Autonomous Trader
3분마다 Claude Opus 4.6이 직접 시장을 분석하고 매수/매도 결정.
AI가 스스로 종목 선정, 방향, 진입가, SL/TP를 판단.

- 3분마다: 전체 종목 데이터 수집 → Claude에게 전달 → 추천 받아 즉시 실행
- 포지션 관리: 30초마다 P&L 체크, SL/TP/트레일링
- 매 시간: 성과 분석 후 전략 자동 수정
"""

import asyncio
import sys
import os
import json
import time
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ccxt.pro as ccxtpro
import anthropic


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"  [{ts}] {msg}", flush=True)


def redis_log(msg):
    try:
        import redis
        r = redis.Redis()
        entry = json.dumps({"ts": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"), "msg": msg})
        r.lpush("brain:recent_logs", entry)
        r.ltrim("brain:recent_logs", 0, 149)
    except Exception:
        pass


class Position:
    def __init__(self, symbol, side, entry, amount, leverage, sl, tp_levels):
        self.symbol = symbol
        self.side = side
        self.entry = entry
        self.amount = amount
        self.leverage = leverage
        self.sl = sl
        self.tp_levels = tp_levels
        self.tp_hit = [False, False, False]
        self.trailing_stop = None
        self.peak_pnl = 0
        self.order_id = ""
        self.opened_at = time.time()

    @property
    def is_long(self):
        return self.side == "long"

    def pnl_pct(self, current):
        if self.is_long:
            return (current - self.entry) / self.entry * 100
        else:
            return (self.entry - current) / self.entry * 100

    def pnl_usd(self, current):
        return self.pnl_pct(current) / 100 * self.entry * self.amount * self.leverage


class AITrader:
    WATCHLIST = [
        "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
        "DOGE/USDT:USDT", "AVAX/USDT:USDT", "NEAR/USDT:USDT",
        "OP/USDT:USDT", "ARB/USDT:USDT", "SUI/USDT:USDT",
        "INJ/USDT:USDT", "LINK/USDT:USDT", "APT/USDT:USDT",
    ]

    def __init__(self, exchange, claude_client):
        self.exchange = exchange
        self.claude = claude_client
        self.positions: dict[str, Position] = {}
        self.max_positions = 3
        self.trades_count = 0
        self.total_pnl = 0
        self.wins = 0
        self.losses = 0
        self.start_equity = 0
        self.cooldown_until: dict[str, float] = {}
        self.hourly_trades: list[dict] = []
        self.strategy_version = 1
        self.last_ai_call = 0

    async def init(self):
        balance = await self.exchange.fetch_balance()
        self.start_equity = balance.get("total", {}).get("USDT", 0)
        free = balance.get("free", {}).get("USDT", 0)
        log(f"시작 잔고: ${self.start_equity:.2f} (사용가능: ${free:.2f})")
        redis_log(f"🧠 AI 트레이더 시작 | 잔고: ${self.start_equity:.2f}")

        # 기존 포지션 로드
        positions = await self.exchange.fetch_positions()
        for pos in positions:
            contracts = abs(float(pos.get("contracts", 0) or 0))
            if contracts > 0:
                symbol = pos.get("symbol", "")
                side = pos.get("side", "")
                entry = float(pos.get("entryPrice", 0) or 0)
                lev = int(pos.get("leverage", 1) or 1)
                if entry > 0:
                    if side == "long":
                        sl = entry * 0.985
                        tp = [entry * 1.03, entry * 1.06, entry * 1.12]
                    else:
                        sl = entry * 1.015
                        tp = [entry * 0.97, entry * 0.94, entry * 0.88]
                    self.positions[symbol] = Position(symbol, side, entry, contracts, lev, sl, tp)
                    log(f"기존 포지션: {side.upper()} {symbol.replace('/USDT:USDT','')} @ ${entry:,.2f} x{contracts}")

    async def gather_market_data(self):
        """전체 워치리스트 시장 데이터 수집."""
        data = []
        for symbol in self.WATCHLIST:
            try:
                ticker = await self.exchange.fetch_ticker(symbol)
                ohlcv = await self.exchange.fetch_ohlcv(symbol, "5m", limit=6)

                sym = symbol.replace("/USDT:USDT", "")
                price = ticker.get("last", 0)
                change = ticker.get("percentage", 0) or 0
                vol = ticker.get("baseVolume", 0) or 0
                high = ticker.get("high", 0) or 0
                low = ticker.get("low", 0) or 0

                # 5분 캔들 요약
                if len(ohlcv) >= 3:
                    recent_closes = [c[4] for c in ohlcv[-4:]]
                    recent_vols = [c[5] for c in ohlcv[-4:]]
                    candle_trend = (recent_closes[-1] - recent_closes[0]) / recent_closes[0] * 100
                    vol_avg = sum(recent_vols[:-1]) / max(len(recent_vols) - 1, 1)
                    vol_ratio = recent_vols[-1] / vol_avg if vol_avg > 0 else 1.0
                else:
                    candle_trend = 0
                    vol_ratio = 1.0

                # 펀딩비
                funding_rate = 0
                try:
                    funding = await self.exchange.fetch_funding_rate(symbol)
                    funding_rate = funding.get("fundingRate", 0) or 0
                except Exception:
                    pass

                in_position = symbol in self.positions
                pos_info = ""
                if in_position:
                    p = self.positions[symbol]
                    current_pnl = p.pnl_pct(price)
                    pos_info = f" [HOLDING: {'LONG' if p.is_long else 'SHORT'} entry=${p.entry:,.2f} P&L={current_pnl:+.1f}%]"

                entry = (
                    f"{sym}: ${price:,.2f} ({change:+.1f}% 24h) | "
                    f"5m trend: {candle_trend:+.2f}% | vol_ratio: {vol_ratio:.1f}x | "
                    f"funding: {funding_rate:.4%} | high: ${high:,.2f} low: ${low:,.2f}"
                    f"{pos_info}"
                )
                data.append(entry)

            except Exception as e:
                continue

        return "\n".join(data)

    async def ask_claude(self, market_data: str):
        """Claude Opus 4.6에게 매매 판단 요청."""
        balance = await self.exchange.fetch_balance()
        equity = balance.get("total", {}).get("USDT", 0)
        free = balance.get("free", {}).get("USDT", 0)

        open_positions = "\n".join(
            f"  {'LONG' if p.is_long else 'SHORT'} {s.replace('/USDT:USDT','')} @ ${p.entry:,.2f} "
            f"P&L: {p.pnl_pct(0):+.1f}% amount: {p.amount}"
            for s, p in self.positions.items()
        ) or "  없음"

        # 최근 거래 성과
        recent_summary = ""
        if self.hourly_trades:
            w = sum(1 for t in self.hourly_trades if (t.get("pnl") or 0) > 0)
            l = len(self.hourly_trades) - w
            rpnl = sum(t.get("pnl", 0) or 0 for t in self.hourly_trades)
            recent_summary = f"\n최근 성과: {len(self.hourly_trades)}건 (W{w}/L{l}) P&L: ${rpnl:+.2f}"

        prompt = f"""지금 크립토 선물 시장을 보고 매수/매도할 종목을 골라줘.

## 내 상태
- 잔고: ${equity:.2f} USDT (사용가능: ${free:.2f})
- 오픈 포지션 ({len(self.positions)}개): 
{open_positions}
- 총 거래: {self.trades_count}건 (W{self.wins}/L{self.losses}) 총P&L: ${self.total_pnl:+.2f}{recent_summary}
- 최대 동시 포지션: {self.max_positions}개
- 사용가능 레버리지: 최대 20x

## 실시간 시장 데이터
{market_data}

## 판단 기준
- 5분 캔들 추세, 24h 변동, 거래량 비율, 펀딩비를 종합 분석
- funding > 0.05% + 가격 상승 = 롱 과밀 → SHORT 기회
- funding < -0.05% + 가격 하락 = 숏 과밀 → LONG 기회  
- vol_ratio > 1.5 = 거래량 급증, 추세 진짜
- [HOLDING] 표시된 종목은 이미 보유 중 → 새로 진입하지 마
- 잔고 부족하면 무리하지 마

## 응답 (JSON)
{{
  "market_view": "현재 시장 전체 흐름 (1-2문장)",
  "actions": [
    {{
      "action": "OPEN_LONG" 또는 "OPEN_SHORT" 또는 "CLOSE" 또는 "HOLD",
      "symbol": "BTC/USDT:USDT",
      "reason": "판단 근거 (구체적으로)",
      "confidence": 0.7,
      "leverage": 7,
      "sl_pct": 0.015,
      "tp_pcts": [0.03, 0.06, 0.12]
    }}
  ]
}}

⚠️ 수수료 절약 중요:
- 매 거래마다 수수료가 나감. 확실한 기회만 진입해.
- 소소한 이유로 포지션을 뒤집지 마. 추세가 확실히 반전됐을 때만 CLOSE.
- 이미 수익 중인 포지션은 최대한 오래 홀딩해. 급하게 익절하지 마.
- HOLD가 최선일 때가 많다. 억지로 거래하지 마.
- 진입은 확신 80% 이상일 때만. 애매하면 HOLD.

오픈 포지션이 -1.5% 이상 손실이고 추세 반대면 CLOSE.
기회가 확실하면 OPEN. 아니면 HOLD."""

        try:
            response = await asyncio.wait_for(
                self.claude.messages.create(
                    model="claude-opus-4-20250514",
                    system="You are an autonomous crypto futures trader AI. Respond ONLY in valid JSON. Be decisive.",
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.4,
                    max_tokens=2000,
                ),
                timeout=90,
            )
            content = response.content[0].text if response.content else ""
            # JSON 파싱
            import re
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                return json.loads(json_match.group())
            return json.loads(content)
        except Exception as e:
            log(f"❌ Claude 호출 실패: {e}")
            return None

    async def execute_ai_decision(self, decision: dict):
        """AI 결정을 실행."""
        market_view = decision.get("market_view", "")
        if market_view:
            log(f"🧠 AI 시장관: {market_view[:100]}")
            redis_log(f"🧠 시장: {market_view[:120]}")

        actions = decision.get("actions", [])
        for action in actions:
            act = action.get("action", "HOLD")
            symbol = action.get("symbol", "")
            reason = action.get("reason", "")
            confidence = action.get("confidence", 0.5)
            sym = symbol.replace("/USDT:USDT", "")

            if act == "HOLD":
                log(f"  ⏸️ {sym}: HOLD - {reason[:60]}")
                continue

            if act == "CLOSE":
                if symbol in self.positions:
                    log(f"  🔄 AI가 {sym} 청산 결정: {reason[:60]}")
                    redis_log(f"🔄 AI 청산 결정: {sym} - {reason[:60]}")
                    await self.close_position(symbol, f"AI: {reason[:30]}")
                continue

            if act in ("OPEN_LONG", "OPEN_SHORT"):
                if symbol in self.positions:
                    continue
                if len(self.positions) >= self.max_positions:
                    log(f"  ⚠️ 최대 포지션({self.max_positions})개 도달, {sym} 스킵")
                    continue
                if symbol in self.cooldown_until and time.time() < self.cooldown_until[symbol]:
                    continue

                direction = "buy" if act == "OPEN_LONG" else "sell"
                leverage = min(action.get("leverage", 10), 20)
                sl_pct = action.get("sl_pct", 0.015)
                tp_pcts = action.get("tp_pcts", [0.03, 0.06, 0.12])

                dir_kr = "🟢 LONG" if direction == "buy" else "🔴 SHORT"
                log(f"  {dir_kr} {sym} (신뢰도 {confidence:.0%}): {reason[:60]}")
                redis_log(f"{dir_kr} AI결정: {sym} - {reason[:80]}")

                await self.open_position(symbol, direction, leverage, sl_pct, tp_pcts)

    async def open_position(self, symbol, direction, leverage, sl_pct, tp_pcts):
        """포지션 진입."""
        balance = await self.exchange.fetch_balance()
        free = balance.get("free", {}).get("USDT", 0)
        sym = symbol.replace("/USDT:USDT", "")

        use_pct = 0.35
        notional = free * use_pct * leverage
        if notional < 110:
            notional = max(110, free * 0.80 * leverage)
        if notional / leverage > free:
            log(f"  ❌ {sym} 잔고 부족")
            return

        try:
            ticker = await self.exchange.fetch_ticker(symbol)
            price = ticker.get("last", 0)
            if price <= 0:
                return

            amount = notional / price
            if "BTC" in symbol:
                amount = round(max(amount, 0.002), 3)
            elif "ETH" in symbol:
                amount = round(max(amount, 0.01), 2)
            elif "DOGE" in symbol:
                amount = round(max(amount, 10), 0)
            else:
                amount = round(max(amount, 0.1), 1)

            if amount * price < 100:
                log(f"  ❌ {sym} 최소주문 미달")
                return

            if direction == "buy":
                sl = price * (1 - sl_pct)
                tps = [price * (1 + tp) for tp in tp_pcts]
            else:
                sl = price * (1 + sl_pct)
                tps = [price * (1 - tp) for tp in tp_pcts]

            await self.exchange.set_leverage(leverage, symbol)
            order = await self.exchange.create_order(
                symbol=symbol, type="market", side=direction, amount=amount,
            )
            filled = order.get("average", price)
            order_id = order.get("id", "")

            # SL 주문
            sl_side = "sell" if direction == "buy" else "buy"
            try:
                await self.exchange.create_order(
                    symbol=symbol, type="stop_market", side=sl_side,
                    amount=amount, params={"stopPrice": round(sl, 2)},
                )
            except Exception:
                pass

            side = "long" if direction == "buy" else "short"
            pos = Position(symbol, side, filled, amount, leverage, sl, tps)
            pos.order_id = order_id
            self.positions[symbol] = pos

            dir_kr = "🟢 LONG" if direction == "buy" else "🔴 SHORT"
            log(f"  ✅ {dir_kr} {sym} @ ${filled:,.2f} | x{amount} | 레버{leverage}x | SL ${sl:,.2f}")
            redis_log(f"✅ 체결: {dir_kr} {sym} @ ${filled:,.2f} {leverage}x")
            self._save_trade(pos, "OPEN")

        except Exception as e:
            log(f"  ❌ {sym} 주문 실패: {e}")

    async def close_position(self, symbol, reason="manual"):
        pos = self.positions.get(symbol)
        if not pos:
            return
        sym = symbol.replace("/USDT:USDT", "")
        close_side = "sell" if pos.is_long else "buy"
        try:
            try:
                orders = await self.exchange.fetch_open_orders(symbol)
                for o in orders:
                    await self.exchange.cancel_order(o["id"], symbol)
            except Exception:
                pass

            order = await self.exchange.create_order(
                symbol=symbol, type="market", side=close_side,
                amount=pos.amount, params={"reduceOnly": True},
            )
            exit_price = order.get("average", 0)
            pnl_pct = pos.pnl_pct(exit_price)
            pnl_usd = pos.pnl_usd(exit_price)
            self.total_pnl += pnl_usd
            self.trades_count += 1

            if pnl_usd > 0:
                self.wins += 1
                emoji = "🎯"
            else:
                self.losses += 1
                emoji = "🛑"
                self.cooldown_until[symbol] = time.time() + 120

            log(f"  {emoji} {sym} 청산 P&L: {pnl_pct:+.2f}% (${pnl_usd:+.2f}) [{reason}]")
            redis_log(f"{emoji} 청산: {sym} {pnl_pct:+.2f}% (${pnl_usd:+.2f}) [{reason}]")
            self._save_trade(pos, "CLOSED", exit_price, pnl_usd, pnl_pct, reason)
            self.hourly_trades.append({
                "symbol": symbol, "pnl": pnl_usd, "pnl_pct": pnl_pct,
                "exit_reason": reason, "closed_at": time.time(),
            })
            del self.positions[symbol]
        except Exception as e:
            log(f"  ❌ {sym} 청산 실패: {e}")

    async def partial_close(self, symbol, ratio, reason):
        pos = self.positions.get(symbol)
        if not pos:
            return
        sym = symbol.replace("/USDT:USDT", "")
        close_amount = pos.amount * ratio
        close_side = "sell" if pos.is_long else "buy"
        if "BTC" in symbol:
            close_amount = round(max(close_amount, 0.001), 3)
        elif "DOGE" in symbol:
            close_amount = round(max(close_amount, 1), 0)
        else:
            close_amount = round(max(close_amount, 0.1 if "SOL" in symbol or "AVAX" in symbol else 0.01), 2)
        close_amount = min(close_amount, pos.amount)
        try:
            order = await self.exchange.create_order(
                symbol=symbol, type="market", side=close_side,
                amount=close_amount, params={"reduceOnly": True},
            )
            exit_price = order.get("average", 0)
            pnl_pct = pos.pnl_pct(exit_price)
            pos.amount = round(pos.amount - close_amount, 4)
            pnl_usd = pnl_pct / 100 * pos.entry * close_amount * pos.leverage
            self.total_pnl += pnl_usd
            log(f"  🎯 {sym} 부분청산 {ratio:.0%} P&L {pnl_pct:+.1f}% | 잔량: {pos.amount}")
            if pos.amount <= 0.0001:
                self.wins += 1
                self.trades_count += 1
                del self.positions[symbol]
        except Exception as e:
            log(f"  ⚠️ {sym} 부분청산 실패: {e}")

    async def check_positions(self):
        for symbol in list(self.positions.keys()):
            pos = self.positions.get(symbol)
            if not pos:
                continue
            sym = symbol.replace("/USDT:USDT", "")
            try:
                ticker = await self.exchange.fetch_ticker(symbol)
                current = ticker.get("last", 0)
                if current <= 0:
                    continue
                pnl = pos.pnl_pct(current)
                pnl_usd = pos.pnl_usd(current)
                color = "\033[92m" if pnl >= 0 else "\033[91m"
                reset = "\033[0m"
                d = "L" if pos.is_long else "S"
                ts_str = f" TS:${pos.trailing_stop:,.0f}" if pos.trailing_stop else ""
                log(f"{d} {sym} ${current:,.2f} | {color}{pnl:+.2f}% (${pnl_usd:+.1f}){reset}{ts_str}")

                # SL
                sl_price = pos.trailing_stop or pos.sl
                if (pos.is_long and current <= sl_price) or (not pos.is_long and current >= sl_price):
                    await self.close_position(symbol, "TRAILING_SL" if pos.trailing_stop else "SL")
                    continue

                # TP
                tp_ratios = [0.30, 0.35, 1.0]
                for i, tp in enumerate(pos.tp_levels):
                    if pos.tp_hit[i]:
                        continue
                    if (pos.is_long and current >= tp) or (not pos.is_long and current <= tp):
                        pos.tp_hit[i] = True
                        if i < 2:
                            await self.partial_close(symbol, tp_ratios[i], f"TP{i+1}")
                        else:
                            await self.close_position(symbol, "TP3")
                        break

                # 트레일링
                if pnl > pos.peak_pnl:
                    pos.peak_pnl = pnl
                if pnl >= 2.0:
                    lock = pnl * 0.55
                    if pos.is_long:
                        new_ts = pos.entry * (1 + lock / 100)
                    else:
                        new_ts = pos.entry * (1 - lock / 100)
                    if pos.trailing_stop is None:
                        pos.trailing_stop = new_ts
                        log(f"  🔒 {sym} 트레일링 @ ${new_ts:,.2f}")
                    elif (pos.is_long and new_ts > pos.trailing_stop) or (not pos.is_long and new_ts < pos.trailing_stop):
                        pos.trailing_stop = new_ts
            except Exception:
                pass

    def _save_trade(self, pos, status, exit_price=None, pnl=None, pnl_pct=None, reason=None):
        try:
            import redis
            r = redis.Redis()
            trade = {
                "symbol": pos.symbol, "direction": "LONG" if pos.is_long else "SHORT",
                "entry_price": pos.entry, "exit_price": exit_price,
                "quantity": pos.amount, "leverage": pos.leverage,
                "pnl": round(pnl, 2) if pnl else None,
                "pnl_pct": round(pnl_pct, 2) if pnl_pct else None,
                "status": status, "order_id": pos.order_id,
                "stop_loss": pos.sl,
                "entry_time": datetime.fromtimestamp(pos.opened_at, tz=KST).strftime("%Y-%m-%d %H:%M:%S"),
                "exit_time": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S") if status == "CLOSED" else None,
                "exit_reason": reason,
            }
            r.set(f"trade:{pos.symbol}:{pos.order_id}", json.dumps(trade, default=str), ex=604800)
        except Exception:
            pass

    async def run(self):
        await self.init()
        cycle = 0
        AI_INTERVAL = 20  # 20 × 30초 = 10분

        log("🧠 AI Autonomous Trader 시작!")
        log(f"  Claude Opus 4.6이 3분마다 직접 판단")
        log(f"  종목: {len(self.WATCHLIST)}개 | 최대 포지션: {self.max_positions}개")
        log(f"  30초마다 포지션 체크, 3분마다 AI 분석\n")
        redis_log("🧠 AI 자율 트레이더 시작 | Claude Opus 4.6 | 3분 주기")

        while True:
            try:
                cycle += 1

                # 포지션 체크 (30초마다)
                if self.positions:
                    await self.check_positions()

                # AI 분석 + 실행 (3분마다)
                if cycle % AI_INTERVAL == 1:
                    log(f"\n{'─'*40}")
                    log(f"🧠 AI 분석 시작 ({len(self.WATCHLIST)}종목 스캔)")
                    redis_log("🧠 AI 분석 시작...")

                    market_data = await self.gather_market_data()
                    decision = await self.ask_claude(market_data)

                    if decision:
                        await self.execute_ai_decision(decision)
                        self._update_analysis_redis(decision)

                        # 상세 AI 판단 로그
                        actions = decision.get("actions", [])
                        for a in actions:
                            act = a.get("action", "")
                            sym = a.get("symbol", "").replace("/USDT:USDT", "")
                            reason = a.get("reason", "")
                            conf = a.get("confidence", 0)
                            redis_log(f"🧠 AI결정: {act} {sym} (신뢰{conf:.0%}) - {reason[:100]}")
                    else:
                        log("  ⚠️ AI 응답 없음, 다음 사이클 대기")
                        redis_log("⚠️ AI 응답 없음")

                    log(f"{'─'*40}\n")

                # 매 시간 성과 리포트 (120 × 30초 = 60분)
                if cycle % 120 == 0:
                    balance = await self.exchange.fetch_balance()
                    equity = balance.get("total", {}).get("USDT", 0)
                    roi = (equity - self.start_equity) / self.start_equity * 100 if self.start_equity > 0 else 0
                    log(f"📊 시간 리포트: ROI {roi:+.2f}% | ${equity:.2f} | W{self.wins}/L{self.losses} | 총P&L ${self.total_pnl:+.2f}")
                    redis_log(f"📊 시간 리포트: ROI {roi:+.2f}% | W{self.wins}/L{self.losses}")
                    # 오래된 거래 정리
                    self.hourly_trades = [t for t in self.hourly_trades if t.get("closed_at", 0) > time.time() - 3600]

                # 5분마다 짧은 상태
                if cycle % 10 == 0 and cycle % AI_INTERVAL != 1:
                    pos_str = ", ".join(
                        f"{'L' if p.is_long else 'S'} {s.replace('/USDT:USDT','')}"
                        for s, p in self.positions.items()
                    ) or "없음"
                    log(f"📈 W{self.wins}/L{self.losses} P&L ${self.total_pnl:+.2f} | 포지션: {pos_str}")

                await asyncio.sleep(30)

            except asyncio.CancelledError:
                break
            except Exception as e:
                log(f"❌ 오류: {e}")
                await asyncio.sleep(30)

        for s in list(self.positions.keys()):
            await self.close_position(s, "SHUTDOWN")

    def _update_analysis_redis(self, decision):
        try:
            import redis
            r = redis.Redis()
            actions = decision.get("actions", [])

            # 모든 액션을 추천 카드로 변환 (HOLD 포함)
            recs = []
            for a in actions:
                act = a.get("action", "HOLD")
                symbol = a.get("symbol", "")
                direction = "LONG" if "LONG" in act else ("SHORT" if "SHORT" in act else "HOLD")

                # 현재 포지션에서 가격 정보 가져오기
                entry = 0
                sl = 0
                tps = [0, 0, 0]
                if symbol in self.positions:
                    p = self.positions[symbol]
                    entry = p.entry
                    sl = p.sl
                    tps = p.tp_levels

                recs.append({
                    "symbol": symbol,
                    "direction": direction if direction != "HOLD" else (
                        "CLOSE" if act == "CLOSE" else "분석만"
                    ),
                    "confidence": a.get("confidence", 0.5),
                    "reasoning": a.get("reason", ""),
                    "counter_argument": f"액션: {act}",
                    "leverage": a.get("leverage", 7),
                    "entry_price": entry,
                    "stop_loss": sl,
                    "take_profit": tps if any(tps) else [0, 0, 0],
                    "position_size_pct": 0.03,
                    "risk_reward_ratio": 2.0,
                    "sector": "", "expected_value": 0,
                    "rank": len(recs) + 1,
                })

            # 현재 오픈 포지션 정보도 추가
            pos_summary = []
            for s, p in self.positions.items():
                sym = s.replace("/USDT:USDT", "")
                d = "LONG" if p.is_long else "SHORT"
                pos_summary.append(f"{d} {sym} @ ${p.entry:,.2f}")

            balance_info = f"잔고 ~${self.start_equity:.0f}"
            analysis = {
                "timestamp": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "ai_autonomous",
                "candidates_count": len(self.WATCHLIST),
                "recommendations_count": len(recs),
                "recommendations": recs,
                "message": (
                    f"AI 자율 분석 | {len(actions)}개 판단 | "
                    f"W{self.wins}/L{self.losses} | P&L ${self.total_pnl:+.2f} | "
                    f"포지션: {', '.join(pos_summary) if pos_summary else '없음'}"
                ),
                "market_assessment": decision.get("market_view", ""),
                "risk_notes": (
                    f"총 P&L: ${self.total_pnl:+.2f} | "
                    f"거래 {self.trades_count}건 | "
                    f"포지션 {len(self.positions)}/{self.max_positions}개"
                ),
            }
            r.set("brain:latest_analysis", json.dumps(analysis, default=str), ex=3600)
        except Exception:
            pass


async def main():
    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_SECRET", "")
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    if not anthropic_key:
        print("❌ ANTHROPIC_API_KEY 없음", flush=True)
        return

    print("=" * 55, flush=True)
    print("  🧠 Alpha Predator - AI Autonomous Trader", flush=True)
    print("  Engine: Claude Opus 4.6 (직접 판단)", flush=True)
    print(f"  거래소: Binance {'Testnet' if testnet else 'MAINNET'}", flush=True)
    print("=" * 55, flush=True)

    options = {
        "apiKey": api_key, "secret": secret,
        "enableRateLimit": True,
        "options": {"defaultType": "swap", "adjustForTimeDifference": True},
    }
    if testnet:
        options["options"]["sandboxMode"] = True

    exchange = ccxtpro.binance(options)
    claude = anthropic.AsyncAnthropic(api_key=anthropic_key)

    try:
        await exchange.load_markets()
        trader = AITrader(exchange, claude)
        await trader.run()
    except KeyboardInterrupt:
        print("\n  ⏹️ 종료", flush=True)
    except Exception as e:
        print(f"\n  ❌ 오류: {e}", flush=True)
        import traceback
        traceback.print_exc()
    finally:
        await exchange.close()

if __name__ == "__main__":
    asyncio.run(main())
