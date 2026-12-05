"""Ledger behaviour that protects capital: cash rule, kill switch, splits. Uses a temp store only."""
import os, sys, tempfile, unittest
import duckdb
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "trading-lab"))
import india_ledger as ledger
import signal_engine as se


def signal(risk_on, picks=("INFY",)):
    """What _prices_and_targets returns: risk-off means an EMPTY pick table."""
    held = picks if risk_on else ()
    df = pd.DataFrame(index=list(held))
    df.attrs["risk_on"] = risk_on
    prices = {s: 100.0 for s in held}
    return prices, {s: 1.0 / len(held) for s in held}, df, df, 0.0


def account(**extra):
    a = {"starting_balance": 1000.0, "cash": 0.0, "history": [], "opened": "2026-11-18",
         "positions": {"TCS": {"qty": 10, "avg_price": 100.0, "entry_date": "2026-11-18"}},
         "last_rebalance_month": pd.Timestamp.now("UTC").strftime("%Y-%m")}
    a.update(extra)
    return a


class Base(unittest.TestCase):
    rows = [("TCS", "2026-12-01", 100, 100), ("TCS", "2026-12-02", 100, 100),
            ("INFY", "2026-12-02", 100, 100)]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db = os.path.join(self.tmp.name, "m.duckdb")
        con = duckdb.connect(db)
        con.execute("CREATE TABLE prices(symbol VARCHAR, date DATE, open DOUBLE, high DOUBLE,"
                    " low DOUBLE, close DOUBLE, volume BIGINT)")
        for s, d, o, c in self.rows:
            con.execute("INSERT INTO prices VALUES (?,?,?,?,?,?,0)", [s, d, o, o, o, c])
        con.close()
        self.saved = {k: getattr(ledger, k) for k in ("DB", "save_acct", "_prices_and_targets")}
        ledger.DB, ledger.save_acct = db, lambda a: None
        self.db = db

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(ledger, k, v)
        self.tmp.cleanup()

    def use(self, risk_on):
        ledger._prices_and_targets = lambda: signal(risk_on)


class TestCashRule(Base):
    def test_risk_off_rebalance_sells_everything(self):
        self.use(False)
        a = account()
        self.assertIsNotNone(ledger.rebalance(a))
        self.assertEqual(a["positions"], {})
        self.assertAlmostEqual(a["cash"], 10 * 100 * (1 - ledger.COST))

    def test_daily_stop_exits_mid_month_then_reenters(self):
        a = account()
        self.use(False)
        ledger.cron(a)
        self.assertEqual(a["positions"], {})
        self.assertTrue(a["regime_cash"])
        self.assertEqual(a["last_regime_exit"], "2026-12-02")
        self.use(True)
        ledger.cron(a)
        self.assertIn("INFY", a["positions"])
        self.assertFalse(a["regime_cash"])

    def test_killed_account_liquidates_and_never_buys(self):
        self.use(True)
        a = account(kill_rule_status="KILLED", last_rebalance_month="2000-01")
        ledger.cron(a)
        ledger.cron(a)
        self.assertEqual(a["positions"], {})
        self.assertEqual([h["action"] for h in a["history"]], ["SELL"])


class TestCorporateActions(Base):
    rows = [("TCS", "2026-12-01", 100, 100), ("TCS", "2026-12-02", 50, 51)]

    def test_split_doubles_quantity_instead_of_halving_value(self):
        a = account(ca_checked="2026-12-01")
        self.assertTrue(ledger.apply_corporate_actions(a))
        self.assertEqual(a["positions"]["TCS"]["qty"], 20)
        self.assertEqual(a["positions"]["TCS"]["avg_price"], 50.0)
        self.assertFalse(ledger.apply_corporate_actions(a))      # never applied twice
        self.assertEqual(a["positions"]["TCS"]["qty"], 20)

    def test_quiet_day_still_saves_how_far_splits_were_checked(self):
        self.use(True)
        saved = []
        ledger.save_acct = lambda a: saved.append(a.get("ca_checked"))
        status, ledger.status = ledger.status, lambda a: None
        try:
            ledger.cron(account())
        finally:
            ledger.status = status
        self.assertEqual(saved, ["2026-12-02"])

    def test_first_run_does_not_adjust_history_already_traded(self):
        a = account()
        self.assertFalse(ledger.apply_corporate_actions(a))
        self.assertEqual(a["ca_checked"], "2026-12-02")
        self.assertEqual(a["positions"]["TCS"]["qty"], 10)

    def test_signal_reads_split_adjusted_prices(self):
        con = duckdb.connect(self.db)
        con.execute("CREATE TABLE index_members(idx VARCHAR, symbol VARCHAR)")
        con.execute("INSERT INTO index_members VALUES ('nifty500','TCS')")
        con.close()
        orig, se.DB = se.DB, self.db
        try:
            px, _ = se._load("nifty500")
        finally:
            se.DB = orig
        self.assertEqual(px["TCS"].tolist(), [50.0, 51.0])


if __name__ == "__main__":
    unittest.main()
