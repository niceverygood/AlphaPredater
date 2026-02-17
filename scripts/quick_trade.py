#!/usr/bin/env python3
"""
즉시 포지션 진입 스크립트.
바이낸스에서 BTC 현재가 조회 → AI 없이 직접 시장가 주문.
"""

import asyncio
import sys
import os

# 프로젝트 루트를 path에 추가
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ccxt.pro as ccxtpro


async def main():
    print("=" * 50)
    print("  🐺 Alpha Predator - 즉시 포지션 진입")
    print("=" * 50)

    # .env 로드
    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_SECRET", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    if not api_key or not secret:
        print("❌ BINANCE_API_KEY / BINANCE_SECRET가 .env에 없습니다.")
        return

    print(f"  거래소: Binance {'Testnet' if testnet else 'MAINNET'}")
    print(f"  API Key: {api_key[:8]}...{api_key[-4:]}")

    # 거래소 연결
    options = {
        "apiKey": api_key,
        "secret": secret,
        "enableRateLimit": True,
        "options": {
            "defaultType": "swap",
            "adjustForTimeDifference": True,
        },
    }
    if testnet:
        options["options"]["sandboxMode"] = True

    exchange = ccxtpro.binance(options)

    try:
        await exchange.load_markets()
        print("  ✅ 거래소 연결 성공")

        # 잔고 확인
        balance = await exchange.fetch_balance()
        total = balance.get("total", {}).get("USDT", 0)
        free = balance.get("free", {}).get("USDT", 0)
        print(f"  잔고: {total:.2f} USDT (사용가능: {free:.2f} USDT)")

        if free < 5:
            print("❌ 잔고 부족 (최소 5 USDT 필요)")
            return

        # BTC 현재가 조회
        symbol = "BTC/USDT:USDT"
        ticker = await exchange.fetch_ticker(symbol)
        price = ticker.get("last") or ticker.get("close")
        change_pct = ticker.get("percentage", 0)

        print(f"\n  📊 BTC 현재가: ${price:,.2f} ({change_pct:+.2f}%)")

        # 방향 결정: 24h 변동에 따라
        if change_pct >= 0:
            direction = "buy"
            direction_kr = "🟢 LONG (매수)"
        else:
            direction = "sell"
            direction_kr = "🔴 SHORT (숏)"

        print(f"  방향: {direction_kr}")

        # 포지션 사이징: 바이낸스 최소 $100 노셔널 충족
        leverage = 7
        # 최소 $110 이상 노셔널 (마진 = notional / leverage)
        min_notional = 110
        notional = max(min_notional, free * 0.3 * leverage)  # 잔고 30% × 레버리지
        amount = notional / price
        amount = round(amount, 3)  # BTC 소수점 3자리
        if amount < 0.002:
            amount = 0.002
        notional = amount * price
        margin_needed = notional / leverage
        if margin_needed > free:
            print(f"❌ 증거금 ${margin_needed:.2f} > 잔고 ${free:.2f}")
            return

        print(f"  레버리지: {leverage}x")
        print(f"  수량: {amount} BTC (≈${amount * price:,.2f})")
        print(f"  증거금: ${amount * price / leverage:,.2f}")

        # SL/TP 계산
        sl_pct = 0.015  # 1.5%
        if direction == "buy":
            stop_loss = price * (1 - sl_pct)
            tp1 = price * 1.04
            tp2 = price * 1.08
            tp3 = price * 1.15
        else:
            stop_loss = price * (1 + sl_pct)
            tp1 = price * 0.96
            tp2 = price * 0.92
            tp3 = price * 0.85

        print(f"  손절: ${stop_loss:,.2f} ({sl_pct:.1%})")
        print(f"  TP1: ${tp1:,.2f} / TP2: ${tp2:,.2f} / TP3: ${tp3:,.2f}")

        # 레버리지 설정
        print(f"\n  ⚡ 레버리지 {leverage}x 설정 중...")
        try:
            await exchange.set_leverage(leverage, symbol)
            print(f"  ✅ 레버리지 설정 완료")
        except Exception as e:
            print(f"  ⚠️ 레버리지 설정: {e} (이미 설정됨일 수 있음)")

        # 시장가 주문 실행
        print(f"\n  ⚡ 시장가 {direction_kr} 주문 실행 중...")
        try:
            order = await exchange.create_order(
                symbol=symbol,
                type="market",
                side=direction,
                amount=amount,
            )
            order_id = order.get("id", "N/A")
            filled_price = order.get("average", price)
            print(f"  ✅ 체결 완료!")
            print(f"     주문 ID: {order_id}")
            print(f"     체결가: ${filled_price:,.2f}")
            print(f"     수량: {amount} BTC")
        except Exception as e:
            print(f"  ❌ 주문 실패: {e}")
            return

        # 손절 주문
        sl_side = "sell" if direction == "buy" else "buy"
        print(f"\n  🛡️ 손절 주문 (${stop_loss:,.2f}) 설정 중...")
        try:
            sl_order = await exchange.create_order(
                symbol=symbol,
                type="stop_market",
                side=sl_side,
                amount=amount,
                params={"stopPrice": round(stop_loss, 2)},
            )
            print(f"  ✅ 손절 설정 완료 (ID: {sl_order.get('id', 'N/A')})")
        except Exception as e:
            print(f"  ⚠️ 손절 설정 실패: {e}")
            print(f"     → 수동으로 손절 설정 필요!")

        # ============================================================
        # Redis에 매매/포지션/AI 로그 기록 (대시보드 표시용)
        # ============================================================
        try:
            import redis as _redis
            from datetime import datetime as _dt, timezone as _tz
            r = _redis.Redis()
            import json as _json

            # 매매 기록
            trade_data = {
                "symbol": symbol, "direction": "LONG" if direction == "buy" else "SHORT",
                "entry_price": filled_price, "exit_price": None,
                "quantity": amount, "leverage": leverage,
                "pnl": None, "pnl_pct": None,
                "entry_time": _dt.now(_tz.utc).isoformat(),
                "exit_time": None, "exit_reason": None,
                "status": "OPEN", "order_id": entry_order_id,
                "stop_loss": stop_loss,
            }
            r.set(f"trade:{symbol}:{entry_order_id}", _json.dumps(trade_data, default=str), ex=604800)

            # 포지션 기록
            pos_data = {
                "symbol": symbol, "direction": trade_data["direction"],
                "entry_price": filled_price, "current_price": filled_price,
                "amount": amount, "leverage": leverage,
                "unrealized_pnl": 0, "unrealized_pnl_pct": 0,
                "stop_loss": stop_loss,
                "take_profit_levels": [tp1, tp2, tp3],
                "opened_at": _dt.now(_tz.utc).isoformat(),
            }
            r.set(f"position:{symbol}", _json.dumps(pos_data, default=str), ex=604800)

            # AI 로그
            dir_kr = "매수(LONG)" if direction == "buy" else "숏(SHORT)"
            logs = [
                f"⚡ 즉시 진입: {symbol} {dir_kr} @ ${filled_price:,.2f} 레버{leverage}x",
                f"  수량: {amount} BTC, 손절: ${stop_loss:,.2f}",
                f"  판단: 24h {change_pct:+.2f}% → {'하락 추세 숏' if direction == 'sell' else '상승 추세 롱'}",
                f"✅ 체결완료: {entry_order_id}",
            ]
            for msg in reversed(logs):
                entry = _json.dumps({"ts": _dt.now(_tz.utc).isoformat(), "msg": msg})
                r.lpush("brain:recent_logs", entry)
            r.ltrim("brain:recent_logs", 0, 99)

            print("  ✅ 대시보드 기록 저장 완료")
        except Exception as redis_err:
            print(f"  ⚠️ Redis 기록 실패: {redis_err}")

        print(f"\n{'=' * 50}")
        print(f"  🐺 포지션 오픈 완료!")
        print(f"  {direction_kr} BTC @ ${filled_price:,.2f}")
        print(f"  레버리지 {leverage}x, 수량 {amount} BTC")
        print(f"  손절 ${stop_loss:,.2f}")
        print(f"{'=' * 50}")

    except Exception as e:
        print(f"\n❌ 오류 발생: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await exchange.close()


if __name__ == "__main__":
    asyncio.run(main())
