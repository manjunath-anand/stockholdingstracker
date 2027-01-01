import sqlite3
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from src.option_chain_dashboard import (
    build_dashboard_data,
    default_database_path,
    load_snapshot_dates,
    load_snapshot_series,
    load_underlyings,
)


@st.cache_data(ttl=5)
def cached_snapshot_dates(database_path: str) -> list[str]:
    return [day.isoformat() for day in load_snapshot_dates(database_path)]


@st.cache_data(ttl=5)
def cached_underlyings(database_path: str, selected_date: str) -> list[str]:
    return load_underlyings(database_path, date.fromisoformat(selected_date))


@st.cache_data(ttl=5)
def cached_snapshot_series(
    database_path: str, selected_date: str, underlying: str
) -> dict:
    return load_snapshot_series(
        database_path, date.fromisoformat(selected_date), underlying
    )


def display_number(value: object, decimals: int = 2) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):,.{decimals}f}"


def display_integer(value: object) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):,.0f}"


st.title("Options insights")
st.caption(
    "Open interest, option activity, liquidity, volatility, Greeks, and underlying "
    "price action from the saved option-chain snapshots. Analytics are descriptive, "
    "not trading recommendations."
)

with st.sidebar:
    st.subheader("Snapshot filters")
    database_path_input = st.text_input(
        "SQLite snapshot database",
        value=str(default_database_path()),
        help="Override with OPTIONCHAIN_DATABASE_PATH to use another analyzer database.",
    )
    if st.button("Refresh snapshots", icon=":material/refresh:"):
        cached_snapshot_dates.clear()
        cached_underlyings.clear()
        cached_snapshot_series.clear()

database_path = str(Path(database_path_input).expanduser())
try:
    available_dates = cached_snapshot_dates(database_path)
except (OSError, sqlite3.Error, ValueError) as exc:
    st.error(f"Could not read option-chain snapshots: {exc}")
    st.stop()

if not available_dates:
    st.info("No option-chain snapshots are available in this database yet.")
    st.stop()

with st.sidebar:
    selected_date = st.selectbox(
        "Snapshot date (UTC)",
        available_dates,
        format_func=lambda value: value,
    )

try:
    underlyings = cached_underlyings(database_path, selected_date)
except (OSError, sqlite3.Error, ValueError) as exc:
    st.error(f"Could not load the available underlyings: {exc}")
    st.stop()

if not underlyings:
    st.info("No underlying snapshots are available for this date.")
    st.stop()

with st.sidebar:
    underlying = st.selectbox("Underlying", underlyings)

try:
    snapshot_series = cached_snapshot_series(
        database_path, selected_date, underlying
    )
except (OSError, sqlite3.Error, ValueError) as exc:
    st.error(f"Could not load the selected snapshots: {exc}")
    st.stop()

if snapshot_series["latest"] is None:
    st.info("No snapshots remain for the selected underlying and date.")
    st.stop()

history, chain = build_dashboard_data(snapshot_series["history"], snapshot_series["latest"])
latest = snapshot_series["latest"]["payload"]
latest_time = pd.to_datetime(snapshot_series["latest"]["timestamp"], utc=True)
latest_time = latest_time.tz_convert("Asia/Kolkata").strftime("%H:%M:%S IST")
oi_summary = latest.get("oi_summary") or {}
price_action = latest.get("price_action") or {}
futures = latest.get("futures") or {}
levels = latest.get("support_resistance") or {}
support = levels.get("support") or {}
resistance = levels.get("resistance") or {}

st.caption(
    f"{underlying} · snapshot date {selected_date} UTC · latest update {latest_time} · "
    f"{len(history):,} minute samples"
)

metric_columns = st.columns(4)
metric_columns[0].metric(
    "Underlying price", display_number(latest.get("underlying_price"))
)
metric_columns[1].metric("Call open interest", display_integer(oi_summary.get("call_oi")))
metric_columns[2].metric("Put open interest", display_integer(oi_summary.get("put_oi")))
metric_columns[3].metric(
    "Put / call OI ratio", display_number(oi_summary.get("put_call_oi_ratio"), 3)
)

level_columns = st.columns(2)
level_columns[0].metric(
    "Max put OI support",
    display_number(support.get("strike")),
    delta=(
        f"OI change {display_integer(support.get('change'))}"
        if support.get("change") is not None
        else None
    ),
    delta_color="off",
)
level_columns[1].metric(
    "Max call OI resistance",
    display_number(resistance.get("strike")),
    delta=(
        f"OI change {display_integer(resistance.get('change'))}"
        if resistance.get("change") is not None
        else None
    ),
    delta_color="off",
)
level_columns[0].caption(f"Strength: {support.get('status', 'unavailable')}")
level_columns[1].caption(f"Strength: {resistance.get('status', 'unavailable')}")

overview_tab, chain_tab, price_tab = st.tabs(
    ["Open interest and activity", "Option chain and liquidity", "Underlying price action"]
)

with overview_tab:
    oi_history = history.dropna(subset=["Call OI", "Put OI"])
    if not oi_history.empty:
        st.subheader("Call and put OI over time")
        st.line_chart(
            oi_history,
            x="Time (IST)",
            y=["Call OI", "Put OI"],
            alt=f"Call and put open interest for {underlying} over time",
        )
    else:
        st.info("Open-interest history is not available for these snapshots.")

    open_interest = chain.dropna(subset=["Open interest"])
    open_interest = open_interest[open_interest["Open interest"] > 0]
    if not open_interest.empty:
        chart_column, concentration_column = st.columns(2)
        with chart_column:
            st.subheader("Open interest by strike")
            st.bar_chart(
                open_interest,
                x="Strike",
                y="Open interest",
                color="Option type",
                stack=False,
                alt=f"Call and put open interest by strike for {underlying}",
            )
        concentration = chain.dropna(subset=["OI concentration (%)"])
        concentration = concentration[concentration["OI concentration (%)"] > 0]
        with concentration_column:
            st.subheader("OI concentration by strike")
            if not concentration.empty:
                st.bar_chart(
                    concentration,
                    x="Strike",
                    y="OI concentration (%)",
                    color="Option type",
                    stack=False,
                    alt=f"Call and put open-interest concentration by strike for {underlying}",
                )
            else:
                st.caption("Open-interest concentration is not available.")

        st.subheader("Largest tick-to-tick OI changes")
        movers = chain.dropna(subset=["OI change"]).copy()
        movers = movers[movers["OI change"].abs() > 0]
        movers = movers.reindex(
            movers["OI change"].abs().sort_values(ascending=False).index
        ).head(12)
        if movers.empty:
            st.caption("No tick-to-tick OI changes are available yet.")
        else:
            st.dataframe(
                movers[
                    ["Symbol", "Option type", "Strike", "Open interest", "OI change"]
                ],
                hide_index=True,
                alt="Option contracts with the largest tick-to-tick open-interest changes",
            )
    else:
        st.info("The latest snapshot does not contain non-zero option open interest.")

    if not chain.empty:
        activity_counts = (
            chain.groupby(["Activity", "Option type"], dropna=False)
            .size()
            .rename("Contracts")
            .reset_index()
        )
        activity_column, confirmation_column = st.columns(2)
        with activity_column:
            st.subheader("Option activity")
            st.bar_chart(
                activity_counts,
                x="Activity",
                y="Contracts",
                color="Option type",
                stack=True,
                alt="Option contract counts by activity label and call or put type",
            )
        confirmed_count = int((chain["Underlying confirmation"] == "confirmed").sum())
        confirmation_column.metric(
            "Underlying-confirmed option moves",
            confirmed_count,
        )
        confirmation_column.caption(
            f"Of {len(chain):,} contracts. Confirmation compares the underlying's "
            "tick-to-tick move with the option premium move."
        )

with chain_tab:
    if chain.empty:
        st.info("The latest snapshot does not contain option contracts.")
    else:
        liquidity_counts = chain["Liquidity"].value_counts()
        liquidity_columns = st.columns(3)
        for column, label in zip(
            liquidity_columns, ["good", "thin", "unknown"], strict=True
        ):
            column.metric(f"{label.title()} liquidity", int(liquidity_counts.get(label, 0)))

        spread_data = chain.dropna(subset=["Volume", "Spread (%)"]).copy()
        spread_data = spread_data[spread_data["Volume"] > 0]
        if not spread_data.empty:
            st.subheader("Volume and bid-ask spread")
            st.scatter_chart(
                spread_data,
                x="Volume",
                y="Spread (%)",
                color="Liquidity",
                size="Open interest",
                alt="Option trading volume versus bid-ask spread, colored by liquidity label",
            )
        else:
            st.info("Spread and positive-volume data are not both available yet.")

        iv_data = chain.dropna(subset=["IV (%)"])
        if not iv_data.empty:
            st.subheader("Implied volatility by strike")
            st.line_chart(
                iv_data,
                x="Strike",
                y="IV (%)",
                color="Option type",
                alt="Estimated implied volatility by option strike and type",
            )
        else:
            st.info("Implied volatility is unavailable for the latest option quotes.")

        st.subheader("Option chain and Greeks")
        st.dataframe(
            chain[
                [
                    "Symbol",
                    "Option type",
                    "Strike",
                    "Premium",
                    "Premium direction",
                    "Open interest",
                    "OI change",
                    "OI concentration (%)",
                    "Volume",
                    "Spread (%)",
                    "Liquidity",
                    "Activity",
                    "Underlying confirmation",
                    "IV (%)",
                    "Delta",
                    "Gamma",
                    "Theta / day",
                    "Vega / 1%",
                ]
            ],
            hide_index=True,
            alt="Option chain with open interest, activity, liquidity, implied volatility, and Greeks",
        )
        if chain[["Delta", "Gamma", "Theta / day", "Vega / 1%"]].isna().all().all():
            st.info("Greeks are not available for the latest option quotes.")

with price_tab:
    spot_history = history.dropna(subset=["Underlying price"])
    price_columns = st.columns(3)
    price_columns[0].metric(
        "VWAP", display_number(price_action.get("vwap"))
    )
    atr_period = price_action.get("atr_period")
    price_columns[1].metric(
        f"ATR ({atr_period} one-minute bars)",
        display_number(price_action.get("atr")),
    )
    momentum = price_action.get("momentum_percent_1m")
    price_columns[2].metric(
        "One-minute momentum",
        f"{display_number(momentum)}%" if momentum is not None else "—",
    )
    futures_columns = st.columns(3)
    futures_columns[0].metric(
        "Nearest liquid futures VWAP",
        display_number(futures.get("vwap")),
    )
    futures_columns[1].metric(
        "Futures VWAP distance / index ATR",
        display_number(futures.get("vwap_dist_atr")),
    )
    futures_columns[2].metric(
        "Futures-index basis / index ATR",
        display_number(futures.get("index_basis_atr")),
    )

    if not spot_history.empty:
        st.subheader("Underlying price and VWAP")
        price_series = spot_history.dropna(subset=["VWAP"], how="all")
        if price_series["VWAP"].notna().any():
            st.line_chart(
                price_series,
                x="Time (IST)",
                y=["Underlying price", "VWAP"],
                alt=f"{underlying} price and session VWAP over time",
            )
        else:
            st.line_chart(
                spot_history,
                x="Time (IST)",
                y="Underlying price",
                alt=f"{underlying} price over time",
            )

        momentum_history = spot_history.dropna(subset=["One-minute momentum (%)"])
        if not momentum_history.empty:
            st.subheader("One-minute momentum")
            st.line_chart(
                momentum_history,
                x="Time (IST)",
                y="One-minute momentum (%)",
                alt=f"{underlying} one-minute price momentum over time",
            )
    else:
        st.info("Underlying price-action history is not available for these snapshots.")

    st.caption(
        f"Price-action bars available in the latest snapshot: "
        f"{display_integer(price_action.get('bars_available'))}. Index VWAP remains "
        "unavailable when the index feed does not report volume; futures VWAP uses "
        "futures prices and volume, normalized by index ATR."
    )
