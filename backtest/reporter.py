"""
백테스트 성과 리포트 생성.
"""

from __future__ import annotations

from typing import Any

from core.logger import get_logger
from backtest.engine import BacktestResult

logger = get_logger("backtest.reporter")


class BacktestReporter:
    """Generates human-readable backtest reports."""

    @staticmethod
    def generate_text_report(result: BacktestResult) -> str:
        """Generate a text-based performance report."""
        lines = [
            "=" * 60,
            "  ALPHA PREDATOR BACKTEST REPORT",
            "=" * 60,
            "",
            "📊 CONFIGURATION",
            f"  Initial Capital: ${result.config.initial_capital:,.2f}",
            f"  Commission: {result.config.commission_pct:.2%}",
            f"  Slippage: {result.config.slippage_pct:.2%}",
            f"  Max Leverage: {result.config.max_leverage}x",
            "",
            "📈 PERFORMANCE",
            f"  Total Return: {result.total_return_pct:.2%}",
            f"  Final Equity: ${result.equity_curve[-1]:,.2f}" if result.equity_curve else "",
            f"  Sharpe Ratio: {result.sharpe_ratio:.2f}",
            f"  Calmar Ratio: {result.calmar_ratio:.2f}",
            f"  Max Drawdown: {result.max_drawdown_pct:.2%}",
            "",
            "📋 TRADE STATISTICS",
            f"  Total Trades: {result.total_trades}",
            f"  Win Rate: {result.win_rate:.1%}",
            f"  Winning Trades: {result.winning_trades}",
            f"  Losing Trades: {result.losing_trades}",
            f"  Profit Factor: {result.profit_factor:.2f}",
            f"  Avg Win: {result.avg_win_pct:.2%}",
            f"  Avg Loss: {result.avg_loss_pct:.2%}",
            f"  Expectancy: {result.expectancy:.4f}",
            f"  Max Consecutive Losses: {result.max_consecutive_losses}",
            "",
            "📊 TRADE BREAKDOWN",
        ]

        # Trade breakdown by exit reason
        exit_reasons: dict[str, list] = {}
        for trade in result.trades:
            reason = trade.exit_reason
            if reason not in exit_reasons:
                exit_reasons[reason] = []
            exit_reasons[reason].append(trade)

        for reason, trades in exit_reasons.items():
            count = len(trades)
            total_pnl = sum(t.pnl for t in trades)
            avg_pnl = total_pnl / count if count > 0 else 0
            lines.append(f"  {reason}: {count} trades, Total P&L: ${total_pnl:,.2f}, Avg: ${avg_pnl:,.2f}")

        lines.extend([
            "",
            "=" * 60,
        ])

        return "\n".join(lines)

    @staticmethod
    def generate_json_report(result: BacktestResult) -> dict[str, Any]:
        """Generate a JSON-serializable report."""
        return {
            "config": {
                "initial_capital": result.config.initial_capital,
                "commission_pct": result.config.commission_pct,
                "slippage_pct": result.config.slippage_pct,
                "max_leverage": result.config.max_leverage,
            },
            "performance": {
                "total_return_pct": round(result.total_return_pct, 4),
                "sharpe_ratio": round(result.sharpe_ratio, 2),
                "calmar_ratio": round(result.calmar_ratio, 2),
                "max_drawdown_pct": round(result.max_drawdown_pct, 4),
                "profit_factor": round(result.profit_factor, 2),
            },
            "trades": {
                "total": result.total_trades,
                "win_rate": round(result.win_rate, 4),
                "winning": result.winning_trades,
                "losing": result.losing_trades,
                "avg_win_pct": round(result.avg_win_pct, 4),
                "avg_loss_pct": round(result.avg_loss_pct, 4),
                "max_consecutive_losses": result.max_consecutive_losses,
                "expectancy": round(result.expectancy, 6),
            },
            "equity_curve": result.equity_curve,
        }
