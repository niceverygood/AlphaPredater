"""
구조화 로깅 (JSON format).
모든 컴포넌트는 이 로거를 사용하여 일관된 로그를 출력합니다.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from typing import Any

import orjson


class JsonFormatter(logging.Formatter):
    """JSON structured log formatter."""

    def format(self, record: logging.LogRecord) -> str:
        log_data: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add extra fields if present
        if hasattr(record, "component"):
            log_data["component"] = record.component
        if hasattr(record, "symbol"):
            log_data["symbol"] = record.symbol
        if hasattr(record, "action"):
            log_data["action"] = record.action
        if hasattr(record, "event_data"):
            log_data["data"] = record.event_data

        # Add exception info
        if record.exc_info and record.exc_info[1]:
            log_data["exception"] = {
                "type": record.exc_info[0].__name__ if record.exc_info[0] else "Unknown",
                "message": str(record.exc_info[1]),
            }

        return orjson.dumps(log_data).decode("utf-8")


class ComponentLogger(logging.LoggerAdapter):
    """Logger adapter that adds component name to all log entries."""

    def __init__(self, logger: logging.Logger, component: str):
        super().__init__(logger, {"component": component})

    def process(self, msg: str, kwargs: dict) -> tuple[str, dict]:
        kwargs.setdefault("extra", {})
        kwargs["extra"]["component"] = self.extra["component"]
        return msg, kwargs

    def with_symbol(self, symbol: str) -> SymbolLogger:
        """Create a sub-logger for a specific symbol."""
        return SymbolLogger(self.logger, self.extra["component"], symbol)

    def event(self, action: str, data: dict | None = None, level: int = logging.INFO) -> None:
        """Log a structured event."""
        extra = {
            "component": self.extra["component"],
            "action": action,
            "event_data": data or {},
        }
        self.logger.log(level, action, extra=extra)


class SymbolLogger(logging.LoggerAdapter):
    """Logger adapter for symbol-specific logging."""

    def __init__(self, logger: logging.Logger, component: str, symbol: str):
        super().__init__(logger, {"component": component, "symbol": symbol})

    def process(self, msg: str, kwargs: dict) -> tuple[str, dict]:
        kwargs.setdefault("extra", {})
        kwargs["extra"]["component"] = self.extra["component"]
        kwargs["extra"]["symbol"] = self.extra["symbol"]
        return msg, kwargs


def setup_logging(level: str = "INFO") -> None:
    """Set up JSON structured logging for the entire application."""
    root_logger = logging.getLogger("alpha_predator")
    root_logger.setLevel(getattr(logging, level.upper()))

    # Remove existing handlers
    root_logger.handlers.clear()

    # Console handler with JSON formatting
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(JsonFormatter())
    root_logger.addHandler(console_handler)

    # Suppress noisy third-party loggers
    for noisy_logger in ["ccxt", "httpx", "asyncio", "urllib3", "websockets"]:
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)


def get_logger(component: str) -> ComponentLogger:
    """
    Get a structured logger for a specific component.

    Usage:
        logger = get_logger("sentinel.price_collector")
        logger.info("Connected to exchange", extra={"exchange": "binance"})
        logger.event("price_update", {"symbol": "BTC/USDT", "price": 65000})

        # Symbol-specific logging
        sym_logger = logger.with_symbol("BTC/USDT:USDT")
        sym_logger.info("New candle formed")
    """
    parent_logger = logging.getLogger("alpha_predator")
    if not parent_logger.handlers:
        setup_logging()
    return ComponentLogger(parent_logger, component)
