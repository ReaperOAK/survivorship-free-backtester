"""Each pre-registered kill trigger (KILL_RULE.md section 3), on made-up numbers."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "trading-lab"))
import kill_rule_watchdog as wd

FLAT = [("2026-11-18", wd.DAY_ZERO_BENCHMARK_NAV)]


def run(acct, equity=1_000_000.0, cash=0.0, date="2026-12-01", navs=FLAT):
    return wd.evaluate(acct, equity, cash, date, navs)


class TestKillRule(unittest.TestCase):
    def test_healthy_account_passes(self):
        a = {}
        self.assertEqual(run(a), [])
        self.assertEqual(a["kill_rule_status"], "PASS")

    def test_drawdown_over_22_percent_kills_and_stays_killed(self):
        a = {"equity_peaks": [1_000_000.0]}
        self.assertTrue(run(a, equity=770_000.0))
        run(a, equity=1_100_000.0)
        self.assertEqual(a["kill_rule_status"], "KILLED")

    def test_cash_drag_counts_monthly_rebalances_not_daily_runs(self):
        a = {"last_rebalance_month": "2026-12"}
        for _ in range(5):
            self.assertEqual(run(a, cash=200_000.0), [])
        for month in ("2027-01", "2027-02"):
            a["last_rebalance_month"] = month
            tripped = run(a, cash=200_000.0)
        self.assertIn("CASH DRAG", tripped[0])

    def test_cash_held_by_regime_stop_is_not_cash_drag(self):
        a = {"regime_cash": True}
        for month in ("2026-12", "2027-01", "2027-02"):
            a["last_rebalance_month"] = month
            self.assertEqual(run(a, cash=1_000_000.0), [])

    def test_market_fall_without_going_to_cash_kills(self):
        navs = FLAT + [("2026-12-01", wd.DAY_ZERO_BENCHMARK_NAV * 0.89)]
        self.assertIn("REGIME", run({}, navs=navs)[0])

    def test_market_fall_after_exit_to_cash_passes(self):
        navs = FLAT + [("2026-12-01", wd.DAY_ZERO_BENCHMARK_NAV * 0.89)]
        self.assertEqual(run({"last_regime_exit": "2026-11-25", "regime_cash": True}, navs=navs), [])

    def test_month_12_after_tax_underperformance(self):
        navs = FLAT + [("2027-11-19", wd.DAY_ZERO_BENCHMARK_NAV * 1.20)]       # fund +16% after tax
        self.assertIn("UNDERPERFORMANCE", run({}, equity=1_100_000.0, date="2027-11-19", navs=navs)[0])  # +8%
        self.assertEqual(run({}, equity=1_150_000.0, date="2027-11-19", navs=navs), [])                  # +12%
        self.assertEqual(run({}, equity=1_000_000.0, date="2027-06-01", navs=navs), [])                  # too early

    def test_month_12_waits_for_the_fund_nav_to_be_published(self):
        a = {}
        navs = FLAT + [("2027-11-18", wd.DAY_ZERO_BENCHMARK_NAV * 1.20)]
        self.assertEqual(run(a, date="2027-11-19", navs=navs), [])
        self.assertNotIn("month12_done", a)


if __name__ == "__main__":
    unittest.main()
