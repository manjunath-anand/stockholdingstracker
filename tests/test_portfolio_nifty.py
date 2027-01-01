from __future__ import annotations

import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from src.portfolio_nifty import (
    MarketBar,
    PortfolioNiftyInput,
    PositionExposure,
    calculate_cash_flow_delta,
    calculate_directional_features,
    calculate_exposures,
    index_symbol_for_portfolio,
)
from src.schedule import INDIA_TIMEZONE
from src.storage import TimeSeriesStore


class PortfolioNiftyRawTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.database_path = Path(self.temporary_directory.name) / "holdings.db"
        self.store = TimeSeriesStore(self.database_path)
        self.session_date = date(2026, 12, 28)
        self.session_start = datetime(
            2026, 12, 28, 9, 15, tzinfo=INDIA_TIMEZONE
        )

    def sample(self, offset: int, **overrides: object) -> PortfolioNiftyInput:
        sample_values: dict[str, object] = {
            "ts_ist": self.session_start + timedelta(minutes=offset),
            "portfolio_id": "Banking",
            "session_date": self.session_date,
            "profit": 10.0,
            "portfolio_ref_value": 1000.0,
        }
        sample_values.update(overrides)
        return PortfolioNiftyInput(**sample_values)  # type: ignore[arg-type]

    def test_portfolio_id_selects_its_index(self) -> None:
        self.assertEqual(index_symbol_for_portfolio("BANKNIFTY"), "BANKNIFTY")
        self.assertEqual(index_symbol_for_portfolio("NIFTY"), "NIFTY")
        self.assertEqual(index_symbol_for_portfolio("Portfolio"), "NIFTY")

    def test_raw_table_is_wal_append_only_and_has_only_requested_features(self) -> None:
        with closing(sqlite3.connect(self.database_path)) as connection:
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(portfolio_nifty_raw)"
                )
            }
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

        self.assertEqual(
            columns,
            {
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
                "profit_level_ratio",
                "profit_positive_streak_min",
                "profit_positive_ratio_15m",
                "profit_slope_3m",
                "profit_growth_consistency_3m",
                "profit_slope_10m",
                "profit_growth_consistency_10m",
                "profit_trend_r2_10m",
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
            },
        )
        self.assertEqual(journal_mode.lower(), "wal")
        first_sample = self.sample(0)
        self.assertTrue(self.store.record_portfolio_nifty_raw(first_sample))
        self.assertFalse(self.store.record_portfolio_nifty_raw(first_sample))

        with closing(sqlite3.connect(self.database_path)) as connection:
            sample_row = connection.execute(
                """
                SELECT ts_ist, portfolio_id, session_date, profit
                FROM portfolio_nifty_raw
                """
            ).fetchone()
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute(
                    "UPDATE portfolio_nifty_raw SET profit = 1"
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM portfolio_nifty_raw")
            connection.rollback()

        self.assertEqual(
            sample_row,
            ("2026-12-28T09:15:00+05:30", "Banking", "2026-12-28", 10.0),
        )

    def test_existing_raw_tables_migrate_to_profit_and_drop_redundant_columns(self) -> None:
        legacy_path = Path(self.temporary_directory.name) / "legacy.db"
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute(
                """
                CREATE TABLE portfolio_nifty_raw (
                    ts_ist TEXT NOT NULL,
                    portfolio_id TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    mins_since_open REAL NOT NULL,
                    profit_unrealized REAL,
                    profit_realized REAL,
                    portfolio_ref_value REAL,
                    cash_flow_delta REAL,
                    gross_exposure REAL,
                    net_delta_exposure REAL,
                    PRIMARY KEY (ts_ist, portfolio_id)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO portfolio_nifty_raw
                VALUES (
                    '2026-12-28T09:15:00+05:30', 'Banking', '2026-12-28',
                    0, 12, 3, 1000, 0, 2500, 2500
                )
                """
            )

            TimeSeriesStore._create_raw_table(connection)

            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(portfolio_nifty_raw)"
                )
            }
            preserved_row = connection.execute(
                "SELECT ts_ist, profit FROM portfolio_nifty_raw"
            ).fetchone()

        self.assertTrue(
            {
                "profit",
                "portfolio_ref_value",
                "profit_level_ratio",
                "profit_positive_streak_min",
                "profit_positive_ratio_15m",
                "profit_slope_10m",
                "profit_growth_consistency_10m",
                "profit_trend_r2_10m",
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
            }.issubset(columns)
        )
        self.assertTrue(
            {
                "mins_since_open",
                "profit_unrealized",
                "profit_realized",
                "cash_flow_delta",
                "gross_exposure",
                "net_delta_exposure",
            }.isdisjoint(columns)
        )
        self.assertEqual(
            tuple(preserved_row),
            ("2026-12-28T09:15:00+05:30", 15.0),
        )

    def test_session_and_sign_changes_reset_streaks(self) -> None:
        for offset, profit in enumerate((5.0, 7.0, -1.0)):
            self.store.record_portfolio_nifty_raw(
                self.sample(offset, profit=profit)
            )
        next_day = date(2026, 12, 29)
        self.store.record_portfolio_nifty_raw(
            PortfolioNiftyInput(
                ts_ist=datetime(2026, 12, 29, 9, 15, tzinfo=INDIA_TIMEZONE),
                portfolio_id="Banking",
                session_date=next_day,
                profit=-2.0,
            )
        )

        with closing(sqlite3.connect(self.database_path)) as connection:
            rows = connection.execute(
                """
                SELECT session_date, pos_streak_min, neg_streak_min,
                    inc_streak_min, dec_streak_min
                FROM portfolio_nifty_raw
                ORDER BY ts_ist
                """
            ).fetchall()

        self.assertEqual(rows[1][1], 1.0)
        self.assertEqual(rows[2][1], 0.0)
        self.assertEqual(rows[2][2], 0.0)
        self.assertEqual(rows[2][4], 1.0)
        self.assertEqual(rows[3][0], next_day.isoformat())
        self.assertEqual(rows[3][2], 0.0)
        self.assertEqual(rows[3][4], 0.0)

    def test_profit_metrics_use_rolling_one_minute_windows(self) -> None:
        for offset in range(15):
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    profit=float(offset - 5),
                    portfolio_ref_value=1000.0,
                )
            )

        latest = self.store.recent_portfolio_nifty_raw(
            self.session_date, "Banking", limit=1
        )[0]
        self.assertAlmostEqual(latest["profit_level_ratio"], 0.009)
        self.assertEqual(latest["profit_positive_streak_min"], 8.0)
        self.assertAlmostEqual(latest["profit_positive_ratio_15m"], 9.0 / 15)
        self.assertAlmostEqual(latest["profit_slope_3m"], 0.001)
        self.assertEqual(latest["profit_growth_consistency_3m"], 1.0)
        self.assertAlmostEqual(latest["profit_slope_10m"], 0.001)
        self.assertEqual(latest["profit_growth_consistency_10m"], 1.0)
        self.assertEqual(latest["profit_trend_r2_10m"], 1.0)

        self.store.record_portfolio_nifty_raw(
            self.sample(
                15,
                profit=0.0,
                portfolio_ref_value=1000.0,
            )
        )
        reset = self.store.recent_portfolio_nifty_raw(
            self.session_date, "Banking", limit=1
        )[0]
        self.assertEqual(reset["profit_positive_streak_min"], 0.0)

    def test_profit_positive_streak_uses_elapsed_minutes(self) -> None:
        self.store.record_portfolio_nifty_raw(
            self.sample(0, profit=0.0, portfolio_ref_value=1000.0)
        )
        self.store.record_portfolio_nifty_raw(
            self.sample(2, profit=10.0, portfolio_ref_value=1000.0)
        )
        self.store.record_portfolio_nifty_raw(
            self.sample(5, profit=12.0, portfolio_ref_value=1000.0)
        )

        latest = self.store.recent_portfolio_nifty_raw(
            self.session_date, "Banking", limit=1
        )[0]
        self.assertEqual(latest["profit_positive_streak_min"], 3.0)

    def test_zero_atr_leaves_normalized_indicators_null(self) -> None:
        for offset in range(35):
            price = 100.0
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=price,
                    nifty_high=price,
                    nifty_low=price,
                    vwap=price,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            latest = connection.execute(
                """
                SELECT atr_14, ema_fast_slow_spread_atr, vwap_dist_atr,
                    trend_slope_atr, adx_14
                FROM portfolio_nifty_raw ORDER BY ts_ist DESC LIMIT 1
                """
            ).fetchone()

        self.assertEqual(latest[0], 0.0)
        self.assertEqual(latest[1:], (None, None, None, None))

    def test_five_minute_nifty_return_and_adx_change(self) -> None:
        for offset in range(35):
            price = 100.0 + offset
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=price,
                    nifty_high=price + 1,
                    nifty_low=price - 1,
                    vwap=price,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            result = connection.execute(
                """
                SELECT nifty_return_5m, adx_change_5m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=34)).isoformat(timespec="seconds"),),
            ).fetchone()

        self.assertAlmostEqual(result[0], 5.0 / 129.0)
        self.assertAlmostEqual(result[1], 0.0)

    def test_directional_indicators_warm_up_on_completed_one_and_five_minute_candles(
        self,
    ) -> None:
        for offset in range(146):
            price = 100.0 + offset
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=price,
                    nifty_high=price + 1,
                    nifty_low=price - 1,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.row_factory = sqlite3.Row
            minute_warmup = connection.execute(
                """
                SELECT adx_14_1m, plus_di_14_1m, minus_di_14_1m,
                    di_spread_1m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=27)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            minute_ready = connection.execute(
                """
                SELECT adx_14_1m, plus_di_14_1m, minus_di_14_1m,
                    di_spread_1m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=28)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            five_minute_warmup = connection.execute(
                """
                SELECT adx_14_5m, plus_di_14_5m, minus_di_14_5m,
                    di_spread_5m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=139)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            five_minute_ready = connection.execute(
                """
                SELECT adx_14_5m, plus_di_14_5m, minus_di_14_5m,
                    di_spread_5m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=140)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()

        self.assertEqual(tuple(minute_warmup), (None, 50.0, 0.0, 50.0))
        self.assertEqual(
            tuple(minute_ready),
            (100.0, 50.0, 0.0, 50.0),
        )
        self.assertEqual(
            tuple(five_minute_warmup),
            (None, 83.33333333333333, 0.0, 83.33333333333333),
        )
        self.assertAlmostEqual(five_minute_ready[0], 100.0)
        self.assertAlmostEqual(five_minute_ready[1], 83.33333333333333)
        self.assertEqual(five_minute_ready[2], 0.0)
        self.assertAlmostEqual(five_minute_ready[3], 83.33333333333333)

    def test_directional_features_reset_after_missing_candles_and_measure_changes(
        self,
    ) -> None:
        for offset in range(181):
            if offset == 80:
                continue
            price = (
                100.0 + offset
                if offset < 150
                else 249.0 - (offset - 150)
            )
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=price,
                    nifty_high=price + 1,
                    nifty_low=price - 1,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.row_factory = sqlite3.Row
            gap = connection.execute(
                """
                SELECT adx_14_1m, plus_di_14_1m, di_spread_change_3m,
                    adx_change_3m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=81)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            current = connection.execute(
                """
                SELECT di_spread_1m, di_spread_change_3m, adx_change_3m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=175)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            previous = connection.execute(
                """
                SELECT di_spread_1m, adx_14_1m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=172)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()
            current_adx = connection.execute(
                """
                SELECT adx_14_1m
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                (
                    (self.session_start + timedelta(minutes=175)).isoformat(
                        timespec="seconds"
                    ),
                ),
            ).fetchone()[0]

        self.assertEqual(tuple(gap), (None, None, None, None))
        self.assertIsNotNone(current["di_spread_change_3m"])
        self.assertIsNotNone(current["adx_change_3m"])
        self.assertNotEqual(current["di_spread_change_3m"], 0.0)
        self.assertNotEqual(current["adx_change_3m"], 0.0)
        self.assertAlmostEqual(
            current["di_spread_change_3m"],
            current["di_spread_1m"] - previous["di_spread_1m"],
        )
        self.assertAlmostEqual(
            current["adx_change_3m"], current_adx - previous["adx_14_1m"]
        )

    def test_thirty_second_samples_form_only_completed_one_minute_candles(self) -> None:
        samples = []
        for sample_index in range(1, 57):
            timestamp = self.session_start + timedelta(seconds=30 * sample_index)
            price = 100.0 + sample_index // 2
            samples.append(
                (
                    timestamp,
                    MarketBar(
                        nifty_ltp=price,
                        nifty_high=price + 1,
                        nifty_low=price - 1,
                    ),
                )
            )

        incomplete = calculate_directional_features(
            samples,
            self.session_start + timedelta(minutes=27, seconds=30),
            self.session_start,
            sampling_interval_seconds=30,
        )
        complete = calculate_directional_features(
            samples,
            self.session_start + timedelta(minutes=28),
            self.session_start,
            sampling_interval_seconds=30,
        )

        self.assertIsNone(incomplete["adx_14_1m"])
        self.assertIsNotNone(complete["adx_14_1m"])
        self.assertAlmostEqual(complete["adx_14_1m"], 100.0)

    def test_wilder_indicators_use_only_history_through_current_bar(self) -> None:
        for offset in range(35):
            price = 100.0 + offset
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=price,
                    nifty_high=price + 1,
                    nifty_low=price - 1,
                    vwap=price - 0.5,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            first_result = connection.execute(
                """
                SELECT atr_14, ema_fast_slow_spread_atr, vwap_dist_atr,
                    trend_slope_atr, adx_14
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=34)).isoformat(timespec="seconds"),),
            ).fetchone()
            returns = connection.execute(
                """
                SELECT r_1, r_3, r_5
                FROM portfolio_nifty_returns
                WHERE ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=34)).isoformat(timespec="seconds"),),
            ).fetchone()

        self.assertAlmostEqual(first_result[0], 2.0)
        self.assertIsNotNone(first_result[1])
        self.assertAlmostEqual(first_result[2], 0.25)
        self.assertAlmostEqual(first_result[3], 0.5)
        self.assertAlmostEqual(first_result[4], 100.0)
        self.assertAlmostEqual(returns[0], math.log(134.0 / 133.0))
        self.assertAlmostEqual(returns[1], math.log(134.0 / 131.0))
        self.assertAlmostEqual(returns[2], math.log(134.0 / 129.0))

        future_price = 10000.0
        self.store.record_portfolio_nifty_raw(
            self.sample(
                35,
                nifty_ltp=future_price,
                nifty_high=future_price + 1,
                nifty_low=future_price - 1,
                vwap=future_price,
            )
        )
        with closing(sqlite3.connect(self.database_path)) as connection:
            after_future = connection.execute(
                """
                SELECT atr_14, ema_fast_slow_spread_atr, vwap_dist_atr,
                    trend_slope_atr, adx_14
                FROM portfolio_nifty_raw
                WHERE ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=34)).isoformat(timespec="seconds"),),
            ).fetchone()
        self.assertEqual(tuple(first_result), tuple(after_future))

    def test_forward_outcomes_use_future_minute_bars_and_complete_path(self) -> None:
        for offset in range(31):
            price = 100.0 + offset
            for portfolio_id in ("Banking", "Gap"):
                if portfolio_id == "Gap" and offset == 20:
                    continue
                self.store.record_portfolio_nifty_raw(
                    self.sample(
                        offset,
                        portfolio_id=portfolio_id,
                        nifty_ltp=price,
                        nifty_high=price + 1,
                        nifty_low=price - 1,
                    )
                )

        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.row_factory = sqlite3.Row
            complete = connection.execute(
                """
                SELECT nifty_ltp, atr_14, nifty_forward_return_5m,
                    nifty_forward_return_15m, nifty_forward_move_atr_5m,
                    nifty_forward_move_atr_15m, nifty_forward_efficiency_15m
                FROM portfolio_nifty_returns
                WHERE portfolio_id = 'Banking' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=15)).isoformat(timespec="seconds"),),
            ).fetchone()
            missing_path = connection.execute(
                """
                SELECT nifty_forward_return_5m, nifty_forward_return_15m,
                    nifty_forward_move_atr_5m, nifty_forward_move_atr_15m,
                    nifty_forward_efficiency_15m
                FROM portfolio_nifty_returns
                WHERE portfolio_id = 'Gap' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=15)).isoformat(timespec="seconds"),),
            ).fetchone()
            last_sample = connection.execute(
                """
                SELECT nifty_forward_return_5m, nifty_forward_return_15m,
                    nifty_forward_move_atr_5m, nifty_forward_move_atr_15m,
                    nifty_forward_efficiency_15m
                FROM portfolio_nifty_returns
                WHERE portfolio_id = 'Banking' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=30)).isoformat(timespec="seconds"),),
            ).fetchone()
            persisted = connection.execute(
                """
                SELECT nifty_forward_return_5m, nifty_forward_return_15m,
                    nifty_forward_move_atr_5m, nifty_forward_move_atr_15m,
                    nifty_forward_efficiency_15m
                FROM portfolio_nifty_forward_targets
                WHERE portfolio_id = 'Banking' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=15)).isoformat(timespec="seconds"),),
            ).fetchone()
            persisted_gap = connection.execute(
                """
                SELECT nifty_forward_efficiency_15m
                FROM portfolio_nifty_forward_targets
                WHERE portfolio_id = 'Gap' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=15)).isoformat(timespec="seconds"),),
            ).fetchone()

        self.assertAlmostEqual(complete["nifty_ltp"], 115.0)
        self.assertAlmostEqual(complete["atr_14"], 2.0)
        self.assertAlmostEqual(complete["nifty_forward_return_5m"], 5.0 / 115.0)
        self.assertAlmostEqual(complete["nifty_forward_return_15m"], 15.0 / 115.0)
        self.assertAlmostEqual(complete["nifty_forward_move_atr_5m"], 2.5)
        self.assertAlmostEqual(complete["nifty_forward_move_atr_15m"], 7.5)
        self.assertEqual(complete["nifty_forward_efficiency_15m"], 1.0)
        self.assertIsNone(missing_path["nifty_forward_return_5m"])
        self.assertIsNotNone(missing_path["nifty_forward_return_15m"])
        self.assertIsNone(missing_path["nifty_forward_efficiency_15m"])
        self.assertEqual(tuple(last_sample), (None, None, None, None, None))
        self.assertAlmostEqual(
            persisted["nifty_forward_return_5m"], complete["nifty_forward_return_5m"]
        )
        self.assertAlmostEqual(
            persisted["nifty_forward_return_15m"], complete["nifty_forward_return_15m"]
        )
        self.assertAlmostEqual(
            persisted["nifty_forward_move_atr_5m"],
            complete["nifty_forward_move_atr_5m"],
        )
        self.assertAlmostEqual(
            persisted["nifty_forward_move_atr_15m"],
            complete["nifty_forward_move_atr_15m"],
        )
        self.assertEqual(
            persisted["nifty_forward_efficiency_15m"],
            complete["nifty_forward_efficiency_15m"],
        )
        self.assertIsNone(persisted_gap["nifty_forward_efficiency_15m"])

        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("DROP TABLE portfolio_nifty_forward_targets")
        TimeSeriesStore(self.database_path)
        with closing(sqlite3.connect(self.database_path)) as connection:
            backfilled = connection.execute(
                """
                SELECT nifty_forward_return_5m, nifty_forward_return_15m,
                    nifty_forward_move_atr_5m, nifty_forward_move_atr_15m,
                    nifty_forward_efficiency_15m
                FROM portfolio_nifty_forward_targets
                WHERE portfolio_id = 'Banking' AND ts_ist = ?
                """,
                ((self.session_start + timedelta(minutes=15)).isoformat(timespec="seconds"),),
            ).fetchone()
        self.assertEqual(tuple(backfilled), tuple(persisted))

    def test_rolling_attribution_matches_linear_synthetic_relationship(self) -> None:
        price = 25000.0
        total_pnl = 0.0
        steps = (0.001, 0.002, -0.001, 0.003, -0.002)
        for offset in range(31):
            if offset:
                one_bar_return = steps[(offset - 1) % len(steps)]
                price *= math.exp(one_bar_return)
                total_pnl += 2.0 * one_bar_return
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    profit=total_pnl,
                    nifty_ltp=price,
                )
            )

        with closing(sqlite3.connect(self.database_path)) as connection:
            result = connection.execute(
                """
                SELECT sample_count, beta_30, corr_30, r2_30
                FROM portfolio_nifty_attribution
                ORDER BY ts_ist DESC LIMIT 1
                """
            ).fetchone()

        self.assertEqual(result[0], 30)
        self.assertAlmostEqual(result[1], 2.0, places=8)
        self.assertAlmostEqual(result[2], 1.0, places=8)
        self.assertAlmostEqual(result[3], 1.0, places=8)

    def test_pnl_delta_uses_the_sample_exactly_one_minute_earlier(self) -> None:
        self.store.record_portfolio_nifty_raw(
            self.sample(0, profit=10.0, nifty_ltp=100.0)
        )
        self.store.record_portfolio_nifty_raw(
            self.sample(
                0,
                ts_ist=self.session_start + timedelta(seconds=30),
                profit=20.0,
                nifty_ltp=101.0,
            )
        )
        self.store.record_portfolio_nifty_raw(
            self.sample(1, profit=30.0, nifty_ltp=102.0)
        )

        with closing(sqlite3.connect(self.database_path)) as connection:
            result = connection.execute(
                """
                SELECT pnl_delta_1m, y, x
                FROM portfolio_nifty_returns
                ORDER BY ts_ist DESC LIMIT 1
                """
            ).fetchone()

        self.assertEqual(result[0], 20.0)
        self.assertEqual(result[1], 20.0)
        self.assertAlmostEqual(result[2], math.log(102.0 / 101.0))

    def test_cash_flow_and_position_exposure_formulas(self) -> None:
        self.assertEqual(calculate_cash_flow_delta(150.0, 100.0), 50.0)
        self.assertIsNone(calculate_cash_flow_delta(150.0, None))
        gross, net = calculate_exposures(
            [
                PositionExposure(quantity=-2, price=100, delta=0.5),
                PositionExposure(quantity=1, price=50, multiplier=2, delta=-0.25),
            ]
        )
        self.assertEqual(gross, 300.0)
        self.assertEqual(net, -1.5)

    def test_raw_input_rejects_non_ist_session_date_mismatch(self) -> None:
        sample = self.sample(0, session_date=date(2026, 12, 29))
        with self.assertRaisesRegex(ValueError, "match session_date"):
            self.store.record_portfolio_nifty_raw(sample)

    def test_latest_aggregated_rows_include_matching_raw_columns(self) -> None:
        timestamp = self.session_start
        self.store.record_observation(
            timestamp,
            self.session_date,
            "Banking",
            10.0,
            1000.0,
        )
        self.store.record_portfolio_nifty_raw(
            self.sample(
                0,
                nifty_ltp=25000.0,
                nifty_high=25010.0,
                nifty_low=24990.0,
                vwap=24995.0,
            )
        )
        for offset in range(1, 16):
            self.store.record_portfolio_nifty_raw(
                self.sample(
                    offset,
                    nifty_ltp=25000.0 + offset,
                    nifty_high=25001.0 + offset,
                    nifty_low=24999.0 + offset,
                )
            )

        latest = self.store.recent_aggregated_observations(
            self.session_date, "Banking", limit=1
        )[0]

        self.assertEqual(latest["nifty_ltp"], 25000.0)
        self.assertAlmostEqual(latest["nifty_forward_return_5m"], 5.0 / 25000.0)
        self.assertAlmostEqual(latest["nifty_forward_return_15m"], 15.0 / 25000.0)
        self.assertEqual(latest["nifty_forward_efficiency_15m"], 1.0)
        self.assertEqual(latest["vwap"], 24995.0)
        self.assertAlmostEqual(latest["profit_level_ratio"], 0.01)
        self.assertEqual(latest["profit_positive_streak_min"], 0.0)
        self.assertIsNone(latest["profit_positive_ratio_15m"])
        self.assertIsNone(latest["profit_slope_10m"])
        self.assertIn("profit_growth_consistency_10m", latest)
        self.assertIn("profit_trend_r2_10m", latest)
        self.assertNotIn("ts_ist", latest)
        self.assertNotIn("portfolio_id", latest)
        self.assertNotIn("session_date", latest)
        self.assertNotIn("profit_unrealized", latest)
        self.assertNotIn("profit_realized", latest)
        self.assertNotIn("portfolio_ref_value", latest)
        self.assertNotIn("positive_duration", latest)
        self.assertNotIn("negative_duration", latest)
        self.assertNotIn("profit_increasing_duration", latest)
        self.assertNotIn("profit_decreasing_duration", latest)


if __name__ == "__main__":
    unittest.main()
