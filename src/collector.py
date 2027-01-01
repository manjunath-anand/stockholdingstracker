from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date, datetime, timedelta
from typing import Any

from .config import Settings
from .instruments import INDEX_QUOTE_NAMES, extend_index_quote
from .kotak import KotakMarketData
from .portfolio import PortfolioValue, calculate_portfolio_value
from .portfolio_nifty import (
    PortfolioNiftyInput,
    index_symbol_for_portfolio,
)
from .schedule import (
    INDIA_TIMEZONE,
    current_thirty_second_slot,
    is_app_available,
    is_observation_slot,
    observation_interval_start,
)
from .storage import TimeSeriesStore

logger = logging.getLogger(__name__)


class PortfolioCollector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = TimeSeriesStore(
            settings.sqlite_path,
            settings.retention_days,
            settings.sampling_interval_seconds,
        )
        self._lock = threading.Lock()
        self._prices: dict[str, float] = {}
        self._index_quotes: dict[str, tuple[float, float, float]] = {}
        self._index_quote_bars: dict[
            str, dict[datetime, tuple[float, float, float]]
        ] = {}
        self._last_update: datetime | None = None
        self._status = "Starting"
        self._error: str | None = None
        self._last_sampled_at: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="kotak-portfolio-feed",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "prices": dict(self._prices),
                "index_quotes": dict(self._index_quotes),
                "last_update": self._last_update,
                "status": self._status,
                "error": self._error,
                "last_sampled_at": self._last_sampled_at,
            }

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run_forever())
        except Exception as exc:
            logger.exception("Portfolio collector stopped unexpectedly")
            self._set_state(status="Stopped", error=str(exc))

    async def _run_forever(self) -> None:
        backoff_seconds = 5
        while not self._stop_event.is_set():
            if not is_app_available():
                return
            try:
                connected = await self._connect_and_collect()
                if self._stop_event.is_set() or not is_app_available():
                    return
                if connected:
                    backoff_seconds = 5
                raise ConnectionError("Kotak Neo market feed disconnected")
            except Exception as exc:
                logger.exception("Kotak Neo feed disconnected")
                self._set_state(status="Reconnecting", error=str(exc))
                for _ in range(backoff_seconds):
                    if self._stop_event.is_set() or not is_app_available():
                        return
                    await asyncio.sleep(1)
                backoff_seconds = min(backoff_seconds * 2, 60)

    async def _wait_until_app_closes(self) -> None:
        while not self._stop_event.is_set() and is_app_available():
            await asyncio.sleep(1)

    async def _connect_and_collect(self) -> bool:
        client = KotakMarketData(self.settings)
        instruments = client.build_instruments()
        prices, closes = client.fetch_quotes(instruments)
        index_quotes = client.fetch_index_quotes()
        today = datetime.now(INDIA_TIMEZONE).date()
        self.store.save_daily_baselines(today, closes)
        baselines = self.store.get_daily_baselines(today)
        quote_time = datetime.now(INDIA_TIMEZONE)
        self._set_state(
            prices=prices,
            last_update=quote_time,
        )
        with self._lock:
            for symbol, quote in index_quotes.items():
                self._update_index_quote_locked(symbol, quote[0], quote_time)

        client.login()
        from neo_api_client.websocket.feed import SFeedIndex, SFeedScrip, WsToken

        stock_tokens = [
            WsToken("nse_cm", instrument.token)
            for instrument in instruments.values()
        ]
        index_tokens = [
            WsToken("nse_cm", instrument_name)
            for instrument_name in INDEX_QUOTE_NAMES.values()
        ]
        async with client.client.create_websocket() as websocket:
            await websocket.subscribe_scrips(stock_tokens)
            await websocket.subscribe_index(index_tokens)
            self._set_state(status="Connected", error=None)
            token_to_symbol = {
                instrument.token: symbol
                for symbol, instrument in instruments.items()
            }
            token_to_symbol.update(
                {
                    instrument_name: symbol
                    for symbol, instrument_name in INDEX_QUOTE_NAMES.items()
                }
            )
            consumer = asyncio.create_task(
                self._consume_messages(
                    websocket, (SFeedScrip, SFeedIndex), token_to_symbol
                )
            )
            sampler = asyncio.create_task(
                self._sample_prices(baselines, today)
            )
            app_closer = asyncio.create_task(self._wait_until_app_closes())
            done, pending = await asyncio.wait(
                (consumer, sampler, app_closer),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
        return True

    async def _consume_messages(
        self,
        websocket: Any,
        message_type: type[Any] | tuple[type[Any], ...],
        token_to_symbol: dict[str, str],
    ) -> None:
        async for message in websocket:
            if not isinstance(message, message_type):
                continue
            instrument_name = getattr(message, "name", None)
            symbol = (
                token_to_symbol.get(str(instrument_name))
                if instrument_name is not None
                else None
            )
            if symbol is None:
                symbol = token_to_symbol.get(str(message.instrument_token))
            if symbol is None:
                continue
            price = float(message.last_traded_price)
            if price <= 0:
                continue
            timestamp = datetime.now(INDIA_TIMEZONE)
            with self._lock:
                if symbol in INDEX_QUOTE_NAMES:
                    self._update_index_quote_locked(symbol, price, timestamp)
                else:
                    self._prices[symbol] = price
                self._last_update = timestamp
                self._error = None

    def _update_index_quote_locked(
        self, symbol: str, price: float, timestamp: datetime
    ) -> None:
        interval_start = observation_interval_start(
            timestamp, self.settings.sampling_interval_seconds
        )
        bars = self._index_quote_bars.setdefault(symbol, {})
        bars = {
            start: quote
            for start, quote in bars.items()
            if start.date() == interval_start.date()
        }
        self._index_quote_bars[symbol] = bars
        quote = extend_index_quote(bars.get(interval_start), price)
        bars[interval_start] = quote
        self._index_quotes[symbol] = quote

    async def _sample_prices(
        self, baselines: dict[str, float], trading_date: date
    ) -> None:
        sampled_slots: set[tuple[str, str]] = set()
        while True:
            now = datetime.now(INDIA_TIMEZONE)
            if now.date() != trading_date:
                return
            slot = current_thirty_second_slot(now)
            if slot is not None:
                with self._lock:
                    prices = dict(self._prices)
                    index_quotes = dict(self._index_quotes)
                    index_quote_bars = {
                        symbol: dict(bars)
                        for symbol, bars in self._index_quote_bars.items()
                    }
                slot_key = slot.isoformat(timespec="seconds")
                for name, holdings in self.settings.portfolios.items():
                    sample_key = (slot_key, name)
                    if sample_key in sampled_slots:
                        continue
                    if not any(holdings.values()):
                        sampled_slots.add(sample_key)
                        continue
                    try:
                        value: PortfolioValue = calculate_portfolio_value(
                            holdings, prices, baselines
                        )
                    except ValueError:
                        continue
                    inserted = False
                    if is_observation_slot(
                        slot, self.settings.sampling_interval_seconds
                    ):
                        index_symbol = index_symbol_for_portfolio(name)
                        completed_interval_start = (
                            observation_interval_start(
                                slot, self.settings.sampling_interval_seconds
                            )
                            - timedelta(
                                seconds=self.settings.sampling_interval_seconds
                            )
                        )
                        index_quote = index_quote_bars.get(
                            index_symbol, {}
                        ).get(completed_interval_start)
                        if index_quote is None:
                            latest_quote = index_quotes.get(index_symbol)
                            if latest_quote is not None:
                                index_quote = (
                                    latest_quote[0],
                                    latest_quote[0],
                                    latest_quote[0],
                                )
                        self.store.record_portfolio_nifty_raw(
                            PortfolioNiftyInput(
                                ts_ist=slot,
                                portfolio_id=name,
                                session_date=trading_date,
                                profit=value.pnl,
                                portfolio_ref_value=value.previous_close_value,
                                nifty_ltp=index_quote[0] if index_quote else None,
                                nifty_high=index_quote[1] if index_quote else None,
                                nifty_low=index_quote[2] if index_quote else None,
                            )
                        )
                        inserted = self.store.record_observation(
                            timestamp=slot,
                            trading_date=trading_date,
                            portfolio=name,
                            profit=value.pnl,
                            portfolio_reference_value=value.previous_close_value,
                        )
                    sampled_slots.add(sample_key)
                    if inserted:
                        with self._lock:
                            self._last_sampled_at = slot_key
            await asyncio.sleep(1)

    def _set_state(
        self,
        *,
        prices: dict[str, float] | None = None,
        last_update: datetime | None = None,
        status: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            if prices is not None:
                self._prices = dict(prices)
            if last_update is not None:
                self._last_update = last_update
            if status is not None:
                self._status = status
            self._error = error
