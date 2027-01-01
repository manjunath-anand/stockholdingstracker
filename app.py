import streamlit as st

from src.schedule import is_app_available

st.set_page_config(page_title="Stock holdings tracker", layout="wide")

if not is_app_available():
    st.info("This app is available daily from 09:00 to 16:00 IST.")
    st.stop()

portfolio_page = st.Page(
    "app_pages/live_portfolio.py",
    title="Live portfolio P&L",
    icon=":material/monitoring:",
    default=True,
)
options_page = st.Page(
    "app_pages/options_insights.py",
    title="Options insights",
    icon=":material/analytics:",
)

page = st.navigation(
    {
        "Portfolio": [portfolio_page],
        "Market analytics": [options_page],
    }
)
page.run()
