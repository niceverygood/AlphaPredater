"""
SQLAlchemy ORM models for Alpha Predator.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class Trade(Base):
    """완료된 거래 기록"""
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    direction: Mapped[str] = mapped_column(String(5))  # long/short
    entry_price: Mapped[float] = mapped_column()
    exit_price: Mapped[Optional[float]] = mapped_column(nullable=True)
    quantity: Mapped[float] = mapped_column()
    leverage: Mapped[int] = mapped_column()
    pnl: Mapped[Optional[float]] = mapped_column(nullable=True)
    pnl_pct: Mapped[Optional[float]] = mapped_column(nullable=True)
    entry_time: Mapped[datetime] = mapped_column(default=func.now())
    exit_time: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    exit_reason: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # tp/sl/trailing/manual/kill_switch
    brain_confidence: Mapped[Optional[float]] = mapped_column(nullable=True)
    signal_score: Mapped[Optional[float]] = mapped_column(nullable=True)
    tier: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)


class Position(Base):
    """현재 활성 포지션"""
    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(20), unique=True)
    direction: Mapped[str] = mapped_column(String(5))
    entry_price: Mapped[float] = mapped_column()
    quantity: Mapped[float] = mapped_column()
    leverage: Mapped[int] = mapped_column()
    unrealized_pnl: Mapped[float] = mapped_column(default=0.0)
    stop_loss: Mapped[float] = mapped_column()
    take_profit: Mapped[Optional[float]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=func.now())
    updated_at: Mapped[datetime] = mapped_column(default=func.now(), onupdate=func.now())


class DailyPnL(Base):
    """일별 손익 기록"""
    __tablename__ = "daily_pnl"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(unique=True, index=True)
    starting_balance: Mapped[float] = mapped_column()
    ending_balance: Mapped[float] = mapped_column()
    realized_pnl: Mapped[float] = mapped_column()
    trade_count: Mapped[int] = mapped_column(default=0)
    win_count: Mapped[int] = mapped_column(default=0)
    loss_count: Mapped[int] = mapped_column(default=0)
    max_drawdown: Mapped[float] = mapped_column(default=0.0)


class SystemEvent(Base):
    """시스템 이벤트 로그"""
    __tablename__ = "system_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(50), index=True)
    severity: Mapped[str] = mapped_column(String(10))  # info/warn/error/critical
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=func.now(), index=True)


class BrainDecision(Base):
    """AI 분석 결과 기록"""
    __tablename__ = "brain_decisions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    gpt_report: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    gemini_validation: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    claude_strategy: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    final_action: Mapped[str] = mapped_column(String(10))  # buy/sell/skip
    confidence: Mapped[float] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=func.now())
