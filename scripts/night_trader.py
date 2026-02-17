#!/usr/bin/env python3
"""
🐺 Alpha Predator - 야간 자동 트레이더
밤새 자동으로 매수/매도를 반복. 수익 나면 익절, 손실 나면 빠르게 손절 후 재진입.

전략:
- 5분 캔들 추세 기반 빠른 진입/청산
- 레버리지 10x, 타이트 손절 1.2%
- 익절 2%에서 즉시 청산 후 재진입
- 방향 바뀌면 즉시 반대 포지션
- 30초마다 가격 체크, 5분마다 방향 재판단
"""

import asyncio
import sys
import os
import json
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ccxt.pro as ccxtpro


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"  [{ts}] {msg}", flush=True)


def redis_log(msg):
    """대시보드 AI 로그에 기록."""
    try:
        import redis
        r = redis.Redis()
        entry = json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "msg": msg})
        r.lpush("brain:recent_logs", entry)
        r.ltrim("brain:recent_logs", 0, 99)
    except Exception:
        pass


class NightTrader:
    def __init__(self, exchange):
        self.exchange = exchange
        self.symbols = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]
        self.leverage = 10
        self.sl_pct = 0.012       # 1.2% 손절
        self.tp_pct = 0.02        # 2% 익절
        self.position = None      # 현재 포지션 정보
        self.trades_count = 0
        self.total_pnl = 0
        self.wins = 0
        self.losses = 0
        self.start_equity = 0

    async def init(self):
        """초기화: 잔고 확인, 기존 포지션 정리."""
        balance = await self.exchange.fetch_balance()
        self.start_equity = balance.get("total", {}).get("USDT", 0)
        free = balance.get("free", {}).get("USDT", 0)
        log(f"시작 잔고: ${self.start_equity:.2f} (사용가능: ${free:.2f})")
        redis_log(f"🌙 야간 트레이더 시작 | 잔고: ${self.start_equity:.2f}")

        # 기존 포지션 확인
        positions = await self.exchange.fetch_positions()
        for pos in positions:
            contracts = abs(float(pos.get("contracts", 0) or 0))
            if contracts > 0:
                symbol = pos.get("symbol", "")
                side = pos.get("side", "")
                entry = float(pos.get("entryPrice", 0) or 0)
                self.position = {
                    "symbol": symbol,
                    "side": side,
                    "entry": entry,
                    "amount": contracts,
                }
                log(f"기존 포지션 발견: {side.upper()} {symbol} @ ${entry:,.2f} x{contracts}")
                break

    async def get_direction(self, symbol):
        """5분 캔들 3개로 추세 판단."""
        try:
            ohlcv = await self.exchange.fetch_ohlcv(symbol, "5m", limit=6)
            if len(ohlcv) < 3:
                return None

            # 최근 3개 캔들
            closes = [c[4] for c in ohlcv[-4:-1]]  # 마지막은 미완성이므로 제외
            current = ohlcv[-1][4]
            volumes = [c[5] for c in ohlcv[-4:-1]]

            # 추세: 3개 캔들 중 2개 이상 상승이면 LONG
            ups = sum(1 for i in range(1, len(closes)) if closes[i] > closes[i-1])
            avg_vol = sum(volumes) / len(volumes) if volumes else 0
            last_vol = ohlcv[-2][5]

            # 모멘텀 계산
            change_pct = (current - closes[0]) / closes[0] * 100

            if ups >= 2 and change_pct > 0.05:
                return "buy", current, change_pct, last_vol > avg_vol
            elif ups <= 1 and change_pct < -0.05:
                return "sell", current, change_pct, last_vol > avg_vol
            else:
                return None  # 방향 불명확

        except Exception as e:
            log(f"⚠️ 추세 판단 오류 ({symbol}): {e}")
            return None

    async def find_best_trade(self):
        """모든 심볼 중 가장 강한 추세 찾기."""
        best = None
        best_strength = 0

        for symbol in self.symbols:
            result = await self.get_direction(symbol)
            if result is None:
                continue
            direction, price, change, vol_confirm = result
            strength = abs(change) * (1.5 if vol_confirm else 1.0)
            if strength > best_strength:
                best_strength = strength
                best = (symbol, direction, price, change, vol_confirm)

        return best

    async def open_position(self, symbol, direction, price):
        """포지션 진입."""
        balance = await self.exchange.fetch_balance()
        free = balance.get("free", {}).get("USDT", 0)

        # 잔고의 30% 사용 (레버리지 적용)
        notional = free * 0.30 * self.leverage
        if notional < 110:
            notional = max(110, free * 0.80 * self.leverage)  # 최소 $110
        if notional / self.leverage > free:
            log(f"❌ 잔고 부족 (free: ${free:.2f})")
            return False

        # 수량 계산
        amount = notional / price
        # 심볼별 최소 수량
        if "BTC" in symbol:
            amount = round(max(amount, 0.002), 3)
        elif "ETH" in symbol:
            amount = round(max(amount, 0.01), 2)
        elif "SOL" in symbol:
            amount = round(max(amount, 0.1), 1)

        actual_notional = amount * price
        if actual_notional < 100:
            log(f"❌ 최소 주문금액 미달 (${actual_notional:.0f} < $100)")
            return False

        try:
            # 레버리지 설정
            await self.exchange.set_leverage(self.leverage, symbol)

            # 시장가 주문
            order = await self.exchange.create_order(
                symbol=symbol, type="market", side=direction, amount=amount,
            )
            filled_price = order.get("average", price)
            order_id = order.get("id", "")

            dir_kr = "🟢 LONG" if direction == "buy" else "🔴 SHORT"
            log(f"{dir_kr} {symbol} @ ${filled_price:,.2f} | 수량: {amount} | 레버{self.leverage}x")
            redis_log(f"{dir_kr} 진입: {symbol} @ ${filled_price:,.2f} 레버{self.leverage}x 수량{amount}")

            # SL/TP 계산
            if direction == "buy":
                sl = filled_price * (1 - self.sl_pct)
                tp = filled_price * (1 + self.tp_pct)
            else:
                sl = filled_price * (1 + self.sl_pct)
                tp = filled_price * (1 - self.tp_pct)

            # 손절 주문
            sl_side = "sell" if direction == "buy" else "buy"
            try:
                await self.exchange.create_order(
                    symbol=symbol, type="stop_market", side=sl_side,
                    amount=amount, params={"stopPrice": round(sl, 2)},
                )
            except Exception as e:
                log(f"⚠️ SL 설정 실패: {e}")

            self.position = {
                "symbol": symbol,
                "side": "long" if direction == "buy" else "short",
                "entry": filled_price,
                "amount": amount,
                "sl": sl,
                "tp": tp,
                "order_id": order_id,
            }

            # Redis 기록
            try:
                import redis
                r = redis.Redis()
                trade = {
                    "symbol": symbol, "direction": "LONG" if direction == "buy" else "SHORT",
                    "entry_price": filled_price, "exit_price": None,
                    "quantity": amount, "leverage": self.leverage,
                    "pnl": None, "status": "OPEN", "order_id": order_id,
                    "stop_loss": sl, "entry_time": datetime.now(timezone.utc).isoformat(),
                }
                r.set(f"trade:{symbol}:{order_id}", json.dumps(trade, default=str), ex=604800)
            except Exception:
                pass

            return True

        except Exception as e:
            log(f"❌ 주문 실패: {e}")
            return False

    async def close_position(self, reason="manual"):
        """현재 포지션 청산."""
        if not self.position:
            return

        pos = self.position
        close_side = "sell" if pos["side"] == "long" else "buy"

        try:
            order = await self.exchange.create_order(
                symbol=pos["symbol"], type="market", side=close_side,
                amount=pos["amount"], params={"reduceOnly": True},
            )
            exit_price = order.get("average", 0)

            # P&L 계산
            if pos["side"] == "long":
                pnl_pct = (exit_price - pos["entry"]) / pos["entry"] * 100
            else:
                pnl_pct = (pos["entry"] - exit_price) / pos["entry"] * 100

            pnl_usd = pnl_pct / 100 * pos["entry"] * pos["amount"] * self.leverage
            self.total_pnl += pnl_usd
            self.trades_count += 1

            if pnl_pct > 0:
                self.wins += 1
                emoji = "🎯"
            else:
                self.losses += 1
                emoji = "🛑"

            log(f"{emoji} 청산 {pos['symbol']} | P&L: {pnl_pct:+.2f}% (${pnl_usd:+.2f}) | 이유: {reason}")
            redis_log(f"{emoji} 청산: {pos['symbol']} P&L {pnl_pct:+.2f}% (${pnl_usd:+.2f}) [{reason}]")

            # Redis 매매 기록 업데이트
            try:
                import redis
                r = redis.Redis()
                trade_key = f"trade:{pos['symbol']}:{pos.get('order_id', '')}"
                raw = r.get(trade_key)
                if raw:
                    trade = json.loads(raw)
                    trade["exit_price"] = exit_price
                    trade["pnl"] = round(pnl_usd, 2)
                    trade["pnl_pct"] = round(pnl_pct, 2)
                    trade["status"] = "CLOSED"
                    trade["exit_reason"] = reason
                    trade["exit_time"] = datetime.now(timezone.utc).isoformat()
                    r.set(trade_key, json.dumps(trade, default=str), ex=604800)
            except Exception:
                pass

            # 기존 주문 취소 (SL 등)
            try:
                orders = await self.exchange.fetch_open_orders(pos["symbol"])
                for o in orders:
                    await self.exchange.cancel_order(o["id"], pos["symbol"])
            except Exception:
                pass

            self.position = None

        except Exception as e:
            log(f"❌ 청산 실패: {e}")

    async def check_position(self):
        """현재 포지션 P&L 체크, TP/SL 판단."""
        if not self.position:
            return

        pos = self.position
        try:
            ticker = await self.exchange.fetch_ticker(pos["symbol"])
            current = ticker.get("last", 0)
            if current <= 0:
                return

            if pos["side"] == "long":
                pnl_pct = (current - pos["entry"]) / pos["entry"] * 100
            else:
                pnl_pct = (pos["entry"] - current) / pos["entry"] * 100

            pnl_usd = pnl_pct / 100 * pos["entry"] * pos["amount"] * self.leverage

            # 상태 표시
            color = "\033[92m" if pnl_pct >= 0 else "\033[91m"
            reset = "\033[0m"
            dir_str = "LONG" if pos["side"] == "long" else "SHORT"
            sym = pos["symbol"].replace("/USDT:USDT", "")
            log(f"{dir_str} {sym} ${current:,.2f} | {color}{pnl_pct:+.2f}% (${pnl_usd:+.2f}){reset} | 총P&L: ${self.total_pnl:+.2f} | W{self.wins}/L{self.losses}")

            # TP 도달 → 청산
            if pnl_pct >= self.tp_pct * 100:
                await self.close_position(f"TP_{pnl_pct:.1f}%")
                return

            # SL 도달 → 청산
            if pnl_pct <= -(self.sl_pct * 100):
                await self.close_position(f"SL_{pnl_pct:.1f}%")
                return

            # 트레일링: 수익 1.5% 이상에서 0.5%로 줄면 청산
            if pnl_pct >= 1.5 and hasattr(pos, "_peak_pnl"):
                if pnl_pct < pos["_peak_pnl"] - 0.5:
                    await self.close_position(f"TRAIL_{pnl_pct:.1f}%")
                    return
            if pnl_pct > pos.get("_peak_pnl", 0):
                pos["_peak_pnl"] = pnl_pct

        except Exception as e:
            log(f"⚠️ 체크 오류: {e}")

    async def run(self):
        """메인 루프: 30초마다 체크, 5분마다 새 트레이드."""
        await self.init()
        cycle = 0

        log("🌙 야간 자동 매매 시작!")
        log(f"  전략: 5분 캔들 추세, 레버 {self.leverage}x, SL {self.sl_pct*100:.1f}%, TP {self.tp_pct*100:.1f}%")
        log(f"  종목: {', '.join(s.replace('/USDT:USDT','') for s in self.symbols)}")
        log(f"  30초마다 체크, 5분마다 새 기회 탐색\n")

        while True:
            try:
                cycle += 1

                # 포지션 있으면 P&L 체크
                if self.position:
                    await self.check_position()

                # 10사이클(5분)마다 새 기회 탐색
                if cycle % 10 == 1 or not self.position:
                    if not self.position:
                        # 포지션 없음 → 새 기회 찾기
                        best = await self.find_best_trade()
                        if best:
                            symbol, direction, price, change, vol_confirm = best
                            sym = symbol.replace("/USDT:USDT", "")
                            vol_str = "📊거래량↑" if vol_confirm else ""
                            log(f"🔍 기회 발견: {sym} {'↑' if direction=='buy' else '↓'}{abs(change):.2f}% {vol_str}")
                            await self.open_position(symbol, direction, price)
                        else:
                            if cycle % 30 == 1:  # 15분마다만 표시
                                log("🔍 명확한 추세 없음, 대기...")

                    else:
                        # 포지션 있는데 방향이 바뀌었는지 확인
                        pos = self.position
                        result = await self.get_direction(pos["symbol"])
                        if result:
                            new_dir, _, change, _ = result
                            current_is_long = pos["side"] == "long"
                            new_is_long = new_dir == "buy"
                            if current_is_long != new_is_long and abs(change) > 0.15:
                                log(f"🔄 추세 반전 감지! {change:+.2f}% → 포지션 전환")
                                await self.close_position("REVERSAL")
                                await asyncio.sleep(1)
                                await self.open_position(pos["symbol"], new_dir, 0)

                # 수익률 보고 (10분마다)
                if cycle % 20 == 0:
                    balance = await self.exchange.fetch_balance()
                    equity = balance.get("total", {}).get("USDT", 0)
                    roi = (equity - self.start_equity) / self.start_equity * 100 if self.start_equity > 0 else 0
                    log(f"📈 수익률: {roi:+.2f}% | 잔고: ${equity:.2f} | 거래: {self.trades_count}건 (W{self.wins}/L{self.losses})")
                    redis_log(f"📈 수익률: {roi:+.2f}% | 잔고: ${equity:.2f} | W{self.wins}/L{self.losses}")

                await asyncio.sleep(30)

            except asyncio.CancelledError:
                break
            except Exception as e:
                log(f"❌ 루프 오류: {e}")
                await asyncio.sleep(30)

        # 종료 시 정리
        if self.position:
            log("종료 전 포지션 청산...")
            await self.close_position("SHUTDOWN")

        balance = await self.exchange.fetch_balance()
        equity = balance.get("total", {}).get("USDT", 0)
        roi = (equity - self.start_equity) / self.start_equity * 100 if self.start_equity > 0 else 0
        log(f"\n{'='*50}")
        log(f"🏁 최종 결과")
        log(f"  시작: ${self.start_equity:.2f} → 종료: ${equity:.2f}")
        log(f"  수익률: {roi:+.2f}%")
        log(f"  거래: {self.trades_count}건 (승: {self.wins}, 패: {self.losses})")
        log(f"  총 P&L: ${self.total_pnl:+.2f}")
        log(f"{'='*50}")
        redis_log(f"🏁 야간 트레이딩 종료 | 수익률: {roi:+.2f}% | ${self.start_equity:.2f}→${equity:.2f}")


async def main():
    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_SECRET", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    print("=" * 55, flush=True)
    print("  🐺 Alpha Predator - 야간 자동 트레이더", flush=True)
    print("  전략: 5분 캔들 추세 추종, 레버 10x", flush=True)
    print(f"  거래소: Binance {'Testnet' if testnet else 'MAINNET'}", flush=True)
    print("=" * 55, flush=True)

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
        trader = NightTrader(exchange)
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
