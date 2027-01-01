# Live portfolio P&L

This app subscribes to Kotak Neo's NSE cash-market feed for the holdings in
`config/watchlist.yaml`. It calculates live portfolio market value and
mark-to-market change against each symbol's previous NSE close, displays the
result in a Streamlit dashboard, and stores aggregated per-portfolio
observations on a configurable cadence (currently one minute) from 09:15
through 14:59 India Standard Time in SQLite. Live feed ticks remain in memory;
scheduled samples are also appended to the NIFTY raw series.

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

3. Set the quantities in `config/watchlist.yaml`. Define multiple named
   portfolios under `market.portfolios`; each appears in its own dashboard tab:

   ```yaml
   market:
     portfolios:
       Banking:
         HDFCBANK: 300
         ICICIBANK: 300
       Technology:
         INFY: 1000
         TCS: 1150
   ```

   Use `0` for symbols you do not currently hold. Quantities must be whole
   shares. Stocks may be nested under sector and size labels such as `Large`,
   `Mid`, and `Small`; these groups are flattened into their parent portfolio
   and do not create tabs. Repeating a symbol with the same quantity in a
   portfolio counts it once; conflicting quantities are rejected.
   Existing `market.portfolio` configurations continue to work and appear as a
   single **Portfolio** tab.

4. Start the dashboard from the repository root:

   ```powershell
   python -m streamlit run app.py
   ```

## Data and sampling

On startup, the app searches for and requests Kotak Neo quotes only for
positive-quantity equities listed in `market.portfolios`, then stores their
reported previous closes as that trading day's baselines. A baseline is
inserted once per symbol and trading date, so restarts do not replace it. Live
prices update the dashboard as feed messages arrive; individual feed ticks are
not written to SQLite. One portfolio observation and one raw row per portfolio
are stored at the configured interval during the 09:15-15:00 IST window. Configure
`storage.sampling_interval_seconds` in
`config/watchlist.yaml`; it must be a positive multiple of 30 and defaults to
60 seconds.

`portfolio_observations` stores the portfolio P&L, previous-close reference,
and positive/negative and increasing/decreasing streak durations. All current-day
observations are shown in the live portfolio page in newest-first pages of 30
rows, with non-duplicate raw features joined by timestamp; identifiers and
duplicated P&L/reference/streak fields are not repeated. The redundant
percentage, period-change, slope, acceleration, and volatility columns have been
removed; existing rows are migrated while their remaining fields are preserved.

The `portfolio_observations` table uses these columns:

```text
timestamp, trading_date, portfolio, index_symbol, index_price,
index_price_change, profit, positive_duration, negative_duration,
profit_increasing_duration, profit_decreasing_duration,
portfolio_reference_value, index_return_3m, target_30s, target_1m, target_3m,
target_5m, target_15m
```

The table retains nullable legacy index columns (`index_symbol`, `index_price`,
`index_price_change`, `index_return_3m`, and `target_*`) for compatibility with
historical observations. New index readings are stored in the matching raw
series row rather than those legacy columns; existing historical values are
preserved.

The append-only `portfolio_nifty_raw` table is stored in the same WAL-mode
database and is not included in the daily retention purge. It contains:

```text
ts_ist, portfolio_id, session_date, profit, portfolio_ref_value,
pos_streak_min, neg_streak_min, inc_streak_min, dec_streak_min,
nifty_ltp, nifty_high, nifty_low, vwap, atr_14,
ema_fast_slow_spread_atr, vwap_dist_atr, trend_slope_atr, adx_14,
profit_level_ratio, profit_positive_streak_min, profit_positive_ratio_15m,
profit_slope_3m, profit_growth_consistency_3m, profit_slope_10m,
profit_growth_consistency_10m, profit_trend_r2_10m,
nifty_return_5m, adx_change_5m,
adx_14_1m, plus_di_14_1m, minus_di_14_1m, di_spread_1m,
adx_14_5m, plus_di_14_5m, minus_di_14_5m, di_spread_5m,
di_spread_change_3m, adx_change_3m
```

The 1-minute and 5-minute directional indicators use independently aggregated,
completed OHLC candles with Wilder smoothing. The 5-minute values only use
complete five-minute groups; gaps break indicator warm-up rather than being
treated as consecutive candles. The 3-minute changes compare 1-minute values
with the value exactly three completed candles earlier.

Forward outcomes are persisted separately in
`portfolio_nifty_forward_targets`, keyed by sample timestamp and portfolio.
As each new raw sample arrives, the 5-minute targets for the matching sample
five minutes earlier and the 15-minute targets for the sample fifteen minutes
earlier are calculated from the same-session index series and saved. The
15-minute efficiency target requires a complete path of 15 one-minute moves.
The latest aggregated statistics table joins these persisted outcomes to the
matching portfolio observation; values remain unavailable until their future
bars have been collected. Existing raw history is backfilled into the targets
table when it is first created.

`PortfolioNiftyInput` is the typed provider contract for appending new samples.
The current feed supplies mark-to-market profit, reference value, and NIFTY /
BANKNIFTY index LTP and intraday high/low. A `BANKNIFTY` portfolio uses the
BANKNIFTY index; other portfolio IDs use NIFTY. Equities use the scrip
subscription (`SFeedScrip`), while indices use the dedicated index
subscription (`SFeedIndex`). Index high/low values are rolled from ticks in
each configured sampling interval. The raw series retains
the historical `nifty_*` column names for these portfolio-specific index
readings. Kotak index quotes and subscriptions use its case-sensitive names
(`Nifty 50` and `Nifty Bank`). `profit` stores total P&L; existing rows are
migrated by adding realized and unrealized profit when available, and new
samples use the feed's mark-to-market profit. There is no trade/flow ledger or
VWAP feed, so VWAP remains `NULL` until a provider supplies it. The added
profit features use `profit`:

```text
profit_level_ratio = profit / portfolio_ref_value
profit_positive_streak_min = elapsed minutes in the consecutive positive-profit streak
profit_positive_ratio_15m = positive profits in last 15 minutes / 15
profit_slope_10m = 10-minute OLS profit slope / portfolio_ref_value
profit_growth_consistency_10m = positive one-minute profit changes / 10
profit_trend_r2_10m = R-squared of the same 10-minute OLS regression
```

Time-window features require minute-aligned observations and remain `NULL`
until their full window is available. Existing rows are preserved during schema
migration, with minute offsets derived from `ts_ist` rather than stored
separately. Indicators are
calculated from the current and
trailing same-session samples only: Wilder RMA(14) ATR/ADX, EMA(12)-EMA(26),
ATR-normalized VWAP distance and 15-bar OLS slope. Returns
(`r_1`, `r_3`, `r_5`), one-minute P&L delta `y`, and the
trailing 30-pair beta/correlation/R² are exposed by the
`portfolio_nifty_returns` and `portfolio_nifty_attribution` views. The return
view uses prior bars only, and the attribution view emits statistics only once
30 valid pairs are available. For each k-bar return,
`r_k = ln(LTP_t / LTP_(t-k))`; `y = profit_t - profit_(t-1)`.
The returns view also
provides five historical ML outcome labels: simple NIFTY returns and ATR moves
at +5 and +15 minutes, plus 15-minute path efficiency. They use future rows
from the same portfolio and session at exact minute offsets; ATR moves use
`atr_14` at time `t`. Efficiency is `NULL` unless all 15 future one-minute
movements are available and their summed absolute move is nonzero. These
labels remain `NULL` until their future observations have arrived and are
outcomes, not live model features.

The configured database path is `data/holdings.db`. The live dashboard and
market-data collector are available daily from 09:00 to 16:00 IST. Outside this
window, the dashboard and collector stop; Streamlit Cloud still controls
whether the hosted app process itself is running. The Streamlit process must
remain running during the availability window to receive live prices and
collect time-series observations.
Aggregated observations and daily baselines are purged at startup and while
new records are saved. Configure `storage.retention_days` in
`config/watchlist.yaml` to change the retention period; it defaults to one day.
Purging frees SQLite pages for reuse, but does not necessarily shrink the
database file already allocated on disk.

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
