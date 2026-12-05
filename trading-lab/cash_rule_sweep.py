"""
Pre-listed comparison of cash rules for the ensemble: after-tax, 0.20% per side,
raw vs split-adjusted prices. Source of the numbers in CHANGELOG v1.2.

  python trading-lab/cash_rule_sweep.py
"""
import os, sys, numpy as np, pandas as pd, duckdb
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import data_store as ds
import strategy_tournament as st
import aftertax_sim as ats

ats.COST = 0.002
K = 20


def load(adjust):
    con = duckdb.connect(st.DB, read_only=True)
    hist = con.execute("SELECT snap_date, symbol FROM index_members_hist WHERE idx='nifty500'").df()
    hist["snap_date"] = pd.to_datetime(hist["snap_date"])
    snaps = {d: set(g["symbol"]) for d, g in hist.groupby("snap_date")}
    dates = sorted(snaps)
    today = {x[0] for x in con.execute("SELECT symbol FROM index_members WHERE idx='nifty500'").fetchall()}
    ever = sorted(set(hist["symbol"]) | today)
    start = (dates[0] - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    ph = ",".join("?" * len(ever))
    df = con.execute(f"SELECT date,symbol,open,close FROM prices WHERE symbol IN ({ph}) AND date>=?",
                     ever + [start]).df()
    con.close()
    if adjust:
        df = ds.back_adjust(df)
    px = df.pivot(index="date", columns="symbol", values="close").sort_index().ffill(limit=5)
    px.index = pd.to_datetime(px.index)

    def pit(t):
        prior = [d for d in dates if d <= t]
        return snaps[prior[-1]] if prior else snaps[dates[0]]
    return px, pit


def weights_at(px, ind, uni_fn, t):
    """Ungated 1/3 momentum + 1/3 low-vol + 1/3 momentum/vol, as the live signal does."""
    uni = [s for s in uni_fn(t) if s in px.columns]
    car, vol = ind["car"].loc[t, uni], ind["vol"].loc[t, uni]
    ok = ind["above"].loc[t, uni] & (ind["mom6"].loc[t, uni] > 0)
    mom = car[ok].dropna().nlargest(K).index
    mv = (car[ok] / (vol[ok] + 1e-9)).dropna().nlargest(K).index
    lv = vol.dropna().nsmallest(K).index
    w = pd.Series(0.0, index=px.columns)
    for sleeve in (mom, mv, lv):
        w[sleeve] += 1.0 / K / 3.0
    return w


def simulate(px, ind, pit, regime, check_daily, taxed):
    """regime=None -> always invested. check_daily False -> cash rule only read at month end."""
    pxf = px.ffill()
    reb = set(st.rebal_dates(px))
    cash, pos, acc, traded = ats.CAP0, {}, {"stcg": 0.0, "ltcg": 0.0}, [0.0]
    eq, fy, in_cash, started, switches = {}, None, False, False, 0
    zeros = pd.Series(0.0, index=px.columns)
    for d in px.index[252:]:
        row = pxf.loc[d]
        year = d.year if d.month >= 4 else d.year - 1
        if fy is None:
            fy = year
        if year != fy:
            if taxed:
                tax = ats.STCG * max(acc["stcg"], 0) + ats.LTCG * max(acc["ltcg"] - ats.LTCG_EXEMPT, 0)
                if tax > 0:
                    cash = ats.raise_cash(cash, pos, row, tax, acc) - tax
            acc, fy = {"stcg": 0.0, "ltcg": 0.0}, year
        month_end = d in reb
        started = started or month_end
        if started and (month_end or (check_daily and regime is not None)):
            on = True if regime is None else bool(regime.loc[d])
            if not on:
                if not in_cash:
                    cash = ats._rebalance_to(pos, cash, row, zeros, acc, traded, d)
                    in_cash, switches = True, switches + 1
            elif month_end or in_cash:
                cash = ats._rebalance_to(pos, cash, row, weights_at(px, ind, pit, d), acc, traded, d)
                in_cash = False
        if started:
            eq[d] = cash + ats._pv(pos, row)
    return pd.Series(eq), switches


def band_state(proxy, sma, band):
    on, out = True, []
    for p, s in zip(proxy, sma):
        if p < s * (1 - band):
            on = False
        elif p > s:
            on = True
        out.append(on)
    return pd.Series(out, index=proxy.index)


def line(name, eq, switches):
    parts = []
    for lo, hi in (("2000", "2100"), ("2000", "2021"), ("2022", "2100")):
        s = ats.curve_stats(eq.loc[lo:hi])
        parts.append(f"{s['cagr']:>6.1%} {s['sharpe']:>5.2f} {s['maxdd']:>6.1%}")
    print(f"{name:24}" + " | ".join(parts) + f" | exits {switches}")


for adjust in (False, True):
    px, pit = load(adjust)
    ind = st.indicators(px)
    proxy = (1 + px.pct_change().clip(-0.35, 0.35).mean(axis=1).fillna(0)).cumprod()
    sma = proxy.rolling(200).mean()
    base = (proxy > sma) | sma.isna()
    confirm = base.astype(int).rolling(3).sum().fillna(3)
    held, state = True, []
    for v in confirm:                       # flip only after 3 straight days
        held = True if v == 3 else False if v == 0 else held
        state.append(held)
    variants = [("no cash rule", None, False), ("monthly check", base, False),
                ("daily stop (registered)", base, True), ("daily, 2% band", band_state(proxy, sma, 0.02), True),
                ("daily, 3-day confirm", pd.Series(state, index=px.index), True)]
    print(f"\n=== {'SPLIT-ADJUSTED' if adjust else 'RAW'} prices, {px.index[252].date()}..{px.index[-1].date()} ===")
    print(f"{'after tax (CAGR Sh DD)':24}{'full':^20} | {'to 2021':^19} | {'2022 on':^19}")
    for name, reg, daily in variants:
        eq, sw = simulate(px, ind, pit, reg, daily, taxed=True)
        line(name, eq, sw)
