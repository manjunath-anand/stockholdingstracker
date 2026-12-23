from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Generator


class TimeSeriesStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS daily_baselines (
                    trading_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    previous_close REAL NOT NULL CHECK (previous_close > 0),
                    PRIMARY KEY (trading_date, symbol)
                );
                CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                    slot TEXT PRIMARY KEY,
                    sampled_at TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    market_value REAL NOT NULL,
                    previous_close_value REAL NOT NULL,
                    pnl REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_portfolio_snapshots_date
                    ON portfolio_snapshots (trading_date, sampled_at);
                """
            )

    def save_daily_baselines(self, trading_date: date, closes: dict[str, float]) -> None:
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT OR IGNORE INTO daily_baselines (trading_date, symbol, previous_close)
                VALUES (?, ?, ?)
                """,
                [(trading_date.isoformat(), symbol, close) for symbol, close in closes.items()],
            )

    def get_daily_baselines(self, trading_date: date) -> dict[str, float]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT symbol, previous_close
                FROM daily_baselines
                WHERE trading_date = ?
                """,
                (trading_date.isoformat(),),
            ).fetchall()
        return {row["symbol"]: float(row["previous_close"]) for row in rows}

    def record_snapshot(
        self,
        slot: str,
        sampled_at: str,
        trading_date: date,
        market_value: float,
        previous_close_value: float,
        pnl: float,
    ) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO portfolio_snapshots
                    (slot, sampled_at, trading_date, market_value, previous_close_value, pnl)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    slot,
                    sampled_at,
                    trading_date.isoformat(),
                    market_value,
                    previous_close_value,
                    pnl,
                ),
            )
        return cursor.rowcount == 1

    def recent_snapshots(self, trading_date: date, limit: int = 120) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT slot, sampled_at, market_value, previous_close_value, pnl
                FROM portfolio_snapshots
                WHERE trading_date = ?
                ORDER BY sampled_at DESC
                LIMIT ?
                """,
                (trading_date.isoformat(), limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]
