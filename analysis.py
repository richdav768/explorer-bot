"""
ANALISIS bot Explorer: indikator, deteksi dasar (base) & breakout, level beli/SL/TP,
kekuatan sektor, kondisi pasar, dan penilaian skor 0–100.
Fungsi di sini murni hitungan (tanpa internet) → dipakai bersama oleh explorer.py dan backtest.py.
"""
from __future__ import annotations

import math
import statistics as stats

DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS
MONDAY_OFFSET = 4 * DAY_MS          # 1 Jan 1970 = Kamis → geser 4 hari supaya minggu mulai Senin


# =============================================================================
# INDIKATOR DASAR
# =============================================================================
def ema(vals, n):
    if not vals:
        return []
    k = 2 / (n + 1)
    out, e = [], vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def atr(rows, n=14):
    """rows = [(t,o,h,l,c,v)]. ATR (Wilder) candle terakhir."""
    if len(rows) < n + 1:
        return None
    trs = [max(rows[i][2] - rows[i][3], abs(rows[i][2] - rows[i - 1][4]), abs(rows[i][3] - rows[i - 1][4]))
           for i in range(1, len(rows))]
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def weekly(rows):
    """Candle harian → mingguan (Senin–Minggu, UTC). Minggu yang belum lengkap tetap ikut (ditandai)."""
    groups = {}
    for r in rows:
        groups.setdefault((r[0] - MONDAY_OFFSET) // WEEK_MS, []).append(r)
    out = []
    for k in sorted(groups):
        g = groups[k]
        out.append((k * WEEK_MS + MONDAY_OFFSET, g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4],
                    sum(x[5] for x in g), len(g)))
    return out


def pct(a, b):
    return (a / b - 1) if b else 0.0


def ret(closes, days):
    return pct(closes[-1], closes[-1 - days]) if len(closes) > days else None


# =============================================================================
# TEKNIKAL: DASAR (BASE) → BREAKOUT → RETEST
# =============================================================================
def find_base(rows, cfg):
    """
    Cari 'dasar' (area sideways/akumulasi) TERPANJANG yang valid, berakhir base_gap_days hari lalu.
    Dasar valid jika (close tertinggi − close terendah) / close terendah ≤ base_max_depth.
    Level breakout = close tertinggi di dasar (berbasis close, bukan wick → tahan sapuan likuiditas).
    """
    gap = cfg["base_gap_days"]
    closes = [r[4] for r in rows]
    for wk in cfg["base_weeks"]:
        n = wk * 7
        if len(rows) < n + gap + 5:
            continue
        seg = closes[-(n + gap):-gap] if gap else closes[-n:]
        hi, lo = max(seg), min(seg)
        if lo <= 0:
            continue
        depth = hi / lo - 1
        if depth <= cfg["base_max_depth"]:
            i_hi = len(rows) - (n + gap) + seg.index(hi)
            return dict(weeks=wk, level=hi, low=lo, depth=depth, start_t=rows[-(n + gap)][0],
                        end_t=rows[-gap - 1][0] if gap else rows[-1][0], level_t=rows[i_hi][0])
    return None


def setup(rows, cfg):
    """
    Status teknikal koin (pakai candle harian yang sudah close):
      'retest'       : sudah breakout ≤ 21 hari lalu, harga kembali dekat level & bertahan → titik beli terbaik
      'breakout'     : close harian menembus level dengan volume besar, belum terlalu jauh
      'pre_breakout' : harga ≤ 8% di bawah level (Pantau, tunggu breakout)
      'extended'     : sudah breakout tapi harga terlalu jauh di atas level (jangan kejar)
      'none'         : tidak ada pola
    """
    out = dict(state="none", base=None, atr=None)
    if len(rows) < 60:
        return out
    a = atr(rows, cfg["atr_len"])
    out["atr"] = a
    closes = [r[4] for r in rows]
    vols = [r[4] * r[5] for r in rows]           # volume dalam USD
    price = closes[-1]

    # Cari dasar yang berakhir SEBELUM breakout. Coba beberapa jarak (breakout bisa terjadi s/d 21 hari lalu).
    base, brk_i = None, None
    for gap in [cfg["base_gap_days"], 7, 10, 14, cfg["breakout_max_age_days"]]:
        b = find_base(rows, {**cfg, "base_gap_days": gap})
        if not b:
            continue
        lvl = b["level"]
        first = None
        for i in range(len(rows) - gap, len(rows)):
            if closes[i] > lvl * (1 + cfg["breakout_buffer"]):
                first = i
                break
        if first is not None:
            base, brk_i = b, first
            break
        if base is None:
            base = b                                # dasar terbaru tanpa breakout (untuk pre_breakout)
    if not base:
        return out
    out["base"] = base
    lvl = base["level"]
    vol30 = stats.mean(vols[-31:-1]) if len(vols) > 31 else stats.mean(vols)
    if brk_i is not None:
        age = len(rows) - 1 - brk_i
        brk_vol = max(vols[brk_i:min(brk_i + 2, len(vols))])         # volume hari breakout / hari berikutnya
        vol_ok = brk_vol >= cfg["breakout_vol_mult"] * vol30
        held = min(closes[brk_i:]) >= lvl - cfg["retest_zone_atr"] * a  # tidak jatuh kembali ke dalam dasar
        ext = pct(price, lvl)
        out.update(brk_t=rows[brk_i][0], brk_age=age, brk_vol_mult=brk_vol / vol30 if vol30 else 0,
                   vol_ok=vol_ok, ext=ext)
        if not held:
            out["state"] = "failed"
        elif ext > cfg["max_extension_pct"]:
            out["state"] = "extended"
        elif age <= cfg["breakout_max_age_days"]:
            near = abs(price - lvl) <= cfg["retest_zone_atr"] * a or ext <= 0.03
            low_recent = min(r[3] for r in rows[-5:])
            touched = low_recent <= lvl + cfg["retest_zone_atr"] * a
            if age >= 3 and (near or touched) and price >= lvl - 0.5 * a:
                out["state"] = "retest"
            elif vol_ok:
                out["state"] = "breakout"
            else:
                out["state"] = "breakout_weak"       # breakout tanpa volume → hanya Pantau
    else:
        below = pct(lvl, price)
        if 0 <= below <= cfg["pre_breakout_pct"]:
            out["state"] = "pre_breakout"
        out["dist_to_level"] = below
    return out


def trend(rows, cfg):
    closes = [r[4] for r in rows]
    e_f, e_s = ema(closes, cfg["ema_fast"]), ema(closes, cfg["ema_slow"])
    wk = [w for w in weekly(rows) if w[6] == 7]               # hanya minggu yang lengkap
    wc = [w[4] for w in wk]
    w20 = ema(wc, 20) if len(wc) >= 10 else []
    return dict(
        above_ema50=closes[-1] > e_s[-1] if e_s else False,
        above_ema20=closes[-1] > e_f[-1] if e_f else False,
        ema20_up=len(e_f) > 5 and e_f[-1] > e_f[-6],
        weekly_above_ema20=bool(w20) and wc[-1] > w20[-1],
        weekly_ema_up=len(w20) > 2 and w20[-1] > w20[-3],
        dist_ema20_atr=None,
    )


def flow(rows, cfg):
    """Aliran uang dari volume harian Hyperliquid (USD)."""
    vols = [r[4] * r[5] for r in rows]
    if len(vols) < 31:
        return dict(vol_ratio=None, gradual=False, spike=False)
    v7, v30 = vols[-7:], vols[-30:]
    m30 = stats.mean(v30)
    med30 = stats.median(v30)
    ratio = stats.mean(v7) / m30 if m30 else 0
    days_up = sum(1 for v in v7 if v > med30)
    spike = (max(v7) / sum(v7)) > cfg["vol_spike_share"] if sum(v7) else False
    return dict(vol_ratio=ratio, gradual=days_up >= cfg["vol_gradual_days"] and not spike, spike=spike,
                days_up=days_up, vol30_usd=m30)


# =============================================================================
# LEVEL BELI / SL / TP
# =============================================================================
def levels(rows, st, cfg):
    """
    Rencana beli bertahap (3 cicilan), SL, dan TP1–3. Mengembalikan None jika SL terlalu jauh.
    """
    a, base = st["atr"], st["base"]
    if not a or not base:
        return None
    price, lvl = rows[-1][4], base["level"]
    # Cicilan 1 = harga sekarang, cicilan 2 & 3 = limit di bawahnya (dekat level breakout).
    e1 = price
    if st["state"] == "retest":
        e2, e3 = min(lvl, price - 0.3 * a), lvl - 0.5 * a
    else:                                                  # breakout
        e2, e3 = (price + lvl) / 2, lvl
    if e2 > e1 - 0.2 * a:
        e2 = e1 - 0.3 * a
    if e3 > e2 - 0.2 * a:
        e3 = e2 - 0.3 * a
    entries = [e1, e2, e3]
    if e3 <= 0:
        return None
    avg = sum(entries) / 3
    swing_low = min(r[3] for r in rows[-5:])
    sl = min(lvl - cfg["sl_atr"] * a, swing_low) - cfg["sl_buffer_atr"] * a
    sl = min(sl, entries[-1] - 0.5 * a)
    risk = (avg - sl) / avg
    if risk < cfg["min_risk_pct"]:
        sl = avg * (1 - cfg["min_risk_pct"])
    if (avg - sl) / avg > cfg["max_risk_pct"] or sl <= 0:
        return None
    R = avg - sl
    tps = [avg + r * R for r in cfg["tp_r"]]
    # TP1 jangan melewati resistance mingguan terdekat (swing high mingguan di atas harga rata-rata)
    res = resistances(rows, avg)
    for x in res:
        if avg + 1.0 * R < x < tps[0]:
            tps[0] = x * 0.99
            break
    measured = lvl + (lvl - base["low"])                    # target "measured move" = tinggi dasar
    if tps[0] < measured < tps[2]:
        tps[1] = max(tps[1], min(measured, tps[2] * 0.95))
    return dict(entries=entries, avg=avg, sl=sl, tps=tps, risk_pct=(avg - sl) / avg, R=R,
                resistance=res[0] if res else None, measured=measured)


def resistances(rows, above):
    """Swing high mingguan (3 kiri/3 kanan → pakai 2 agar lebih banyak level) di atas harga tertentu."""
    wk = weekly(rows)
    hs = [w[2] for w in wk]
    out = []
    for i in range(2, len(hs) - 2):
        if hs[i] == max(hs[i - 2:i + 3]) and hs[i] > above:
            out.append(hs[i])
    return sorted(set(out))


# =============================================================================
# SEKTOR
# =============================================================================
def is_generic(cat, cfg):
    return any(w.lower() in cat.lower() for w in cfg["generic_category_words"])


def sector_stats(members, rets):
    """
    members: {kategori: [coin,...]}, rets: {coin: dict(r7, r30, above20)}.
    Hasil per kategori: median return 7/30 hari, breadth (% koin di atas EMA20), jumlah koin.
    """
    out = {}
    for cat, coins in members.items():
        rs = [rets[c] for c in coins if c in rets and rets[c].get("r7") is not None]
        if len(rs) < 3:
            continue
        r7 = stats.median(x["r7"] for x in rs)
        r30 = stats.median(x["r30"] for x in rs if x.get("r30") is not None) if any(
            x.get("r30") is not None for x in rs) else 0.0
        br = sum(1 for x in rs if x.get("above20")) / len(rs)
        out[cat] = dict(r7=r7, r30=r30, breadth=br, n=len(rs))
    return out


def cat_mcap_change(hist, cat_id, days):
    """Perubahan market cap kategori CoinGecko dari snapshot harian yang disimpan bot."""
    snaps = hist.get("cat_mcap") or {}
    dates = sorted(snaps)
    if len(dates) < days + 1:
        return None
    now, old = snaps[dates[-1]].get(cat_id), snaps[dates[-1 - days]].get(cat_id)
    return pct(now, old) if now and old else None


def sector_score(coin_cats, sec, cg_cat_change, btc_r7, btc_r30):
    """
    0–20 poin. Diambil kategori TERBAIK si koin:
      - median return 7 & 30 hari koin-koin sektornya dibanding BTC (relative)
      - breadth (berapa % koin sektor itu sedang di atas EMA20)
      - perubahan market cap kategori di CoinGecko (7 hari, kalau datanya sudah ada)
    """
    best, best_cat, detail = 0.0, None, None
    for cat in coin_cats:
        s = sec.get(cat)
        cg = cg_cat_change.get(cat)
        if not s and cg is None:
            continue
        pts = 0.0
        if s:
            rel7 = s["r7"] - (btc_r7 or 0)
            rel30 = s["r30"] - (btc_r30 or 0)
            pts += 5 if rel7 > 0.05 else 3 if rel7 > 0 else 0
            pts += 5 if rel30 > 0.10 else 3 if rel30 > 0 else 0
            pts += 5 if s["breadth"] >= 0.6 else 3 if s["breadth"] >= 0.4 else 0
        if cg is not None:
            pts += 5 if cg > 0.15 else 3 if cg > 0.03 else 0
        elif s:
            pts *= 20 / 15                              # belum ada data CoinGecko 7 hari → skala ulang
        if pts > best:
            best, best_cat, detail = pts, cat, dict(stats=s, cg7=cg)
    return min(20.0, best), best_cat, detail


# =============================================================================
# KONDISI PASAR
# =============================================================================
def regime(btc_rows, eth_rows, breadth50, stable_now, stable_30, dom_now, dom_7d):
    """Skor 0–5 → Risk-on / Netral / Risk-off, plus rincian (untuk laporan)."""
    closes = [r[4] for r in btc_rows]
    ma50 = sum(closes[-50:]) / 50 if len(closes) >= 50 else None
    ma200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None
    pts, items = 0, []
    if ma50:
        ok = closes[-1] > ma50
        pts += ok
        items.append(("BTC di atas MA50 harian", ok))
    ethbtc = None
    if eth_rows and len(eth_rows) > 31 and len(btc_rows) > 31:
        ethbtc = pct(eth_rows[-1][4] / btc_rows[-1][4], eth_rows[-31][4] / btc_rows[-31][4])
        pts += ethbtc > 0
        items.append((f"ETH/BTC 30 hari {ethbtc:+.1%}", ethbtc > 0))
    sc = None
    if stable_now and stable_30:
        sc = pct(stable_now, stable_30)
        pts += sc > 0.01
        items.append((f"Stablecoin beredar 30 hari {sc:+.1%}", sc > 0.01))
    if dom_now is not None and dom_7d is not None:
        down = dom_now < dom_7d
        pts += down
        items.append((f"Dominasi BTC {dom_now:.1f}% ({dom_now - dom_7d:+.1f} dlm 7 hari)", down))
    if breadth50 is not None:
        ok = breadth50 >= 0.5
        pts += ok
        items.append((f"{breadth50:.0%} koin HL di atas EMA50", ok))
    n = len(items) or 1
    ratio = pts / n
    label = "RISK-ON 🟢" if ratio >= 0.7 else "NETRAL 🟡" if ratio >= 0.4 else "RISK-OFF 🔴"
    return dict(label=label, riskoff=ratio < 0.4, pts=pts, n=len(items), items=items,
                btc_ma50=ma50, btc_ma200=ma200, ethbtc30=ethbtc, stable30=sc)


# =============================================================================
# SKOR FUNDAMENTAL
# =============================================================================
def fundamental_score(cg, det, tvl, fees, rev, commits, cfg):
    """
    0–35 poin + daftar alasan (Bahasa Indonesia).
      Traksi produk (12) · Developer (8) · Tokenomics (10) · Listing exchange (5)
    """
    pts, why, warn = 0.0, [], []
    mcap = cg.get("market_cap") or 0

    # --- Traksi (DefiLlama) ---
    t = 0.0
    if tvl and tvl.get("tvl", 0) > 1e6:
        g30 = pct(tvl["tvl"], tvl["tvl_30d"]) if tvl.get("tvl_30d") else None
        if g30 is not None:
            t += 4 if g30 > 0.20 else 2 if g30 > 0 else 0
            why.append(f"TVL ${_m(tvl['tvl'])} ({g30:+.0%} dalam 30 hari)")
            if g30 < -0.30:
                warn.append(f"TVL turun {g30:.0%} dalam 30 hari")
    if fees and fees.get("d30", 0) > 0:
        fg = pct(fees["d30"], fees["prev30"]) if fees.get("prev30") else None
        if fg is not None:
            t += 4 if fg > 0.25 else 2 if fg > 0 else 0
        why.append(f"Fee protokol ${_m(fees['d30'])}/30 hari" + (f" ({fg:+.0%})" if fg is not None else ""))
        income = (rev or {}).get("d30") or 0
        if income > 0 and mcap:
            ps = mcap / (income * 12)
            t += 4 if ps < 10 else 2 if ps < 25 else 0
            why.append(f"Pendapatan ${_m(income)}/30 hari → valuasi {ps:.0f}x pendapatan setahun")
    has_defi = bool((tvl and tvl.get("tvl", 0) > 1e6) or (fees and fees.get("d30", 0) > 0))
    if not has_defi:
        t = 4.0                                            # bukan protokol DeFi → netral (tidak dihukum)
        why.append("Bukan protokol DeFi (data TVL/fee tidak ada) → traksi dinilai netral")
    pts += min(12.0, t)

    # --- Developer ---
    if commits is None:
        pts += 2
        why.append("Aktivitas GitHub tidak bisa dicek")
    else:
        d = next((p for th, p in cfg["commits_tiers"] if commits >= th), 0)
        pts += d
        if commits == 0:
            warn.append("Tidak ada commit GitHub 90 hari terakhir (atau repo tidak publik)")
        else:
            why.append(f"{commits}{'+' if commits >= 300 else ''} commit GitHub dalam 90 hari")

    # --- Tokenomics ---
    circ, tot, mx, fdv = (cg.get("circulating_supply") or 0, cg.get("total_supply") or 0,
                          cg.get("max_supply") or 0, cg.get("fully_diluted_valuation") or 0)
    supply = max(tot, mx) if (tot or mx) else 0
    if circ and supply:
        f = min(1.0, circ / supply)
        pts += 5 if f >= 0.7 else 4 if f >= 0.5 else 2 if f >= 0.3 else 0
        why.append(f"Supply beredar {f:.0%}")
        if f < 0.3:
            warn.append(f"Supply beredar baru {f:.0%} → banyak token akan dilepas (unlock)")
    else:
        pts += 2
    if fdv and mcap:
        r = fdv / mcap
        pts += 5 if r <= 1.5 else 3 if r <= 2.5 else 1 if r <= 4 else 0
        if r > 4:
            warn.append(f"FDV {r:.1f}x market cap (tekanan jual dari unlock)")
    else:
        pts += 2

    # --- Listing exchange ---
    if det:
        ex = det.get("exchanges") or []
        major = sorted({e for e in ex if e in cfg["major_exchanges"]})
        pts += 3 if len(major) >= 2 else 2 if major else 0
        pts += 2 if len(ex) >= 15 else 1 if len(ex) >= 7 else 0
        names = ", ".join(_EXN.get(e, e) for e in major) or "belum ada CEX besar"
        why.append(f"Listing di {len(ex)} exchange ({names})")
    return min(35.0, pts), why, warn


_EXN = {"binance": "Binance", "coinbase": "Coinbase", "gdax": "Coinbase", "okex": "OKX", "okx": "OKX",
        "bybit_spot": "Bybit", "upbit": "Upbit", "kraken": "Kraken"}


def _m(x):
    x = float(x or 0)
    if x >= 1e9:
        return f"{x / 1e9:.2f} M"
    if x >= 1e6:
        return f"{x / 1e6:.1f} jt"
    if x >= 1e3:
        return f"{x / 1e3:.0f} rb"
    return f"{x:.0f}"


# =============================================================================
# SKOR TEKNIKAL & ALIRAN UANG
# =============================================================================
STATE_PTS = {"retest": 12, "breakout": 10, "pre_breakout": 6, "breakout_weak": 4}


def technical_score(st, tr, r30_rel, r90_rel):
    pts, why = 0.0, []
    s = st["state"]
    pts += STATE_PTS.get(s, 0)
    b = st.get("base")
    if b:
        pts += 6 if b["weeks"] >= 12 and b["depth"] <= 0.5 else 3 if b["weeks"] >= 8 else 0
    pts += 3 if tr["above_ema50"] else 0
    pts += 3 if tr["weekly_above_ema20"] else 0
    if r30_rel is not None:
        pts += 3 if r30_rel > 0 else 0
    if r90_rel is not None:
        pts += 3 if r90_rel > 0 else 0
    return min(30.0, pts), why


def flow_score(fl, taker, oi7, funding, price7, cfg):
    pts, why, warn = 0.0, [], []
    vr = fl.get("vol_ratio")
    if vr is not None:
        if vr >= cfg["vol_ratio_strong"] and fl["gradual"]:
            pts += 6
        elif vr >= cfg["vol_ratio_ok"] and not fl["spike"]:
            pts += 3
        why.append(f"Volume 7 hari {vr:.1f}x rata-rata 30 hari ({fl.get('days_up', 0)}/7 hari di atas normal)")
        if fl["spike"]:
            warn.append("Volume naik karena lonjakan 1 hari saja (waspada pump sesaat)")
    if taker is None:
        pts += 2
    else:
        pts += 4 if taker >= cfg["taker_buy_strong"] else 2 if taker >= cfg["taker_buy_ok"] else 0
        why.append(f"Pembelian agresif (taker-buy Binance) {taker:.0%}")
    if oi7 is None:
        pts += 1
    else:
        up = oi7 > cfg["oi_up_7d"]
        if up and (price7 or 0) > 0:
            pts += 3
            why.append(f"Open interest naik {oi7:+.0%} bersama harga")
        elif oi7 > 0:
            pts += 1
    if funding is not None:
        if funding > cfg["funding_crowded"]:
            warn.append(f"Funding tinggi ({funding * 100:.4f}%/jam) → posisi long sudah ramai")
        else:
            pts += 2
    return min(15.0, pts), why, warn


# =============================================================================
# MANAJEMEN POSISI (dipakai bersama oleh pemantauan live & backtest → aturannya identik)
# =============================================================================
def avg_entry(s):
    got = [e for e, f in zip(s["entries"], s["filled"]) if f]
    return sum(got) / len(got) if got else s["entries"][0]


def trade_step(s, bar, cfg):
    """
    Proses 1 candle (15 menit live / harian backtest) untuk 1 posisi. Mengubah s, mengembalikan daftar kejadian:
      ("fill", i, harga) · ("near_sl", harga_low, sl) · ("tp", i, harga, sl_baru, cicilan_dibatalkan)
      ("close", jenis, harga)  jenis: SL / BE / TRAIL / TP3
    Urutan dalam 1 candle: cicilan terisi → SL → peringatan dekat SL → TP (paling konservatif).
    """
    t, o, hi, lo, c = bar[:5]
    ev = []
    s["peak"] = max(s.get("peak", 0), hi)
    if not s["cancelled_rest"]:
        for i in (1, 2):
            if not s["filled"][i] and lo <= s["entries"][i]:
                s["filled"][i] = True
                ev.append(("fill", i, s["entries"][i]))
    avg = avg_entry(s)
    R = avg - s["sl0"]
    if lo <= s["sl"]:
        kind = "SL" if not any(s["tp_hit"]) else ("BE" if s["sl"] <= avg * 1.001 else "TRAIL")
        px = min(s["sl"], o) if o < s["sl"] else s["sl"]           # gap ke bawah SL → keluar di harga buka
        ev.append(("close", kind, px))
        return ev
    near = s["sl"] + cfg["near_sl_r"] * R
    key = f"near_{s['sl']:.10g}"
    if not any(s["tp_hit"]) and lo <= near and not s["alerts"].get(key):
        s["alerts"][key] = t
        ev.append(("near_sl", lo, s["sl"]))
    sp = cfg["tp_sell_pct"]
    for i in range(3):
        if s["tp_hit"][i] or hi < s["tps"][i]:
            continue
        s["tp_hit"][i] = True
        if i == 2:
            s["sold"].append([sp[2], s["tps"][2]])
            ev.append(("close", "TP3", s["tps"][2]))
            return ev
        s["sold"].append([sp[i], s["tps"][i]])
        cancelled = False
        if i == 0 and not all(s["filled"]):
            s["cancelled_rest"] = cancelled = True
        s["sl"] = max(s["sl"], avg if i == 0 else s["tps"][0])
        ev.append(("tp", i, s["tps"][i], s["sl"], cancelled))
    return ev


def trail_level(daily_rows, s):
    """Trailing mingguan setelah TP1: low terendah 2 candle mingguan lengkap terakhir (None jika tidak naik)."""
    if not s["tp_hit"][0]:
        return None
    wk = [w for w in weekly(daily_rows) if w[6] == 7]
    if len(wk) < 2:
        return None
    lvl = min(wk[-1][3], wk[-2][3])
    last = daily_rows[-1][4] if daily_rows else None
    if lvl > s["sl"] and (last is None or lvl < last):
        return lvl
    return None


def time_rule(s, days, px, cfg):
    """'TIME' = time stop 14 hari tanpa progres · 'MAXHOLD' = batas holding · None = lanjut."""
    avg = avg_entry(s)
    R = avg - s["sl0"]
    if days >= cfg["time_stop_days"] and not s["tp_hit"][0] and px < avg + cfg["time_stop_min_r"] * R:
        return "TIME"
    if days >= cfg["max_hold_days"]:
        return "MAXHOLD"
    return None


def settle(s, px):
    """Tutup sisa posisi di harga px → return % tertimbang (dari harga beli rata-rata)."""
    left = 100 - sum(p for p, _ in s["sold"])
    if left > 0:
        s["sold"].append([left, px])
    avg = avg_entry(s)
    return sum(p / 100 * (x / avg - 1) for p, x in s["sold"])


def grade(score, cfg):
    return "AAA" if score >= cfg["grade_aaa"] else "AA" if score >= cfg["grade_aa"] else "A"


def position_pct(score, cfg):
    return next(p for th, p in cfg["position_tiers"] if score >= th)


def fp(x):
    """Format harga dengan jumlah desimal yang pas."""
    if not x:
        return "0"
    dec = max(0, 4 - int(math.floor(math.log10(abs(x)))))
    return f"{x:,.{min(dec, 10)}f}"
