# Live portfolio P&L

This app subscribes to Kotak Neo's NSE cash-market feed for the holdings in
`config/watchlist.yaml`. It calculates live portfolio market value and
mark-to-market change against each symbol's previous NSE close, displays the
result in a Streamlit dashboard, and stores one P&L snapshot every five minutes
from 09:00 through 14:55 India Standard Time in SQLite.

The displayed day change is an indicative price-based P&L for the configured
share quantities. It does not measure money flowing into or out of the market,
is not an options signal, and does not place orders.

## Setup

1. Use Python 3.10 or later (with Streamlit 1.65 or later) and install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and add your Kotak Neo Trade API credentials.
   `KOTAK_TOTP_SECRET` is the Base32 secret from TOTP registration; the app
   generates a fresh one-time code when it authenticates. Base32 padding is
   optional. Keep `.env` private.

3. Set the quantity of each holding in `config/watchlist.yaml`. Use `0` for
   symbols you do not currently hold. Quantities must be whole shares.

4. Start the dashboard from the repository root:

   ```powershell
   python -m streamlit run app.py
   ```

## Data and sampling

On startup, the app requests Kotak Neo quotes and stores each symbol's reported
previous close as that trading day's baseline. The baseline is inserted once
per symbol and trading date, so restarts do not replace it. Live prices update
the dashboard as feed messages arrive. The SQLite database stores unique
five-minute time slots during the configured 09:00-15:00 IST window.

The configured database path is `data/holdings.db`. The Streamlit process must
remain running to receive live prices and collect time-series snapshots.

## Option-chain insights

The app also includes an **Options insights** page for visualizing snapshots
written by the separate `optionchain_analyzer` collector. It shows call/put OI
and put-call ratio, OI by strike and tick-to-tick changes, max-OI support and
resistance, option activity and underlying confirmation, volume/spread and
liquidity, implied volatility and Greeks, plus underlying VWAP, ATR, and
one-minute momentum.

The page reads the analyzer's SQLite database without modifying it. By default,
it looks for `optionchain_analyzer/data/market.db` beside this project. Set
`OPTIONCHAIN_DATABASE_PATH` in `.env` or the process environment to use a
different database. Snapshot timestamps are stored in UTC; charts display times
in India Standard Time. Trend charts use the latest snapshot from each minute,
while the option-chain table and tick-to-tick OI changes use the latest saved
snapshot.
