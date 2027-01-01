from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "watchlist.yaml"


@dataclass(frozen=True)
class Settings:
    holdings: dict[str, int]
    portfolios: dict[str, dict[str, int]]
    sqlite_path: Path
    retention_days: int
    sampling_interval_seconds: int
    consumer_key: str
    mobile_number: str
    ucc: str
    mpin: str
    totp_secret: str


def load_settings(config_path: Path = DEFAULT_CONFIG_PATH) -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    with config_path.open(encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    market = config.get("market", {})
    if "portfolios" in market and "portfolio" in market:
        raise ValueError("Configure either market.portfolios or market.portfolio, not both")
    configured_portfolios = market.get("portfolios")
    if configured_portfolios is None:
        configured_portfolios = {"Portfolio": market.get("portfolio", {})}
    if not isinstance(configured_portfolios, dict) or not configured_portfolios:
        raise ValueError("market.portfolios must map portfolio names to stock holdings")

    portfolios: dict[str, dict[str, int]] = {}
    holdings: dict[str, int] = {}

    def stock_entries(
        group: dict[str, object], group_path: tuple[str, ...] = ()
    ) -> list[tuple[str, object]]:
        entries: list[tuple[str, object]] = []
        for key, value in group.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(
                    "Portfolio symbols and group names must be non-empty strings"
                )
            current_path = (*group_path, key)
            if isinstance(value, dict):
                if not value:
                    raise ValueError(
                        f"Portfolio group {' / '.join(current_path)!r} must not be empty"
                    )
                entries.extend(stock_entries(value, current_path))
            else:
                entries.append((key, value))
        return entries

    for name, portfolio in configured_portfolios.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Portfolio names must be non-empty strings")
        if not isinstance(portfolio, dict) or not portfolio:
            raise ValueError(f"Portfolio {name!r} must map stock symbols to share quantities")

        portfolio_holdings: dict[str, int] = {}
        for symbol, quantity in stock_entries(portfolio):
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 0
            ):
                raise ValueError(
                    f"Share quantity for {symbol} must be a non-negative integer"
                )
            normalized_symbol = symbol.strip().upper()
            if normalized_symbol in portfolio_holdings:
                if portfolio_holdings[normalized_symbol] != quantity:
                    raise ValueError(
                        f"Stock {normalized_symbol} appears more than once in portfolio "
                        f"{name!r} with different quantities"
                    )
                continue
            portfolio_holdings[normalized_symbol] = quantity
            holdings[normalized_symbol] = holdings.get(normalized_symbol, 0) + quantity
        portfolios[name.strip()] = portfolio_holdings
    if not any(holdings.values()):
        raise ValueError("At least one portfolio holding must have a positive share quantity")

    storage = config.get("storage", {})
    sqlite_path = Path(storage.get("sqlite_path", "data/holdings.db"))
    if not sqlite_path.is_absolute():
        sqlite_path = PROJECT_ROOT / sqlite_path

    retention_days = storage.get("retention_days", 1)
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or retention_days < 1
    ):
        raise ValueError("storage.retention_days must be a positive integer")

    sampling_interval_seconds = storage.get("sampling_interval_seconds", 60)
    if (
        isinstance(sampling_interval_seconds, bool)
        or not isinstance(sampling_interval_seconds, int)
        or sampling_interval_seconds <= 0
        or sampling_interval_seconds % 30 != 0
    ):
        raise ValueError(
            "storage.sampling_interval_seconds must be a positive multiple of 30"
        )

    return Settings(
        holdings=holdings,
        portfolios=portfolios,
        sqlite_path=sqlite_path,
        retention_days=retention_days,
        sampling_interval_seconds=sampling_interval_seconds,
        consumer_key=os.getenv("KOTAK_CONSUMER_KEY", ""),
        mobile_number=os.getenv("KOTAK_MOBILE_NUMBER", ""),
        ucc=os.getenv("KOTAK_UCC", ""),
        mpin=os.getenv("KOTAK_MPIN", ""),
        totp_secret=os.getenv("KOTAK_TOTP_SECRET", ""),
    )


def validate_credentials(settings: Settings) -> None:
    missing = [
        name
        for name, value in (
            ("KOTAK_CONSUMER_KEY", settings.consumer_key),
            ("KOTAK_MOBILE_NUMBER", settings.mobile_number),
            ("KOTAK_UCC", settings.ucc),
            ("KOTAK_MPIN", settings.mpin),
            ("KOTAK_TOTP_SECRET", settings.totp_secret),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"Missing Kotak Neo credentials: {', '.join(missing)}")
