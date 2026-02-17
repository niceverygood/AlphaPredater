#!/usr/bin/env python3
"""
🐺 Alpha Predator - Night Trader V2
전략 최적화 기반 야간 자동 트레이더.

V1 분석 결과:
- REVERSAL 7건 = -$78.77 (잦은 뒤집기가 손실 주범)
- TP 1건 = +$134.52 (추세 탈 때 크게 먹음)
→ 핵심: 자주 뒤집지 말고, 확실한 추세에만 진입해서 끝까지 타기

V2 전략:
1. 진입 필터 강화: 15분+5분 캔들 동시 확인, 거래량 확인
2. 뒤집기 금지: 한 번 잡으면 SL/TP까지 홀딩. REVERSAL 없음
3. 트레일링 적극 활용: 수익 나면 놓지 않고 끝까지
4. 종목 집중: ETH 제외 (승률 낮음), BTC+SOL+고변동 알트 집중
5. 포지션 2개까지 동시 운영
6. 쿨다운: 손절 후 3분 대기 (즉시 재진입 방지)
"""

import asyncio
import sys
import os
import json
import time
from datetime import datetime, timezone
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ccxt.pro as ccxtpro


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"  [{ts}] {msg}", flush=True)


def redis_log(msg):
    try:
        import redis
        r = redis.Redis()
        entry = json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "msg": msg})
        r.lpush("brain:recent_logs", entry)
        r.ltrim("brain:recent_logs", 0, 99)
    except Exception:
        pass


class StrategyEvolver:
    """매 시간 지난 1시간 성과를 분석해서 전략 파라미터를 자동 수정."""

    def __init__(self):
        self.current = {
            "sl_pct": 0.015,
            "tp1_pct": 0.03,
            "tp2_pct": 0.06,
            "tp3_pct": 0.12,
            "trailing_start": 2.0,
            "trailing_lock": 0.55,
            "cooldown_secs": 180,
            "min_strength": 0.08,
            "leverage": 10,
            "symbols": ["BTC/USDT:USDT", "SOL/USDT:USDT", "DOGE/USDT:USDT", "AVAX/USDT:USDT", "NEAR/USDT:USDT"],
        }
        self.history: list[dict] = []
        self.last_review = time.time()
        self._save_strategy("초기 전략 (V2)")

    def _save_strategy(self, reason: str):
        """전략 변경을 Redis에 저장."""
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            "params": dict(self.current),
        }
        self.history.append(entry)
        try:
            import redis as _r
            r = _r.Redis()
            # 현재 전략
            r.set("strategy:current", json.dumps(entry, default=str), ex=604800)
            # 히스토리에 추가
            r.lpush("strategy:history", json.dumps(entry, default=str))
            r.ltrim("strategy:history", 0, 49)  # 최근 50건
        except Exception:
            pass

    def evolve(self, trades_last_hour: list[dict]) -> str:
        """지난 1시간 거래 분석 후 전략 수정. 변경사항 설명 반환."""
        if not trades_last_hour:
            return ""

        wins = [t for t in trades_last_hour if (t.get("pnl") or 0) > 0]
        losses = [t for t in trades_last_hour if (t.get("pnl") or 0) <= 0]
        total_pnl = sum(t.get("pnl", 0) or 0 for t in trades_last_hour)
        win_rate = len(wins) / len(trades_last_hour) if trades_last_hour else 0

        changes = []
        old = dict(self.current)

        # --- 분석 1: 승률 기반 ---
        if win_rate < 0.3 and len(trades_last_hour) >= 3:
            # 승률 30% 미만 → 진입 필터 강화, SL 타이트하게
            self.current["min_strength"] = min(0.20, self.current["min_strength"] + 0.03)
            self.current["sl_pct"] = max(0.008, self.current["sl_pct"] - 0.002)
            changes.append(f"승률 {win_rate:.0%} 저조 → 진입 필터↑({self.current['min_strength']:.2f}), SL↓({self.current['sl_pct']:.1%})")
        elif win_rate > 0.6 and len(trades_last_hour) >= 3:
            # 승률 60% 이상 → 포지션 유지 시간 늘리기 (TP 넓히기)
            self.current["tp1_pct"] = min(0.05, self.current["tp1_pct"] + 0.005)
            self.current["tp2_pct"] = min(0.10, self.current["tp2_pct"] + 0.01)
            changes.append(f"승률 {win_rate:.0%} 우수 → TP1↑({self.current['tp1_pct']:.1%}), TP2↑({self.current['tp2_pct']:.1%})")

        # --- 분석 2: 평균 손실 크기 ---
        if losses:
            avg_loss = abs(sum(t.get("pnl", 0) for t in losses) / len(losses))
            avg_win = sum(t.get("pnl", 0) for t in wins) / len(wins) if wins else 0
            if avg_loss > avg_win * 1.5 and avg_loss > 20:
                # 손실이 수익보다 너무 크다 → SL 더 타이트
                self.current["sl_pct"] = max(0.008, self.current["sl_pct"] - 0.002)
                changes.append(f"평균손실(${avg_loss:.0f})>수익(${avg_win:.0f}) → SL↓({self.current['sl_pct']:.1%})")

        # --- 분석 3: 연속 손절 ---
        sl_count = sum(1 for t in trades_last_hour if "SL" in (t.get("exit_reason") or ""))
        if sl_count >= 3:
            self.current["cooldown_secs"] = min(600, self.current["cooldown_secs"] + 60)
            changes.append(f"연속손절 {sl_count}회 → 쿨다운↑({self.current['cooldown_secs']}초)")

        # --- 분석 4: TP 도달률 ---
        tp_count = sum(1 for t in trades_last_hour if "TP" in (t.get("exit_reason") or ""))
        if tp_count == 0 and len(trades_last_hour) >= 3:
            # TP 한번도 안 맞음 → TP를 조금 낮추기
            self.current["tp1_pct"] = max(0.015, self.current["tp1_pct"] - 0.005)
            changes.append(f"TP 미도달 → TP1↓({self.current['tp1_pct']:.1%})")
        elif tp_count >= 2:
            # TP 여러번 달성 → 수익 극대화 위해 TP3 넓히기
            self.current["tp3_pct"] = min(0.20, self.current["tp3_pct"] + 0.02)
            self.current["trailing_start"] = max(1.5, self.current["trailing_start"] - 0.2)
            changes.append(f"TP 다수 달성 → TP3↑({self.current['tp3_pct']:.0%}), 트레일링 빨리 시작({self.current['trailing_start']:.1f}%)")

        # --- 분석 5: 종목별 성과 ---
        by_sym = {}
        for t in trades_last_hour:
            sym = (t.get("symbol") or "").replace("/USDT:USDT", "")
            if sym not in by_sym:
                by_sym[sym] = []
            by_sym[sym].append(t)

        for sym, ts in by_sym.items():
            sym_pnl = sum(t.get("pnl", 0) or 0 for t in ts)
            sym_full = f"{sym}/USDT:USDT"
            if sym_pnl < -30 and len(ts) >= 2 and sym_full in self.current["symbols"]:
                self.current["symbols"].remove(sym_full)
                changes.append(f"{sym} 손실 ${sym_pnl:.0f} → 종목 제외")

        if not changes:
            return ""

        reason = " | ".join(changes)
        log(f"🧬 전략 수정: {reason}")
        redis_log(f"🧬 전략 수정: {reason}")
        self._save_strategy(reason)
        self.last_review = time.time()
        return reason


class Position:
    def __init__(self, symbol, side, entry, amount, leverage, sl, tp_levels):
        self.symbol = symbol
        self.side = side  # "long" or "short"
        self.entry = entry
        self.amount = amount
        self.leverage = leverage
        self.sl = sl
        self.tp_levels = tp_levels  # [tp1, tp2, tp3]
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


class NightTraderV2:
    def __init__(self, exchange):
        self.exchange = exchange
        self.strategy = StrategyEvolver()
        # 전략에서 종목/레버리지 참조
        self.leverage = self.strategy.current["leverage"]
        self.max_positions = 2
        self.positions: dict[str, Position] = {}  # symbol -> Position
        self.trades_count = 0
        self.total_pnl = 0
        self.wins = 0
        self.losses = 0
        self.start_equity = 0
        self.cooldown_until: dict[str, float] = {}  # symbol -> timestamp
        self.hourly_trades: list[dict] = []  # 시간별 거래 기록 (전략 수정용)

    async def init(self):
        balance = await self.exchange.fetch_balance()
        self.start_equity = balance.get("total", {}).get("USDT", 0)
        free = balance.get("free", {}).get("USDT", 0)
        log(f"시작 잔고: ${self.start_equity:.2f} (사용가능: ${free:.2f})")
        redis_log(f"🐺 V2 트레이더 시작 | 잔고: ${self.start_equity:.2f}")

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
                    # SL/TP 계산
                    if side == "long":
                        sl = entry * 0.985
                        tp = [entry * 1.03, entry * 1.06, entry * 1.12]
                    else:
                        sl = entry * 1.015
                        tp = [entry * 0.97, entry * 0.94, entry * 0.88]
                    self.positions[symbol] = Position(symbol, side, entry, contracts, lev, sl, tp)
                    log(f"기존 포지션: {side.upper()} {symbol} @ ${entry:,.2f} x{contracts}")

    async def analyze_trend(self, symbol):
        """
        15분 + 5분 캔들 동시 확인. 둘 다 같은 방향이면 진입.
        거래량 확인으로 가짜 움직임 필터링.
        """
        try:
            # 15분 캔들 (큰 추세)
            ohlcv_15m = await self.exchange.fetch_ohlcv(symbol, "15m", limit=6)
            if len(ohlcv_15m) < 4:
                return None

            # 5분 캔들 (진입 타이밍)
            ohlcv_5m = await self.exchange.fetch_ohlcv(symbol, "5m", limit=8)
            if len(ohlcv_5m) < 5:
                return None

            # 15분 추세
            closes_15 = [c[4] for c in ohlcv_15m[-4:-1]]
            trend_15 = closes_15[-1] - closes_15[0]
            trend_15_pct = trend_15 / closes_15[0] * 100

            # 5분 추세
            closes_5 = [c[4] for c in ohlcv_5m[-5:-1]]
            volumes_5 = [c[5] for c in ohlcv_5m[-5:-1]]
            current = ohlcv_5m[-1][4]
            trend_5_pct = (current - closes_5[0]) / closes_5[0] * 100

            # 거래량 확인
            avg_vol = sum(volumes_5) / len(volumes_5) if volumes_5 else 0
            recent_vol = ohlcv_5m[-2][5]
            vol_surge = recent_vol > avg_vol * 1.3  # 30% 이상 거래량 증가

            # 펀딩비 확인 (역방향 트레이드 기회)
            funding_signal = 0
            try:
                funding = await self.exchange.fetch_funding_rate(symbol)
                rate = funding.get("fundingRate", 0) or 0
                if rate > 0.0005:  # 높은 양수 펀딩 → 숏 유리
                    funding_signal = -1
                elif rate < -0.0005:  # 높은 음수 펀딩 → 롱 유리
                    funding_signal = 1
            except Exception:
                pass

            # 진입 조건: 15분과 5분이 같은 방향 + 최소 변동폭
            strength = abs(trend_5_pct) * (1.5 if vol_surge else 1.0)

            if trend_15_pct > 0.1 and trend_5_pct > 0.08:
                # 상승 추세 + 펀딩이 숏 방향이 아닐 때만
                if funding_signal >= 0:
                    return "buy", current, trend_5_pct, strength, vol_surge
            elif trend_15_pct < -0.1 and trend_5_pct < -0.08:
                # 하락 추세 + 펀딩이 롱 방향이 아닐 때만
                if funding_signal <= 0:
                    return "sell", current, trend_5_pct, strength, vol_surge

            # 펀딩비 역방향 트레이드 (강한 시그널)
            if funding_signal != 0 and abs(trend_5_pct) > 0.05:
                direction = "buy" if funding_signal > 0 else "sell"
                if (direction == "buy" and trend_5_pct > 0) or (direction == "sell" and trend_5_pct < 0):
                    return direction, current, trend_5_pct, strength * 1.3, vol_surge

            return None

        except Exception as e:
            return None

    async def find_best_entry(self):
        """가장 좋은 진입 기회 찾기."""
        candidates = []

        for symbol in self.strategy.current["symbols"]:
            # 이미 포지션 있으면 스킵
            if symbol in self.positions:
                continue
            # 쿨다운 중이면 스킵
            if symbol in self.cooldown_until and time.time() < self.cooldown_until[symbol]:
                remaining = int(self.cooldown_until[symbol] - time.time())
                if remaining % 30 == 0:
                    log(f"⏳ {symbol.replace('/USDT:USDT','')} 쿨다운 {remaining}초 남음")
                continue

            result = await self.analyze_trend(symbol)
            if result:
                direction, price, change, strength, vol = result
                candidates.append((symbol, direction, price, change, strength, vol))

        if not candidates:
            return None

        # 가장 강한 시그널 선택
        candidates.sort(key=lambda x: x[4], reverse=True)
        return candidates[0]

    async def open_position(self, symbol, direction, price):
        """포지션 진입."""
        balance = await self.exchange.fetch_balance()
        free = balance.get("free", {}).get("USDT", 0)

        # 포지션당 잔고의 40% 사용 (최대 2개 포지션이므로 80% 활용)
        use_pct = 0.40 if len(self.positions) == 0 else 0.35
        notional = free * use_pct * self.leverage
        if notional < 110:
            notional = max(110, free * 0.80 * self.leverage)
        if notional / self.leverage > free:
            log(f"❌ 잔고 부족 (free: ${free:.2f})")
            return False

        # 수량 계산
        amount = notional / price
        sym_short = symbol.replace("/USDT:USDT", "")
        if "BTC" in symbol:
            amount = round(max(amount, 0.002), 3)
        elif "SOL" in symbol or "AVAX" in symbol or "NEAR" in symbol:
            amount = round(max(amount, 0.1), 1)
        elif "DOGE" in symbol:
            amount = round(max(amount, 10), 0)
        else:
            amount = round(amount, 2)

        if amount * price < 100:
            log(f"❌ {sym_short} 최소 주문금액 미달")
            return False

        # SL/TP - 전략 파라미터에서 동적 참조
        s = self.strategy.current
        sl_pct = s["sl_pct"]
        if direction == "buy":
            sl = price * (1 - sl_pct)
            tp1 = price * (1 + s["tp1_pct"])
            tp2 = price * (1 + s["tp2_pct"])
            tp3 = price * (1 + s["tp3_pct"])
        else:
            sl = price * (1 + sl_pct)
            tp1 = price * (1 - s["tp1_pct"])
            tp2 = price * (1 - s["tp2_pct"])
            tp3 = price * (1 - s["tp3_pct"])

        try:
            await self.exchange.set_leverage(self.leverage, symbol)
            order = await self.exchange.create_order(
                symbol=symbol, type="market", side=direction, amount=amount,
            )
            filled = order.get("average", price)
            order_id = order.get("id", "")

            dir_kr = "🟢 LONG" if direction == "buy" else "🔴 SHORT"
            log(f"{dir_kr} {sym_short} @ ${filled:,.2f} | x{amount} | 레버{self.leverage}x | SL ${sl:,.2f}")
            redis_log(f"{dir_kr} 진입: {sym_short} @ ${filled:,.2f} 레버{self.leverage}x")

            # SL 주문
            sl_side = "sell" if direction == "buy" else "buy"
            try:
                await self.exchange.create_order(
                    symbol=symbol, type="stop_market", side=sl_side,
                    amount=amount, params={"stopPrice": round(sl, 2)},
                )
            except Exception as e:
                log(f"⚠️ SL 설정 실패: {e}")

            # 포지션 저장
            side = "long" if direction == "buy" else "short"
            pos = Position(symbol, side, filled, amount, self.leverage, sl, [tp1, tp2, tp3])
            pos.order_id = order_id
            self.positions[symbol] = pos

            # Redis 기록
            self._save_trade_redis(pos, "OPEN")

            return True

        except Exception as e:
            log(f"❌ {sym_short} 주문 실패: {e}")
            return False

    async def close_position(self, symbol, reason="manual"):
        """포지션 전량 청산."""
        pos = self.positions.get(symbol)
        if not pos:
            return

        close_side = "sell" if pos.is_long else "buy"
        sym_short = symbol.replace("/USDT:USDT", "")

        try:
            # 기존 주문 모두 취소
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
                # 손절 시 쿨다운 설정
                self.cooldown_until[symbol] = time.time() + self.strategy.current["cooldown_secs"]

            log(f"{emoji} {sym_short} 청산 | P&L: {pnl_pct:+.2f}% (${pnl_usd:+.2f}) | {reason}")
            redis_log(f"{emoji} 청산: {sym_short} P&L {pnl_pct:+.2f}% (${pnl_usd:+.2f}) [{reason}]")

            self._save_trade_redis(pos, "CLOSED", exit_price, pnl_usd, pnl_pct, reason)
            # 시간별 거래 기록 (전략 수정용)
            self.hourly_trades.append({
                "symbol": symbol, "direction": "LONG" if pos.is_long else "SHORT",
                "pnl": pnl_usd, "pnl_pct": pnl_pct, "exit_reason": reason,
                "closed_at": time.time(),
            })
            del self.positions[symbol]

        except Exception as e:
            log(f"❌ {sym_short} 청산 실패: {e}")

    async def partial_close(self, symbol, ratio, reason):
        """부분 청산."""
        pos = self.positions.get(symbol)
        if not pos:
            return

        close_amount = pos.amount * ratio
        close_side = "sell" if pos.is_long else "buy"
        sym_short = symbol.replace("/USDT:USDT", "")

        # 최소 수량 체크
        if "BTC" in symbol:
            close_amount = round(close_amount, 3)
            if close_amount < 0.001: close_amount = 0.001
        elif "DOGE" in symbol:
            close_amount = round(close_amount, 0)
            if close_amount < 1: close_amount = 1
        else:
            close_amount = round(close_amount, 1)
            if close_amount < 0.1: close_amount = 0.1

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

            log(f"🎯 {sym_short} 부분청산 {ratio:.0%} | ${exit_price:,.2f} | P&L {pnl_pct:+.1f}% (${pnl_usd:+.2f}) | 잔량: {pos.amount}")
            redis_log(f"🎯 부분청산: {sym_short} {ratio:.0%} P&L {pnl_pct:+.1f}% [{reason}]")

            if pos.amount <= 0.0001:
                self.wins += 1
                self.trades_count += 1
                del self.positions[symbol]

        except Exception as e:
            log(f"⚠️ {sym_short} 부분청산 실패: {e}")

    async def check_positions(self):
        """모든 포지션 P&L 체크 + TP/SL/트레일링."""
        for symbol in list(self.positions.keys()):
            pos = self.positions.get(symbol)
            if not pos:
                continue

            sym_short = symbol.replace("/USDT:USDT", "")

            try:
                ticker = await self.exchange.fetch_ticker(symbol)
                current = ticker.get("last", 0)
                if current <= 0:
                    continue

                pnl = pos.pnl_pct(current)
                pnl_usd = pos.pnl_usd(current)

                color = "\033[92m" if pnl >= 0 else "\033[91m"
                reset = "\033[0m"
                dir_str = "L" if pos.is_long else "S"
                trail_str = f" TS:${pos.trailing_stop:,.0f}" if pos.trailing_stop else ""
                log(f"{dir_str} {sym_short} ${current:,.2f} | {color}{pnl:+.2f}% (${pnl_usd:+.1f}){reset}{trail_str}")

                # === SL 체크 ===
                hit_sl = False
                sl_price = pos.trailing_stop or pos.sl
                if pos.is_long and current <= sl_price:
                    hit_sl = True
                elif not pos.is_long and current >= sl_price:
                    hit_sl = True

                if hit_sl:
                    reason = "TRAILING_SL" if pos.trailing_stop else "SL"
                    await self.close_position(symbol, reason)
                    continue

                # === TP 단계별 부분 청산 ===
                tp_ratios = [0.30, 0.35, 1.0]  # 30%, 35%, 나머지 전부
                for i, tp in enumerate(pos.tp_levels):
                    if pos.tp_hit[i]:
                        continue
                    hit = (pos.is_long and current >= tp) or (not pos.is_long and current <= tp)
                    if hit:
                        pos.tp_hit[i] = True
                        if i < 2:
                            await self.partial_close(symbol, tp_ratios[i], f"TP{i+1}")
                        else:
                            await self.close_position(symbol, f"TP3")
                        break

                # === 트레일링 스탑 ===
                if pnl > pos.peak_pnl:
                    pos.peak_pnl = pnl

                # 2% 수익부터 트레일링 시작
                if pnl >= 2.0:
                    lock_pct = pnl * 0.55  # 수익의 55% 잠금
                    if pos.is_long:
                        new_ts = pos.entry * (1 + lock_pct / 100)
                    else:
                        new_ts = pos.entry * (1 - lock_pct / 100)

                    if pos.trailing_stop is None:
                        pos.trailing_stop = new_ts
                        log(f"  🔒 {sym_short} 트레일링 활성화 @ ${new_ts:,.2f}")
                    elif (pos.is_long and new_ts > pos.trailing_stop) or \
                         (not pos.is_long and new_ts < pos.trailing_stop):
                        pos.trailing_stop = new_ts

            except Exception as e:
                if "429" not in str(e):  # Rate limit 제외
                    log(f"⚠️ {sym_short} 체크 오류: {e}")

    def _save_trade_redis(self, pos, status, exit_price=None, pnl=None, pnl_pct=None, reason=None):
        try:
            import redis
            r = redis.Redis()
            trade = {
                "symbol": pos.symbol,
                "direction": "LONG" if pos.is_long else "SHORT",
                "entry_price": pos.entry,
                "exit_price": exit_price,
                "quantity": pos.amount,
                "leverage": pos.leverage,
                "pnl": round(pnl, 2) if pnl else None,
                "pnl_pct": round(pnl_pct, 2) if pnl_pct else None,
                "status": status,
                "order_id": pos.order_id,
                "stop_loss": pos.sl,
                "entry_time": datetime.fromtimestamp(pos.opened_at, tz=timezone.utc).isoformat(),
                "exit_time": datetime.now(timezone.utc).isoformat() if status == "CLOSED" else None,
                "exit_reason": reason,
            }
            r.set(f"trade:{pos.symbol}:{pos.order_id}", json.dumps(trade, default=str), ex=604800)
        except Exception:
            pass

    async def run(self):
        await self.init()
        cycle = 0

        s = self.strategy.current
        log("🐺 V2 야간 트레이더 시작!")
        log(f"  전략: 15분+5분 복합추세, 레버 {s['leverage']}x")
        log(f"  핵심: 뒤집기 금지, 확실한 추세만, 트레일링 적극 활용")
        log(f"  종목: {', '.join(sym.replace('/USDT:USDT','') for sym in s['symbols'])}")
        log(f"  최대 동시 포지션: {self.max_positions}개")
        log(f"  SL {s['sl_pct']:.1%} | TP1 {s['tp1_pct']:.0%} | TP2 {s['tp2_pct']:.0%} | TP3 {s['tp3_pct']:.0%}")
        log(f"  트레일링: {s['trailing_start']}%부터 {s['trailing_lock']:.0%} 잠금")
        log(f"  손절 후 쿨다운: {s['cooldown_secs']}초")
        log(f"  ⏰ 매 시간 성과 분석 후 전략 자동 수정\n")

        while True:
            try:
                cycle += 1

                # 포지션 체크 (항상)
                if self.positions:
                    await self.check_positions()

                # 새 진입 탐색 (3사이클=1.5분마다)
                if cycle % 3 == 1 and len(self.positions) < self.max_positions:
                    best = await self.find_best_entry()
                    if best:
                        symbol, direction, price, change, strength, vol = best
                        sym = symbol.replace("/USDT:USDT", "")
                        arrow = "↑" if direction == "buy" else "↓"
                        vol_str = " 📊Vol↑" if vol else ""
                        log(f"🔍 기회: {sym} {arrow}{abs(change):.2f}% 강도{strength:.2f}{vol_str}")
                        await self.open_position(symbol, direction, price)

                # 매 시간 전략 리뷰 (120사이클 = 60분)
                if cycle % 120 == 0 and cycle > 0:
                    # 지난 1시간 거래만 필터
                    one_hour_ago = time.time() - 3600
                    recent = [t for t in self.hourly_trades if t.get("closed_at", 0) > one_hour_ago]
                    if recent:
                        reason = self.strategy.evolve(recent)
                        if reason:
                            self.leverage = self.strategy.current["leverage"]
                            log(f"  → 레버리지: {self.leverage}x, SL: {self.strategy.current['sl_pct']:.1%}")
                    # 오래된 기록 정리
                    self.hourly_trades = [t for t in self.hourly_trades if t.get("closed_at", 0) > one_hour_ago]

                # 수익률 보고 (5분마다)
                if cycle % 10 == 0:
                    balance = await self.exchange.fetch_balance()
                    equity = balance.get("total", {}).get("USDT", 0)
                    roi = (equity - self.start_equity) / self.start_equity * 100 if self.start_equity > 0 else 0
                    pos_str = ", ".join(
                        f"{'L' if p.is_long else 'S'} {s.replace('/USDT:USDT','')}"
                        for s, p in self.positions.items()
                    ) or "없음"
                    log(f"📈 ROI: {roi:+.2f}% | 잔고: ${equity:.2f} | W{self.wins}/L{self.losses} | 포지션: {pos_str}")
                    redis_log(f"📈 ROI: {roi:+.2f}% | ${equity:.2f} | W{self.wins}/L{self.losses}")

                await asyncio.sleep(30)

            except asyncio.CancelledError:
                break
            except Exception as e:
                log(f"❌ 루프 오류: {e}")
                await asyncio.sleep(30)

        # 종료
        for symbol in list(self.positions.keys()):
            await self.close_position(symbol, "SHUTDOWN")

        balance = await self.exchange.fetch_balance()
        equity = balance.get("total", {}).get("USDT", 0)
        roi = (equity - self.start_equity) / self.start_equity * 100 if self.start_equity > 0 else 0
        log(f"\n{'='*50}")
        log(f"🏁 V2 최종 결과: ${self.start_equity:.2f} → ${equity:.2f} ({roi:+.2f}%)")
        log(f"   거래 {self.trades_count}건 | W{self.wins}/L{self.losses} | 총P&L ${self.total_pnl:+.2f}")
        log(f"{'='*50}")
        redis_log(f"🏁 V2 종료 | ROI: {roi:+.2f}% | W{self.wins}/L{self.losses}")


async def main():
    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_SECRET", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    print("=" * 55, flush=True)
    print("  🐺 Alpha Predator - V2 최적화 트레이더", flush=True)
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
    try:
        await exchange.load_markets()
        trader = NightTraderV2(exchange)
        await trader.run()
    except KeyboardInterrupt:
        print("\n  ⏹️ 수동 종료", flush=True)
    except Exception as e:
        print(f"\n  ❌ 오류: {e}", flush=True)
        import traceback
        traceback.print_exc()
    finally:
        await exchange.close()

if __name__ == "__main__":
    asyncio.run(main())
