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
    sqlite_path: Path
    consumer_key: str
    mobile_number: str
    ucc: str
    mpin: str
    totp_secret: str


def load_settings(config_path: Path = DEFAULT_CONFIG_PATH) -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    with config_path.open(encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    portfolio = config.get("market", {}).get("portfolio", {})
    if not isinstance(portfolio, dict) or not portfolio:
        raise ValueError("market.portfolio must map stock symbols to share quantities")

    holdings: dict[str, int] = {}
    for symbol, quantity in portfolio.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Portfolio symbols must be non-empty strings")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
            raise ValueError(f"Share quantity for {symbol} must be a non-negative integer")
        holdings[symbol.strip().upper()] = quantity
    if not any(holdings.values()):
        raise ValueError("At least one portfolio holding must have a positive share quantity")

    sqlite_path = Path(config.get("storage", {}).get("sqlite_path", "data/holdings.db"))
    if not sqlite_path.is_absolute():
        sqlite_path = PROJECT_ROOT / sqlite_path

    return Settings(
        holdings=holdings,
        sqlite_path=sqlite_path,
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
