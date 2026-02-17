"""
환경변수 기반 전역 설정.
.env 파일에서 로드하며, Pydantic Settings를 사용합니다.
"""

from __future__ import annotations

from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class AppEnv(str, Enum):
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class ExchangeConfig(BaseSettings):
    """Single exchange API configuration."""
    api_key: str = ""
    secret: str = ""
    passphrase: str = ""  # OKX only
    testnet: bool = True


class ExchangeSettings(BaseSettings):
    """All exchange configurations."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Binance (Primary)
    binance_api_key: str = Field(default="", alias="BINANCE_API_KEY")
    binance_secret: str = Field(default="", alias="BINANCE_SECRET")
    binance_testnet: bool = Field(default=True, alias="BINANCE_TESTNET")

    # Exchange minimums (0 = disable floor, 100 = Binance Futures min notional)
    min_notional_usdt: float = Field(default=100, alias="MIN_NOTIONAL_USDT")

    # Bybit (Backup)
    bybit_api_key: str = Field(default="", alias="BYBIT_API_KEY")
    bybit_secret: str = Field(default="", alias="BYBIT_SECRET")
    bybit_testnet: bool = Field(default=True, alias="BYBIT_TESTNET")

    # OKX (Arbitrage)
    okx_api_key: str = Field(default="", alias="OKX_API_KEY")
    okx_secret: str = Field(default="", alias="OKX_SECRET")
    okx_passphrase: str = Field(default="", alias="OKX_PASSPHRASE")
    okx_testnet: bool = Field(default=True, alias="OKX_TESTNET")

    def get_exchange_config(self, name: str) -> ExchangeConfig:
        """Get config for a specific exchange."""
        configs = {
            "binance": ExchangeConfig(
                api_key=self.binance_api_key,
                secret=self.binance_secret,
                testnet=self.binance_testnet,
            ),
            "bybit": ExchangeConfig(
                api_key=self.bybit_api_key,
                secret=self.bybit_secret,
                testnet=self.bybit_testnet,
            ),
            "okx": ExchangeConfig(
                api_key=self.okx_api_key,
                secret=self.okx_secret,
                passphrase=self.okx_passphrase,
                testnet=self.okx_testnet,
            ),
        }
        return configs[name]


class AISettings(BaseSettings):
    """LLM API keys and model settings."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Anthropic API 직접 연결 (Claude Opus 4.6 단일 모델)
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")

    # 모든 단계를 Claude Opus 4.6으로 통합
    claude_model: str = "claude-opus-4-20250514"
    claude_fallback_model: str = "claude-sonnet-4-20250514"

    # Timeout
    claude_timeout: int = 90


class DatabaseSettings(BaseSettings):
    """Database connection settings."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    database_url: str = Field(
        default="postgresql+asyncpg://alpha:alpha_secret@localhost:5432/alpha_predator",
        alias="DATABASE_URL",
    )

    # Redis TTL settings (seconds)
    redis_price_ttl: int = 86400        # 24 hours
    redis_signal_ttl: int = 3600        # 1 hour
    redis_analysis_ttl: int = 1800      # 30 minutes
    redis_position_ttl: int = 604800    # 7 days


class TelegramSettings(BaseSettings):
    """Telegram bot settings."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    chat_id: str = Field(default="", alias="TELEGRAM_CHAT_ID")
    enabled: bool = True


class MonitoringSettings(BaseSettings):
    """Monitoring and metrics settings."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    prometheus_port: int = Field(default=9090, alias="PROMETHEUS_PORT")
    grafana_port: int = Field(default=3000, alias="GRAFANA_PORT")


class AppSettings(BaseSettings):
    """Master application settings that aggregates all sub-settings."""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_env: AppEnv = Field(default=AppEnv.DEVELOPMENT, alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    paper_trading: bool = Field(default=True, alias="PAPER_TRADING")

    # Sub-settings (loaded separately)
    exchange: ExchangeSettings = Field(default_factory=ExchangeSettings)
    ai: AISettings = Field(default_factory=AISettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    monitoring: MonitoringSettings = Field(default_factory=MonitoringSettings)

    # Sentinel settings
    scan_interval_active: int = 60       # seconds - active market
    scan_interval_quiet: int = 300       # seconds - quiet market
    signal_threshold: int = Field(default=55, alias="SIGNAL_THRESHOLD")

    # Brain settings (AI 분석 주기)
    brain_interval_active: int = Field(default=60, alias="BRAIN_INTERVAL_ACTIVE")   # 1분 (기본)
    brain_interval_quiet: int = Field(default=300, alias="BRAIN_INTERVAL_QUIET")      # 5분

    # AI-First mode: AI가 인간 지표(RSI, MACD 등) 없이 raw 데이터로 직접 사고
    ai_first_mode: bool = Field(default=True, alias="AI_FIRST_MODE")

    # 공격적 매매 모드: 타이트한 손절, 빠른 진입, 높은 레버리지
    aggressive_mode: bool = Field(default=True, alias="AGGRESSIVE_MODE")

    # Symbol filter settings
    min_market_cap_usd: float = 50_000_000     # $50M
    max_market_cap_usd: float = 500_000_000    # $500M
    min_24h_volume_usd: float = 10_000_000     # $10M
    min_listing_age_days: int = 180             # 6 months

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        v = v.upper()
        if v not in valid_levels:
            raise ValueError(f"Invalid log level: {v}. Must be one of {valid_levels}")
        return v

    @property
    def is_production(self) -> bool:
        return self.app_env == AppEnv.PRODUCTION

    @property
    def is_development(self) -> bool:
        return self.app_env == AppEnv.DEVELOPMENT


@lru_cache()
def get_settings() -> AppSettings:
    """Get cached application settings singleton."""
    return AppSettings()
