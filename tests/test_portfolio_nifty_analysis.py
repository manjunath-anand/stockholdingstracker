from __future__ import annotations

import csv
import math
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from scripts.analyze_portfolio_nifty import (
    _correlation,
    _derive_features_and_targets,
    _rank,
    _vif,
    write_target_export,
)


class PortfolioNiftyAnalysisTests(unittest.TestCase):
    def test_derives_exact_horizon_targets_and_efficiency_in_memory(self) -> None:
        start = datetime.fromisoformat("2026-12-28T10:00:00+05:30")
        rows = [
            {
                "ts_ist": (start + timedelta(minutes=minute)).isoformat(),
                "portfolio_id": "NIFTY",
                "session_date": "2026-12-28",
                "nifty_ltp": 100.0 + minute,
                "atr_14": 2.0,
                "adx_14": float(minute),
            }
            for minute in range(16)
        ]

        _derive_features_and_targets(rows, set())

        self.assertAlmostEqual(rows[0]["nifty_forward_return_5m"], 0.05)
        self.assertAlmostEqual(rows[0]["nifty_forward_return_15m"], 0.15)
        self.assertAlmostEqual(rows[0]["nifty_forward_move_atr_5m"], 2.5)
        self.assertAlmostEqual(rows[0]["nifty_forward_move_atr_15m"], 7.5)
        self.assertAlmostEqual(rows[0]["nifty_forward_efficiency_15m"], 1.0)
        self.assertAlmostEqual(rows[5]["nifty_return_5m"], 5.0 / 100.0)
        self.assertEqual(rows[5]["adx_change_5m"], 5.0)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "targets.csv"
            write_target_export(rows[:1], output)
            with output.open(encoding="utf-8-sig", newline="") as stream:
                exported = csv.DictReader(stream)
                self.assertTrue(set((
                    "nifty_forward_return_5m",
                    "nifty_forward_return_15m",
                    "nifty_forward_move_atr_5m",
                    "nifty_forward_move_atr_15m",
                    "nifty_forward_efficiency_15m",
                )).issubset(exported.fieldnames or []))
                exported_row = next(exported)
            self.assertAlmostEqual(
                float(exported_row["nifty_forward_return_5m"]), 0.05
            )

    def test_missing_intermediate_price_invalidates_path_efficiency(self) -> None:
        start = datetime.fromisoformat("2026-12-28T10:00:00+05:30")
        rows = [
            {
                "ts_ist": (start + timedelta(minutes=minute)).isoformat(),
                "portfolio_id": "NIFTY",
                "session_date": "2026-12-28",
                "nifty_ltp": None if minute == 7 else 100.0 + minute,
                "atr_14": 2.0,
                "adx_14": float(minute),
            }
            for minute in range(16)
        ]

        _derive_features_and_targets(rows, set())

        self.assertIsNone(rows[0]["nifty_forward_efficiency_15m"])
        self.assertAlmostEqual(rows[0]["nifty_forward_return_15m"], 0.15)

    def test_constant_and_dependent_features_do_not_crash_vif(self) -> None:
        rows = [
            {
                "profit_level_ratio": float(index),
                "profit_slope_10m": float(index * 2),
                "net_delta_exposure": 4.0,
            }
            for index in range(5)
        ]

        table, flags = _vif(rows)

        self.assertIn("∞", table)
        self.assertIn("Excluded constant feature(s): net_delta_exposure.", table)
        self.assertEqual(len(flags), 2)

    def test_rank_and_correlation_handle_ties_and_constants(self) -> None:
        ranks = _rank(np.array([1.0, 1.0, 3.0]))

        self.assertEqual(ranks.tolist(), [1.5, 1.5, 3.0])
        self.assertIsNone(_correlation([2.0, 2.0], [1.0, 3.0]))
        self.assertTrue(math.isfinite(_correlation([1.0, 2.0], [1.0, 4.0])))


if __name__ == "__main__":
    unittest.main()
