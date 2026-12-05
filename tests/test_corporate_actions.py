"""NSE bhavcopy prices are raw: a split looks like a crash unless the store reader adjusts it."""
import os, sys, unittest
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "trading-lab"))
import data_store as ds


def frame(rows):
    return pd.DataFrame(rows, columns=["symbol", "date", "open", "close"]).assign(
        date=lambda d: pd.to_datetime(d["date"]))


class TestSplitFactor(unittest.TestCase):
    def test_split_gap_snaps_to_exact_ratio(self):
        self.assertEqual(ds.split_factor(1813.9, 911.0), 0.5)   # TECHM 2026-11-30
        self.assertEqual(ds.split_factor(402.2, 82.0), 0.2)     # CUPID 2026-03-09

    def test_unusual_gap_keeps_raw_ratio(self):
        self.assertAlmostEqual(ds.split_factor(773.6, 289.5), 289.5 / 773.6)  # VEDL demerger

    def test_ordinary_moves_and_bad_data_are_left_alone(self):
        for prev, open_ in [(100, 80), (100, 125), (100, 0), (None, 50), (float("nan"), 50)]:
            self.assertIsNone(ds.split_factor(prev, open_), (prev, open_))


class TestBackAdjust(unittest.TestCase):
    def test_history_before_split_is_rescaled(self):
        df = frame([("A", "2026-01-01", 100, 100), ("A", "2026-01-02", 100, 102),
                    ("A", "2026-01-05", 51, 52),   ("A", "2026-01-06", 52, 53),
                    ("B", "2026-01-01", 10, 10),   ("B", "2026-01-02", 10, 11)])
        out = ds.back_adjust(df)
        self.assertEqual(out[out.symbol == "A"]["close"].tolist(), [50.0, 51.0, 52.0, 53.0])
        self.assertEqual(out[out.symbol == "B"]["close"].tolist(), [10.0, 11.0])

    def test_gap_after_long_suspension_is_not_treated_as_split(self):
        df = frame([("A", "2026-01-01", 100, 100), ("A", "2026-03-01", 40, 40)])
        self.assertEqual(ds.back_adjust(df)["close"].tolist(), [100.0, 40.0])


if __name__ == "__main__":
    unittest.main()
