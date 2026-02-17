"""
Prometheus 메트릭 수집.
"""

from __future__ import annotations

from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    Info,
    start_http_server,
)

from core.logger import get_logger

logger = get_logger("dashboard.metrics")

# ============================================================
# System Metrics
# ============================================================

SYSTEM_INFO = Info("alpha_predator", "System information")

TOTAL_EQUITY = Gauge(
    "alpha_predator_total_equity_usd",
    "Total equity in USD",
)

OPEN_POSITIONS = Gauge(
    "alpha_predator_open_positions",
    "Number of open positions",
)

# ============================================================
# Trading Metrics
# ============================================================

ORDERS_TOTAL = Counter(
    "alpha_predator_orders_total",
    "Total number of orders",
    ["side", "type", "status"],
)

ORDERS_REJECTED = Counter(
    "alpha_predator_orders_rejected_total",
    "Orders rejected by risk engine",
    ["check_name"],
)

PNL_DAILY = Gauge(
    "alpha_predator_pnl_daily_pct",
    "Daily P&L percentage",
)

PNL_MONTHLY = Gauge(
    "alpha_predator_pnl_monthly_pct",
    "Monthly P&L percentage",
)

MAX_DRAWDOWN = Gauge(
    "alpha_predator_max_drawdown_pct",
    "Maximum drawdown percentage",
)

# ============================================================
# Signal Metrics
# ============================================================

SIGNAL_SCORES = Histogram(
    "alpha_predator_signal_scores",
    "Distribution of signal scores",
    buckets=[10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
)

CANDIDATES_PER_SCAN = Histogram(
    "alpha_predator_candidates_per_scan",
    "Number of candidates per scan",
    buckets=[0, 1, 2, 5, 10, 15, 20],
)

# ============================================================
# Brain Metrics
# ============================================================

LLM_LATENCY = Histogram(
    "alpha_predator_llm_latency_seconds",
    "LLM API call latency",
    ["provider"],
    buckets=[1, 2, 5, 10, 15, 20, 30],
)

LLM_ERRORS = Counter(
    "alpha_predator_llm_errors_total",
    "LLM API errors",
    ["provider", "error_type"],
)

RECOMMENDATIONS_PER_ANALYSIS = Histogram(
    "alpha_predator_recommendations_per_analysis",
    "Number of recommendations per analysis",
    buckets=[0, 1, 2, 3, 4, 5],
)

# ============================================================
# Risk Metrics
# ============================================================

CIRCUIT_BREAKER_ACTIVATIONS = Counter(
    "alpha_predator_circuit_breaker_total",
    "Circuit breaker activations",
    ["level"],
)

COOLDOWN_ACTIVE = Gauge(
    "alpha_predator_cooldown_active",
    "Whether a cooldown is currently active (0 or 1)",
)


def start_metrics_server(port: int = 9090) -> None:
    """Start Prometheus metrics HTTP server."""
    start_http_server(port)
    SYSTEM_INFO.info({
        "version": "1.0.0",
        "name": "alpha-predator",
    })
    logger.info(f"Prometheus metrics server started on port {port}")
