"""Persist and evaluate future outcomes for generated strategy setups."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pandas as pd


def setup_id(market_key: str, signal_date: str) -> str:
    """Create a stable identity for one generated setup."""
    return hashlib.sha256(f"{market_key}|{signal_date}".encode()).hexdigest()


def save_strategy_setups(db_path: str | Path, rows: list[dict[str, object]]) -> int:
    """Persist newly generated setups without replacing existing records."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    inserted = 0
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS strategy_setups (
          setup_id TEXT PRIMARY KEY,
          market_key TEXT NOT NULL,
          exchange TEXT NOT NULL,
          index_name TEXT NOT NULL,
          symbol TEXT NOT NULL,
          signal_date TEXT NOT NULL,
          signal_close REAL NOT NULL,
          stop_loss_pct REAL NOT NULL,
          currency TEXT NOT NULL,
          created_at TEXT NOT NULL
        )""")
        for row in rows:
            signal_date = str(row["Signal date"])
            market_key = str(row["Market key"])
            record = {
                "setup_id": setup_id(market_key, signal_date),
                "market_key": market_key,
                "exchange": str(row["Exchange"]),
                "index_name": str(row["Index"]),
                "symbol": str(row["Symbol"]),
                "signal_date": signal_date,
                "signal_close": float(row["Signal close"]),
                "stop_loss_pct": float(row["Stop loss percent"]),
                "currency": str(row["Currency"]),
                "created_at": pd.Timestamp.now(tz="UTC").isoformat(),
            }
            cursor = connection.execute(
                """INSERT OR IGNORE INTO strategy_setups
                   (setup_id, market_key, exchange, index_name, symbol, signal_date,
                    signal_close, stop_loss_pct, currency, created_at)
                   VALUES
                   (:setup_id, :market_key, :exchange, :index_name, :symbol,
                    :signal_date, :signal_close, :stop_loss_pct, :currency,
                    :created_at)""",
                record,
            )
            inserted += cursor.rowcount
    return inserted


def load_strategy_setups(db_path: str | Path) -> pd.DataFrame:
    """Load all generated strategy setups from the local database."""
    path = Path(db_path)
    columns = [
        "setup_id", "market_key", "exchange", "index_name", "symbol",
        "signal_date", "signal_close", "stop_loss_pct", "currency", "created_at",
    ]
    if not path.exists():
        return pd.DataFrame(columns=columns)
    with sqlite3.connect(path) as connection:
        try:
            frame = pd.read_sql_query(
                "SELECT * FROM strategy_setups ORDER BY signal_date, market_key",
                connection,
            )
        except sqlite3.OperationalError:
            return pd.DataFrame(columns=columns)
    if frame.empty:
        return frame
    frame["signal_date"] = pd.to_datetime(frame["signal_date"], errors="raise")
    return frame


def evaluate_strategy_setup(
    setup: dict[str, object] | pd.Series,
    data: pd.DataFrame,
) -> dict[str, object]:
    """Evaluate one setup using the next open as entry and future OHLC bars."""
    required = {"Date", "Open", "High", "Low", "Close", "EMA_220"}
    missing = required - set(data.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")

    signal_date = pd.Timestamp(setup["signal_date"])
    stop_loss_pct = float(setup["stop_loss_pct"])
    bars = data.copy()
    bars["Date"] = pd.to_datetime(bars["Date"], errors="raise")
    bars = bars.sort_values("Date").drop_duplicates("Date")
    future = bars[bars["Date"] > signal_date]

    base = {
        "Setup ID": str(setup["setup_id"]),
        "Market": str(setup["exchange"]),
        "Index": str(setup["index_name"]),
        "Symbol": str(setup["symbol"]),
        "Signal date": signal_date,
        "Signal close": float(setup["signal_close"]),
        "Currency": str(setup["currency"]),
        "Entry date": pd.NaT,
        "Entry price": None,
        "Actual stop": None,
        "Stop triggered": False,
        "Exit date": pd.NaT,
        "Exit price": None,
        "Exit reason": "",
        "Return %": None,
        "Result": "Pending",
        "Status": "Pending entry",
    }
    if future.empty:
        return base

    entry_bar = future.iloc[0]
    entry_price = float(entry_bar["Open"])
    if entry_price <= 0:
        return base

    stop = entry_price * (1 - stop_loss_pct)
    base.update({
        "Entry date": pd.Timestamp(entry_bar["Date"]),
        "Entry price": entry_price,
        "Actual stop": stop,
        "Status": "Open",
        "Result": "Open",
    })

    for position, row in enumerate(future.itertuples(index=False), start=0):
        low = float(row.Low)
        open_price = float(row.Open)
        if low <= stop:
            exit_price = min(open_price, stop) if open_price > 0 else stop
            return _closed_result(
                base, pd.Timestamp(row.Date), exit_price, "Stop loss"
            )

        if float(row.Close) < float(row.EMA_220):
            next_position = position + 1
            if next_position >= len(future):
                base.update({
                    "Exit reason": "220 EMA exit queued",
                    "Status": "Exit queued",
                    "Result": "Pending",
                })
                return base
            exit_bar = future.iloc[next_position]
            exit_price = float(exit_bar["Open"])
            if exit_price <= 0:
                base.update({
                    "Exit reason": "220 EMA exit queued",
                    "Status": "Exit queued",
                    "Result": "Pending",
                })
                return base
            return _closed_result(
                base,
                pd.Timestamp(exit_bar["Date"]),
                exit_price,
                "220 EMA exit",
            )

    return base


def _closed_result(
    base: dict[str, object],
    exit_date: pd.Timestamp,
    exit_price: float,
    reason: str,
) -> dict[str, object]:
    entry_price = float(base["Entry price"])
    return_pct = ((exit_price / entry_price) - 1) * 100
    if return_pct > 0:
        result = "Win"
    elif return_pct < 0:
        result = "Loss"
    else:
        result = "Breakeven"
    base.update({
        "Exit date": exit_date,
        "Exit price": exit_price,
        "Exit reason": reason,
        "Return %": return_pct,
        "Result": result,
        "Status": "Closed",
        "Stop triggered": reason == "Stop loss",
    })
    return base


def analyze_strategy_setups(
    db_path: str | Path,
    market_data: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    """Evaluate all saved setups against the available local market history."""
    setups = load_strategy_setups(db_path)
    if setups.empty:
        return pd.DataFrame()

    rows = []
    for setup in setups.to_dict(orient="records"):
        market_key = str(setup["market_key"])
        if market_key not in market_data:
            raise ValueError(f"Market data not found for saved setup: {market_key}")
        rows.append(evaluate_strategy_setup(setup, market_data[market_key]))
    return pd.DataFrame(rows)
