"""
kill_rule_watchdog.py — Automated enforcement watchdog for pre-registered kill rules.

Runs DAILY via cron, after the ledger. Evaluates the KILL_RULE.md triggers:
  1. Month-12 after-tax underperformance vs the Nifty 500 index fund (ICICI Pru 153161) by > 6pp.
  2. Peak-to-trough drawdown over 22.0%.
  3. Idle cash over 15.0% at 3 consecutive monthly rebalances (regime-stop cash excluded).
  4. Fund down 10%+ from peak while the book never went to cash, or fell further than the fund.
  Fail-loudly: Raises RuntimeError if any held symbol lacks closing price (no cost-basis fallback).

Usage:
  python trading-lab/kill_rule_watchdog.py
"""
from __future__ import annotations
import os, sys, json
import duckdb
import httpx

ACCOUNT = os.path.expanduser("~/.vibe-trading/india_account.json")
DB = os.path.expanduser("~/.vibe-trading/market.duckdb")
LOG = os.path.expanduser("~/.vibe-trading/kill_rule_audit.log")

MAX_DD_LIMIT = 0.22
MAX_CASH_DRAG = 0.15
MAX_UNDERPERF_PP = 0.06  # 6.0 percentage points trailing benchmark after-tax
STCG_RATE = 0.20         # 20.0% Indian Short-Term Capital Gains tax rate

# Benchmark Registration
BENCHMARK_SCHEME = "153161"  # ICICI Pru Nifty 500 Index Fund (Direct - Growth)
DAY_ZERO_BENCHMARK_NAV = 10.6787
DAY_ZERO_BENCHMARK_UNITS = 93644.3575  # Rs 10,00,000 / 10.6787
DAY_ZERO_EQUITY = 998128.35
START_CASH = 1_000_000.0
DAY_ZERO_DATE, MONTH_12 = "2026-11-18", "2027-11-19"


def benchmark_navs() -> list:
    """[(YYYY-MM-DD, nav)] of the benchmark fund since day zero, oldest first."""
    r = httpx.get(f"https://api.mfapi.in/mf/{BENCHMARK_SCHEME}", timeout=30)
    r.raise_for_status()
    rows = [(f"{x['date'][6:]}-{x['date'][3:5]}-{x['date'][:2]}", float(x["nav"])) for x in r.json()["data"]]
    return sorted(row for row in rows if row[0] >= DAY_ZERO_DATE)


def _after_tax(value: float) -> float:
    return value - STCG_RATE * max(0.0, value - START_CASH)


def evaluate(acct: dict, equity: float, cash: float, date: str, navs: list) -> list:
    """Apply every trigger to one day's close. Updates acct; returns the tripped triggers."""
    tripped = []

    peaks = acct.setdefault("equity_peaks", [equity])
    if equity > max(peaks):
        peaks.append(equity)
    dd = 1 - equity / max(peaks)
    if dd > MAX_DD_LIMIT:
        tripped.append(f"DRAWDOWN BREACH: {dd:.1%} > limit {MAX_DD_LIMIT:.1%}")

    month = acct.get("last_rebalance_month")
    if month and month != acct.get("cash_drag_month") and not acct.get("regime_cash"):
        acct["cash_drag_month"] = month
        high = equity > 0 and cash / equity > MAX_CASH_DRAG
        acct["consecutive_cash_violations"] = acct.get("consecutive_cash_violations", 0) + 1 if high else 0
        if acct["consecutive_cash_violations"] >= 3:
            tripped.append(f"CASH DRAG FAILURE: 3 consecutive months > {MAX_CASH_DRAG:.1%}")

    known = [row for row in navs if row[0] <= date]
    if known:
        peak_date, peak = max(known, key=lambda row: row[1])
        fund_dd = 1 - known[-1][1] / peak
        if fund_dd >= 0.10:
            exited = acct.get("regime_cash") or (acct.get("last_regime_exit") or "") >= peak_date
            if not exited or dd > fund_dd:
                why = "never went to cash" if not exited else f"book fell {dd:.1%}"
                tripped.append(f"REGIME FAILURE: fund down {fund_dd:.1%}, {why}")

    published = bool(navs) and navs[-1][0] >= MONTH_12
    if date >= MONTH_12 and published and not acct.get("month12_done"):
        fund = _after_tax(DAY_ZERO_BENCHMARK_UNITS * [r for r in known if r[0] <= MONTH_12][-1][1])
        gap = (fund - _after_tax(equity)) / START_CASH
        acct["month12_done"] = True
        if gap > MAX_UNDERPERF_PP:
            tripped.append(f"UNDERPERFORMANCE: trails fund after tax by {gap:.1%}")

    if tripped:
        acct["kill_rule_triggers"] = tripped
    acct["kill_rule_status"] = "KILLED" if tripped or acct.get("kill_rule_status") == "KILLED" else "PASS"
    return tripped


def run_watchdog():
    if not os.path.exists(ACCOUNT) or not os.path.exists(DB):
        sys.exit("Account or DuckDB missing: kill rule NOT evaluated.")

    with open(ACCOUNT) as f:
        acct = json.load(f)

    try:
        navs, nav_error = benchmark_navs(), None
    except Exception as e:
        navs, nav_error = [], str(e)

    con = duckdb.connect(DB, read_only=True)
    date = str(con.execute("SELECT max(date) FROM prices").fetchone()[0])
    # Month 12 is judged on the registered date's close, once the fund NAV for it is out.
    if not acct.get("month12_done") and navs and navs[-1][0] >= MONTH_12:
        date = min(date, MONTH_12)

    cash, pos_val = float(acct["cash"]), 0.0
    for s, p in acct.get("positions", {}).items():
        row = con.execute("SELECT close FROM prices WHERE symbol = ? AND date <= ? ORDER BY date DESC LIMIT 1",
                          [s, date]).fetchone()
        if not row or row[0] is None:
            con.close()
            raise RuntimeError(f"Watchdog CRITICAL: Held symbol '{s}' has no market price in DuckDB! Aborting audit.")
        pos_val += p["qty"] * float(row[0])
    con.close()

    equity = cash + pos_val
    tripped = evaluate(acct, equity, cash, date, navs)
    acct["watchdog_date"] = date

    msg = (f"[{date}] Equity: Rs {equity:,.2f} | DD: {1 - equity / max(acct['equity_peaks']):.1%} | "
           f"Cash Drag: {cash / equity if equity > 0 else 0:.1%} | Status: {acct['kill_rule_status']}")
    if tripped:
        msg += f" | Triggers: {'; '.join(tripped)}"
    if nav_error:
        msg += f" | BENCHMARK NOT CHECKED: {nav_error}"
    print(msg)
    with open(LOG, "a") as f:
        f.write(msg + "\n")
    with open(ACCOUNT, "w") as f:
        json.dump(acct, f, indent=2)
    if nav_error:
        sys.exit(1)


if __name__ == "__main__":
    run_watchdog()
