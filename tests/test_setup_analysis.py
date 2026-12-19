import tempfile
import unittest
from pathlib import Path

import pandas as pd

from setup_analysis import (
    analyze_strategy_setups,
    evaluate_strategy_setup,
    save_strategy_setups,
)


def setup_record() -> dict[str, object]:
    return {
        "setup_id": "setup-1",
        "market_key": "NSE/NIFTY 50/TEST",
        "exchange": "NSE",
        "index_name": "NIFTY 50",
        "symbol": "TEST",
        "signal_date": pd.Timestamp("2026-01-01"),
        "signal_close": 100.0,
        "stop_loss_pct": 0.08,
        "currency": "INR",
    }


def bars(rows: list[tuple[str, float, float, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["Date", "Open", "High", "Low", "Close", "EMA_220"],
    )


class SetupAnalysisTests(unittest.TestCase):
    def test_stop_loss_is_triggered_by_intraday_low(self) -> None:
        data = bars([
            ("2026-01-02", 100, 102, 98, 101, 95),
            ("2026-01-03", 95, 96, 91, 94, 95),
        ])

        result = evaluate_strategy_setup(setup_record(), data)

        self.assertEqual(result["Status"], "Closed")
        self.assertEqual(result["Result"], "Loss")
        self.assertTrue(result["Stop triggered"])
        self.assertEqual(result["Exit price"], 92.0)
        self.assertEqual(result["Exit reason"], "Stop loss")

    def test_ema_exit_uses_next_session_open(self) -> None:
        data = bars([
            ("2026-01-02", 100, 102, 98, 101, 95),
            ("2026-01-03", 99, 100, 97, 97, 98),
            ("2026-01-04", 105, 106, 103, 104, 99),
        ])

        result = evaluate_strategy_setup(setup_record(), data)

        self.assertEqual(result["Status"], "Closed")
        self.assertEqual(result["Result"], "Win")
        self.assertFalse(result["Stop triggered"])
        self.assertEqual(result["Exit price"], 105.0)
        self.assertEqual(result["Exit reason"], "220 EMA exit")

    def test_entry_bar_ema_exit_is_queued_for_next_open(self) -> None:
        data = bars([
            ("2026-01-02", 100, 102, 98, 97, 98),
            ("2026-01-03", 105, 106, 103, 104, 99),
        ])

        result = evaluate_strategy_setup(setup_record(), data)

        self.assertEqual(result["Status"], "Closed")
        self.assertEqual(result["Result"], "Win")
        self.assertEqual(result["Exit date"], pd.Timestamp("2026-01-03"))
        self.assertEqual(result["Exit price"], 105.0)

    def test_setup_without_next_bar_remains_pending_entry(self) -> None:
        data = bars([("2026-01-01", 100, 102, 98, 100, 95)])

        result = evaluate_strategy_setup(setup_record(), data)

        self.assertEqual(result["Status"], "Pending entry")
        self.assertEqual(result["Result"], "Pending")

    def test_saved_setups_are_analyzed_again_after_data_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "trade_journal.sqlite3"
            save_strategy_setups(db_path, [{
                "Signal date": "2026-01-01",
                "Market key": "NSE/NIFTY 50/TEST",
                "Exchange": "NSE",
                "Index": "NIFTY 50",
                "Symbol": "TEST",
                "Signal close": 100.0,
                "Stop loss percent": 0.08,
                "Currency": "INR",
            }])
            data = bars([
                ("2026-01-02", 100, 102, 98, 101, 95),
                ("2026-01-03", 95, 96, 91, 94, 95),
            ])

            result = analyze_strategy_setups(
                db_path,
                {"NSE/NIFTY 50/TEST": data},
            )

            self.assertEqual(len(result), 1)
            self.assertEqual(result.iloc[0]["Status"], "Closed")
            self.assertTrue(result.iloc[0]["Stop triggered"])


if __name__ == "__main__":
    unittest.main()
