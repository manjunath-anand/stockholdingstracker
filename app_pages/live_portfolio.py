from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from src.collector import PortfolioCollector
from src.config import DEFAULT_CONFIG_PATH, load_settings, validate_credentials
from src.portfolio import calculate_portfolio_value
from src.portfolio_nifty import index_symbol_for_portfolio
from src.schedule import INDIA_TIMEZONE, is_app_available

st.title("Live portfolio P&L")
st.caption(
    "Indicative mark-to-market change against the previous NSE close. "
    "This is not a measure of fund flows or a recommendation to trade options."
)

STAT_DISPLAY_FIELDS = (
    ("Portfolio", "portfolio", "text"),
    ("Trading date / time", "timestamp", "timestamp"),
    ("Profit", "profit", "currency"),
    ("Portfolio reference value", "portfolio_reference_value", "currency"),
    ("Positive streak (min)", "pos_streak_min", "duration"),
    ("Negative streak (min)", "neg_streak_min", "duration"),
    ("Increasing streak (min)", "inc_streak_min", "duration"),
    ("Decreasing streak (min)", "dec_streak_min", "duration"),
    ("Profit level ratio", "profit_level_ratio", "number"),
    ("Profit positive streak (min)", "profit_positive_streak_min", "duration"),
    ("Profit positive ratio (15m)", "profit_positive_ratio_15m", "number"),
    ("Profit slope (3m) / reference", "profit_slope_3m", "number"),
    (
        "Profit growth consistency (3m)",
        "profit_growth_consistency_3m",
        "number",
    ),
    ("Profit slope (10m) / reference", "profit_slope_10m", "number"),
    (
        "Profit growth consistency (10m)",
        "profit_growth_consistency_10m",
        "number",
    ),
    ("Profit trend R² (10m)", "profit_trend_r2_10m", "number"),
    ("VWAP", "vwap", "number"),
    ("ATR (14)", "atr_14", "number"),
    ("EMA spread / ATR", "ema_fast_slow_spread_atr", "number"),
    ("VWAP distance / ATR", "vwap_dist_atr", "number"),
    ("Trend slope / ATR", "trend_slope_atr", "number"),
    ("ADX (14)", "adx_14", "number"),
    ("ADX (14, 1m)", "adx_14_1m", "number"),
    ("+DI (14, 1m)", "plus_di_14_1m", "number"),
    ("-DI (14, 1m)", "minus_di_14_1m", "number"),
    ("DI spread (1m)", "di_spread_1m", "number"),
    ("ADX (14, 5m)", "adx_14_5m", "number"),
    ("+DI (14, 5m)", "plus_di_14_5m", "number"),
    ("-DI (14, 5m)", "minus_di_14_5m", "number"),
    ("DI spread (5m)", "di_spread_5m", "number"),
    ("DI spread change (3m)", "di_spread_change_3m", "number"),
    ("ADX change (3m)", "adx_change_3m", "number"),
    ("NIFTY return (5m)", "nifty_return_5m", "number"),
    ("ADX change (5m)", "adx_change_5m", "number"),
    ("Forward return (1m)", "nifty_forward_return_1m", "percent"),
    ("Forward return (3m)", "nifty_forward_return_3m", "percent"),
    ("Index forward return (5m)", "nifty_forward_return_5m", "percent"),
    ("Index forward return (15m)", "nifty_forward_return_15m", "percent"),
    ("Index forward ATR move (5m)", "nifty_forward_move_atr_5m", "number"),
    ("Index forward ATR move (15m)", "nifty_forward_move_atr_15m", "number"),
    (
        "Index forward efficiency (15m)",
        "nifty_forward_efficiency_15m",
        "number",
    ),
)


def _format_stat_value(value: object, format_type: str) -> str:
    if value is None:
        return "—"
    if format_type == "text":
        return str(value)
    if format_type == "timestamp":
        timestamp = datetime.fromisoformat(str(value))
        if timestamp.tzinfo is not None:
            timestamp = timestamp.astimezone(INDIA_TIMEZONE)
        return timestamp.strftime("%Y-%m-%d %H:%M:%S IST")
    if not isinstance(value, (int, float)):
        return str(value)
    number = float(value)
    if format_type == "currency":
        return f"₹{number:,.2f}"
    if format_type == "points":
        return f"{number:+,.2f}"
    if format_type == "percent":
        return f"{number:+.4%}"
    if format_type == "duration":
        return f"{number:.1f} min"
    if format_type == "number":
        return f"{number:,.4f}"
    return f"{number:,.2f}"


def _interval_label(interval_seconds: int) -> str:
    if interval_seconds % 60 == 0:
        return f"{interval_seconds // 60}-minute"
    return f"{interval_seconds}-second"


@st.cache_resource
def get_collector(config_path: str) -> PortfolioCollector:
    settings = load_settings(Path(config_path))
    return PortfolioCollector(settings)


try:
    settings = load_settings(DEFAULT_CONFIG_PATH)
    validate_credentials(settings)
    collector = get_collector(str(DEFAULT_CONFIG_PATH))
    collector.start()
except Exception as exc:
    st.error(str(exc))
    st.stop()


@st.fragment(run_every="2s")
def render_dashboard() -> None:
    if not is_app_available():
        collector.stop()
        st.rerun()

    state = collector.state()
    status_text = f"Feed: {state['status']}"
    if state["last_update"] is not None:
        status_text += f" · Last price update: {state['last_update'].strftime('%H:%M:%S IST')}"
    st.caption(status_text)
    if state["error"]:
        st.warning(f"Kotak Neo connection issue: {state['error']}")

    today = datetime.now(INDIA_TIMEZONE).date()
    baselines = collector.store.get_daily_baselines(today)
    tabs = st.tabs(list(settings.portfolios))
    for tab, (name, holdings) in zip(tabs, settings.portfolios.items()):
        with tab:
            try:
                value = calculate_portfolio_value(holdings, state["prices"], baselines)
            except ValueError as exc:
                st.info(str(exc))
                continue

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
            second.metric(f"{name} value", f"₹{value.market_value:,.2f}")
            third.metric("Previous close value", f"₹{value.previous_close_value:,.2f}")

            holding_rows = []
            for symbol, quantity in holdings.items():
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
                alt=f"Live holdings and day profit and loss for {name}",
            )

            observations = collector.store.recent_observations(today, name)
            interval_label = _interval_label(settings.sampling_interval_seconds)
            if observations:
                chart = pd.DataFrame(observations)
                chart["timestamp"] = pd.to_datetime(chart["timestamp"])
                st.subheader(f"{interval_label} portfolio P&L")
                st.line_chart(
                    chart.set_index("timestamp")["profit"],
                    alt=f"{interval_label} profit trend for {name}",
                )
            total_stats = collector.store.count_aggregated_observations(today, name)
            if total_stats:
                st.subheader("Aggregated statistics")
                page_size = 30
                page_count = (total_stats + page_size - 1) // page_size
                page_number = int(
                    st.number_input(
                        "Aggregated statistics page",
                        min_value=1,
                        max_value=page_count,
                        value=1,
                        step=1,
                        key=f"aggregated_stats_page_{today.isoformat()}_{name}",
                    )
                )
                offset = (page_number - 1) * page_size
                recent_stats = collector.store.recent_aggregated_observations(
                    today, name, limit=page_size, offset=offset
                )
                page_first_timestamp = datetime.fromisoformat(
                    recent_stats[0]["timestamp"]
                )
                st.caption(
                    "Page starts at "
                    f"{page_first_timestamp.strftime('%H:%M:%S IST')}; "
                    f"showing {offset + 1}–{offset + len(recent_stats)} of "
                    f"{total_stats} records, newest first; "
                    "non-duplicate raw features are joined by timestamp. "
                    "Future index outcomes populate after their prediction "
                    "horizon is observed; unavailable values display as —."
                )
                index_name = index_symbol_for_portfolio(name)
                stat_display_fields = (
                    *STAT_DISPLAY_FIELDS[:5],
                    (f"{index_name} index LTP", "nifty_ltp", "number"),
                    (f"{index_name} index high", "nifty_high", "number"),
                    (f"{index_name} index low", "nifty_low", "number"),
                    *(
                        (
                            label.replace("Index", index_name),
                            key,
                            format_type,
                        )
                        if key in {
                            "nifty_forward_return_5m",
                            "nifty_forward_return_15m",
                            "nifty_forward_move_atr_5m",
                            "nifty_forward_move_atr_15m",
                            "nifty_forward_efficiency_15m",
                        }
                        else (label, key, format_type)
                        for label, key, format_type in STAT_DISPLAY_FIELDS[5:]
                    ),
                )
                stats = pd.DataFrame(
                    [
                        {
                            label: _format_stat_value(observation[key], format_type)
                            for label, key, format_type in stat_display_fields
                        }
                        for observation in recent_stats
                    ]
                )
                st.dataframe(
                    stats,
                    width="stretch",
                    hide_index=True,
                    alt=f"Latest aggregated statistics for {name}",
                )
            else:
                st.caption(
                    f"Aggregated statistics will be saved every {interval_label} "
                    "from 09:15 to 14:59 IST."
                )


render_dashboard()
