from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE_PATH = PROJECT_ROOT.parent / "optionchain_analyzer" / "data" / "market.db"
_ACTIVITY_LABELS = {
    "long_build_up": "Long build-up",
    "writing_or_short_build_up": "Writing / short build-up",
    "short_covering": "Short covering",
    "long_unwinding": "Long unwinding",
    "mixed_or_unchanged": "Mixed / unchanged",
}


def default_database_path() -> Path:
    load_dotenv(PROJECT_ROOT / ".env")
    configured_path = os.getenv("OPTIONCHAIN_DATABASE_PATH")
    path = Path(configured_path).expanduser() if configured_path else DEFAULT_DATABASE_PATH
    return path if path.is_absolute() else PROJECT_ROOT / path


def _connect_read_only(database_path: str | Path) -> sqlite3.Connection:
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {path}")
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)


def _date_bounds(selected_date: date) -> tuple[str, str]:
    start = f"{selected_date.isoformat()}T00:00:00"
    end = f"{(selected_date + timedelta(days=1)).isoformat()}T00:00:00"
    return start, end


def load_snapshot_dates(database_path: str | Path) -> list[date]:
    with closing(_connect_read_only(database_path)) as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT substr(timestamp, 1, 10) AS snapshot_date
            FROM snapshots
            WHERE timestamp IS NOT NULL AND length(timestamp) >= 10
            ORDER BY snapshot_date DESC
            """
        ).fetchall()
    return [datetime.strptime(row[0], "%Y-%m-%d").date() for row in rows]


def load_underlyings(database_path: str | Path, selected_date: date) -> list[str]:
    start, end = _date_bounds(selected_date)
    with closing(_connect_read_only(database_path)) as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT underlying
            FROM snapshots
            WHERE timestamp >= ? AND timestamp < ?
            ORDER BY underlying
            """,
            (start, end),
        ).fetchall()
    return [row[0] for row in rows]


def _decode_snapshot(row: tuple[Any, ...]) -> dict[str, Any]:
    snapshot_id, timestamp, payload_text = row
    try:
        payload = json.loads(payload_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"Snapshot {snapshot_id} contains invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Snapshot {snapshot_id} must contain a JSON object")
    return {"id": snapshot_id, "timestamp": timestamp, "payload": payload}


def load_snapshot_series(
    database_path: str | Path, selected_date: date, underlying: str
) -> dict[str, Any]:
    start, end = _date_bounds(selected_date)
    with closing(_connect_read_only(database_path)) as connection:
        history_rows = connection.execute(
            """
            SELECT id, timestamp, payload
            FROM (
                SELECT id, timestamp, payload,
                    ROW_NUMBER() OVER (
                        PARTITION BY substr(timestamp, 1, 16)
                        ORDER BY timestamp DESC, id DESC
                    ) AS minute_rank
                FROM snapshots
                WHERE underlying = ? AND timestamp >= ? AND timestamp < ?
            )
            WHERE minute_rank = 1
            ORDER BY timestamp, id
            """,
            (underlying, start, end),
        ).fetchall()
        latest_row = connection.execute(
            """
            SELECT id, timestamp, payload
            FROM snapshots
            WHERE underlying = ? AND timestamp >= ? AND timestamp < ?
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (underlying, start, end),
        ).fetchone()

    if latest_row is None:
        return {"history": [], "latest": None}
    return {
        "history": [_decode_snapshot(row) for row in history_rows],
        "latest": _decode_snapshot(latest_row),
    }


def build_dashboard_data(
    history_snapshots: list[dict[str, Any]], latest_snapshot: dict[str, Any]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    history_rows = []
    for snapshot in history_snapshots:
        payload = snapshot["payload"]
        oi_summary = payload.get("oi_summary") or {}
        price_action = payload.get("price_action") or {}
        timestamp = pd.to_datetime(snapshot["timestamp"], utc=True)
        history_rows.append(
            {
                "Time (IST)": timestamp.tz_convert("Asia/Kolkata").tz_localize(None),
                "Underlying price": payload.get("underlying_price"),
                "Underlying change": payload.get("underlying_change"),
                "Call OI": oi_summary.get("call_oi"),
                "Put OI": oi_summary.get("put_oi"),
                "Put / call OI ratio": oi_summary.get("put_call_oi_ratio"),
                "VWAP": price_action.get("vwap"),
                "ATR": price_action.get("atr"),
                "One-minute momentum (%)": price_action.get("momentum_percent_1m"),
            }
        )

    history = pd.DataFrame(
        history_rows,
        columns=[
            "Time (IST)",
            "Underlying price",
            "Underlying change",
            "Call OI",
            "Put OI",
            "Put / call OI ratio",
            "VWAP",
            "ATR",
            "One-minute momentum (%)",
        ],
    )
    if not history.empty:
        for column in history.columns.drop("Time (IST)"):
            history[column] = pd.to_numeric(history[column], errors="coerce")

    option_rows = []
    options = latest_snapshot["payload"].get("options") or []
    for option in options:
        if not isinstance(option, dict):
            raise ValueError("An option-chain row must be a JSON object")
        greeks = option.get("greeks") or {}
        if not isinstance(greeks, dict):
            raise ValueError("Option Greeks must be a JSON object")
        activity = option.get("activity")
        option_rows.append(
            {
                "Symbol": option.get("symbol"),
                "Option type": option.get("option_type"),
                "Strike": option.get("strike"),
                "Premium": option.get("premium"),
                "Premium direction": option.get("premium_direction"),
                "Open interest": option.get("open_interest"),
                "OI change": option.get("oi_change"),
                "OI concentration (%)": option.get("oi_concentration_percent"),
                "Volume": option.get("volume"),
                "Bid": option.get("bid"),
                "Ask": option.get("ask"),
                "Spread (%)": option.get("spread_percent"),
                "Liquidity": option.get("liquidity"),
                "IV (%)": option.get("iv_percent"),
                "Activity": _ACTIVITY_LABELS.get(
                    activity,
                    str(activity).replace("_", " ").title() if activity else "Unknown",
                ),
                "Underlying confirmation": option.get("underlying_confirmation"),
                "Delta": greeks.get("delta"),
                "Gamma": greeks.get("gamma"),
                "Theta / day": greeks.get("theta_per_day"),
                "Vega / 1%": greeks.get("vega_per_1pct"),
            }
        )

    chain = pd.DataFrame(
        option_rows,
        columns=[
            "Symbol",
            "Option type",
            "Strike",
            "Premium",
            "Premium direction",
            "Open interest",
            "OI change",
            "OI concentration (%)",
            "Volume",
            "Bid",
            "Ask",
            "Spread (%)",
            "Liquidity",
            "IV (%)",
            "Activity",
            "Underlying confirmation",
            "Delta",
            "Gamma",
            "Theta / day",
            "Vega / 1%",
        ],
    )
    if not chain.empty:
        numeric_columns = [
            "Strike",
            "Premium",
            "Open interest",
            "OI change",
            "OI concentration (%)",
            "Volume",
            "Bid",
            "Ask",
            "Spread (%)",
            "IV (%)",
            "Delta",
            "Gamma",
            "Theta / day",
            "Vega / 1%",
        ]
        for column in numeric_columns:
            chain[column] = pd.to_numeric(chain[column], errors="coerce")
    return history, chain
