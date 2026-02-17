"""Verify all module imports in Alpha Predator."""
import importlib
import sys
from pathlib import Path

# Ensure project root is in path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

modules = [
    "config.settings",
    "config.risk_params",
    "config.indicators",
    "config.exchanges",
    "core.event_bus",
    "core.logger",
    "core.exceptions",
    "brain.models",
    "brain.gpt_gatherer",
    "brain.gemini_validator",
    "brain.claude_strategist",
    "brain.pipeline",
    "sentinel.signal_engine",
    "sentinel.scanner",
    "sentinel.collector.price_collector",
    "sentinel.collector.funding_collector",
    "sentinel.collector.oi_collector",
    "sentinel.collector.liquidation_collector",
    "sentinel.collector.onchain_collector",
    "sentinel.collector.social_collector",
    "sentinel.collector.news_collector",
    "sentinel.collector.macro_collector",
    "sentinel.indicators.technical",
    "sentinel.indicators.derivatives",
    "sentinel.indicators.onchain",
    "sentinel.indicators.sentiment",
    "executor.exchange_client",
    "executor.risk_engine",
    "executor.order_manager",
    "executor.position_manager",
    "executor.anti_ruin",
    "dashboard.telegram_bot",
    "dashboard.api",
    "dashboard.metrics",
    "backtest.engine",
    "backtest.data_loader",
    "backtest.reporter",
    "db.base",
    "db.models",
    "db.repository",
]

passed = 0
failed = 0
errors = []

for mod in modules:
    try:
        importlib.import_module(mod)
        print(f"  ✅ {mod}")
        passed += 1
    except Exception as e:
        print(f"  ❌ {mod} → {e}")
        failed += 1
        errors.append((mod, str(e)))

print(f"\n{'='*50}")
print(f"결과: {passed} 통과 / {failed} 실패")
if errors:
    print(f"\n실패 목록:")
    for mod, err in errors:
        print(f"  - {mod}: {err}")
