from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from src.option_chain_dashboard import (
    build_dashboard_data,
    load_snapshot_dates,
    load_snapshot_series,
    load_underlyings,
)


def snapshot_payload(call_oi: int, timestamp: str) -> dict:
    return {
        "underlying": "RELIANCE",
        "timestamp": timestamp,
        "underlying_price": 1500.0 + call_oi,
        "underlying_change": 1.5,
        "oi_summary": {
            "call_oi": call_oi,
            "put_oi": 120,
            "put_call_oi_ratio": 120 / call_oi,
        },
        "price_action": {
            "vwap": 1498.0,
            "atr": 3.0,
            "atr_period": 14,
            "momentum_percent_1m": 0.25,
        },
        "support_resistance": {},
        "options": [
            {
                "symbol": "RELIANCE26DEC1500CE",
                "option_type": "CE",
                "strike": 1500,
                "premium": 25.5,
                "premium_direction": "rising",
                "open_interest": 80,
                "oi_change": 5,
                "oi_concentration_percent": 66.7,
                "volume": 400,
                "bid": 25.0,
                "ask": 26.0,
                "spread_percent": 3.92,
                "liquidity": "thin",
                "iv_percent": 22.0,
                "activity": "long_build_up",
                "underlying_confirmation": "confirmed",
                "greeks": {
                    "delta": 0.55,
                    "gamma": 0.02,
                    "theta_per_day": -1.2,
                    "vega_per_1pct": 0.8,
                },
            }
        ],
    }


class OptionChainDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "market.db"
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                """
                CREATE TABLE snapshots (
                    id INTEGER PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    underlying TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """
            )
            samples = [
                ("2026-12-23T09:00:10+00:00", 100),
                ("2026-12-23T09:00:45+00:00", 110),
                ("2026-12-23T09:01:05+00:00", 120),
            ]
            connection.executemany(
                "INSERT INTO snapshots (timestamp, underlying, payload) VALUES (?, ?, ?)",
                [
                    (
                        timestamp,
                        "RELIANCE",
                        json.dumps(snapshot_payload(call_oi, timestamp)),
                    )
                    for timestamp, call_oi in samples
                ],
            )
            connection.execute(
                "INSERT INTO snapshots (timestamp, underlying, payload) VALUES (?, ?, ?)",
                (
                    "2026-12-23T09:01:06+00:00",
                    "INFY",
                    json.dumps({"underlying": "INFY"}),
                ),
            )
            connection.commit()

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_reads_snapshot_dates_and_underlyings_without_writing(self) -> None:
        self.assertEqual(
            load_snapshot_dates(self.database_path),
            [date(2026, 12, 23)],
        )
        self.assertEqual(
            load_underlyings(self.database_path, date(2026, 12, 23)),
            ["INFY", "RELIANCE"],
        )
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],
                4,
            )

    def test_samples_latest_snapshot_per_minute_and_keeps_latest_chain(self) -> None:
        series = load_snapshot_series(
            self.database_path, date(2026, 12, 23), "RELIANCE"
        )

        self.assertEqual(len(series["history"]), 2)
        self.assertEqual(series["history"][0]["payload"]["oi_summary"]["call_oi"], 110)
        self.assertEqual(series["latest"]["payload"]["oi_summary"]["call_oi"], 120)

        history, chain = build_dashboard_data(series["history"], series["latest"])
        self.assertEqual(history["Call OI"].tolist(), [110, 120])
        self.assertEqual(history["Time (IST)"].iloc[0].hour, 14)
        self.assertEqual(chain.loc[0, "Activity"], "Long build-up")
        self.assertEqual(chain.loc[0, "Delta"], 0.55)
        self.assertEqual(chain.loc[0, "Spread (%)"], 3.92)

    def test_builds_expected_columns_when_snapshot_has_no_options_or_history(self) -> None:
        history, chain = build_dashboard_data(
            [],
            {"payload": {"options": []}},
        )

        self.assertIn("Call OI", history.columns)
        self.assertIn("Open interest", chain.columns)
        self.assertTrue(history.dropna(subset=["Call OI", "Put OI"]).empty)
        self.assertTrue(chain.dropna(subset=["Open interest"]).empty)


if __name__ == "__main__":
    unittest.main()
