"""
백테스트 실행 엔진.
히스토리 데이터로 전략을 검증합니다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np

from core.logger import get_logger
from config.risk_params import (
    STOP_LOSS_PCT,
    TP_SPLIT_RATIOS,
    MAX_LEVERAGE,
    MAX_OPEN_POSITIONS,
    MAX_DAILY_LOSS_PCT,
    KILL_SWITCH_PCT,
)

logger = get_logger("backtest.engine")


@dataclass
class BacktestConfig:
    """Backtesting configuration."""
    initial_capital: float = 10_000.0
    commission_pct: float = 0.0004  # 0.04% taker fee
    slippage_pct: float = 0.001    # 0.1% slippage assumption
    max_leverage: int = MAX_LEVERAGE
    max_positions: int = MAX_OPEN_POSITIONS
    start_date: str = ""
    end_date: str = ""


@dataclass
class BacktestTrade:
    """Record of a single backtest trade."""
    symbol: str
    direction: str
    entry_price: float
    exit_price: float
    entry_time: datetime | None = None
    exit_time: datetime | None = None
    amount: float = 0
    leverage: int = 1
    pnl: float = 0
    pnl_pct: float = 0
    exit_reason: str = ""  # stop_loss, take_profit, signal_exit


@dataclass
class BacktestResult:
    """Complete backtest results."""
    config: BacktestConfig
    trades: list[BacktestTrade] = field(default_factory=list)
    equity_curve: list[float] = field(default_factory=list)
    timestamps: list[datetime] = field(default_factory=list)

    # Performance metrics
    total_return_pct: float = 0
    annual_return_pct: float = 0
    sharpe_ratio: float = 0
    max_drawdown_pct: float = 0
    win_rate: float = 0
    profit_factor: float = 0
    avg_win_pct: float = 0
    avg_loss_pct: float = 0
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    avg_holding_period: float = 0  # hours
    max_consecutive_losses: int = 0
    calmar_ratio: float = 0
    expectancy: float = 0


class BacktestEngine:
    """
    Event-driven backtesting engine.
    Simulates the full trading pipeline on historical data.
    """

    def __init__(self, config: BacktestConfig | None = None):
        self.config = config or BacktestConfig()
        self._equity = self.config.initial_capital
        self._peak_equity = self._equity
        self._equity_curve: list[float] = [self._equity]
        self._trades: list[BacktestTrade] = []
        self._open_positions: dict[str, dict] = {}
        self._daily_pnl: float = 0
        self._halted = False

    async def run(
        self,
        ohlcv_data: dict[str, list[list]],
        signals: list[dict],
    ) -> BacktestResult:
        """
        Run backtest on historical data.

        Args:
            ohlcv_data: Dict of symbol → OHLCV candles
            signals: List of signal events with timestamps

        Returns:
            BacktestResult with performance metrics
        """
        logger.info(f"Starting backtest with ${self.config.initial_capital:,.2f}")

        for signal in sorted(signals, key=lambda s: s.get("timestamp", 0)):
            if self._halted:
                break

            symbol = signal.get("symbol", "")
            direction = signal.get("direction", "LONG")
            entry_price = signal.get("entry_price", 0)
            stop_loss = signal.get("stop_loss", 0)
            take_profit = signal.get("take_profit", [])
            leverage = min(signal.get("leverage", 1), self.config.max_leverage)
            position_size_pct = signal.get("position_size_pct", 0.03)

            if not entry_price or not stop_loss:
                continue

            # Check constraints
            if len(self._open_positions) >= self.config.max_positions:
                continue

            if symbol in self._open_positions:
                continue

            # Simulate entry
            self._enter_position(
                symbol=symbol,
                direction=direction,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                leverage=leverage,
                position_size_pct=position_size_pct,
                timestamp=signal.get("timestamp"),
            )

            # Simulate price movement through candles
            candles = ohlcv_data.get(symbol, [])
            signal_ts = signal.get("timestamp", 0)

            for candle in candles:
                ts, open_p, high, low, close, volume = candle
                if ts < signal_ts:
                    continue

                # Check SL/TP hits
                self._check_exits(symbol, high, low, ts)

                if symbol not in self._open_positions:
                    break

                # Update equity curve
                self._update_equity(close)

            # Check daily loss limit
            if self._daily_pnl / self.config.initial_capital <= -MAX_DAILY_LOSS_PCT:
                logger.info("Daily loss limit hit in backtest")
                self._halted = True

            # Check kill switch
            drawdown = (self._peak_equity - self._equity) / self._peak_equity
            if drawdown >= KILL_SWITCH_PCT:
                logger.info("Kill switch triggered in backtest")
                self._halted = True

        # Close any remaining positions
        for symbol in list(self._open_positions.keys()):
            pos = self._open_positions[symbol]
            last_price = pos.get("entry_price", 0)  # Fallback
            self._close_position(symbol, last_price, "backtest_end")

        # Calculate results
        result = self._calculate_results()
        logger.info(
            f"Backtest complete: {result.total_trades} trades, "
            f"Return: {result.total_return_pct:.2%}, "
            f"Win Rate: {result.win_rate:.1%}, "
            f"Max DD: {result.max_drawdown_pct:.2%}"
        )

        return result

    def _enter_position(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: list[float],
        leverage: int,
        position_size_pct: float,
        timestamp: Any = None,
    ) -> None:
        """Simulate position entry."""
        # Apply slippage
        slippage = entry_price * self.config.slippage_pct
        if direction == "LONG":
            actual_entry = entry_price + slippage
        else:
            actual_entry = entry_price - slippage

        position_value = self._equity * position_size_pct
        amount = (position_value * leverage) / actual_entry

        # Deduct commission
        commission = position_value * leverage * self.config.commission_pct
        self._equity -= commission

        self._open_positions[symbol] = {
            "direction": direction,
            "entry_price": actual_entry,
            "stop_loss": stop_loss,
            "take_profit": take_profit or [],
            "amount": amount,
            "leverage": leverage,
            "entry_time": timestamp,
            "tp_filled": [False, False, False],
        }

    def _check_exits(self, symbol: str, high: float, low: float, timestamp: Any) -> None:
        """Check if SL or TP levels are hit."""
        if symbol not in self._open_positions:
            return

        pos = self._open_positions[symbol]
        direction = pos["direction"]

        # Check stop loss
        if direction == "LONG" and low <= pos["stop_loss"]:
            self._close_position(symbol, pos["stop_loss"], "stop_loss", timestamp)
            return
        elif direction == "SHORT" and high >= pos["stop_loss"]:
            self._close_position(symbol, pos["stop_loss"], "stop_loss", timestamp)
            return

        # Check take profits (partial fills)
        for i, tp in enumerate(pos.get("take_profit", [])):
            if pos["tp_filled"][i]:
                continue

            if direction == "LONG" and high >= tp:
                pos["tp_filled"][i] = True
                partial_amount = pos["amount"] * TP_SPLIT_RATIOS[i]
                self._partial_close(symbol, tp, partial_amount, f"tp{i+1}", timestamp)
            elif direction == "SHORT" and low <= tp:
                pos["tp_filled"][i] = True
                partial_amount = pos["amount"] * TP_SPLIT_RATIOS[i]
                self._partial_close(symbol, tp, partial_amount, f"tp{i+1}", timestamp)

        # All TPs filled → position closed
        if all(pos["tp_filled"]):
            if symbol in self._open_positions:
                del self._open_positions[symbol]

    def _close_position(
        self, symbol: str, exit_price: float, reason: str, timestamp: Any = None
    ) -> None:
        """Close an entire position."""
        if symbol not in self._open_positions:
            return

        pos = self._open_positions.pop(symbol)
        direction = pos["direction"]
        entry = pos["entry_price"]
        amount = pos["amount"]
        leverage = pos["leverage"]

        # Apply slippage on exit
        slippage = exit_price * self.config.slippage_pct
        if direction == "LONG":
            actual_exit = exit_price - slippage
            pnl_pct = (actual_exit - entry) / entry
        else:
            actual_exit = exit_price + slippage
            pnl_pct = (entry - actual_exit) / entry

        pnl = amount * actual_exit * pnl_pct
        commission = abs(amount * actual_exit) * self.config.commission_pct
        net_pnl = pnl - commission

        self._equity += net_pnl
        self._daily_pnl += net_pnl
        self._peak_equity = max(self._peak_equity, self._equity)

        self._trades.append(BacktestTrade(
            symbol=symbol,
            direction=direction,
            entry_price=entry,
            exit_price=actual_exit,
            entry_time=pos.get("entry_time"),
            exit_time=timestamp,
            amount=amount,
            leverage=leverage,
            pnl=net_pnl,
            pnl_pct=pnl_pct,
            exit_reason=reason,
        ))

    def _partial_close(
        self, symbol: str, exit_price: float, amount: float, reason: str, timestamp: Any
    ) -> None:
        """Partially close a position (for TP levels)."""
        pos = self._open_positions.get(symbol)
        if not pos:
            return

        direction = pos["direction"]
        entry = pos["entry_price"]

        if direction == "LONG":
            pnl_pct = (exit_price - entry) / entry
        else:
            pnl_pct = (entry - exit_price) / entry

        pnl = amount * exit_price * pnl_pct
        commission = abs(amount * exit_price) * self.config.commission_pct
        net_pnl = pnl - commission

        self._equity += net_pnl
        self._peak_equity = max(self._peak_equity, self._equity)

        pos["amount"] -= amount

        self._trades.append(BacktestTrade(
            symbol=symbol,
            direction=direction,
            entry_price=entry,
            exit_price=exit_price,
            amount=amount,
            pnl=net_pnl,
            pnl_pct=pnl_pct,
            exit_reason=reason,
        ))

    def _update_equity(self, current_price: float) -> None:
        """Update equity curve."""
        self._equity_curve.append(self._equity)

    def _calculate_results(self) -> BacktestResult:
        """Calculate comprehensive backtest metrics."""
        result = BacktestResult(config=self.config)
        result.trades = self._trades
        result.equity_curve = self._equity_curve
        result.total_trades = len(self._trades)

        if not self._trades:
            return result

        # Win/Loss counts
        winners = [t for t in self._trades if t.pnl > 0]
        losers = [t for t in self._trades if t.pnl <= 0]

        result.winning_trades = len(winners)
        result.losing_trades = len(losers)
        result.win_rate = len(winners) / len(self._trades) if self._trades else 0

        # Average win/loss
        result.avg_win_pct = np.mean([t.pnl_pct for t in winners]) if winners else 0
        result.avg_loss_pct = np.mean([t.pnl_pct for t in losers]) if losers else 0

        # Total return
        result.total_return_pct = (self._equity - self.config.initial_capital) / self.config.initial_capital

        # Max drawdown
        equity_array = np.array(self._equity_curve)
        peak = np.maximum.accumulate(equity_array)
        drawdowns = (peak - equity_array) / peak
        result.max_drawdown_pct = float(np.max(drawdowns)) if len(drawdowns) > 0 else 0

        # Profit factor
        total_wins = sum(t.pnl for t in winners)
        total_losses = abs(sum(t.pnl for t in losers))
        result.profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

        # Sharpe ratio (simplified, assuming daily returns)
        if len(self._equity_curve) > 1:
            returns = np.diff(self._equity_curve) / self._equity_curve[:-1]
            if np.std(returns) > 0:
                result.sharpe_ratio = float(np.mean(returns) / np.std(returns) * np.sqrt(252))

        # Calmar ratio
        if result.max_drawdown_pct > 0:
            result.calmar_ratio = result.total_return_pct / result.max_drawdown_pct

        # Max consecutive losses
        consecutive = 0
        max_consecutive = 0
        for trade in self._trades:
            if trade.pnl <= 0:
                consecutive += 1
                max_consecutive = max(max_consecutive, consecutive)
            else:
                consecutive = 0
        result.max_consecutive_losses = max_consecutive

        # Expectancy
        if result.win_rate > 0:
            result.expectancy = (
                result.win_rate * result.avg_win_pct
                + (1 - result.win_rate) * result.avg_loss_pct
            )

        return result
