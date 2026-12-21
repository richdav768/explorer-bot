"""
BACKTEST bot Explorer — hanya bagian TEKNIKAL + VOLUME + manajemen posisi (cicilan, SL, TP1–3, trailing, time stop).
Fundamental, sektor, OI, taker-buy, dan GoPlus TIDAK bisa di-backtest (tidak ada data historisnya gratis).

Memakai candle harian Hyperliquid semua perp yang MASIH listing (bias: koin yang sudah delist tidak ikut,
jadi hasil cenderung sedikit lebih bagus dari kenyataan). Aturan posisi memakai fungsi yang SAMA dengan bot live
(analysis.setup / levels / trade_step / trail_level / time_rule).

  python backtest.py                 # semua perp HL, ± 2 tahun
  python backtest.py --days 500 --coins 80
"""
from __future__ import annotations

import argparse
import statistics as stats
import time

import analysis as an
from config import CONFIG
import data as D

DAY = an.DAY_MS


def simulate(rows, btc, cfg, variant):
    """Semua posisi untuk 1 koin. variant = dict filter tambahan."""
    trades = []
    btc_idx = {r[0]: i for i, r in enumerate(btc)}
    btc_c = [r[4] for r in btc]
    closes = [r[4] for r in rows]
    pos, cool_until = None, 0
    for i in range(130, len(rows)):
        bar = rows[i]
        if pos:
            evs = an.trade_step(pos, bar, cfg)
            closed = next((e for e in evs if e[0] == "close"), None)
            if not closed:
                if (bar[0] - an.MONDAY_OFFSET) % an.WEEK_MS == 0:          # Senin: trailing mingguan
                    lvl = an.trail_level(rows[max(0, i - 30):i], pos)
                    if lvl:
                        pos["sl"] = lvl
                rule = an.time_rule(pos, (bar[0] - pos["t0"]) / DAY + 1, bar[4], cfg)
                if rule:
                    closed = ("close", rule, bar[4])
            if closed:
                ret = an.settle(pos, closed[2])
                avg = an.avg_entry(pos)
                risk = (avg - pos["sl0"]) / avg
                bi0, bi1 = btc_idx.get(pos["t0"]), btc_idx.get(bar[0])
                bret = btc_c[bi1] / btc_c[bi0] - 1 if bi0 is not None and bi1 is not None else None
                trades.append(dict(ret=ret, r=ret / risk, kind=closed[1], days=(bar[0] - pos["t0"]) / DAY + 1,
                                   btc=bret, t=pos["t0"], fills=sum(pos["filled"])))
                pos, cool_until = None, bar[0] + cfg["signal_cooldown_days"] * DAY
            continue
        if bar[0] < cool_until:
            continue
        # prefilter murah: close harus dekat high 6 bulan (kalau tidak, mustahil breakout/retest)
        hi = max(closes[max(0, i - 182):i - 2]) if i > 3 else closes[i]
        if closes[i] < 0.8 * hi:
            continue
        hist = rows[max(0, i - cfg["daily_bars"] + 1):i + 1]
        st = an.setup(hist, cfg)
        if st["state"] not in ("retest", "breakout"):
            continue
        if (an.ret([r[4] for r in hist], 7) or 0) > cfg["max_gain_7d"]:
            continue
        if variant.get("trend"):
            tr = an.trend(hist, cfg)
            if not (tr["above_ema50"] and tr["weekly_above_ema20"]):
                continue
        if variant.get("volume"):
            fl = an.flow(hist, cfg)
            if not (fl["vol_ratio"] and fl["vol_ratio"] >= cfg["vol_ratio_ok"] and not fl["spike"]):
                continue
        if variant.get("btc"):
            bi = btc_idx.get(bar[0])
            if bi is None or bi < 50 or btc_c[bi] < sum(btc_c[bi - 49:bi + 1]) / 50:
                continue
        if variant.get("rs"):
            bi = btc_idx.get(bar[0])
            if bi is None or bi < 30 or i < 30:
                continue
            if closes[i] / closes[i - 30] - btc_c[bi] / btc_c[bi - 30] <= 0:
                continue
        lv = an.levels(hist, st, cfg)
        if not lv:
            continue
        pos = dict(entries=lv["entries"], filled=[True, False, False], cancelled_rest=False, sl0=lv["sl"],
                   sl=lv["sl"], tps=lv["tps"], tp_hit=[False] * 3, sold=[], alerts={}, t0=bar[0] + DAY,
                   peak=lv["entries"][0])
    return trades


def summarize(name, trades):
    if not trades:
        return f"{name:<42} tidak ada trade"
    rets = [t["ret"] for t in trades]
    rs = [t["r"] for t in trades]
    wins = sum(1 for x in rets if x > 0)
    gp = sum(x for x in rets if x > 0)
    gl = -sum(x for x in rets if x < 0)
    btc = [t["btc"] for t in trades if t["btc"] is not None]
    return (f"{name:<42} n={len(trades):4d} · menang {wins / len(trades):5.1%} · rata2 {stats.mean(rets):+6.2%} · "
            f"median {stats.median(rets):+6.2%} · {stats.mean(rs):+.2f}R · PF {gp / gl if gl else 99:4.2f} · "
            f"hold {stats.mean(t['days'] for t in trades):4.1f} hr · BTC periode sama "
            f"{stats.mean(btc) if btc else 0:+6.2%}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--coins", type=int, default=0, help="0 = semua perp")
    a = ap.parse_args()
    cfg = CONFIG
    hl = D.Hyperliquid(0.25)
    perps = hl.perps()
    names = [k for k, p in sorted(perps.items(), key=lambda kv: -kv[1]["vol_usd"]) if not p["delisted"]]
    if a.coins:
        names = names[:a.coins]
    end = int(time.time() * 1000)
    start = end - a.days * DAY
    btc = hl.candles("BTC", "1d", start, end)
    print(f"Backtest {len(names)} perp HL · {a.days} hari · data sampai {time.strftime('%Y-%m-%d')}")
    data = {}
    for n in names:
        try:
            data[n] = hl.candles(n, "1d", start, end)
        except Exception as ex:
            print(f"  {n} gagal: {ex}")
    variants = [
        ("A. Breakout/retest saja", {}),
        ("B. + tren (EMA50 harian & EMA20 mingguan)", {"trend": True}),
        ("C. + volume naik bertahap", {"trend": True, "volume": True}),
        ("D. + lebih kuat dari BTC 30 hari", {"trend": True, "volume": True, "rs": True}),
        ("E. + BTC di atas MA50 (pasar sehat)", {"trend": True, "volume": True, "rs": True, "btc": True}),
    ]
    print()
    allres = {}
    for name, v in variants:
        trades = []
        for n, rows in data.items():
            if n == "BTC" or len(rows) < 200:
                continue
            for t in simulate(rows, btc, cfg, v):
                t["coin"] = n
                trades.append(t)
        allres[name] = trades
        print(summarize(name, trades))
    best = allres[variants[-1][0]]
    if best:
        print("\nRincian varian E per cara keluar:")
        for k in ("SL", "BE", "TRAIL", "TP3", "TIME", "MAXHOLD"):
            tt = [t for t in best if t["kind"] == k]
            if tt:
                print(f"  {k:<8} {len(tt):3d}x · rata2 {stats.mean(t['ret'] for t in tt):+6.2%}")
        half = sorted(best, key=lambda t: t["t"])
        mid = len(half) // 2
        print("\nStabilitas (paruh pertama vs paruh kedua periode):")
        print("  " + summarize("paruh 1", half[:mid]))
        print("  " + summarize("paruh 2", half[mid:]))


if __name__ == "__main__":
    main()
