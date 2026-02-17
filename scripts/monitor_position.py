#!/usr/bin/env python3
"""
포지션 실시간 모니터 + 자동 익절/손절.
메인 시스템 없이도 독립 실행 가능.

- 10초마다 포지션 체크
- TP1 도달 시 30% 익절
- TP2 도달 시 30% 익절
- TP3 도달 시 나머지 전량 익절
- 손절가 도달 시 전량 청산
- 트레일링 스탑: 수익 2배 이상 시 수익의 50% 잠금
"""

import asyncio
import sys
import os
import json
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ccxt.pro as ccxtpro


class PositionMonitor:
    def __init__(self, exchange, symbol, direction, entry_price, amount,
                 stop_loss, take_profits, leverage):
        self.exchange = exchange
        self.symbol = symbol
        self.direction = direction  # "buy" or "sell" (entry side)
        self.entry_price = entry_price
        self.amount = amount
        self.remaining = amount
        self.stop_loss = stop_loss
        self.take_profits = take_profits  # [tp1, tp2, tp3]
        self.leverage = leverage
        self.tp_ratios = [0.30, 0.30, 0.40]  # 30%, 30%, 40%
        self.tp_hit = [False, False, False]
        self.trailing_stop = None
        self.peak_pnl_pct = 0
        self.is_long = direction == "buy"

    def calc_pnl_pct(self, current_price):
        if self.is_long:
            return (current_price - self.entry_price) / self.entry_price * 100
        else:
            return (self.entry_price - current_price) / self.entry_price * 100

    async def check(self):
        """현재가 체크 후 필요한 액션 수행."""
        try:
            ticker = await self.exchange.fetch_ticker(self.symbol)
            current = ticker.get("last") or ticker.get("close") or 0
            if current <= 0:
                return True  # 계속 모니터링

            pnl_pct = self.calc_pnl_pct(current)
            pnl_usd = pnl_pct / 100 * self.entry_price * self.remaining * self.leverage

            # 방향 표시
            dir_str = "LONG" if self.is_long else "SHORT"
            pnl_color = "\033[92m" if pnl_pct >= 0 else "\033[91m"
            reset = "\033[0m"

            now = datetime.now().strftime("%H:%M:%S")
            print(
                f"  [{now}] {dir_str} {self.symbol} | "
                f"현재: ${current:,.2f} | "
                f"P&L: {pnl_color}{pnl_pct:+.2f}% (${pnl_usd:+.2f}){reset} | "
                f"잔량: {self.remaining:.4f}",
                end=""
            )

            # 트레일링 스탑 업데이트
            if pnl_pct > self.peak_pnl_pct:
                self.peak_pnl_pct = pnl_pct
                if pnl_pct >= 3.0:  # 3% 이상 수익 시 트레일링 시작
                    lock_pct = pnl_pct * 0.50  # 수익의 50% 잠금
                    if self.is_long:
                        new_ts = self.entry_price * (1 + lock_pct / 100)
                    else:
                        new_ts = self.entry_price * (1 - lock_pct / 100)

                    if self.trailing_stop is None:
                        self.trailing_stop = new_ts
                        print(f" | 🔒 트레일링 스탑 ${new_ts:,.2f}", end="")
                    elif (self.is_long and new_ts > self.trailing_stop) or \
                         (not self.is_long and new_ts < self.trailing_stop):
                        self.trailing_stop = new_ts
                        print(f" | 🔒 트레일링 ↑ ${new_ts:,.2f}", end="")

            print()  # 줄바꿈

            # === 손절 체크 ===
            hit_sl = False
            if self.is_long and current <= self.stop_loss:
                hit_sl = True
            elif not self.is_long and current >= self.stop_loss:
                hit_sl = True

            # 트레일링 스탑 체크
            if self.trailing_stop:
                if self.is_long and current <= self.trailing_stop:
                    hit_sl = True
                    print(f"  🔒 트레일링 스탑 히트! (${self.trailing_stop:,.2f})")
                elif not self.is_long and current >= self.trailing_stop:
                    hit_sl = True
                    print(f"  🔒 트레일링 스탑 히트! (${self.trailing_stop:,.2f})")

            if hit_sl:
                print(f"  🛑 손절 실행! 전량 {self.remaining:.4f} 청산")
                await self._close_position(self.remaining, "STOP_LOSS")
                return False  # 모니터링 종료

            # === 익절 체크 ===
            for i, tp in enumerate(self.take_profits):
                if self.tp_hit[i]:
                    continue
                tp_reached = (self.is_long and current >= tp) or \
                             (not self.is_long and current <= tp)
                if tp_reached:
                    self.tp_hit[i] = True
                    if i < 2:  # TP1, TP2: 부분 청산
                        close_amount = round(self.amount * self.tp_ratios[i], 4)
                        close_amount = min(close_amount, self.remaining)
                    else:  # TP3: 전량 청산
                        close_amount = self.remaining

                    pnl_at_tp = self.calc_pnl_pct(tp)
                    print(f"  🎯 TP{i+1} 도달! ${tp:,.2f} (수익 {pnl_at_tp:+.1f}%) → {close_amount:.4f} 청산")
                    await self._close_position(close_amount, f"TP{i+1}")

                    if self.remaining <= 0.0001:
                        print(f"  🏆 전량 익절 완료!")
                        return False

            return True  # 계속 모니터링

        except Exception as e:
            print(f"  ⚠️ 체크 오류: {e}")
            return True

    async def _close_position(self, amount, reason):
        """포지션 청산 (부분 또는 전량)."""
        close_side = "sell" if self.is_long else "buy"
        try:
            order = await self.exchange.create_order(
                symbol=self.symbol,
                type="market",
                side=close_side,
                amount=amount,
                params={"reduceOnly": True},
            )
            filled = order.get("average", 0)
            self.remaining = round(self.remaining - amount, 4)
            pnl = self.calc_pnl_pct(filled)
            print(f"  ✅ 청산 완료: {amount:.4f} @ ${filled:,.2f} (P&L: {pnl:+.2f}%) [{reason}]")

            # Redis 로그
            try:
                import redis
                r = redis.Redis()
                entry = json.dumps({
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "msg": f"{'🎯' if 'TP' in reason else '🛑'} {reason}: {self.symbol} {amount:.4f} @ ${filled:,.2f} (P&L {pnl:+.2f}%)"
                })
                r.lpush("brain:recent_logs", entry)
                r.ltrim("brain:recent_logs", 0, 99)
            except Exception:
                pass

        except Exception as e:
            print(f"  ❌ 청산 실패: {e}")


async def main():
    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_SECRET", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    print("=" * 55)
    print("  🐺 Alpha Predator - 포지션 모니터 (자동 익절/손절)")
    print("=" * 55)

    options = {
        "apiKey": api_key,
        "secret": secret,
        "enableRateLimit": True,
        "options": {"defaultType": "swap", "adjustForTimeDifference": True},
    }
    if testnet:
        options["options"]["sandboxMode"] = True

    exchange = ccxtpro.binance(options)

    try:
        await exchange.load_markets()
        print(f"  거래소: Binance {'Testnet' if testnet else 'MAINNET'}")

        # 오픈 포지션 조회
        positions = await exchange.fetch_positions()
        open_pos = [p for p in positions if abs(float(p.get("contracts", 0) or 0)) > 0]

        if not open_pos:
            print("  ❌ 오픈 포지션 없음")
            return

        print(f"  오픈 포지션: {len(open_pos)}건\n")

        monitors = []
        for pos in open_pos:
            symbol = pos.get("symbol", "")
            side = pos.get("side", "")  # "long" or "short"
            entry = float(pos.get("entryPrice", 0) or 0)
            contracts = abs(float(pos.get("contracts", 0) or 0))
            leverage = int(pos.get("leverage", 1) or 1)

            if entry <= 0 or contracts <= 0:
                continue

            is_long = side == "long"
            direction = "buy" if is_long else "sell"

            # TP/SL 계산
            sl_pct = 0.015
            if is_long:
                sl = entry * (1 - sl_pct)
                tp1 = entry * 1.04
                tp2 = entry * 1.08
                tp3 = entry * 1.15
            else:
                sl = entry * (1 + sl_pct)
                tp1 = entry * 0.96
                tp2 = entry * 0.92
                tp3 = entry * 0.85

            dir_str = "LONG" if is_long else "SHORT"
            print(f"  📍 {dir_str} {symbol}")
            print(f"     진입: ${entry:,.2f} | 수량: {contracts} | 레버리지: {leverage}x")
            print(f"     손절: ${sl:,.2f} | TP1: ${tp1:,.2f} | TP2: ${tp2:,.2f} | TP3: ${tp3:,.2f}")
            print()

            mon = PositionMonitor(
                exchange=exchange,
                symbol=symbol,
                direction=direction,
                entry_price=entry,
                amount=contracts,
                stop_loss=sl,
                take_profits=[tp1, tp2, tp3],
                leverage=leverage,
            )
            monitors.append(mon)

        if not monitors:
            print("  ❌ 모니터링 가능한 포지션 없음")
            return

        print("  ⏱️  10초마다 가격 체크 시작 (Ctrl+C로 종료)\n")

        while monitors:
            still_alive = []
            for mon in monitors:
                keep = await mon.check()
                if keep:
                    still_alive.append(mon)
            monitors = still_alive

            if not monitors:
                print("\n  🏁 모든 포지션 청산 완료!")
                break

            await asyncio.sleep(10)

    except KeyboardInterrupt:
        print("\n\n  ⏹️  모니터 중단 (포지션은 거래소에 유지)")
    except Exception as e:
        print(f"\n  ❌ 오류: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await exchange.close()


if __name__ == "__main__":
    asyncio.run(main())
