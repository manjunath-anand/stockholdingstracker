from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from typing import Any, Generator

from .portfolio_features import (
    PortfolioProfitObservation,
    calculate_profit_metrics,
    calculate_streaks,
)
from .portfolio_nifty import (
    MarketBar,
    PortfolioNiftyInput,
    calculate_nifty_indicators,
    calculate_directional_features,
)
from .schedule import INDIA_TIMEZONE, MARKET_START

_PROFIT_METRIC_COLUMNS = (
    "profit_level_ratio",
    "profit_positive_streak_min",
    "profit_positive_ratio_15m",
    "profit_slope_3m",
    "profit_growth_consistency_3m",
    "profit_slope_10m",
    "profit_growth_consistency_10m",
    "profit_trend_r2_10m",
)
_DERIVED_FEATURE_COLUMNS = (
    "nifty_return_5m",
    "adx_change_5m",
    "adx_14_1m",
    "plus_di_14_1m",
    "minus_di_14_1m",
    "di_spread_1m",
    "adx_14_5m",
    "plus_di_14_5m",
    "minus_di_14_5m",
    "di_spread_5m",
    "di_spread_change_3m",
    "adx_change_3m",
)
_FORWARD_TARGET_COLUMNS = (
    "nifty_forward_return_1m",
    "nifty_forward_return_3m",
    "nifty_forward_return_5m",
    "nifty_forward_return_15m",
    "nifty_forward_move_atr_5m",
    "nifty_forward_move_atr_15m",
    "nifty_forward_efficiency_15m",
)
_FORWARD_TARGETS_TABLE_COLUMNS = """
    ts_ist TEXT NOT NULL,
    portfolio_id TEXT NOT NULL,
    session_date TEXT NOT NULL,
    nifty_forward_return_1m REAL,
    nifty_forward_return_3m REAL,
    nifty_forward_return_5m REAL,
    nifty_forward_return_15m REAL,
    nifty_forward_move_atr_5m REAL,
    nifty_forward_move_atr_15m REAL,
    nifty_forward_efficiency_15m REAL,
    PRIMARY KEY (ts_ist, portfolio_id)
"""

_RAW_TABLE_COLUMNS = """
    ts_ist TEXT NOT NULL,
    portfolio_id TEXT NOT NULL,
    session_date TEXT NOT NULL,
    profit REAL,
    portfolio_ref_value REAL,
    pos_streak_min REAL,
    neg_streak_min REAL,
    inc_streak_min REAL,
    dec_streak_min REAL,
    nifty_ltp REAL,
    nifty_high REAL,
    nifty_low REAL,
    vwap REAL,
    atr_14 REAL,
    ema_fast_slow_spread_atr REAL,
    vwap_dist_atr REAL,
    trend_slope_atr REAL,
    adx_14 REAL,
    profit_level_ratio REAL,
    profit_positive_streak_min REAL,
    profit_positive_ratio_15m REAL,
    profit_slope_3m REAL,
    profit_growth_consistency_3m REAL,
    profit_slope_10m REAL,
    profit_growth_consistency_10m REAL,
    profit_trend_r2_10m REAL,
    nifty_return_5m REAL,
    adx_change_5m REAL,
    adx_14_1m REAL,
    plus_di_14_1m REAL,
    minus_di_14_1m REAL,
    di_spread_1m REAL,
    adx_14_5m REAL,
    plus_di_14_5m REAL,
    minus_di_14_5m REAL,
    di_spread_5m REAL,
    di_spread_change_3m REAL,
    adx_change_3m REAL,
    PRIMARY KEY (ts_ist, portfolio_id)
"""
_RAW_TABLE_COLUMN_NAMES = (
    "ts_ist",
    "portfolio_id",
    "session_date",
    "profit",
    "portfolio_ref_value",
    "pos_streak_min",
    "neg_streak_min",
    "inc_streak_min",
    "dec_streak_min",
    "nifty_ltp",
    "nifty_high",
    "nifty_low",
    "vwap",
    "atr_14",
    "ema_fast_slow_spread_atr",
    "vwap_dist_atr",
    "trend_slope_atr",
    "adx_14",
    *_PROFIT_METRIC_COLUMNS,
    *_DERIVED_FEATURE_COLUMNS,
)


_OBSERVATION_COLUMNS = """
    timestamp TEXT NOT NULL,
    trading_date TEXT NOT NULL,
    portfolio TEXT NOT NULL,
    index_symbol TEXT,
    index_price REAL,
    index_price_change REAL,
    profit REAL NOT NULL,
    positive_duration REAL NOT NULL,
    negative_duration REAL NOT NULL,
    profit_increasing_duration REAL NOT NULL,
    profit_decreasing_duration REAL NOT NULL,
    portfolio_reference_value REAL NOT NULL,
    index_return_3m REAL,
    target_30s REAL,
    target_1m REAL,
    target_3m REAL,
    target_5m REAL,
    target_15m REAL,
    PRIMARY KEY (timestamp, portfolio)
"""
_OBSERVATION_COLUMN_NAMES = (
    "timestamp",
    "trading_date",
    "portfolio",
    "index_symbol",
    "index_price",
    "index_price_change",
    "profit",
    "positive_duration",
    "negative_duration",
    "profit_increasing_duration",
    "profit_decreasing_duration",
    "portfolio_reference_value",
    "index_return_3m",
    "target_30s",
    "target_1m",
    "target_3m",
    "target_5m",
    "target_15m",
)


class TimeSeriesStore:
    def __init__(
        self,
        path: Path,
        retention_days: int = 1,
        sampling_interval_seconds: int = 60,
    ):
        if (
            isinstance(retention_days, bool)
            or not isinstance(retention_days, int)
            or retention_days < 1
        ):
            raise ValueError("retention_days must be a positive integer")
        if (
            isinstance(sampling_interval_seconds, bool)
            or not isinstance(sampling_interval_seconds, int)
            or sampling_interval_seconds <= 0
        ):
            raise ValueError("sampling_interval_seconds must be a positive integer")
        self.path = path
        self.retention_days = retention_days
        self.sampling_interval_seconds = sampling_interval_seconds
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
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_baselines (
                    trading_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    previous_close REAL NOT NULL CHECK (previous_close > 0),
                    PRIMARY KEY (trading_date, symbol)
                )
                """
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS portfolio_observations ("
                + _OBSERVATION_COLUMNS
                + ")"
            )
            self._migrate_observation_columns(connection)
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_portfolio_observations_date
                ON portfolio_observations (trading_date, portfolio, timestamp)
                """
            )
            self._create_raw_table(connection)
            self._create_raw_views(connection)
            self._create_forward_targets_table(connection)
            self._purge_expired(connection)

    @staticmethod
    def _migrate_observation_columns(connection: sqlite3.Connection) -> None:
        rows = connection.execute(
            "PRAGMA table_info(portfolio_observations)"
        ).fetchall()
        existing_names = {row["name"] for row in rows}
        has_required_index_fields = any(
            row["name"] in {"index_symbol", "index_price", "index_price_change"}
            and row["notnull"]
            for row in rows
        )
        if existing_names == set(_OBSERVATION_COLUMN_NAMES) and not has_required_index_fields:
            return

        connection.execute(
            "CREATE TABLE portfolio_observations_migrated ("
            + _OBSERVATION_COLUMNS
            + ")"
        )
        shared_columns = [
            name for name in _OBSERVATION_COLUMN_NAMES if name in existing_names
        ]
        if shared_columns:
            column_list = ", ".join(shared_columns)
            connection.execute(
                "INSERT INTO portfolio_observations_migrated ("
                + column_list
                + ") SELECT "
                + column_list
                + " FROM portfolio_observations"
            )
        connection.execute("DROP TABLE portfolio_observations")
        connection.execute(
            "ALTER TABLE portfolio_observations_migrated "
            "RENAME TO portfolio_observations"
        )

    @staticmethod
    def _create_raw_table(connection: sqlite3.Connection) -> None:
        table_exists = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'portfolio_nifty_raw'
            """
        ).fetchone()
        if table_exists is None:
            connection.execute(
                "CREATE TABLE portfolio_nifty_raw (" + _RAW_TABLE_COLUMNS + ")"
            )
        else:
            existing_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(portfolio_nifty_raw)"
                ).fetchall()
            }
            if existing_columns != set(_RAW_TABLE_COLUMN_NAMES):
                if not connection.in_transaction:
                    connection.execute("BEGIN IMMEDIATE")
                connection.execute("DROP VIEW IF EXISTS portfolio_nifty_attribution")
                connection.execute("DROP VIEW IF EXISTS portfolio_nifty_returns")
                connection.execute(
                    "DROP TRIGGER IF EXISTS portfolio_nifty_raw_no_insert_duplicate"
                )
                connection.execute(
                    "DROP TRIGGER IF EXISTS portfolio_nifty_raw_no_update"
                )
                connection.execute(
                    "DROP TRIGGER IF EXISTS portfolio_nifty_raw_no_delete"
                )
                connection.execute(
                    "CREATE TABLE portfolio_nifty_raw_migrated ("
                    + _RAW_TABLE_COLUMNS
                    + ")"
                )
                select_columns = []
                for name in _RAW_TABLE_COLUMN_NAMES:
                    if name in existing_columns:
                        select_columns.append(name)
                    elif name == "profit" and {
                        "profit_realized",
                        "profit_unrealized",
                    } & existing_columns:
                        realized = (
                            "profit_realized"
                            if "profit_realized" in existing_columns
                            else "NULL"
                        )
                        unrealized = (
                            "profit_unrealized"
                            if "profit_unrealized" in existing_columns
                            else "NULL"
                        )
                        select_columns.append(
                            "CASE WHEN "
                            + realized
                            + " IS NULL AND "
                            + unrealized
                            + " IS NULL THEN NULL ELSE COALESCE("
                            + realized
                            + ", 0) + COALESCE("
                            + unrealized
                            + ", 0) END"
                        )
                    else:
                        select_columns.append("NULL")
                connection.execute(
                    "INSERT INTO portfolio_nifty_raw_migrated ("
                    + ", ".join(_RAW_TABLE_COLUMN_NAMES)
                    + ") SELECT "
                    + ", ".join(select_columns)
                    + " FROM portfolio_nifty_raw"
                )
                connection.execute("DROP TABLE portfolio_nifty_raw")
                connection.execute(
                    "ALTER TABLE portfolio_nifty_raw_migrated "
                    "RENAME TO portfolio_nifty_raw"
                )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_portfolio_nifty_raw_session
            ON portfolio_nifty_raw (session_date, portfolio_id, ts_ist)
            """
        )
        connection.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS portfolio_nifty_raw_no_insert_duplicate
            BEFORE INSERT ON portfolio_nifty_raw
            WHEN EXISTS (
                SELECT 1 FROM portfolio_nifty_raw
                WHERE ts_ist = NEW.ts_ist AND portfolio_id = NEW.portfolio_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'portfolio_nifty_raw is append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_nifty_raw_no_update
            BEFORE UPDATE ON portfolio_nifty_raw
            BEGIN
                SELECT RAISE(ABORT, 'portfolio_nifty_raw is append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_nifty_raw_no_delete
            BEFORE DELETE ON portfolio_nifty_raw
            BEGIN
                SELECT RAISE(ABORT, 'portfolio_nifty_raw is append-only');
            END;
            """
        )

    @staticmethod
    def _create_raw_views(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            DROP VIEW IF EXISTS portfolio_nifty_attribution;
            DROP VIEW IF EXISTS portfolio_nifty_returns;
            CREATE VIEW portfolio_nifty_returns AS
            WITH lagged AS (
                SELECT raw.*,
                    (
                        SELECT prior.profit
                        FROM portfolio_nifty_raw AS prior
                        WHERE prior.portfolio_id = raw.portfolio_id
                            AND prior.session_date = raw.session_date
                            AND prior.ts_ist < raw.ts_ist
                            AND abs(
                                (julianday(raw.ts_ist) - julianday(prior.ts_ist))
                                * 1440.0 - 1.0
                            ) < 1e-6
                        ORDER BY prior.ts_ist DESC
                        LIMIT 1
                    ) AS previous_profit,
                    LAG(nifty_ltp, 1) OVER series AS nifty_ltp_1,
                    LAG(nifty_ltp, 3) OVER series AS nifty_ltp_3,
                    LAG(nifty_ltp, 5) OVER series AS nifty_ltp_5
                FROM portfolio_nifty_raw AS raw
                WINDOW series AS (
                    PARTITION BY portfolio_id, session_date
                    ORDER BY ts_ist
                )
            ),
            returns AS (
                SELECT lagged.*,
                    CASE WHEN nifty_ltp > 0 AND nifty_ltp_1 > 0
                        THEN ln(nifty_ltp / nifty_ltp_1) END AS r_1,
                    CASE WHEN nifty_ltp > 0 AND nifty_ltp_3 > 0
                        THEN ln(nifty_ltp / nifty_ltp_3) END AS r_3,
                    CASE WHEN nifty_ltp > 0 AND nifty_ltp_5 > 0
                        THEN ln(nifty_ltp / nifty_ltp_5) END AS r_5,
                    CASE WHEN profit IS NOT NULL
                            AND previous_profit IS NOT NULL
                        THEN profit - previous_profit END AS pnl_delta_1m
                FROM lagged
            ),
            future_15m_path AS (
                SELECT current.portfolio_id, current.session_date, current.ts_ist,
                    COUNT(future.ts_ist) AS future_point_count,
                    COUNT(future.nifty_ltp) AS valid_future_price_count,
                    COUNT(previous.nifty_ltp) AS valid_previous_price_count,
                    SUM(ABS(future.nifty_ltp - previous.nifty_ltp)) AS path_length
                FROM portfolio_nifty_raw AS current
                LEFT JOIN portfolio_nifty_raw AS future
                    ON future.portfolio_id = current.portfolio_id
                    AND future.session_date = current.session_date
                    AND future.ts_ist > current.ts_ist
                    AND ROUND(
                        (julianday(future.ts_ist) - julianday(current.ts_ist))
                        * 1440.0
                    ) BETWEEN 1 AND 15
                    AND ABS(
                        (julianday(future.ts_ist) - julianday(current.ts_ist))
                        * 1440.0 - ROUND(
                            (julianday(future.ts_ist) - julianday(current.ts_ist))
                            * 1440.0
                        )
                    ) < 1e-6
                LEFT JOIN portfolio_nifty_raw AS previous
                    ON previous.portfolio_id = future.portfolio_id
                    AND previous.session_date = future.session_date
                    AND ABS(
                        (julianday(future.ts_ist) - julianday(previous.ts_ist))
                        * 1440.0 - 1.0
                    ) < 1e-6
                GROUP BY current.portfolio_id, current.session_date, current.ts_ist
            ),
            forward_targets AS (
                SELECT current.portfolio_id, current.session_date, current.ts_ist,
                    CASE WHEN current.nifty_ltp > 0
                            AND future_1.nifty_ltp IS NOT NULL
                        THEN (future_1.nifty_ltp - current.nifty_ltp)
                            / current.nifty_ltp END
                        AS nifty_forward_return_1m,
                    CASE WHEN current.nifty_ltp > 0
                            AND future_3.nifty_ltp IS NOT NULL
                        THEN (future_3.nifty_ltp - current.nifty_ltp)
                            / current.nifty_ltp END
                        AS nifty_forward_return_3m,
                    CASE WHEN current.nifty_ltp > 0
                            AND future_5.nifty_ltp IS NOT NULL
                        THEN (future_5.nifty_ltp - current.nifty_ltp)
                            / current.nifty_ltp END
                        AS nifty_forward_return_5m,
                    CASE WHEN current.nifty_ltp > 0
                            AND future_15.nifty_ltp IS NOT NULL
                        THEN (future_15.nifty_ltp - current.nifty_ltp)
                            / current.nifty_ltp END
                        AS nifty_forward_return_15m,
                    CASE WHEN current.atr_14 > 0
                            AND future_5.nifty_ltp IS NOT NULL
                            AND current.nifty_ltp IS NOT NULL
                        THEN (future_5.nifty_ltp - current.nifty_ltp)
                            / current.atr_14 END
                        AS nifty_forward_move_atr_5m,
                    CASE WHEN current.atr_14 > 0
                            AND future_15.nifty_ltp IS NOT NULL
                            AND current.nifty_ltp IS NOT NULL
                        THEN (future_15.nifty_ltp - current.nifty_ltp)
                            / current.atr_14 END
                        AS nifty_forward_move_atr_15m,
                    CASE WHEN current.nifty_ltp IS NOT NULL
                            AND future_15.nifty_ltp IS NOT NULL
                            AND path.future_point_count = 15
                            AND path.valid_future_price_count = 15
                            AND path.valid_previous_price_count = 15
                            AND path.path_length > 0
                        THEN ABS(future_15.nifty_ltp - current.nifty_ltp)
                            / path.path_length END
                        AS nifty_forward_efficiency_15m
                FROM portfolio_nifty_raw AS current
                LEFT JOIN portfolio_nifty_raw AS future_1
                    ON future_1.portfolio_id = current.portfolio_id
                    AND future_1.session_date = current.session_date
                    AND ABS(
                        (julianday(future_1.ts_ist) - julianday(current.ts_ist))
                        * 1440.0 - 1.0
                    ) < 1e-6
                LEFT JOIN portfolio_nifty_raw AS future_3
                    ON future_3.portfolio_id = current.portfolio_id
                    AND future_3.session_date = current.session_date
                    AND ABS(
                        (julianday(future_3.ts_ist) - julianday(current.ts_ist))
                        * 1440.0 - 3.0
                    ) < 1e-6
                LEFT JOIN portfolio_nifty_raw AS future_5
                    ON future_5.portfolio_id = current.portfolio_id
                    AND future_5.session_date = current.session_date
                    AND ABS(
                        (julianday(future_5.ts_ist) - julianday(current.ts_ist))
                        * 1440.0 - 5.0
                    ) < 1e-6
                LEFT JOIN portfolio_nifty_raw AS future_15
                    ON future_15.portfolio_id = current.portfolio_id
                    AND future_15.session_date = current.session_date
                    AND ABS(
                        (julianday(future_15.ts_ist) - julianday(current.ts_ist))
                        * 1440.0 - 15.0
                    ) < 1e-6
                LEFT JOIN future_15m_path AS path
                    ON path.portfolio_id = current.portfolio_id
                    AND path.session_date = current.session_date
                    AND path.ts_ist = current.ts_ist
            )
            SELECT returns.*,
                pnl_delta_1m AS y,
                r_1 AS x,
                forward_targets.nifty_forward_return_1m,
                forward_targets.nifty_forward_return_3m,
                forward_targets.nifty_forward_return_5m,
                forward_targets.nifty_forward_return_15m,
                forward_targets.nifty_forward_move_atr_5m,
                forward_targets.nifty_forward_move_atr_15m,
                forward_targets.nifty_forward_efficiency_15m
            FROM returns
            JOIN forward_targets
                ON forward_targets.portfolio_id = returns.portfolio_id
                AND forward_targets.session_date = returns.session_date
                AND forward_targets.ts_ist = returns.ts_ist;

            CREATE VIEW portfolio_nifty_attribution AS
            WITH pairs AS (
                SELECT portfolio_id, session_date, ts_ist, x, y,
                    CASE WHEN x IS NOT NULL AND y IS NOT NULL THEN x END AS pair_x,
                    CASE WHEN x IS NOT NULL AND y IS NOT NULL THEN y END AS pair_y
                FROM portfolio_nifty_returns
            ),
            rolling AS (
                SELECT pairs.*,
                    COUNT(pair_x) OVER window_30 AS sample_count,
                    AVG(pair_x) OVER window_30 AS mean_x,
                    AVG(pair_y) OVER window_30 AS mean_y,
                    AVG(pair_x * pair_y) OVER window_30 AS mean_xy,
                    AVG(pair_x * pair_x) OVER window_30 AS mean_x2,
                    AVG(pair_y * pair_y) OVER window_30 AS mean_y2
                FROM pairs
                WINDOW window_30 AS (
                    PARTITION BY portfolio_id, session_date
                    ORDER BY ts_ist
                    ROWS BETWEEN 29 PRECEDING AND CURRENT ROW
                )
            ),
            moments AS (
                SELECT rolling.*,
                    mean_xy - mean_x * mean_y AS cov_30,
                    mean_x2 - mean_x * mean_x AS var_x_30,
                    mean_y2 - mean_y * mean_y AS var_y_30
                FROM rolling
            ),
            correlated AS (
                SELECT moments.*,
                    CASE WHEN sample_count = 30 AND var_x_30 > 1e-18
                        THEN cov_30 / var_x_30 END AS beta_30,
                    CASE WHEN sample_count = 30
                            AND var_x_30 > 1e-18 AND var_y_30 > 1e-18
                        THEN cov_30 / sqrt(var_x_30 * var_y_30) END AS corr_30
                FROM moments
            )
            SELECT correlated.*,
                corr_30 * corr_30 AS r2_30
            FROM correlated;
            """
        )

    def _purge_expired(self, connection: sqlite3.Connection) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.retention_days)
        baseline_cutoff = date.today() - timedelta(days=self.retention_days)
        connection.execute(
            "DELETE FROM portfolio_observations WHERE trading_date < ?",
            (baseline_cutoff.isoformat(),),
        )
        connection.execute(
            "DELETE FROM daily_baselines WHERE trading_date < ?",
            (baseline_cutoff.isoformat(),),
        )
        legacy_snapshot_table = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'portfolio_snapshots'
            """
        ).fetchone()
        if legacy_snapshot_table is not None:
            connection.execute(
                """
                DELETE FROM portfolio_snapshots
                WHERE julianday(sampled_at) < julianday(?)
                """,
                (cutoff.isoformat(),),
            )

    def save_daily_baselines(self, trading_date: date, closes: dict[str, float]) -> None:
        with self._connect() as connection:
            self._purge_expired(connection)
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

    def record_observation(
        self,
        timestamp: datetime,
        trading_date: date,
        portfolio: str,
        profit: float,
        portfolio_reference_value: float,
    ) -> bool:
        if portfolio_reference_value <= 0:
            raise ValueError("portfolio_reference_value must be positive")

        timestamp_text = timestamp.isoformat(timespec="seconds")
        with self._connect() as connection:
            self._purge_expired(connection)
            history_rows = connection.execute(
                """
                SELECT timestamp, profit AS profit_total, positive_duration,
                    negative_duration, profit_increasing_duration,
                    profit_decreasing_duration
                FROM portfolio_observations
                WHERE trading_date = ? AND portfolio = ? AND timestamp < ?
                ORDER BY timestamp DESC
                LIMIT 2
                """,
                (trading_date.isoformat(), portfolio, timestamp_text),
            ).fetchall()
            history = [dict(row) for row in reversed(history_rows)]
            features = calculate_streaks(timestamp, profit, history)
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO portfolio_observations (
                    timestamp, trading_date, portfolio, profit,
                    positive_duration, negative_duration,
                    profit_increasing_duration, profit_decreasing_duration,
                    portfolio_reference_value
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp_text,
                    trading_date.isoformat(),
                    portfolio,
                    profit,
                    features["positive_duration"],
                    features["negative_duration"],
                    features["profit_increasing_duration"],
                    features["profit_decreasing_duration"],
                    portfolio_reference_value,
                ),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _create_forward_targets_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS portfolio_nifty_forward_targets ("
            + _FORWARD_TARGETS_TABLE_COLUMNS
            + ")"
        )
        existing_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(portfolio_nifty_forward_targets)"
            ).fetchall()
        }
        for column_name in (
            "nifty_forward_return_1m",
            "nifty_forward_return_3m",
        ):
            if column_name not in existing_columns:
                connection.execute(
                    f"ALTER TABLE portfolio_nifty_forward_targets "
                    f"ADD COLUMN {column_name} REAL"
                )

        column_names = ", ".join(
            ("ts_ist", "portfolio_id", "session_date", *_FORWARD_TARGET_COLUMNS)
        )
        targets = connection.execute(
            f"SELECT {column_names} FROM portfolio_nifty_returns"
        ).fetchall()
        if targets:
            connection.executemany(
                f"INSERT OR IGNORE INTO portfolio_nifty_forward_targets "
                f"({column_names}) VALUES ({', '.join('?' for _ in range(3 + len(_FORWARD_TARGET_COLUMNS)))})",
                [tuple(row) for row in targets],
            )

    @staticmethod
    def _persist_recent_forward_targets(
        connection: sqlite3.Connection,
        portfolio_id: str,
        session_date: str,
        timestamp_text: str,
    ) -> None:
        timestamp = datetime.fromisoformat(timestamp_text)
        first_timestamp = (timestamp - timedelta(minutes=15)).isoformat(
            timespec="seconds"
        )
        column_names = ", ".join(
            ("ts_ist", "portfolio_id", "session_date", *_FORWARD_TARGET_COLUMNS)
        )
        target_rows = connection.execute(
            f"""
            SELECT {column_names}
            FROM portfolio_nifty_returns
            WHERE portfolio_id = ? AND session_date = ?
                AND ts_ist >= ? AND ts_ist <= ?
            ORDER BY ts_ist
            """,
            (portfolio_id, session_date, first_timestamp, timestamp_text),
        ).fetchall()
        if target_rows:
            connection.executemany(
                f"INSERT OR REPLACE INTO portfolio_nifty_forward_targets "
                f"({column_names}) VALUES ({', '.join('?' for _ in range(3 + len(_FORWARD_TARGET_COLUMNS)))})",
                [tuple(row) for row in target_rows],
            )

    def record_portfolio_nifty_raw(self, sample: PortfolioNiftyInput) -> bool:
        if not sample.portfolio_id.strip():
            raise ValueError("portfolio_id must be non-empty")
        for field in (
            "profit",
            "portfolio_ref_value",
            "nifty_ltp",
            "nifty_high",
            "nifty_low",
            "vwap",
        ):
            value = getattr(sample, field)
            if value is not None and (
                not isinstance(value, (int, float)) or not isfinite(value)
            ):
                raise ValueError(f"{field} must be finite or None")
        if sample.nifty_ltp is not None and sample.nifty_ltp <= 0:
            raise ValueError("nifty_ltp must be positive")
        if (
            sample.nifty_high is not None
            and sample.nifty_low is not None
            and sample.nifty_high < sample.nifty_low
        ):
            raise ValueError("nifty_high must be at least nifty_low")
        if sample.ts_ist.tzinfo is None or sample.ts_ist.utcoffset() is None:
            raise ValueError("ts_ist must be timezone-aware")
        local_timestamp = sample.ts_ist.astimezone(INDIA_TIMEZONE)
        if local_timestamp.date() != sample.session_date:
            raise ValueError("ts_ist date must match session_date in IST")
        session_open = datetime.combine(
            sample.session_date, MARKET_START, tzinfo=INDIA_TIMEZONE
        )
        if local_timestamp < session_open:
            raise ValueError("ts_ist must be at or after the market open")
        timestamp_text = local_timestamp.isoformat(timespec="seconds")

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            duplicate = connection.execute(
                """
                SELECT 1 FROM portfolio_nifty_raw
                WHERE ts_ist = ? AND portfolio_id = ?
                """,
                (timestamp_text, sample.portfolio_id),
            ).fetchone()
            if duplicate is not None:
                return False
            latest = connection.execute(
                """
                SELECT ts_ist FROM portfolio_nifty_raw
                WHERE portfolio_id = ? AND session_date = ?
                ORDER BY ts_ist DESC LIMIT 1
                """,
                (sample.portfolio_id, sample.session_date.isoformat()),
            ).fetchone()
            if latest is not None and timestamp_text <= latest["ts_ist"]:
                raise ValueError("ts_ist must be strictly increasing within a session")
            history_rows = connection.execute(
                """
                SELECT ts_ist, nifty_ltp, nifty_high, nifty_low, vwap,
                    profit, portfolio_ref_value
                FROM portfolio_nifty_raw
                WHERE portfolio_id = ? AND session_date = ? AND ts_ist < ?
                ORDER BY ts_ist
                """,
                (sample.portfolio_id, sample.session_date.isoformat(), timestamp_text),
            ).fetchall()
            history = [
                MarketBar(
                    nifty_ltp=row["nifty_ltp"],
                    nifty_high=row["nifty_high"],
                    nifty_low=row["nifty_low"],
                    vwap=row["vwap"],
                )
                for row in history_rows
            ]
            profit_history = [
                PortfolioProfitObservation(
                    timestamp=datetime.fromisoformat(row["ts_ist"]),
                    profit=row["profit"],
                    portfolio_reference_value=row["portfolio_ref_value"],
                )
                for row in history_rows
            ]
            indicators = calculate_nifty_indicators(
                history,
                MarketBar(
                    nifty_ltp=sample.nifty_ltp,
                    nifty_high=sample.nifty_high,
                    nifty_low=sample.nifty_low,
                    vwap=sample.vwap,
                ),
            )
            directional_features = calculate_directional_features(
                [
                    (
                        datetime.fromisoformat(row["ts_ist"]),
                        MarketBar(
                            nifty_ltp=row["nifty_ltp"],
                            nifty_high=row["nifty_high"],
                            nifty_low=row["nifty_low"],
                        ),
                    )
                    for row in history_rows
                ]
                + [
                    (
                        local_timestamp,
                        MarketBar(
                            nifty_ltp=sample.nifty_ltp,
                            nifty_high=sample.nifty_high,
                            nifty_low=sample.nifty_low,
                        ),
                    )
                ],
                local_timestamp,
                datetime.combine(
                    sample.session_date, MARKET_START, tzinfo=INDIA_TIMEZONE
                ),
                self.sampling_interval_seconds,
            )
            profit_metrics = calculate_profit_metrics(
                profit_history,
                PortfolioProfitObservation(
                    timestamp=local_timestamp,
                    profit=sample.profit,
                    portfolio_reference_value=sample.portfolio_ref_value,
                ),
            )
            prior_5m_timestamp = (
                local_timestamp - timedelta(minutes=5)
            ).isoformat(timespec="seconds")
            prior_5m = connection.execute(
                """
                SELECT nifty_ltp, adx_14
                FROM portfolio_nifty_raw
                WHERE portfolio_id = ?
                    AND session_date = ?
                    AND ts_ist = ?
                LIMIT 1
                """,
                (
                    sample.portfolio_id,
                    sample.session_date.isoformat(),
                    prior_5m_timestamp,
                ),
            ).fetchone()
            nifty_return_5m = (
                (sample.nifty_ltp - prior_5m["nifty_ltp"])
                / prior_5m["nifty_ltp"]
                if prior_5m is not None
                and sample.nifty_ltp is not None
                and prior_5m["nifty_ltp"] is not None
                and isfinite(float(prior_5m["nifty_ltp"]))
                and float(prior_5m["nifty_ltp"]) > 0
                else None
            )
            adx_change_5m = (
                indicators["adx_14"] - prior_5m["adx_14"]
                if prior_5m is not None
                and indicators["adx_14"] is not None
                and prior_5m["adx_14"] is not None
                else None
            )

            prior_rows = connection.execute(
                """
                SELECT ts_ist, profit AS profit_total,
                    pos_streak_min, neg_streak_min, inc_streak_min, dec_streak_min
                FROM portfolio_nifty_raw
                WHERE portfolio_id = ? AND session_date = ? AND ts_ist < ?
                ORDER BY ts_ist DESC
                LIMIT 2
                """,
                (sample.portfolio_id, sample.session_date.isoformat(), timestamp_text),
            ).fetchall()
            streak_history = [
                {
                    "timestamp": row["ts_ist"],
                    "profit_total": row["profit_total"],
                    "positive_duration": row["pos_streak_min"],
                    "negative_duration": row["neg_streak_min"],
                    "profit_increasing_duration": row["inc_streak_min"],
                    "profit_decreasing_duration": row["dec_streak_min"],
                }
                for row in reversed(prior_rows)
            ]
            streaks = calculate_streaks(
                local_timestamp, sample.profit, streak_history
            )
            cursor = connection.execute(
                """
                INSERT INTO portfolio_nifty_raw (
                    ts_ist, portfolio_id, session_date, profit,
                    portfolio_ref_value,
                    pos_streak_min, neg_streak_min, inc_streak_min, dec_streak_min,
                    nifty_ltp, nifty_high, nifty_low, vwap, atr_14,
                    ema_fast_slow_spread_atr, vwap_dist_atr,
                    trend_slope_atr, adx_14, profit_level_ratio,
                    profit_positive_streak_min, profit_positive_ratio_15m,
                    profit_slope_3m, profit_growth_consistency_3m,
                    profit_slope_10m, profit_growth_consistency_10m,
                    profit_trend_r2_10m, nifty_return_5m, adx_change_5m,
                    adx_14_1m, plus_di_14_1m, minus_di_14_1m, di_spread_1m,
                    adx_14_5m, plus_di_14_5m, minus_di_14_5m, di_spread_5m,
                    di_spread_change_3m, adx_change_3m
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp_text,
                    sample.portfolio_id,
                    sample.session_date.isoformat(),
                    sample.profit,
                    sample.portfolio_ref_value,
                    streaks["positive_duration"],
                    streaks["negative_duration"],
                    streaks["profit_increasing_duration"],
                    streaks["profit_decreasing_duration"],
                    sample.nifty_ltp,
                    sample.nifty_high,
                    sample.nifty_low,
                    sample.vwap,
                    indicators["atr_14"],
                    indicators["ema_fast_slow_spread_atr"],
                    indicators["vwap_dist_atr"],
                    indicators["trend_slope_atr"],
                    indicators["adx_14"],
                    profit_metrics["profit_level_ratio"],
                    profit_metrics["profit_positive_streak_min"],
                    profit_metrics["profit_positive_ratio_15m"],
                    profit_metrics["profit_slope_3m"],
                    profit_metrics["profit_growth_consistency_3m"],
                    profit_metrics["profit_slope_10m"],
                    profit_metrics["profit_growth_consistency_10m"],
                    profit_metrics["profit_trend_r2_10m"],
                    nifty_return_5m,
                    adx_change_5m,
                    directional_features["adx_14_1m"],
                    directional_features["plus_di_14_1m"],
                    directional_features["minus_di_14_1m"],
                    directional_features["di_spread_1m"],
                    directional_features["adx_14_5m"],
                    directional_features["plus_di_14_5m"],
                    directional_features["minus_di_14_5m"],
                    directional_features["di_spread_5m"],
                    directional_features["di_spread_change_3m"],
                    directional_features["adx_change_3m"],
                ),
            )
            self._persist_recent_forward_targets(
                connection,
                sample.portfolio_id,
                sample.session_date.isoformat(),
                timestamp_text,
            )
        return cursor.rowcount == 1

    def recent_observations(
        self, trading_date: date, portfolio: str, limit: int = 120
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT timestamp, profit
                FROM portfolio_observations
                WHERE trading_date = ? AND portfolio = ?
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (trading_date.isoformat(), portfolio, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def latest_observation(
        self, trading_date: date, portfolio: str
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM portfolio_observations
                WHERE trading_date = ? AND portfolio = ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (trading_date.isoformat(), portfolio),
            ).fetchone()
        return dict(row) if row is not None else None

    def recent_aggregated_observations(
        self,
        trading_date: date,
        portfolio: str,
        limit: int = 30,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT observations.timestamp,
                    observations.trading_date,
                    observations.portfolio,
                    observations.profit,
                    observations.portfolio_reference_value,
                    raw.pos_streak_min,
                    raw.neg_streak_min,
                    raw.inc_streak_min,
                    raw.dec_streak_min,
                    raw.nifty_ltp,
                    raw.nifty_high,
                    raw.nifty_low,
                    raw.vwap,
                    raw.atr_14,
                    raw.ema_fast_slow_spread_atr,
                    raw.vwap_dist_atr,
                    raw.trend_slope_atr,
                    raw.adx_14,
                    raw.profit_level_ratio,
                    raw.profit_positive_streak_min,
                    raw.profit_positive_ratio_15m,
                    raw.profit_slope_3m,
                    raw.profit_growth_consistency_3m,
                    raw.profit_slope_10m,
                    raw.profit_growth_consistency_10m,
                    raw.profit_trend_r2_10m,
                    raw.nifty_return_5m,
                    raw.adx_change_5m,
                    raw.adx_14_1m,
                    raw.plus_di_14_1m,
                    raw.minus_di_14_1m,
                    raw.di_spread_1m,
                    raw.adx_14_5m,
                    raw.plus_di_14_5m,
                    raw.minus_di_14_5m,
                    raw.di_spread_5m,
                    raw.di_spread_change_3m,
                    raw.adx_change_3m,
                    targets.nifty_forward_return_1m,
                    targets.nifty_forward_return_3m,
                    targets.nifty_forward_return_5m,
                    targets.nifty_forward_return_15m,
                    targets.nifty_forward_move_atr_5m,
                    targets.nifty_forward_move_atr_15m,
                    targets.nifty_forward_efficiency_15m
                FROM portfolio_observations AS observations
                LEFT JOIN portfolio_nifty_raw AS raw
                    ON raw.ts_ist = observations.timestamp
                    AND raw.portfolio_id = observations.portfolio
                    AND raw.session_date = observations.trading_date
                LEFT JOIN portfolio_nifty_forward_targets AS targets
                    ON targets.ts_ist = observations.timestamp
                    AND targets.portfolio_id = observations.portfolio
                    AND targets.session_date = observations.trading_date
                WHERE observations.trading_date = ? AND observations.portfolio = ?
                ORDER BY observations.timestamp DESC
                LIMIT ? OFFSET ?
                """,
                (trading_date.isoformat(), portfolio, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_aggregated_observations(
        self, trading_date: date, portfolio: str
    ) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*)
                FROM portfolio_observations
                WHERE trading_date = ? AND portfolio = ?
                """,
                (trading_date.isoformat(), portfolio),
            ).fetchone()
        return int(row[0])

    def recent_portfolio_nifty_raw(
        self, session_date: date, portfolio_id: str, limit: int = 30
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM portfolio_nifty_raw
                WHERE session_date = ? AND portfolio_id = ?
                ORDER BY ts_ist DESC
                LIMIT ?
                """,
                (session_date.isoformat(), portfolio_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]
