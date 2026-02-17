"""
비동기 CRUD 함수 for database operations.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, AsyncGenerator

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.base import get_session
from db.models import BrainDecision, DailyPnL, Position, SystemEvent, Trade


@asynccontextmanager
async def _session_ctx() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for database session (with auto-commit)."""
    import db.base as db_base
    if not db_base._async_session_factory:
        raise RuntimeError("Database not initialized. Call init_db() first.")
    async with db_base._async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def save_trade(trade_data: dict[str, Any]) -> Trade:
    """Save a completed trade record."""
    async with _session_ctx() as session:
        trade = Trade(
            symbol=trade_data.get("symbol", ""),
            direction=trade_data.get("direction", ""),
            entry_price=trade_data.get("entry_price", 0),
            exit_price=trade_data.get("exit_price"),
            quantity=trade_data.get("quantity", 0),
            leverage=trade_data.get("leverage", 1),
            pnl=trade_data.get("pnl"),
            pnl_pct=trade_data.get("pnl_pct"),
            entry_time=trade_data.get("entry_time"),
            exit_time=trade_data.get("exit_time"),
            exit_reason=trade_data.get("exit_reason"),
            brain_confidence=trade_data.get("brain_confidence"),
            signal_score=trade_data.get("signal_score"),
            tier=trade_data.get("tier"),
        )
        session.add(trade)
        await session.flush()
        await session.refresh(trade)
        return trade


async def save_position(position_data: dict[str, Any]) -> Position:
    """Save or update an active position (upsert by symbol)."""
    async with _session_ctx() as session:
        symbol = position_data.get("symbol", "")
        existing = await session.execute(
            select(Position).where(Position.symbol == symbol)
        )
        pos = existing.scalar_one_or_none()

        take_profit = position_data.get("take_profit")
        tp_val = take_profit[2] if isinstance(take_profit, (list, tuple)) and len(take_profit) >= 3 else None

        if pos:
            pos.direction = position_data.get("direction", pos.direction)
            pos.entry_price = position_data.get("entry_price", pos.entry_price)
            pos.quantity = position_data.get("quantity", pos.quantity)
            pos.leverage = position_data.get("leverage", pos.leverage)
            pos.unrealized_pnl = position_data.get("unrealized_pnl", 0)
            pos.stop_loss = position_data.get("stop_loss", pos.stop_loss)
            pos.take_profit = tp_val
        else:
            pos = Position(
                symbol=symbol,
                direction=position_data.get("direction", ""),
                entry_price=position_data.get("entry_price", 0),
                quantity=position_data.get("quantity", 0),
                leverage=position_data.get("leverage", 1),
                unrealized_pnl=position_data.get("unrealized_pnl", 0),
                stop_loss=position_data.get("stop_loss", 0),
                take_profit=tp_val,
            )
            session.add(pos)

        await session.flush()
        await session.refresh(pos)
        return pos


async def get_active_positions() -> list[Position]:
    """Get all active positions from DB."""
    async with _session_ctx() as session:
        result = await session.execute(select(Position))
        return list(result.scalars().all())


async def remove_position(symbol: str) -> None:
    """Remove an active position by symbol."""
    async with _session_ctx() as session:
        result = await session.execute(select(Position).where(Position.symbol == symbol))
        pos = result.scalar_one_or_none()
        if pos:
            await session.delete(pos)


async def save_daily_pnl(pnl_data: dict[str, Any]) -> DailyPnL:
    """Save daily P&L record."""
    async with _session_ctx() as session:
        pnl = DailyPnL(
            date=pnl_data.get("date"),
            starting_balance=pnl_data.get("starting_balance", 0),
            ending_balance=pnl_data.get("ending_balance", 0),
            realized_pnl=pnl_data.get("realized_pnl", 0),
            trade_count=pnl_data.get("trade_count", 0),
            win_count=pnl_data.get("win_count", 0),
            loss_count=pnl_data.get("loss_count", 0),
            max_drawdown=pnl_data.get("max_drawdown", 0),
        )
        session.add(pnl)
        await session.flush()
        await session.refresh(pnl)
        return pnl


async def log_system_event(
    event_type: str,
    severity: str,
    message: str,
    data: dict | None = None,
) -> SystemEvent:
    """Log a system event."""
    async with _session_ctx() as session:
        event = SystemEvent(
            event_type=event_type,
            severity=severity,
            message=message,
            data=data,
        )
        session.add(event)
        await session.flush()
        await session.refresh(event)
        return event


async def save_brain_decision(decision_data: dict[str, Any]) -> BrainDecision:
    """Save a brain decision record."""
    async with _session_ctx() as session:
        decision = BrainDecision(
            symbol=decision_data.get("symbol", ""),
            gpt_report=decision_data.get("gpt_report"),
            gemini_validation=decision_data.get("gemini_validation"),
            claude_strategy=decision_data.get("claude_strategy"),
            final_action=decision_data.get("final_action", "skip"),
            confidence=decision_data.get("confidence", 0),
        )
        session.add(decision)
        await session.flush()
        await session.refresh(decision)
        return decision


async def get_recent_trades(limit: int = 50) -> list[Trade]:
    """Get most recent trades (for dashboard)."""
    async with _session_ctx() as session:
        result = await session.execute(
            select(Trade).order_by(Trade.id.desc()).limit(limit)
        )
        return list(result.scalars().all())


async def get_trades_since(since: datetime) -> list[Trade]:
    """Get trades since a given datetime."""
    async with _session_ctx() as session:
        result = await session.execute(
            select(Trade)
            .where(Trade.exit_time.isnot(None), Trade.exit_time >= since)
            .order_by(Trade.exit_time)
        )
        return list(result.scalars().all())


async def get_daily_pnl_range(
    start_date: date,
    end_date: date,
) -> list[DailyPnL]:
    """Get daily P&L records for a date range."""
    async with _session_ctx() as session:
        result = await session.execute(
            select(DailyPnL)
            .where(DailyPnL.date >= start_date, DailyPnL.date <= end_date)
            .order_by(DailyPnL.date)
        )
        return list(result.scalars().all())
