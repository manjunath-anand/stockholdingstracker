from __future__ import annotations

import base64
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.collector import PortfolioCollector
from src.config import Settings, load_settings
from src.instruments import (
    Instrument,
    INDEX_QUOTE_NAMES,
    extract_quote_values,
    extend_index_quote,
)
from src.kotak import KotakMarketData, current_totp
from src.portfolio import calculate_portfolio_value
from src.schedule import (
    INDIA_TIMEZONE,
    current_thirty_second_slot,
    is_app_available,
    is_observation_slot,
    observation_interval_start,
)
from src.storage import TimeSeriesStore


class PortfolioValueTests(unittest.TestCase):
    def test_calculates_weighted_value_and_day_change(self) -> None:
        value = calculate_portfolio_value(
            {"RELIANCE": 10, "INFY": 3, "ICICIBANK": 0},
            {"RELIANCE": 110.0, "INFY": 90.0},
            {"RELIANCE": 100.0, "INFY": 95.0},
        )

        self.assertEqual(value.market_value, 1370.0)
        self.assertEqual(value.previous_close_value, 1285.0)
        self.assertEqual(value.pnl, 85.0)

    def test_requires_complete_market_data_for_held_symbols(self) -> None:
        with self.assertRaisesRegex(ValueError, "RELIANCE"):
            calculate_portfolio_value({"RELIANCE": 1}, {}, {})


class QuoteParsingTests(unittest.TestCase):
    def test_live_index_ticks_extend_current_interval_high_and_low(self) -> None:
        initial = (25000.0, 25000.0, 25000.0)
        higher = extend_index_quote(initial, 25200.0)
        lower = extend_index_quote(higher, 24800.0)
        next_interval = extend_index_quote(None, 25100.0)

        self.assertEqual(higher, (25200.0, 25200.0, 25000.0))
        self.assertEqual(lower, (24800.0, 25200.0, 24800.0))
        self.assertEqual(next_interval, (25100.0, 25100.0, 25100.0))

    def test_observation_intervals_are_aligned_to_configured_seconds(self) -> None:
        timestamp = datetime(2026, 12, 28, 9, 16, 29, tzinfo=INDIA_TIMEZONE)

        self.assertEqual(
            observation_interval_start(timestamp, 60),
            datetime(2026, 12, 28, 9, 16, tzinfo=INDIA_TIMEZONE),
        )
        self.assertEqual(
            observation_interval_start(timestamp, 30),
            datetime(2026, 12, 28, 9, 16, tzinfo=INDIA_TIMEZONE),
        )

    def test_extracts_ltp_and_previous_close_by_instrument_token(self) -> None:
        prices, closes = extract_quote_values(
            [
                {
                    "exchange_token": "2885",
                    "ltp": "1500.25",
                    "ohlc": {"close": "1490.00"},
                }
            ],
            {"RELIANCE": Instrument("RELIANCE", "2885")},
        )

        self.assertEqual(prices, {"RELIANCE": 1500.25})
        self.assertEqual(closes, {"RELIANCE": 1490.0})

    def test_index_quotes_use_kotaks_index_names_not_scrip_search(self) -> None:
        class FakeNeoClient:
            instrument_tokens: list[dict[str, str]] | None = None
            quote_type: str | None = None

            def quotes(
                self,
                instrument_tokens: list[dict[str, str]],
                quote_type: str,
            ) -> list[dict[str, object]]:
                self.instrument_tokens = instrument_tokens
                self.quote_type = quote_type
                return [
                    {
                        "exchange_token": "Nifty 50",
                        "ltp": "25000",
                        "ohlc": {"high": "25100", "low": "24900"},
                    },
                    {
                        "exchange_token": "Nifty Bank",
                        "ltp": "54000",
                        "ohlc": {"high": "54200", "low": "53800"},
                    },
                ]

        market_data = object.__new__(KotakMarketData)
        market_data.client = FakeNeoClient()

        quotes = market_data.fetch_index_quotes()

        self.assertEqual(
            market_data.client.instrument_tokens,
            [
                {"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"},
                {"instrument_token": "Nifty Bank", "exchange_segment": "nse_cm"},
            ],
        )
        self.assertEqual(market_data.client.quote_type, "all")
        self.assertEqual(
            quotes,
            {
                "NIFTY": (25000.0, 25100.0, 24900.0),
                "BANKNIFTY": (54000.0, 54200.0, 53800.0),
            },
        )
        self.assertEqual(
            INDEX_QUOTE_NAMES,
            {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank"},
        )


class IndexFeedMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_index_messages_map_by_name_and_update_interval_quote(
        self,
    ) -> None:
        class IndexTick:
            instrument_token = "server-index-token"
            name = "Nifty 50"
            last_traded_price = 25025.0

        class FakeWebSocket:
            def __init__(self) -> None:
                self.messages = [IndexTick()]

            def __aiter__(self) -> FakeWebSocket:
                return self

            async def __anext__(self) -> IndexTick:
                if not self.messages:
                    raise StopAsyncIteration
                return self.messages.pop()

        collector = object.__new__(PortfolioCollector)
        collector.settings = SimpleNamespace(sampling_interval_seconds=60)
        collector._lock = threading.Lock()
        collector._prices = {}
        collector._index_quotes = {}
        collector._index_quote_bars = {}
        collector._last_update = None
        collector._error = None

        await collector._consume_messages(
            FakeWebSocket(), IndexTick, {"Nifty 50": "NIFTY"}
        )

        self.assertEqual(
            collector._index_quotes["NIFTY"],
            (25025.0, 25025.0, 25025.0),
        )


class TotpTests(unittest.TestCase):
    def test_generates_rfc6238_sha1_code(self) -> None:
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        with patch("src.kotak.time.time", return_value=59):
            self.assertEqual(current_totp(secret), "287082")

    def test_accepts_unpadded_base32_secret(self) -> None:
        padded_secret = base64.b32encode(b"1234567890123456").decode("ascii")
        with patch("src.kotak.time.time", return_value=59):
            self.assertEqual(
                current_totp(padded_secret.rstrip("=")),
                current_totp(padded_secret),
            )

    def test_rejects_invalid_base32_secret(self) -> None:
        with self.assertRaisesRegex(ValueError, "valid Base32 TOTP secret"):
            current_totp("not-a-base32-secret!")


class SettingsTests(unittest.TestCase):
    def test_retention_defaults_to_one_day(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "watchlist.yaml"
            config_path.write_text(
                "market:\n  portfolio:\n    RELIANCE: 1\n",
                encoding="utf-8",
            )

            settings = load_settings(config_path)

            self.assertEqual(settings.retention_days, 1)
            self.assertEqual(settings.sampling_interval_seconds, 60)
            self.assertEqual(settings.portfolios, {"Portfolio": {"RELIANCE": 1}})

    def test_flattens_nested_portfolio_groups_into_two_tabs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "watchlist.yaml"
            config_path.write_text(
                "market:\n"
                "  portfolios:\n"
                "    BANKNIFTY:\n"
                "      HDFCBANK: 3\n"
                "      RELIANCE: 2\n"
                "    NIFTY:\n"
                "      Information Technology:\n"
                "        Large:\n"
                "          INFY: 2\n"
                "        Mid:\n"
                "          COFORGE: 3\n"
                "      Other Holdings:\n"
                "        Large:\n"
                "          RELIANCE: 4\n"
                "        Small:\n"
                "          RELIANCE: 4\n",
                encoding="utf-8",
            )

            settings = load_settings(config_path)

            self.assertEqual(
                settings.portfolios,
                {
                    "BANKNIFTY": {"HDFCBANK": 3, "RELIANCE": 2},
                    "NIFTY": {"INFY": 2, "COFORGE": 3, "RELIANCE": 4},
                },
            )
            self.assertEqual(list(settings.portfolios), ["BANKNIFTY", "NIFTY"])
            self.assertEqual(
                settings.holdings,
                {"HDFCBANK": 3, "RELIANCE": 6, "INFY": 2, "COFORGE": 3},
            )

    def test_rejects_conflicting_quantities_for_duplicate_grouped_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "watchlist.yaml"
            config_path.write_text(
                "market:\n"
                "  portfolios:\n"
                "    NIFTY:\n"
                "      Technology:\n"
                "        Large:\n"
                "          INFY: 2\n"
                "        Mid:\n"
                "          INFY: 3\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "different quantities"):
                load_settings(config_path)

    def test_rejects_sampling_intervals_that_do_not_align_with_feature_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "watchlist.yaml"
            config_path.write_text(
                "market:\n  portfolio:\n    RELIANCE: 1\n"
                "storage:\n  sampling_interval_seconds: 45\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "multiple of 30"):
                load_settings(config_path)


class TimeSeriesStoreTests(unittest.TestCase):
    def test_baselines_are_immutable_and_observations_are_unique(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date.today()
            store.save_daily_baselines(today, {"RELIANCE": 100.0})
            store.save_daily_baselines(today, {"RELIANCE": 101.0})
            self.assertEqual(store.get_daily_baselines(today), {"RELIANCE": 100.0})

            timestamp = datetime.combine(
                today, time(9, 0), tzinfo=INDIA_TIMEZONE
            )
            args = (
                timestamp,
                today,
                "Banking",
                10.0,
                100.0,
            )
            self.assertTrue(store.record_observation(*args))
            self.assertFalse(store.record_observation(*args))
            self.assertEqual(len(store.recent_observations(today, "Banking")), 1)

    def test_calculates_streaks_without_index_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date.today()
            first_timestamp = datetime.combine(
                today, time(9, 0), tzinfo=INDIA_TIMEZONE
            )

            for sample in range(13):
                store.record_observation(
                    first_timestamp + timedelta(seconds=30 * sample),
                    today,
                    "Banking",
                    10.0 * sample,
                    1000.0,
                )

            with closing(sqlite3.connect(store.path)) as connection:
                connection.row_factory = sqlite3.Row
                latest = connection.execute(
                    """
                    SELECT * FROM portfolio_observations
                    ORDER BY timestamp DESC LIMIT 1
                    """
                ).fetchone()

            self.assertAlmostEqual(latest["positive_duration"], 5.5)
            self.assertEqual(latest["profit_increasing_duration"], 6.0)

    def test_persisted_streaks_follow_saved_observation_cadence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date.today()
            first_timestamp = datetime.combine(
                today, time(9, 0), tzinfo=INDIA_TIMEZONE
            )
            for sample in range(13):
                timestamp = first_timestamp + timedelta(seconds=30 * sample)
                profit = 10.0 * sample
                store.record_observation(
                    timestamp,
                    today,
                    "Banking",
                    profit,
                    1000.0,
                )

            with closing(sqlite3.connect(store.path)) as connection:
                connection.row_factory = sqlite3.Row
                latest = connection.execute(
                    """
                    SELECT * FROM portfolio_observations
                    ORDER BY timestamp DESC LIMIT 1
                    """
                ).fetchone()
                columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(portfolio_observations)"
                    )
                }

            self.assertEqual(latest["positive_duration"], 5.5)
            self.assertEqual(latest["profit_increasing_duration"], 6.0)
            self.assertNotIn("profit_pct", columns)
            self.assertNotIn("profit_change_1m", columns)
            self.assertNotIn("profit_acceleration", columns)

    def test_recent_aggregated_observations_are_paginated_newest_first(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date.today()
            first_timestamp = datetime.combine(
                today, time(9, 0), tzinfo=INDIA_TIMEZONE
            )
            for sample in range(35):
                store.record_observation(
                    first_timestamp + timedelta(minutes=sample),
                    today,
                    "Banking",
                    float(sample),
                    1000.0,
                )

            first_page = store.recent_aggregated_observations(today, "Banking")
            second_page = store.recent_aggregated_observations(
                today, "Banking", limit=30, offset=30
            )

            self.assertEqual(store.count_aggregated_observations(today, "Banking"), 35)
            self.assertEqual(len(first_page), 30)
            self.assertEqual(
                [row["profit"] for row in first_page],
                [float(sample) for sample in range(34, 4, -1)],
            )
            self.assertTrue(first_page[0]["timestamp"].endswith("09:34:00+05:30"))
            self.assertEqual(
                [row["profit"] for row in second_page],
                [4.0, 3.0, 2.0, 1.0, 0.0],
            )

    def test_negative_and_directional_durations_reset_when_conditions_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date.today()
            first_timestamp = datetime.combine(
                today, time(9, 0), tzinfo=INDIA_TIMEZONE
            )

            for sample, profit in enumerate((-10.0, -20.0, -30.0, 0.0, -10.0)):
                store.record_observation(
                    first_timestamp + timedelta(seconds=30 * sample),
                    today,
                    "Banking",
                    profit,
                    1000.0,
                )

            with closing(sqlite3.connect(store.path)) as connection:
                connection.row_factory = sqlite3.Row
                observations = connection.execute(
                    """
                    SELECT profit, negative_duration, profit_increasing_duration,
                        profit_decreasing_duration
                    FROM portfolio_observations
                    ORDER BY timestamp
                    """
                ).fetchall()

            self.assertEqual(observations[2]["negative_duration"], 1.0)
            self.assertEqual(observations[2]["profit_decreasing_duration"], 1.0)
            self.assertEqual(observations[3]["negative_duration"], 0.0)
            self.assertEqual(observations[3]["profit_increasing_duration"], 0.5)
            self.assertEqual(observations[3]["profit_decreasing_duration"], 0.0)
            self.assertEqual(observations[4]["negative_duration"], 0.0)
            self.assertEqual(observations[4]["profit_decreasing_duration"], 0.5)

    def test_purges_records_older_than_configured_retention(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "holdings.db"
            with closing(sqlite3.connect(database_path)) as connection, connection:
                connection.executescript(
                    """
                    CREATE TABLE daily_baselines (
                        trading_date TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        previous_close REAL NOT NULL,
                        PRIMARY KEY (trading_date, symbol)
                    );
                    CREATE TABLE portfolio_snapshots (
                        slot TEXT PRIMARY KEY,
                        sampled_at TEXT NOT NULL,
                        trading_date TEXT NOT NULL,
                        market_value REAL NOT NULL,
                        previous_close_value REAL NOT NULL,
                        pnl REAL NOT NULL
                    );
                    """
                )
                connection.executemany(
                    "INSERT INTO daily_baselines VALUES (?, ?, ?)",
                    [
                        ("2000-01-01", "OLD", 100.0),
                        (date.today().isoformat(), "CURRENT", 100.0),
                    ],
                )
                connection.executemany(
                    "INSERT INTO portfolio_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            "old",
                            "2000-01-01T09:00:00+05:30",
                            "2000-01-01",
                            100.0,
                            90.0,
                            10.0,
                        ),
                        (
                            "current",
                            datetime.now(INDIA_TIMEZONE).isoformat(),
                            date.today().isoformat(),
                            100.0,
                            90.0,
                            10.0,
                        ),
                    ],
                )

            TimeSeriesStore(database_path, retention_days=1)

            with closing(sqlite3.connect(database_path)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT slot FROM portfolio_snapshots"
                    ).fetchall(),
                    [("current",)],
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT symbol FROM daily_baselines"
                    ).fetchall(),
                    [("CURRENT",)],
                )

    def test_purges_expired_portfolio_observations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "holdings.db"
            TimeSeriesStore(database_path)
            with closing(sqlite3.connect(database_path)) as connection, connection:
                connection.executemany(
                    """
                    INSERT INTO portfolio_observations (
                        timestamp, trading_date, portfolio, profit,
                        positive_duration, negative_duration,
                        profit_increasing_duration, profit_decreasing_duration,
                        portfolio_reference_value
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "2000-01-01T09:00:00+05:30",
                            "2000-01-01",
                            "Portfolio",
                            10.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            1000.0,
                        ),
                        (
                            datetime.now(INDIA_TIMEZONE).isoformat(timespec="seconds"),
                            date.today().isoformat(),
                            "Portfolio",
                            10.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            1000.0,
                        ),
                    ],
                )

            TimeSeriesStore(database_path, retention_days=1)

            with closing(sqlite3.connect(database_path)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT trading_date FROM portfolio_observations"
                    ).fetchall(),
                    [(date.today().isoformat(),)],
                )

    def test_makes_legacy_index_fields_optional_without_losing_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "holdings.db"
            with closing(sqlite3.connect(database_path)) as connection, connection:
                connection.execute(
                    """
                    CREATE TABLE portfolio_observations (
                        timestamp TEXT NOT NULL,
                        trading_date TEXT NOT NULL,
                        portfolio TEXT NOT NULL,
                        index_symbol TEXT NOT NULL,
                        index_price REAL NOT NULL,
                        index_price_change REAL NOT NULL,
                        profit REAL NOT NULL,
                        profit_pct REAL NOT NULL,
                        positive_duration REAL NOT NULL,
                        negative_duration REAL NOT NULL,
                        profit_increasing_duration REAL NOT NULL,
                        profit_decreasing_duration REAL NOT NULL,
                        portfolio_reference_value REAL NOT NULL,
                        PRIMARY KEY (timestamp, portfolio)
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO portfolio_observations VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        "2026-12-28T09:00:00+05:30",
                        date.today().isoformat(),
                        "Portfolio",
                        "NIFTY",
                        25000.0,
                        100.0,
                        10.0,
                        1.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        1000.0,
                    ),
                )

            store = TimeSeriesStore(database_path)
            with closing(sqlite3.connect(database_path)) as connection:
                connection.row_factory = sqlite3.Row
                legacy_row = connection.execute(
                    "SELECT index_symbol, index_price FROM portfolio_observations"
                ).fetchone()
                index_columns = connection.execute(
                    "PRAGMA table_info(portfolio_observations)"
                ).fetchall()
                observation_column_names = {row["name"] for row in index_columns}

            self.assertEqual(legacy_row["index_symbol"], "NIFTY")
            self.assertEqual(legacy_row["index_price"], 25000.0)
            for removed_column in (
                "profit_pct",
                "profit_change_1m",
                "profit_change_3m",
                "profit_change_5m",
                "profit_slope",
                "profit_acceleration",
                "profit_pct_change_3m",
                "profit_volatility_5m",
            ):
                self.assertNotIn(removed_column, observation_column_names)
            self.assertFalse(
                any(
                    row["name"] in {"index_symbol", "index_price"}
                    and row["notnull"]
                    for row in index_columns
                )
            )
            self.assertTrue(
                store.record_observation(
                    datetime(2026, 12, 28, 9, 1, tzinfo=INDIA_TIMEZONE),
                    date.today(),
                    "Portfolio",
                    11.0,
                    1000.0,
                )
            )
            with closing(sqlite3.connect(database_path)) as connection:
                self.assertEqual(
                    connection.execute(
                        """
                        SELECT index_symbol FROM portfolio_observations
                        ORDER BY timestamp DESC LIMIT 1
                        """
                    ).fetchone(),
                    (None,),
                )

    def test_rejects_non_positive_retention_period(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, "positive integer"):
                TimeSeriesStore(
                    Path(temporary_directory) / "holdings.db", retention_days=0
                )


class SamplingScheduleTests(unittest.TestCase):
    def test_app_is_available_daily_only_during_ist_window(self) -> None:
        self.assertFalse(
            is_app_available(datetime(2026, 11, 29, 8, 59, tzinfo=INDIA_TIMEZONE))
        )
        self.assertTrue(
            is_app_available(datetime(2026, 11, 29, 9, 0, tzinfo=INDIA_TIMEZONE))
        )
        self.assertTrue(
            is_app_available(datetime(2026, 11, 29, 15, 59, tzinfo=INDIA_TIMEZONE))
        )
        self.assertFalse(
            is_app_available(datetime(2026, 11, 29, 16, 0, tzinfo=INDIA_TIMEZONE))
        )

    def test_samples_thirty_second_slots_inside_configured_window(self) -> None:
        inside = datetime(2026, 11, 30, 9, 20, 42, tzinfo=INDIA_TIMEZONE)
        other_half_minute = datetime(2026, 11, 30, 9, 21, 12, tzinfo=INDIA_TIMEZONE)
        at_end = datetime(2026, 11, 30, 15, 0, tzinfo=INDIA_TIMEZONE)
        weekend = datetime(2026, 11, 29, 9, 5, tzinfo=INDIA_TIMEZONE)

        self.assertEqual(current_thirty_second_slot(inside).second, 30)
        self.assertEqual(current_thirty_second_slot(other_half_minute).second, 0)
        self.assertIsNone(current_thirty_second_slot(at_end))
        self.assertIsNone(current_thirty_second_slot(weekend))
        inside_slot = inside.replace(second=30, microsecond=0)
        minute_slot = other_half_minute.replace(second=0, microsecond=0)
        self.assertFalse(is_observation_slot(inside_slot, 60))
        self.assertTrue(is_observation_slot(minute_slot, 60))
        self.assertTrue(is_observation_slot(inside_slot, 30))
        self.assertTrue(is_observation_slot(minute_slot, 30))


class KotakInstrumentTests(unittest.TestCase):
    def test_builds_instruments_only_for_positive_portfolio_holdings(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.search_symbols: list[str] = []

            def search_scrip(
                self, **kwargs: str
            ) -> list[dict[str, str]] | dict[str, str]:
                symbol = kwargs["symbol"]
                self.search_symbols.append(symbol)
                return [
                    {
                        "pExchSeg": "nse_cm",
                        "pGroup": "EQ",
                        "pTrdSymbol": f"{symbol}-EQ",
                        "pSymbol": "2885" if symbol == "RELIANCE" else "1594",
                    }
                ]

        settings = Settings(
            holdings={"RELIANCE": 1, "INFY": 0},
            portfolios={"Portfolio": {"RELIANCE": 1, "INFY": 0}},
            sqlite_path=Path("holdings.db"),
            retention_days=1,
            sampling_interval_seconds=60,
            consumer_key="",
            mobile_number="",
            ucc="",
            mpin="",
            totp_secret="",
        )
        market_data = object.__new__(KotakMarketData)
        market_data.settings = settings
        market_data.client = FakeClient()

        instruments = market_data.build_instruments()

        self.assertEqual(market_data.client.search_symbols, ["RELIANCE"])
        self.assertEqual(set(instruments), {"RELIANCE"})
        self.assertEqual(instruments["RELIANCE"].token, "2885")


if __name__ == "__main__":
    unittest.main()
