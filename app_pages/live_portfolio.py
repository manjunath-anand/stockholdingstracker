from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from src.collector import PortfolioCollector
from src.config import DEFAULT_CONFIG_PATH, load_settings, validate_credentials
from src.portfolio import calculate_portfolio_value
from src.schedule import INDIA_TIMEZONE

st.title("Live portfolio P&L")
st.caption(
    "Indicative mark-to-market change against the previous NSE close. "
    "This is not a measure of fund flows or a recommendation to trade options."
)


@st.cache_resource
def get_collector(config_path: str) -> PortfolioCollector:
    settings = load_settings(Path(config_path))
    collector = PortfolioCollector(settings)
    collector.start()
    return collector


try:
    settings = load_settings(DEFAULT_CONFIG_PATH)
    validate_credentials(settings)
    collector = get_collector(str(DEFAULT_CONFIG_PATH))
except Exception as exc:
    st.error(str(exc))
    st.stop()


@st.fragment(run_every="2s")
def render_dashboard() -> None:
    state = collector.state()
    status_text = f"Feed: {state['status']}"
    if state["last_update"] is not None:
        status_text += f" · Last price update: {state['last_update'].strftime('%H:%M:%S IST')}"
    st.caption(status_text)
    if state["error"]:
        st.warning(f"Kotak Neo connection issue: {state['error']}")

    today = datetime.now(INDIA_TIMEZONE).date()
    baselines = collector.store.get_daily_baselines(today)
    try:
        value = calculate_portfolio_value(settings.holdings, state["prices"], baselines)
    except ValueError as exc:
        st.info(str(exc))
    else:
        pnl_percent = (
            value.pnl / value.previous_close_value * 100
            if value.previous_close_value
            else 0.0
        )
        first, second, third = st.columns(3)
        first.metric(
            "Change vs previous close",
            f"₹{value.pnl:,.2f}",
            f"{pnl_percent:+.2f}%",
        )
        second.metric("Current portfolio value", f"₹{value.market_value:,.2f}")
        third.metric("Previous close value", f"₹{value.previous_close_value:,.2f}")

        holding_rows = []
        for symbol, quantity in settings.holdings.items():
            price = state["prices"].get(symbol)
            previous_close = baselines.get(symbol)
            holding_rows.append(
                {
                    "Symbol": symbol,
                    "Shares": quantity,
                    "LTP": price,
                    "Previous close": previous_close,
                    "Day P&L": (
                        (price - previous_close) * quantity
                        if price is not None and previous_close is not None
                        else None
                    ),
                }
            )
        st.dataframe(
            pd.DataFrame(holding_rows).style.format(
                {
                    "LTP": "₹{:,.2f}",
                    "Previous close": "₹{:,.2f}",
                    "Day P&L": "₹{:,.2f}",
                },
                na_rep="—",
            ),
            width="stretch",
            hide_index=True,
        )

    snapshots = collector.store.recent_snapshots(today)
    if snapshots:
        chart = pd.DataFrame(snapshots)
        chart["sampled_at"] = pd.to_datetime(chart["sampled_at"])
        st.subheader("5-minute portfolio P&L")
        st.line_chart(chart.set_index("sampled_at")["pnl"])
    else:
        st.caption("Time-series snapshots will appear at 5-minute intervals from 09:00 to 15:00 IST.")


render_dashboard()
