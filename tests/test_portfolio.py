from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from src.instruments import Instrument, extract_quote_values
from src.kotak import current_totp
from src.portfolio import calculate_portfolio_value
from src.schedule import INDIA_TIMEZONE, current_five_minute_slot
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


class TimeSeriesStoreTests(unittest.TestCase):
    def test_baselines_are_immutable_and_snapshot_slots_are_unique(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = TimeSeriesStore(Path(temporary_directory) / "holdings.db")
            today = date(2026, 11, 29)
            store.save_daily_baselines(today, {"RELIANCE": 100.0})
            store.save_daily_baselines(today, {"RELIANCE": 101.0})
            self.assertEqual(store.get_daily_baselines(today), {"RELIANCE": 100.0})

            args = (
                "2026-11-29T09:00:00+05:30",
                "2026-11-29T09:00:01+05:30",
                today,
                110.0,
                100.0,
                10.0,
            )
            self.assertTrue(store.record_snapshot(*args))
            self.assertFalse(store.record_snapshot(*args))
            self.assertEqual(len(store.recent_snapshots(today)), 1)


class SamplingScheduleTests(unittest.TestCase):
    def test_samples_only_five_minute_slots_inside_configured_window(self) -> None:
        inside = datetime(2026, 11, 30, 9, 5, 12, tzinfo=INDIA_TIMEZONE)
        outside_interval = datetime(2026, 11, 30, 9, 6, tzinfo=INDIA_TIMEZONE)
        at_end = datetime(2026, 11, 30, 15, 0, tzinfo=INDIA_TIMEZONE)
        weekend = datetime(2026, 11, 29, 9, 5, tzinfo=INDIA_TIMEZONE)

        self.assertEqual(current_five_minute_slot(inside).minute, 5)
        self.assertIsNone(current_five_minute_slot(outside_interval))
        self.assertIsNone(current_five_minute_slot(at_end))
        self.assertIsNone(current_five_minute_slot(weekend))


if __name__ == "__main__":
    unittest.main()
