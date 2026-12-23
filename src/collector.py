from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date, datetime
from typing import Any

from .config import Settings
from .kotak import KotakMarketData
from .portfolio import PortfolioValue, calculate_portfolio_value
from .schedule import INDIA_TIMEZONE, current_five_minute_slot
from .storage import TimeSeriesStore

logger = logging.getLogger(__name__)


class PortfolioCollector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = TimeSeriesStore(settings.sqlite_path)
        self._lock = threading.Lock()
        self._prices: dict[str, float] = {}
        self._last_update: datetime | None = None
        self._status = "Starting"
        self._error: str | None = None
        self._last_sampled_at: str | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._thread_main,
            name="kotak-portfolio-feed",
            daemon=True,
        )
        self._thread.start()

    def state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "prices": dict(self._prices),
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
        while True:
            try:
                connected = await self._connect_and_collect()
                if connected:
                    backoff_seconds = 5
                raise ConnectionError("Kotak Neo market feed disconnected")
            except Exception as exc:
                logger.exception("Kotak Neo feed disconnected")
                self._set_state(status="Reconnecting", error=str(exc))
                await asyncio.sleep(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 60)

    async def _connect_and_collect(self) -> bool:
        client = KotakMarketData(self.settings)
        instruments = client.build_instruments()
        prices, closes = client.fetch_quotes(instruments)
        today = datetime.now(INDIA_TIMEZONE).date()
        self.store.save_daily_baselines(today, closes)
        baselines = self.store.get_daily_baselines(today)
        self._set_state(prices=prices, last_update=datetime.now(INDIA_TIMEZONE))

        client.login()
        from neo_api_client.websocket.feed import SFeedScrip, WsToken

        tokens = [WsToken("nse_cm", instrument.token) for instrument in instruments.values()]
        async with client.client.create_websocket() as websocket:
            await websocket.subscribe_scrips(tokens)
            self._set_state(status="Connected", error=None)
            token_to_symbol = {
                instrument.token: symbol for symbol, instrument in instruments.items()
            }
            consumer = asyncio.create_task(
                self._consume_messages(websocket, SFeedScrip, token_to_symbol)
            )
            sampler = asyncio.create_task(
                self._sample_prices(baselines, today)
            )
            done, pending = await asyncio.wait(
                (consumer, sampler), return_when=asyncio.FIRST_COMPLETED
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
        message_type: type[Any],
        token_to_symbol: dict[str, str],
    ) -> None:
        async for message in websocket:
            if not isinstance(message, message_type):
                continue
            symbol = token_to_symbol.get(str(message.instrument_token))
            if symbol is None:
                continue
            price = float(message.last_traded_price)
            if price <= 0:
                continue
            with self._lock:
                self._prices[symbol] = price
                self._last_update = datetime.now(INDIA_TIMEZONE)
                self._error = None

    async def _sample_prices(
        self, baselines: dict[str, float], trading_date: date
    ) -> None:
        sampled_slots: set[str] = set()
        while True:
            now = datetime.now(INDIA_TIMEZONE)
            if now.date() != trading_date:
                return
            slot = current_five_minute_slot(now)
            if slot is not None and slot.isoformat() not in sampled_slots:
                with self._lock:
                    prices = dict(self._prices)
                try:
                    value: PortfolioValue = calculate_portfolio_value(
                        self.settings.holdings, prices, baselines
                    )
                except ValueError:
                    pass
                else:
                    slot_key = slot.isoformat()
                    sampled_at = now.isoformat()
                    inserted = self.store.record_snapshot(
                        slot=slot_key,
                        sampled_at=sampled_at,
                        trading_date=trading_date,
                        market_value=value.market_value,
                        previous_close_value=value.previous_close_value,
                        pnl=value.pnl,
                    )
                    sampled_slots.add(slot_key)
                    if inserted:
                        with self._lock:
                            self._last_sampled_at = sampled_at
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
