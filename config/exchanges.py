"""
거래소 설정 - 수수료, 심볼 매핑, API 제한 등.
"""

from __future__ import annotations

from typing import Final


# ============================================================
# EXCHANGE FEE STRUCTURE
# ============================================================

EXCHANGE_FEES: Final[dict[str, dict[str, float]]] = {
    "binance": {
        "maker": 0.0002,   # 0.02%
        "taker": 0.0004,   # 0.04%
        "funding_interval_hours": 8,
    },
    "bybit": {
        "maker": 0.0001,   # 0.01%
        "taker": 0.0006,   # 0.06%
        "funding_interval_hours": 8,
    },
    "okx": {
        "maker": 0.0002,   # 0.02%
        "taker": 0.0005,   # 0.05%
        "funding_interval_hours": 8,
    },
}

# ============================================================
# EXCHANGE PRIORITY (failover order)
# ============================================================

EXCHANGE_PRIORITY: Final[list[str]] = ["binance", "bybit", "okx"]

# ============================================================
# RATE LIMITS (requests per minute)
# ============================================================

RATE_LIMITS: Final[dict[str, dict[str, int]]] = {
    "binance": {
        "weight_per_minute": 1200,
        "orders_per_second": 10,
        "orders_per_day": 200000,
    },
    "bybit": {
        "weight_per_minute": 120,
        "orders_per_second": 10,
        "orders_per_day": 100000,
    },
    "okx": {
        "weight_per_minute": 60,
        "orders_per_second": 10,
        "orders_per_day": 100000,
    },
}

# ============================================================
# SYMBOL MAPPING
# ============================================================
# Unified symbol format: BASE/QUOTE:QUOTE (e.g., BTC/USDT:USDT)
# This is the ccxt unified format for USDT-margined perpetual futures

SYMBOL_MAPPING: Final[dict[str, dict[str, str]]] = {
    # Add exchange-specific symbol overrides here if needed
    # Most symbols follow ccxt unified format automatically
}

# ============================================================
# WEBSOCKET CONFIGURATION
# ============================================================

WS_CONFIG: Final[dict[str, dict]] = {
    "binance": {
        "orderbook_depth": 20,
        "trade_limit": 100,
        "reconnect_delay_base": 1,       # seconds
        "reconnect_delay_max": 60,        # seconds
        "ping_interval": 180,             # seconds (3 min)
        "ws_url": "wss://fstream.binance.com/ws",
        "testnet_ws_url": "wss://stream.binancefuture.com/ws",
    },
    "bybit": {
        "orderbook_depth": 25,
        "trade_limit": 100,
        "reconnect_delay_base": 1,
        "reconnect_delay_max": 60,
        "ping_interval": 20,
        "ws_url": "wss://stream.bybit.com/v5/public/linear",
        "testnet_ws_url": "wss://stream-testnet.bybit.com/v5/public/linear",
    },
    "okx": {
        "orderbook_depth": 20,
        "trade_limit": 100,
        "reconnect_delay_base": 1,
        "reconnect_delay_max": 60,
        "ping_interval": 25,
        "ws_url": "wss://ws.okx.com:8443/ws/v5/public",
        "testnet_ws_url": "wss://wspap.okx.com:8443/ws/v5/public",
    },
}

# ============================================================
# ccxt EXCHANGE INITIALIZATION OPTIONS
# ============================================================

def get_ccxt_options(exchange_name: str, testnet: bool = True) -> dict:
    """Get ccxt exchange initialization options."""
    base_options = {
        "enableRateLimit": True,
        "options": {
            "defaultType": "swap",           # Perpetual futures
            "adjustForTimeDifference": True,
            "recvWindow": 10000,
        },
    }

    if testnet:
        if exchange_name == "binance":
            base_options["options"]["sandboxMode"] = True
        elif exchange_name == "bybit":
            base_options["options"]["testnet"] = True
        elif exchange_name == "okx":
            base_options["options"]["sandboxMode"] = True

    return base_options

# ============================================================
# SUPPORTED QUOTE CURRENCIES
# ============================================================

SUPPORTED_QUOTES: Final[list[str]] = ["USDT"]  # Only USDT-margined futures

# ============================================================
# EXCLUDED SYMBOLS (stablecoins, wrapped tokens, etc.)
# ============================================================

EXCLUDED_SYMBOLS: Final[set[str]] = {
    "USDC/USDT:USDT",
    "BUSD/USDT:USDT",
    "DAI/USDT:USDT",
    "TUSD/USDT:USDT",
    "USDP/USDT:USDT",
    "WBTC/USDT:USDT",
    "STETH/USDT:USDT",
}
