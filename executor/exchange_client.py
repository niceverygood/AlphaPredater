"""
ccxt 기반 멀티 거래소 클라이언트.
Binance(메인), Bybit(백업), OKX(아비트라지)를 통합 관리합니다.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import ccxt.pro as ccxtpro

from core.logger import get_logger
from core.exceptions import (
    ExchangeError,
    ExchangeConnectionError,
    ExchangeRateLimitError,
    InsufficientBalanceError,
)
from config.settings import ExchangeSettings
from config.exchanges import EXCHANGE_PRIORITY, get_ccxt_options

logger = get_logger("executor.exchange_client")


class ExchangeClient:
    """
    Multi-exchange client with automatic failover.
    Primary: Binance → Backup: Bybit → Tertiary: OKX
    """

    def __init__(self, exchange_settings: ExchangeSettings):
        self._settings = exchange_settings
        self._exchanges: dict[str, Any] = {}
        self._initialized = False

    async def initialize(self) -> None:
        """Initialize all exchange connections."""
        for name in EXCHANGE_PRIORITY:
            try:
                config = self._settings.get_exchange_config(name)
                if not config.api_key:
                    logger.info(f"Skipping {name}: no API key configured")
                    continue

                exchange_class = getattr(ccxtpro, name)
                options = get_ccxt_options(name, config.testnet)

                exchange = exchange_class({
                    "apiKey": config.api_key,
                    "secret": config.secret,
                    **({"password": config.passphrase} if name == "okx" else {}),
                    **options,
                })

                # Load markets to validate connection
                await exchange.load_markets()
                self._exchanges[name] = exchange
                logger.info(f"Exchange {name} initialized (testnet={config.testnet})")

            except Exception as e:
                logger.error(f"Failed to initialize {name}: {e}")

        if not self._exchanges:
            raise ExchangeConnectionError("No exchanges could be initialized")

        self._initialized = True
        logger.info(f"Exchange client ready: {list(self._exchanges.keys())}")

    async def close(self) -> None:
        """Close all exchange connections."""
        for name, exchange in self._exchanges.items():
            try:
                await exchange.close()
            except Exception as e:
                logger.error(f"Error closing {name}: {e}")
        self._exchanges.clear()
        self._initialized = False

    # -------------------------------------------------------
    # Order Operations (with failover)
    # -------------------------------------------------------

    async def create_order(
        self,
        symbol: str,
        side: str,
        type: str,
        amount: float,
        price: Optional[float] = None,
        params: Optional[dict] = None,
    ) -> dict:
        """
        Create an order with automatic exchange failover.

        Args:
            symbol: Trading pair (e.g., "BTC/USDT:USDT")
            side: "buy" or "sell"
            type: "limit", "market", "stop_market", "take_profit_market"
            amount: Order quantity
            price: Limit price (required for limit orders)
            params: Exchange-specific parameters

        Returns:
            Order response dict

        Raises:
            ExchangeError: If order fails on all exchanges
        """
        params = params or {}
        last_error = None

        for exchange_name in self._get_priority_order():
            exchange = self._exchanges.get(exchange_name)
            if not exchange:
                continue

            try:
                logger.info(
                    f"Creating order on {exchange_name}: "
                    f"{side} {amount} {symbol} @ {price or 'market'} ({type})"
                )

                order = await exchange.create_order(
                    symbol=symbol,
                    type=type,
                    side=side,
                    amount=amount,
                    price=price,
                    params=params,
                )

                logger.event(
                    "order_created",
                    {
                        "exchange": exchange_name,
                        "symbol": symbol,
                        "side": side,
                        "type": type,
                        "amount": amount,
                        "price": price,
                        "order_id": order.get("id"),
                    },
                )

                return order

            except ccxtpro.NetworkError as e:
                last_error = e
                logger.warning(f"Network error on {exchange_name}: {e}, trying next exchange")
                continue

            except ccxtpro.RateLimitExceeded as e:
                last_error = e
                logger.warning(f"Rate limit on {exchange_name}: {e}, trying next exchange")
                continue

            except ccxtpro.InsufficientFunds as e:
                raise InsufficientBalanceError(str(e))

            except ccxtpro.ExchangeError as e:
                # Exchange errors (invalid params, etc.) should not be retried
                raise ExchangeError(str(e))

            except Exception as e:
                last_error = e
                logger.error(f"Unexpected error on {exchange_name}: {e}")
                continue

        raise ExchangeError(f"Order failed on all exchanges: {last_error}")

    async def cancel_order(self, order_id: str, symbol: str) -> dict:
        """Cancel a specific order."""
        for exchange_name in self._get_priority_order():
            exchange = self._exchanges.get(exchange_name)
            if not exchange:
                continue
            try:
                result = await exchange.cancel_order(order_id, symbol)
                logger.event("order_cancelled", {"exchange": exchange_name, "order_id": order_id})
                return result
            except ccxtpro.OrderNotFound:
                continue
            except Exception as e:
                logger.warning(f"Cancel order failed on {exchange_name}: {e}")
                continue

        raise ExchangeError(f"Failed to cancel order {order_id}")

    async def cancel_all_orders(self, symbol: str) -> list[dict]:
        """Cancel all open orders for a symbol."""
        results = []
        for exchange_name, exchange in self._exchanges.items():
            try:
                result = await exchange.cancel_all_orders(symbol)
                results.extend(result if isinstance(result, list) else [result])
                logger.event("all_orders_cancelled", {"exchange": exchange_name, "symbol": symbol})
            except Exception as e:
                logger.warning(f"Cancel all orders failed on {exchange_name}: {e}")
        return results

    # -------------------------------------------------------
    # Position & Balance Operations
    # -------------------------------------------------------

    async def get_balance(self) -> dict:
        """Get aggregated balance across all exchanges."""
        total_balance = {
            "total": 0,
            "free": 0,
            "used": 0,
            "by_exchange": {},
        }

        for exchange_name, exchange in self._exchanges.items():
            try:
                balance = await exchange.fetch_balance()
                usdt = balance.get("USDT", {})
                total_balance["total"] += usdt.get("total", 0) or 0
                total_balance["free"] += usdt.get("free", 0) or 0
                total_balance["used"] += usdt.get("used", 0) or 0
                total_balance["by_exchange"][exchange_name] = {
                    "total": usdt.get("total", 0) or 0,
                    "free": usdt.get("free", 0) or 0,
                    "used": usdt.get("used", 0) or 0,
                }
            except Exception as e:
                logger.error(f"Failed to fetch balance from {exchange_name}: {e}")

        return total_balance

    async def get_positions(self) -> list[dict]:
        """Get all open positions across all exchanges."""
        all_positions = []

        for exchange_name, exchange in self._exchanges.items():
            try:
                positions = await exchange.fetch_positions()
                for pos in positions:
                    contracts = float(pos.get("contracts", 0) or 0)
                    if contracts > 0:
                        pos["_exchange"] = exchange_name
                        all_positions.append(pos)
            except Exception as e:
                logger.error(f"Failed to fetch positions from {exchange_name}: {e}")

        return all_positions

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        """Set leverage for a symbol on the primary exchange."""
        for exchange_name in self._get_priority_order():
            exchange = self._exchanges.get(exchange_name)
            if not exchange:
                continue
            try:
                await exchange.set_leverage(leverage, symbol)
                logger.info(f"Set leverage {leverage}x for {symbol} on {exchange_name}")
                return
            except Exception as e:
                logger.warning(f"Set leverage failed on {exchange_name}: {e}")
                continue

        logger.error(f"Failed to set leverage for {symbol} on all exchanges")

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        limit: int = 500,
    ) -> list[list]:
        """Fetch OHLCV candles from exchange."""
        for exchange_name in self._get_priority_order():
            exchange = self._exchanges.get(exchange_name)
            if not exchange:
                continue
            try:
                return await exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
            except Exception as e:
                logger.warning(f"OHLCV fetch failed on {exchange_name}: {e}")
                continue

        return []

    async def fetch_ticker(self, symbol: str) -> dict:
        """Fetch current ticker for a symbol."""
        for exchange_name in self._get_priority_order():
            exchange = self._exchanges.get(exchange_name)
            if not exchange:
                continue
            try:
                return await exchange.fetch_ticker(symbol)
            except Exception as e:
                logger.warning(f"Ticker fetch failed on {exchange_name}: {e}")
                continue
        return {}

    # -------------------------------------------------------
    # Internal Helpers
    # -------------------------------------------------------

    def _get_priority_order(self) -> list[str]:
        """Get exchange priority order, filtering to initialized only."""
        return [name for name in EXCHANGE_PRIORITY if name in self._exchanges]

    @property
    def primary_exchange(self) -> Any:
        """Get the primary (first available) exchange instance."""
        for name in EXCHANGE_PRIORITY:
            if name in self._exchanges:
                return self._exchanges[name]
        return None

    @property
    def is_initialized(self) -> bool:
        return self._initialized and len(self._exchanges) > 0
