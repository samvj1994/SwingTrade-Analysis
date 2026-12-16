"""SAHI market-data client for historical candles used by the dashboard."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd
from dotenv import load_dotenv


load_dotenv()

AUTH_URL = "https://apis.sahi.com/api/v1/apikeys/token"
INSTRUMENTS_URL = "https://assets.sahi.com/external/instruments.csv"
API_URL = "https://direct.sahi.com/v1"
INSTRUMENT_CACHE = Path(__file__).resolve().parent / "work" / "sahi_instruments.csv"


class SahiMarketDataClient:
    """Small read-only SAHI REST client focused on daily candles."""

    def __init__(self, key_id: str, secret: str) -> None:
        self.key_id = key_id
        self.secret = secret
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._instruments: pd.DataFrame | None = None
        self._last_candle_request_at = 0.0

    def _request_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body: dict[str, object] | None = None,
        authenticated: bool = True,
    ) -> dict[str, object]:
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if authenticated:
            headers["Authorization"] = f"Bearer {self.access_token()}"
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code == 429:
                raise
            if url == AUTH_URL and error.code == 401:
                raise RuntimeError(
                    "SAHI authentication failed (401). Verify that SAHI_KEY_ID "
                    "and SAHI_API_SECRET belong to the same active key; revoke "
                    "and recreate the key if the secret was copied incorrectly."
                ) from error
            raise RuntimeError(f"SAHI API request failed with HTTP {error.code}.") from error
        if not isinstance(payload, dict):
            raise RuntimeError("SAHI returned an unexpected response.")
        return payload

    def access_token(self) -> str:
        """Mint and cache the daily SAHI access token."""
        if self._token and time.time() < self._token_expires_at:
            return self._token
        payload = self._request_json(
            AUTH_URL,
            method="POST",
            body={"key_id": self.key_id, "secret": self.secret},
            authenticated=False,
        )
        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise RuntimeError("SAHI did not return an access token.")
        self._token = token
        self._token_expires_at = time.time() + 20 * 60 * 60
        return token

    def instruments(self) -> pd.DataFrame:
        if self._instruments is None:
            INSTRUMENT_CACHE.parent.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(INSTRUMENTS_URL, headers={"Accept": "text/csv"})
            with urllib.request.urlopen(request, timeout=30) as response:
                INSTRUMENT_CACHE.write_bytes(response.read())
            self._instruments = pd.read_csv(INSTRUMENT_CACHE, dtype=str).fillna("")
        return self._instruments

    def instrument_id(self, symbol: str, exchange: str, reference: str = "") -> int:
        instruments = self.instruments()
        rows = instruments[
            (instruments["segment"] == exchange)
            & (instruments["instrument_type"] == "STK")
        ]
        matches = rows[rows["symbol"].str.upper() == symbol.upper()]
        if matches.empty and reference:
            matches = rows[rows["token"] == str(reference)]
        if matches.empty:
            raise ValueError(f"SAHI instrument not found for {exchange}-{symbol}.")
        return int(matches.iloc[0]["id"])

    def daily_candles(
        self,
        symbol: str,
        exchange: str,
        start_date: str,
        end_date: str | None,
        reference: str = "",
    ) -> pd.DataFrame:
        instrument_id = self.instrument_id(symbol, exchange, reference)
        start = pd.Timestamp(start_date).tz_localize("Asia/Kolkata")
        end = pd.Timestamp(end_date or (pd.Timestamp.today().normalize() + pd.Timedelta(days=1))).tz_localize("Asia/Kolkata")
        url = f"{API_URL}/marketdata/candles?{urllib.parse.urlencode({
            'instrument_id': instrument_id,
            'size': '1d',
            'from': int(start.timestamp() * 1000),
            'to': int(end.timestamp() * 1000),
        })}"
        for attempt in range(4):
            elapsed = time.monotonic() - self._last_candle_request_at
            if elapsed < 0.55:
                time.sleep(0.55 - elapsed)
            self._last_candle_request_at = time.monotonic()
            try:
                response = self._request_json(url)
                break
            except urllib.error.HTTPError as error:
                if error.code != 429 or attempt == 3:
                    raise RuntimeError("SAHI candle request was rate-limited after retries.") from error
                retry_after = error.headers.get("Retry-After", "1")
                try:
                    time.sleep(max(1.0, float(retry_after)))
                except ValueError:
                    time.sleep(1.0)
        else:
            raise RuntimeError("SAHI candle request failed.")
        candles = response.get("candles", [])
        if not isinstance(candles, list) or not candles:
            raise ValueError(f"SAHI returned no daily candles for {exchange}-{symbol}.")
        rows = [candle[:6] for candle in candles if isinstance(candle, list) and len(candle) >= 6]
        data = pd.DataFrame(rows, columns=["timestamp", "Open", "High", "Low", "Close", "Volume"])
        data["Date"] = pd.to_datetime(data.pop("timestamp"), unit="ms", utc=True).dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
        for column in ("Open", "High", "Low", "Close"):
            data[column] = pd.to_numeric(data[column], errors="coerce") / 100
        data["Volume"] = pd.to_numeric(data["Volume"], errors="coerce")
        return data[["Date", "Open", "High", "Low", "Close", "Volume"]].dropna().reset_index(drop=True)


def get_sahi_market_client() -> SahiMarketDataClient:
    key_id = os.environ.get("SAHI_KEY_ID", "").strip()
    secret = os.environ.get("SAHI_API_SECRET", "").strip()
    if not key_id or not secret:
        raise RuntimeError("Set SAHI_KEY_ID and SAHI_API_SECRET in .env.")
    return SahiMarketDataClient(key_id, secret)
