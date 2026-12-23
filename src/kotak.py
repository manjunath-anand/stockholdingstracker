from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time
from typing import Any

from .config import Settings, validate_credentials
from .instruments import Instrument, extract_quote_values, resolve_spot_instruments


def _check_response(response: Any, step: str) -> None:
    if not isinstance(response, dict) or any(
        response.get(key) for key in ("error", "Error", "Error Message")
    ):
        raise RuntimeError(f"Kotak Neo {step} failed: {response!r}")


def current_totp(secret: str) -> str:
    normalized_secret = "".join(secret.split()).upper()
    try:
        unpadded_secret = normalized_secret.rstrip("=")
        supplied_padding = len(normalized_secret) - len(unpadded_secret)
        required_padding = (-len(unpadded_secret)) % 8
        if supplied_padding not in (0, required_padding):
            raise ValueError("Invalid Base32 padding")
        key = base64.b32decode(
            unpadded_secret + "=" * required_padding,
            casefold=True,
        )
    except (ValueError, binascii.Error) as exc:
        raise ValueError("KOTAK_TOTP_SECRET must be a valid Base32 TOTP secret") from exc
    counter = int(time.time() // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


class KotakMarketData:
    def __init__(self, settings: Settings):
        validate_credentials(settings)
        from neo_api_client import NeoAPI

        self.settings = settings
        self.client = NeoAPI(environment="prod", consumer_key=settings.consumer_key)

    def login(self) -> None:
        response = self.client.totp_login(
            mobile_number=self.settings.mobile_number,
            ucc=self.settings.ucc,
            totp=current_totp(self.settings.totp_secret),
        )
        _check_response(response, "TOTP login")
        response = self.client.totp_validate(mpin=self.settings.mpin)
        _check_response(response, "TOTP validation")

    def build_instruments(self) -> dict[str, Instrument]:
        active_symbols = [
            symbol for symbol, quantity in self.settings.holdings.items() if quantity > 0
        ]
        results: dict[str, list[dict[str, Any]]] = {}
        for symbol in active_symbols:
            response = self.client.search_scrip(
                exchange_segment="nse_cm",
                symbol=symbol,
                expiry="",
                option_type="",
                strike_price="",
            )
            if not isinstance(response, list):
                raise RuntimeError(f"Kotak Neo scrip search failed for {symbol}: {response!r}")
            results[symbol] = response
        return resolve_spot_instruments(results, active_symbols)

    def fetch_quotes(
        self, instruments: dict[str, Instrument]
    ) -> tuple[dict[str, float], dict[str, float]]:
        response = self.client.quotes(
            instrument_tokens=[instrument.subscription_token() for instrument in instruments.values()],
            quote_type="all",
        )
        if isinstance(response, dict) and any(
            response.get(key) for key in ("error", "Error", "Error Message")
        ):
            raise RuntimeError(f"Kotak Neo quotes failed: {response!r}")
        return extract_quote_values(response, instruments)
