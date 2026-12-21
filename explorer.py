"""
BOT EXPLORER — pencari koin market cap kecil ($10–300 juta) dengan fundamental bagus, untuk dipegang 1 minggu – 1 bulan.
Hanya koin yang bisa dibeli di app Hyperliquid (spot, atau perp long 1x). Bot HANYA mengirim sinyal ke Telegram:
tidak memakai wallet, tidak bisa membeli/menjual apa pun.

Cara jalan (lihat README.md):
  python explorer.py --mode auto      # dipanggil tiap 15 menit: pantau harga; jam 07:00 WIB sekali sehari scan penuh
  python explorer.py --mode scan      # paksa scan penuh sekarang
  python explorer.py --mode monitor   # hanya pantau harga sinyal aktif & watchlist
  python explorer.py --mode report    # kirim laporan mingguan sekarang
  python explorer.py --mode scan --no-telegram   # uji coba: hasil hanya dicetak di layar
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import statistics as stats
import time

import requests

import analysis as an
from analysis import fp
from config import CONFIG
import data as D

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE, "state")
OUT_DIR = os.path.join(BASE, "out")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
HIST_FILE = os.path.join(STATE_DIR, "history.json")
CACHE_FILE = os.path.join(STATE_DIR, "cache.json")
JOURNAL = os.path.join(STATE_DIR, "journal.csv")
WIB = dt.timezone(dt.timedelta(hours=7))
DAY_MS = 86_400_000
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
SETUP_TXT = {"retest": "Retest setelah breakout", "breakout": "Breakout dari dasar", "pre_breakout": "Hampir breakout",
             "breakout_weak": "Breakout tanpa volume", "extended": "Sudah terlalu jauh dari level",
             "failed": "Breakout gagal", "none": "Belum ada pola"}
JOURNAL_COLS = ["id", "coin", "grade", "score", "sektor", "setup", "dibuat_wib", "ditutup_wib", "hari",
                "cicilan_terisi", "harga_rata2", "sl_awal", "tp1", "tp2", "tp3", "keluar", "hasil_pct", "hasil_r",
                "btc_pct", "hasil"]


# =============================================================================
# Utilitas waktu & file
# =============================================================================
def now_ms():
    return int(time.time() * 1000)


def wib(ms):
    return dt.datetime.fromtimestamp(ms / 1000, WIB)


def tgl(ms):
    d = wib(ms)
    return f"{d.day} {BULAN[d.month - 1]} {d.year}"


def today_wib(ms):
    return wib(ms).strftime("%Y-%m-%d")


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=0, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, path)


def h(x):
    return html.escape(str(x), quote=False)


def money(x):
    x = float(x or 0)
    if x >= 1e9:
        return f"${x / 1e9:.2f} M"
    if x >= 1e6:
        return f"${x / 1e6:.1f} jt"
    if x >= 1e3:
        return f"${x / 1e3:.0f} rb"
    return f"${x:.0f}"


# =============================================================================
# Telegram
# =============================================================================
class Notifier:
    def __init__(self, enabled):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat = os.getenv("TELEGRAM_CHAT_ID")
        self.enabled = bool(enabled and self.token and self.chat)
        self.base = f"https://api.telegram.org/bot{self.token}"

    @staticmethod
    def _chunks(text, limit=3900):
        parts, cur = [], ""
        for line in text.split("\n"):
            if len(cur) + len(line) + 1 > limit and cur:
                parts.append(cur)
                cur = ""
            cur += line + "\n"
        if cur.strip():
            parts.append(cur)
        return parts

    @staticmethod
    def _plain(text):
        for t in ("<b>", "</b>", "<i>", "</i>", "<code>", "</code>"):
            text = text.replace(t, "")
        return html.unescape(text)

    def text(self, text, reply_to=None):
        """Kirim teks. Mengembalikan message_id pesan pertama (atau None)."""
        print("\n" + self._plain(text))
        if not self.enabled:
            return None
        first = None
        for part in self._chunks(text):
            data = {"chat_id": self.chat, "text": part, "parse_mode": "HTML", "disable_web_page_preview": True}
            if reply_to and first is None:
                data["reply_parameters"] = json.dumps({"message_id": reply_to, "allow_sending_without_reply": True})
            try:
                r = requests.post(f"{self.base}/sendMessage", data=data, timeout=30)
                res = r.json()
                if not res.get("ok"):
                    print(f"[telegram] ditolak: {res.get('description')}")
                if first is None:
                    first = (res.get("result") or {}).get("message_id")
            except (requests.RequestException, ValueError) as ex:
                print(f"[telegram] gagal: {ex}")
        return first

    def photo(self, path, caption):
        """Kirim chart + caption (≤ 1024 karakter). Kalau caption kepanjangan: chart dulu, teks sebagai balasan."""
        print("\n" + self._plain(caption))
        if not self.enabled:
            return None
        if not path or not os.path.exists(path):
            return self.text(caption)
        try:
            with open(path, "rb") as f:
                data = {"chat_id": self.chat, "parse_mode": "HTML"}
                if len(caption) <= 1024:
                    data["caption"] = caption
                r = requests.post(f"{self.base}/sendPhoto", data=data, files={"photo": f}, timeout=60)
            res = r.json()
            if not res.get("ok"):
                print(f"[telegram] foto ditolak: {res.get('description')}")
                return self.text(caption)
            mid = (res.get("result") or {}).get("message_id")
            if len(caption) > 1024:
                return self.text(caption, reply_to=mid) or mid
            return mid
        except (requests.RequestException, ValueError, OSError) as ex:
            print(f"[telegram] gagal: {ex}")
            return self.text(caption)


# =============================================================================
# Universe: koin yang bisa dibeli di Hyperliquid
# =============================================================================
def cg_symbol(name):
    """kPEPE → PEPE (perp 'k' = harga per 1000 token)."""
    if len(name) > 1 and name[0] == "k" and name[1:].isupper():
        return name[1:]
    return name


def scale(name):
    return 1000.0 if len(name) > 1 and name[0] == "k" and name[1:].isupper() else 1.0


def build_universe(perps, spots, cfg):
    """
    Satu entri per koin. key = nama perp (mis. 'PENDLE') atau 'SPOT:<token>' untuk koin yang hanya ada di spot.
    entri: dict(key, name, perp, spot, candle_coin, scale, symbol)
    """
    uni = {}
    for name, p in perps.items():
        if p["delisted"] or p["mark"] <= 0:
            continue
        uni[name] = dict(key=name, name=name, perp=p, spot=None, candle_coin=name, scale=scale(name),
                         symbol=cg_symbol(name))
    for tok, s in spots.items():
        if tok in ("USDC", "USDT0", "USDH", "USDE", "FEUSD"):
            continue
        target = cfg["spot_aliases"].get(tok) or (tok if tok in uni else None)
        if not target and s["full_name"].startswith("Unit ") and tok.startswith("U") and tok[1:] in uni:
            target = tok[1:]
        if target and target in uni:
            u = uni[target]
            px_perp = u["perp"]["mark"] / u["scale"]
            if px_perp > 0 and abs(s["mark"] / px_perp - 1) <= 0.03:          # pastikan aset yang sama
                if not u["spot"] or s["vol_usd"] > u["spot"]["vol_usd"]:
                    u["spot"] = s
                continue
        if s["vol_usd"] < cfg["min_hl_spot_volume_usd"]:
            continue
        sym = tok[1:] if s["full_name"].startswith("Unit ") and tok.startswith("U") else tok
        uni[f"SPOT:{tok}"] = dict(key=f"SPOT:{tok}", name=tok, perp=None, spot=s, candle_coin=s["pair"], scale=1.0,
                                  symbol=sym)
    return uni


def hl_price(u):
    """Harga per 1 token (untuk dibandingkan dengan CoinGecko)."""
    if u["perp"]:
        return u["perp"]["mark"] / u["scale"]
    return u["spot"]["mark"] if u["spot"] else 0


def map_coingecko(uni, cgc, cache, cfg, ms, log):
    """
    Cocokkan tiap koin HL dengan id CoinGecko (disimpan 7 hari).
    Kandidat = id override / semua id dengan simbol sama. Dipilih market cap terbesar yang harganya cocok (±25%).
    """
    cmap = cache.setdefault("cg_map", {})
    stale = ms - cache.get("cg_map_t", 0) > 7 * DAY_MS
    need = [k for k in uni if stale or k not in cmap]
    if need:
        clist = cgc.coin_list()
        by_sym = {}
        for c in clist:
            by_sym.setdefault((c.get("symbol") or "").lower(), []).append(c["id"])
        if not clist:
            log.append("CoinGecko /coins/list gagal → pakai pemetaan lama")
            need = []
        cand = {}
        for k in need:
            u = uni[k]
            ov = cfg["coingecko_overrides"].get(u["name"])
            ids = [ov] if ov else []
            ids += by_sym.get(u["symbol"].lower(), [])[:25]
            cand[k] = list(dict.fromkeys(ids))
        allids = sorted({i for v in cand.values() for i in v})
        mk = {m["id"]: m for m in cgc.markets_by_ids(allids)} if allids else {}
        for k, ids in cand.items():
            if ids and not any(i in mk for i in ids):
                continue                     # data CoinGecko tidak terambil (batas/gagal) → coba lagi scan berikutnya
            px = hl_price(uni[k])
            best = None
            for i in ids:
                m = mk.get(i)
                if not m or not m.get("current_price") or not px:
                    continue
                if abs(m["current_price"] / px - 1) > cfg["price_match_tolerance"]:
                    continue
                if best is None or (m.get("market_cap") or 0) > (best.get("market_cap") or 0):
                    best = m
            cmap[k] = best["id"] if best else None
        if stale and clist and mk:
            cache["cg_map_t"] = ms
    return {k: cmap.get(k) for k in uni}


# =============================================================================
# Data harian (scan)
# =============================================================================
def collect(cfg, log):
    ms = now_ms()
    hl = D.Hyperliquid(cfg["request_pause"])
    perps, spots = hl.perps(), hl.spots()
    uni = build_universe(perps, spots, cfg)
    start = ms - cfg["daily_bars"] * DAY_MS
    for k, u in uni.items():
        try:
            u["rows"] = hl.candles(u["candle_coin"], "1d", start, ms)
        except Exception as ex:                      # satu koin gagal tidak menghentikan scan
            u["rows"] = []
            log.append(f"candle {k} gagal: {ex}")
    return hl, perps, spots, uni


def coin_rets(rows, cfg):
    closes = [r[4] for r in rows]
    if len(closes) < 31:
        return None
    e20 = an.ema(closes, cfg["ema_fast"])
    e50 = an.ema(closes, cfg["ema_slow"])
    return dict(r7=an.ret(closes, 7), r30=an.ret(closes, 30), r90=an.ret(closes, 90),
                above20=closes[-1] > e20[-1], above50=closes[-1] > e50[-1] if len(closes) >= 50 else None)


# =============================================================================
# SCAN PENUH
# =============================================================================
def scan(cfg, st, hist, cache, notifier, force_report=False):
    log = []
    ms = now_ms()
    day = today_wib(ms)
    print(f"=== SCAN {wib(ms):%Y-%m-%d %H:%M} WIB ===")
    hl, perps, spots, uni = collect(cfg, log)
    print(f"Universe Hyperliquid: {len(uni)} koin ({sum(1 for u in uni.values() if u['perp'])} perp, "
          f"{sum(1 for u in uni.values() if u['spot'])} punya spot)")

    # ---------- CoinGecko ----------
    cgc = D.CoinGecko()
    cmap = map_coingecko(uni, cgc, cache, cfg, ms, log)
    ids = sorted({i for i in cmap.values() if i})
    cgm = {m["id"]: m for m in cgc.markets_by_ids(ids)} if ids else {}
    cats = cgc.categories()
    glob = cgc.global_data()
    dom = (glob.get("market_cap_percentage") or {}).get("btc")

    # snapshot market cap kategori (untuk perubahan 7 hari) & dominasi
    snap = {c["name"]: round(c["market_cap"]) for c in cats if c.get("name") and (c.get("market_cap") or 0) >= 20e6}
    if snap:
        hist.setdefault("cat_mcap", {})[day] = snap
        for name in snap:
            hist.setdefault("cat_first_seen", {}).setdefault(name, day)
    hist["cat_mcap"] = {d: v for d, v in sorted(hist.get("cat_mcap", {}).items())[-36:]}
    if dom:
        hist.setdefault("dom", {})[day] = dom
        hist["dom"] = dict(sorted(hist["dom"].items())[-40:])
    cat_chg = {name: an.cat_mcap_change(hist, name, 7) for name in snap}
    start_day = min(hist.get("cat_first_seen", {}).values() or [day])
    new_cats = {n for n, d0 in hist.get("cat_first_seen", {}).items()
                if d0 > start_day and (dt.date.fromisoformat(day) - dt.date.fromisoformat(d0)).days <= 30}

    # ---------- DefiLlama ----------
    ll = D.DefiLlama()
    tvl, id2g = ll.tvl_by_gecko()
    fees = ll.fees_by_gecko(id2g, "dailyFees") if id2g else {}
    rev = ll.fees_by_gecko(id2g, "dailyRevenue") if id2g else {}
    stable_now, stable_30 = ll.stablecoins()

    # ---------- Filter Explorer ----------
    rets = {k: coin_rets(u["rows"], cfg) for k, u in uni.items()}
    cand = []
    for k, u in uni.items():
        cid = cmap.get(k)
        m = cgm.get(cid) if cid else None
        u["cg_id"], u["cg"] = cid, m
        if not m:
            continue
        mc = m.get("market_cap") or 0
        if not (cfg["mcap_min_usd"] <= mc <= cfg["mcap_max_usd"]):
            continue
        if (m.get("total_volume") or 0) < cfg["min_volume_usd"]:
            continue
        if len(u["rows"]) < cfg["min_listing_days"]:
            continue
        pv = u["perp"]["vol_usd"] if u["perp"] else 0
        sv = u["spot"]["vol_usd"] if u["spot"] else 0
        if pv < cfg["min_hl_perp_volume_usd"] and sv < cfg["min_hl_spot_volume_usd"]:
            continue
        cand.append(k)
    print(f"Kandidat Explorer (MC {money(cfg['mcap_min_usd'])}–{money(cfg['mcap_max_usd'])}, "
          f"volume, umur, likuiditas HL): {len(cand)} koin")

    # ---------- Detail CoinGecko (kategori, link, exchange) — prioritas kandidat ----------
    det = cache.setdefault("detail", {})
    budget = cfg["coingecko_detail_max_calls"] if cgc.key else min(25, cfg["coingecko_detail_max_calls"])
    order = cand + [k for k in uni if k not in cand]
    for k in order:
        cid = uni[k].get("cg_id")
        if cgc.limited:
            log.append("CoinGecko membatasi akses (429) → sisa detail koin dilanjutkan di scan berikutnya")
            break
        if not cid or budget <= 0:
            continue
        old = det.get(cid)
        if old and time.time() - old.get("fetched", 0) < cfg["detail_cache_days"] * 86400:
            continue
        d = cgc.detail(cid)
        budget -= 1
        if d:
            if old:
                d["prev_exchanges"] = old.get("exchanges", [])
            det[cid] = d
    print(f"CoinGecko: {cgc.calls} panggilan API ({cgc.hits_429}x kena batas)"
          + ("" if cgc.key else " · TANPA API key → isi secret COINGECKO_API_KEY supaya lebih cepat"))

    # ---------- Statistik sektor (semua koin HL yang kategorinya diketahui) ----------
    members = {}
    for k, u in uni.items():
        d = det.get(u.get("cg_id") or "")
        if not d:
            continue
        if any(c in cfg["exclude_categories"] for c in d["categories"]):
            continue                                 # stablecoin / saham tokenisasi / LST bukan "sektor"
        for c in d["categories"]:
            if not an.is_generic(c, cfg) and c not in cfg["exclude_categories"]:
                members.setdefault(c, []).append(k)
    sec = an.sector_stats(members, {k: v for k, v in rets.items() if v})
    btc = uni.get("BTC")
    btc_r = rets.get("BTC") or {}
    eth = uni.get("ETH")
    breadth50 = [v["above50"] for v in rets.values() if v and v.get("above50") is not None]
    dom_7d = None
    dd = sorted(hist.get("dom", {}).items())
    if len(dd) >= 8:
        dom_7d = dd[-8][1]
    reg = an.regime(btc["rows"] if btc else [], eth["rows"] if eth else [],
                    sum(breadth50) / len(breadth50) if breadth50 else None, stable_now, stable_30, dom, dom_7d)
    fng = D.fear_greed(requests.Session())

    # ---------- OI harian (untuk perubahan OI 7 hari) ----------
    oi_hist = hist.setdefault("oi", {})
    for k, u in uni.items():
        if u["perp"]:
            oi_hist.setdefault(k, {})[day] = round(u["perp"]["oi_usd"])
    for k in list(oi_hist):
        oi_hist[k] = dict(sorted(oi_hist[k].items())[-10:])
        if k not in uni:
            del oi_hist[k]

    # ---------- Penilaian tiap kandidat ----------
    gh, gp, bs = D.GitHub(), D.GoPlus(), requests.Session()
    ghc, gpc = cache.setdefault("github", {}), cache.setdefault("goplus", {})
    results, rejected = [], []
    for k in cand:
        u = uni[k]
        cid, m = u["cg_id"], u["cg"]
        d = det.get(cid)
        if d and any(x.lower() in [c.lower() for c in d["categories"]] for x in cfg["exclude_categories"]):
            continue
        rows = u["rows"]
        # GitHub (cache 7 hari)
        g = ghc.get(cid)
        if d and (not g or time.time() - g["t"] > cfg["github_cache_days"] * 86400):
            urls = list(d.get("github") or [])
            c = gh.commits_90d(urls) if urls else 0
            if c is not None or not g:
                ghc[cid] = g = dict(n=c, t=int(time.time()))
        commits = g["n"] if g else None
        # GoPlus (cache 7 hari)
        s = gpc.get(cid)
        if d and (not s or time.time() - s["t"] > cfg["goplus_cache_days"] * 86400):
            res = gp.check(d.get("platforms") or {})
            gpc[cid] = s = dict(r=res, t=int(time.time()))
        sec_res = (s or {}).get("r")
        if sec_res and sec_res["hard"] and d:
            majors = {x for x in d.get("exchanges") or [] if x in cfg["major_exchanges"]}
            if len(majors) >= 2:
                # sudah lolos review ≥ 2 exchange besar → tanda "pemilik/upgrade" diturunkan jadi peringatan;
                # honeypot & pajak tinggi tetap dibuang
                keep = [x for x in sec_res["hard"] if "honeypot" in x or "pajak" in x]
                soft = [x for x in sec_res["hard"] if x not in keep]
                sec_res = dict(sec_res, hard=keep, warn=list(sec_res["warn"]) + soft)
        if sec_res and sec_res["hard"]:
            rejected.append((k, "kontrak berbahaya: " + "; ".join(sec_res["hard"])))
            continue
        # Teknikal
        stp = an.setup(rows, cfg)
        tr = an.trend(rows, cfg)
        r = rets[k] or {}
        rel30 = (r["r30"] - btc_r["r30"]) if r.get("r30") is not None and btc_r.get("r30") is not None else None
        rel90 = (r["r90"] - btc_r["r90"]) if r.get("r90") is not None and btc_r.get("r90") is not None else None
        tech, _ = an.technical_score(stp, tr, rel30, rel90)
        # Aliran uang
        fl = an.flow(rows, cfg)
        taker = D.taker_buy_ratio(bs, u["symbol"])
        oi7 = None
        if u["perp"]:
            oh = sorted(oi_hist.get(k, {}).items())
            if len(oh) >= 8 and oh[-8][1] > 0:
                oi7 = oh[-1][1] / oh[-8][1] - 1
        funding = u["perp"]["funding"] if u["perp"] else None
        flw, fwhy, fwarn = an.flow_score(fl, taker, oi7, funding, r.get("r7"), cfg)
        # Fundamental
        fnd, why, warn = an.fundamental_score(m, d, tvl.get(cid), fees.get(cid), rev.get(cid), commits, cfg)
        if d and d.get("prev_exchanges") is not None:
            added = sorted(set(d["exchanges"]) - set(d["prev_exchanges"]))
            if len(added) >= 2 or any(a in cfg["major_exchanges"] for a in added):
                why.append(f"Listing exchange bertambah: {', '.join(added[:5])}")
        # Sektor
        coin_cats = [c for c in (d["categories"] if d else []) if not an.is_generic(c, cfg)]
        sct, sct_cat, sct_det = an.sector_score(coin_cats, sec, cat_chg, btc_r.get("r7"), btc_r.get("r30"))
        score = fnd + sct + tech + flw
        # Penalti
        warns = list(warn) + list(fwarn)
        thin = False
        if u["perp"] and not (u["spot"] and u["spot"]["vol_usd"] >= cfg["thin_volume_usd"]):
            if u["perp"]["oi_usd"] < cfg["thin_oi_usd"] or u["perp"]["vol_usd"] < cfg["thin_volume_usd"]:
                thin = True
        if thin:
            score -= 5
            warns.append(f"Likuiditas tipis di HL (OI {money(u['perp']['oi_usd'])}, volume "
                         f"{money(u['perp']['vol_usd'])}) → rawan dimanipulasi, pakai porsi kecil")
        if sec_res:
            score -= min(6, 2 * len([w for w in sec_res["warn"] if "mint" not in w and "proxy" not in w]))
            warns += [f"Kontrak: {w}" for w in sec_res["warn"]]
        if funding is not None and funding > cfg["funding_crowded"]:
            score -= 3
        hot = (r.get("r7") or 0) > cfg["max_gain_7d"]
        if hot:
            score -= 5
            warns.append(f"Sudah naik {r['r7']:+.0%} dalam 7 hari → jangan kejar, tunggu koreksi")
        if not d:
            warns.append("Detail CoinGecko belum tersedia (kuota) → sektor & listing belum dinilai")
        if reg["riskoff"]:
            score *= cfg["riskoff_score_mult"]
        score = max(0.0, min(100.0, score))
        lv = an.levels(rows, stp, cfg) if stp["state"] in ("retest", "breakout") else None
        min_ready = cfg["riskoff_min_score_ready"] if reg["riskoff"] else cfg["min_score_ready"]
        status = None
        if score >= min_ready and lv and not hot and d:
            status = "ready"
        elif score >= cfg["min_score_watch"]:
            status = "watch"
        res = dict(key=k, name=u["name"], cg_id=cid, score=round(score, 1), grade=an.grade(score, cfg),
                   parts=dict(f=fnd, s=sct, t=tech, fl=flw), status=status, setup=stp, trend=tr, rets=r,
                   rel30=rel30, rel90=rel90, flow=fl, taker=taker, oi7=oi7, funding=funding, why=why, fwhy=fwhy,
                   warns=warns, sector=sct_cat, sector_det=sct_det, new_sector=sct_cat in new_cats, levels=lv,
                   mcap=m.get("market_cap"), fdv=m.get("fully_diluted_valuation"), vol=m.get("total_volume"),
                   commits=commits, goplus=sec_res, detail=d, price=rows[-1][4] if rows else 0,
                   no_lv_reason=None if lv or stp["state"] not in ("retest", "breakout") else "SL > 30%")
        results.append(res)
    results.sort(key=lambda x: x["score"], reverse=True)
    print(f"GitHub: {gh.calls} panggilan · dinilai: {len(results)} · dibuang (kontrak): {len(rejected)}")
    for k, why in rejected:
        print(f"  ✗ {k}: {why}")

    # ---------- Sinyal baru ----------
    active = {s["key"]: s for s in st["signals"].values() if s["status"] == "active"}
    sect_count = {}
    for s in active.values():
        sect_count[s.get("sector") or "-"] = sect_count.get(s.get("sector") or "-", 0) + 1
    new_today = sum(1 for s in st["signals"].values() if today_wib(s["created_t"]) == day)
    sent = []
    for r in results:
        if r["status"] != "ready":
            continue
        blocked = None
        last_close = st.get("closed_at", {}).get(r["key"], 0)
        if r["key"] in active:
            blocked = "sudah ada posisi aktif"
        elif ms - last_close < cfg["signal_cooldown_days"] * DAY_MS:
            blocked = "baru ditutup (jeda 14 hari)"
        elif len(active) >= cfg["max_active_signals"]:
            blocked = f"posisi aktif sudah {cfg['max_active_signals']} (batas portofolio)"
        elif sect_count.get(r["sector"] or "-", 0) >= cfg["max_per_sector"]:
            blocked = f"sudah {cfg['max_per_sector']} koin dari sektor {r['sector']}"
        elif new_today >= cfg["max_new_per_day"]:
            blocked = "batas sinyal baru per hari"
        if blocked:
            r["status"], r["blocked"] = "watch", blocked
            continue
        sig = open_signal(r, uni[r["key"]], btc, reg, cfg, ms, notifier)
        st["signals"][sig["id"]] = sig
        active[r["key"]] = sig
        sect_count[r["sector"] or "-"] = sect_count.get(r["sector"] or "-", 0) + 1
        new_today += 1
        sent.append(r)

    # ---------- Cek ulang alasan beli posisi aktif ----------
    by_key = {r["key"]: r for r in results}
    for s in st["signals"].values():
        if s["status"] != "active":
            continue
        thesis_check(s, by_key.get(s["key"]), uni.get(s["key"]), sec, cfg, notifier)

    # ---------- Watchlist untuk pemantauan 15 menit ----------
    st["watch"] = {}
    for r in results:
        if r["status"] == "watch" and r["setup"].get("base") and r["setup"]["state"] in (
                "pre_breakout", "breakout_weak", "none"):
            st["watch"][r["key"]] = dict(level=r["setup"]["base"]["level"], name=r["name"], score=r["score"],
                                         vol30=r["flow"].get("vol30_usd"), alerted={})
    st["watch"] = dict(list(st["watch"].items())[:15])

    # ---------- Laporan ----------
    weekly_day = wib(ms).weekday() == cfg["weekly_report_weekday"]
    ctx = dict(reg=reg, fng=fng, btc=btc, dom=dom, stable=(stable_now, stable_30), sec=sec, cat_chg=cat_chg,
               new_cats=new_cats, results=results, sent=sent, cand=len(cand), uni=len(uni), members=members)
    if weekly_day or force_report:
        weekly_report(ctx, st, cfg, ms, notifier)
    else:
        daily_update(ctx, st, cfg, ms, notifier)
    st["last_scan"] = day
    st["last_scan_ms"] = ms
    st["last_results"] = [dict(key=r["key"], name=r["name"], score=r["score"], status=r["status"],
                               sector=r["sector"], setup=r["setup"]["state"]) for r in results[:30]]
    if log:
        print("Catatan:\n  " + "\n  ".join(log[:20]))
    return ctx


# =============================================================================
# Sinyal: buka, teks, chart
# =============================================================================
def how_to_buy(u):
    lines = []
    if u["spot"]:
        lines.append(f"✅ <b>Spot HL</b>: {h(u['spot']['token'])}/{h(u['spot']['quote'])}")
    if u["perp"]:
        f = u["perp"]["funding"]
        month = f * 24 * 30 * 100
        txt = (f"Perp HL <b>long 1x isolated</b> · funding ≈ {month:+.1f}%/bulan "
               f"({'kamu bayar' if f > 0 else 'kamu dibayar'})")
        lines.append(("atau " if u["spot"] else "🟣 ") + txt)
        if u["scale"] != 1:
            lines.append(f"ℹ️ Harga {u['name']} di HL = harga per 1.000 token")
    return lines


def open_signal(r, u, btc, reg, cfg, ms, notifier):
    lv = r["levels"]
    sid = f"{r['key'].replace('SPOT:', 'S-')}-{wib(ms):%y%m%d}"
    sig = dict(id=sid, key=r["key"], name=r["name"], cg_id=r["cg_id"], created_t=ms, status="active",
               entries=lv["entries"], filled=[True, False, False], cancelled_rest=False, sl0=lv["sl"], sl=lv["sl"],
               tps=lv["tps"], tp_hit=[False, False, False], sold=[], score=r["score"], grade=r["grade"],
               sector=r["sector"], setup=r["setup"]["state"], level=r["setup"]["base"]["level"],
               risk_pct=lv["risk_pct"], btc_open=btc["rows"][-1][4] if btc and btc["rows"] else None,
               candle_coin=u["candle_coin"], last_check=ms, alerts={}, peak=lv["entries"][0],
               pos_pct=an.position_pct(r["score"], cfg))
    text = signal_text(r, u, sig, reg, cfg)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = chart(r, u, sig, os.path.join(OUT_DIR, f"{sid}.png"))
    sig["msg_id"] = notifier.photo(path, text)
    notifier.text(analysis_text(r, u, sig, cfg), reply_to=sig["msg_id"])
    return sig


avg_entry = an.avg_entry


def signal_text(r, u, sig, reg, cfg):
    lv = r["levels"]
    avg = lv["avg"]
    p = lambda x: f"{(x / avg - 1) * 100:+.0f}%"
    sp = cfg["tp_sell_pct"]
    eq = cfg["equity_usd"]
    pos = sig["pos_pct"]
    pos_txt = f"{pos:.1f}% modal" + (f" (± ${eq * pos / 100:,.0f})" if eq else "")
    stop_day = tgl(sig["created_t"] + cfg["time_stop_days"] * DAY_MS)
    tag = " · 🆕 sektor baru" if r["new_sector"] else ""
    lines = [
        f"🔍 <b>EXPLORER · {h(r['name'])}</b> · Grade <b>{r['grade']}</b> · Skor <b>{r['score']:.0f}</b>/100",
        f"🟢 <b>SIAP BELI</b> · {SETUP_TXT[r['setup']['state']]}",
        f"🏷️ Sektor: {h(r['sector'] or '-')}{tag}",
        f"💰 MC {money(r['mcap'])} · FDV {money(r['fdv'])} · Vol 24j {money(r['vol'])}",
        *how_to_buy(u),
        "",
        "📥 <b>Beli dicicil 3x</b> (masing-masing 1/3):",
        f"  1) {fp(lv['entries'][0])} (sekarang)",
        f"  2) {fp(lv['entries'][1])} (limit)",
        f"  3) {fp(lv['entries'][2])} (limit)",
        f"  Rata-rata ≈ {fp(avg)}",
        f"🛑 <b>SL {fp(lv['sl'])}</b> ({p(lv['sl'])}) · jual semua jika tembus",
        f"🎯 TP1 {fp(lv['tps'][0])} ({p(lv['tps'][0])}) · jual {sp[0]}% → SL ke harga beli",
        f"🎯 TP2 {fp(lv['tps'][1])} ({p(lv['tps'][1])}) · jual {sp[1]}% → SL ke TP1",
        f"🎯 TP3 {fp(lv['tps'][2])} ({p(lv['tps'][2])}) · jual sisa {sp[2]}% (atau ikuti trailing mingguan)",
        f"💼 Porsi: <b>{pos_txt}</b> · ⏳ time stop {stop_day}",
        "",
        f"📊 Fundamental {r['parts']['f']:.0f}/35 · Sektor {r['parts']['s']:.0f}/20 · "
        f"Teknikal {r['parts']['t']:.0f}/30 · Aliran uang {r['parts']['fl']:.0f}/15",
        f"🌍 Pasar: {reg['label']}",
        "<i>Not Financial Advice · paper trading dulu</i>",
    ]
    return "\n".join(lines)


def analysis_text(r, u, sig, cfg):
    d = r["detail"] or {}
    out = [f"🧾 <b>Kenapa {h(r['name'])}?</b>", "", "🧪 <b>Fundamental</b>"]
    out += [f"• {h(w)}" for w in r["why"]]
    out += ["", "🧭 <b>Sektor</b>"]
    sd = r.get("sector_det") or {}
    s = sd.get("stats")
    if r["sector"] and s:
        out.append(f"• {h(r['sector'])}: median {s['r7']:+.0%} (7 hari) / {s['r30']:+.0%} (30 hari) dari "
                   f"{s['n']} koin di HL, {s['breadth']:.0%} di atas EMA20")
    if sd.get("cg7") is not None:
        out.append(f"• Market cap sektor di CoinGecko {sd['cg7']:+.0%} dalam 7 hari")
    if not r["sector"]:
        out.append("• Sektor belum menonjol")
    stp = r["setup"]
    b = stp.get("base") or {}
    out += ["", "📈 <b>Teknikal</b>"]
    if b:
        out.append(f"• Dasar {b['weeks']} minggu (rentang {b['depth']:.0%}), level breakout {fp(b['level'])}")
    if stp.get("brk_t"):
        out.append(f"• Breakout {tgl(stp['brk_t'])} ({stp['brk_age']} hari lalu), volume "
                   f"{stp['brk_vol_mult']:.1f}x rata-rata, harga {stp['ext']:+.0%} dari level")
    t = r["trend"]
    out.append(f"• {'Di atas' if t['above_ema50'] else 'Di bawah'} EMA50 harian · tren mingguan "
               f"{'naik' if t['weekly_above_ema20'] else 'belum naik'}")
    if r["rel30"] is not None:
        out.append(f"• vs BTC: {r['rel30']:+.0%} (30 hari)" + (f", {r['rel90']:+.0%} (90 hari)"
                                                           if r["rel90"] is not None else ""))
    lv = r.get("levels") or {}
    if lv.get("resistance"):
        out.append(f"• Resistance mingguan terdekat {fp(lv['resistance'])}")
    out += ["", "💧 <b>Aliran uang</b>"] + [f"• {h(w)}" for w in r["fwhy"]]
    gp = r.get("goplus")
    out += ["", "🛡️ <b>Keamanan kontrak</b>"]
    if gp:
        out.append(f"• GoPlus ({h(gp['chain'])}): " + ("tidak ada tanda bahaya berat" if not gp["hard"] else "BAHAYA"))
    else:
        out.append("• Belum bisa dicek (bukan token EVM/Solana atau data tidak ada)")
    if r["warns"]:
        out += ["", "⚠️ <b>Perhatikan</b>"] + [f"• {h(w)}" for w in r["warns"]]
    if d.get("about"):
        out += ["", f"ℹ️ <i>{h(d['about'])}</i>"]
    links = [f"https://www.coingecko.com/en/coins/{r['cg_id']}"]
    if d.get("homepage"):
        links.append(d["homepage"])
    if d.get("twitter"):
        links.append(f"https://x.com/{d['twitter']}")
    out += ["🔗 " + " · ".join(h(x) for x in links)]
    out += ["", "🧠 <b>Disiplin</b>: beli dicicil, jangan tambah di bawah SL, jangan pakai leverage > 1x. "
                "Bot akan mengingatkan saat harga menyentuh cicilan, TP1/TP2/TP3, atau SL."]
    return "\n".join(out)


def chart(r, u, sig, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        return None
    rows = u["rows"][-170:]
    if len(rows) < 20:
        return None
    t0 = rows[0][0]
    xs = lambda t: (t - t0) / DAY_MS
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=110)
    fig.patch.set_facecolor("#0b0b0f")
    ax.set_facecolor("#0b0b0f")
    for i, (t, o, hi, lo, c, v) in enumerate(rows):
        col = "#26a69a" if c >= o else "#ef5350"
        ax.vlines(i, lo, hi, color=col, linewidth=0.7)
        ax.add_patch(Rectangle((i - 0.35, min(o, c)), 0.7, max(abs(c - o), 1e-12), color=col))
    b = r["setup"].get("base")
    n = len(rows)
    right = n + 14
    if b:
        x0 = max(0, xs(b["start_t"]))
        x1 = max(x0 + 1, xs(b["end_t"]))
        ax.add_patch(Rectangle((x0, b["low"]), x1 - x0, b["level"] - b["low"], facecolor="#7b3fe4", alpha=0.16,
                               edgecolor="none"))
        ax.text(x0 + 1, b["low"], f" DASAR {b['weeks']} MINGGU", color="#d7c4ff", fontsize=7, va="bottom")
        ax.hlines(b["level"], x0, right, color="#f0f0f0", linestyles="dashed", linewidth=1.0)
        ax.text(x0 + 1, b["level"], " LEVEL BREAKOUT", color="#f0f0f0", fontsize=7, va="bottom")
    lv = r["levels"]
    for i, e in enumerate(lv["entries"]):
        ax.hlines(e, n - 1, right, color="#f5c542", linewidth=1.0, alpha=0.9)
        ax.text(right + 0.5, e, f"BELI {i + 1} {fp(e)}", color="#f5c542", fontsize=7, va="center")
    ax.hlines(lv["sl"], n - 1, right, color="#ef5350", linewidth=1.2)
    ax.text(right + 0.5, lv["sl"], f"SL {fp(lv['sl'])}", color="#ef5350", fontsize=8, va="center")
    for i, tp in enumerate(lv["tps"]):
        ax.hlines(tp, n - 1, right, color="#26a69a", linewidth=1.1)
        ax.text(right + 0.5, tp, f"TP{i + 1} {fp(tp)}", color="#26a69a", fontsize=8, va="center")
    ax.set_xlim(-1, right + 16)
    ax.set_title(f"{r['name']} · Daily · EXPLORER · Grade {r['grade']} · Skor {r['score']:.0f}", color="white",
                 fontsize=12)
    ax.text(0.5, 0.95, "Not Financial Advice", transform=ax.transAxes, color="#ff6b6b", fontsize=7, ha="center")
    ax.tick_params(colors="#888888", labelsize=7)
    ax.set_xticks([])
    for spn in ax.spines.values():
        spn.set_color("#222")
    ax.yaxis.tick_right()
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


# =============================================================================
# Cek ulang alasan beli (tiap scan harian)
# =============================================================================
def thesis_check(s, r, u, sec, cfg, notifier):
    reasons = []
    if u is None:
        return                                       # ditangani monitor (delist)
    if r is not None:                                # r None = keluar saringan (mis. MC sudah > $300 jt) → wajar
        if r["score"] < 40:
            reasons.append(("score", f"skor turun ke {r['score']:.0f}/100 (awal {s['score']:.0f})"))
        if r["goplus"] and r["goplus"]["hard"]:
            reasons.append(("goplus", "kontrak kini ditandai berbahaya: " + "; ".join(r["goplus"]["hard"])))
        for w in r["warns"]:
            if w.startswith("TVL turun"):
                reasons.append(("tvl", w))
    ss = sec.get(s.get("sector") or "")
    if ss and ss["breadth"] < 0.3 and ss["r7"] < -0.05:
        reasons.append(("sector", f"sektor {s['sector']} mendingin (median 7 hari {ss['r7']:+.0%}, "
                                  f"hanya {ss['breadth']:.0%} koin di atas EMA20)"))
    for key, txt in reasons:
        if s["alerts"].get(f"thesis_{key}"):
            continue
        s["alerts"][f"thesis_{key}"] = now_ms()
        notifier.text(f"⚠️ <b>{h(s['name'])}: alasan beli melemah</b>\n• {h(txt)}\n"
                      f"Pertimbangkan keluar lebih awal atau perketat SL. Keputusan di kamu.", reply_to=s.get("msg_id"))


# =============================================================================
# PEMANTAUAN 15 MENIT
# =============================================================================
def monitor(cfg, st, hist, notifier):
    ms = now_ms()
    hl = D.Hyperliquid(cfg["request_pause"])
    try:
        perps, spots = hl.perps(), hl.spots()
    except Exception as ex:
        print(f"[monitor] Hyperliquid gagal: {ex}")
        return
    uni = build_universe(perps, spots, {**cfg, "min_hl_spot_volume_usd": 0})   # jangan anggap delist krn volume sepi
    actives = [s for s in st["signals"].values() if s["status"] == "active"]
    print(f"=== MONITOR {wib(ms):%Y-%m-%d %H:%M} WIB · {len(actives)} posisi aktif · "
          f"{len(st.get('watch', {}))} watchlist ===")
    for s in actives:
        u = uni.get(s["key"])
        if u is None:
            # delist dari HL (perp & spot) → tutup
            p = perps.get(s["key"])
            px = p["mark"] if p else s.get("last_px") or avg_entry(s)
            notifier.text(f"🚨 <b>{h(s['name'])} tidak lagi tersedia di Hyperliquid</b> (delist). "
                          f"Posisi ditutup di {fp(px)}. Cek app HL sekarang!", reply_to=s.get("msg_id"))
            close_signal(s, px, ms, "DELIST", st, cfg, hist)
            continue
        try:
            start = max(s["last_check"], ms - 3 * DAY_MS)
            bars = hl.candles(s["candle_coin"], "15m", start - 15 * 60_000, ms)
        except Exception as ex:
            print(f"[monitor] candle {s['key']} gagal: {ex}")
            continue
        for b in bars:
            if b[0] + 15 * 60_000 <= s["last_check"] - 1:     # bar yang sudah diproses
                continue
            step(s, b, cfg, st, hist, notifier)
            if s["status"] != "active":
                break
        if s["status"] == "active":
            s["last_check"] = bars[-1][0] + 15 * 60_000 if bars else s["last_check"]
            s["last_px"] = bars[-1][4] if bars else s.get("last_px")
            weekly_trail(s, hl, cfg, ms, notifier)
            time_rules(s, cfg, ms, st, hist, notifier)

    # Watchlist & lonjakan volume/OI
    oi_snap = st.setdefault("oi_snap", {})
    keys = set(st.get("watch", {})) | {s["key"] for s in st["signals"].values() if s["status"] == "active"}
    for k in keys:
        u = uni.get(k)
        if not u:
            continue
        px = u["perp"]["mark"] if u["perp"] else u["spot"]["mark"]
        w = st.get("watch", {}).get(k)
        day = today_wib(ms)
        if w:
            al = w.setdefault("alerted", {})
            if px > w["level"] * (1 + cfg["breakout_buffer"]) and al.get("brk") != day:
                al["brk"] = day
                notifier.text(f"⚡ <b>{h(w['name'])} sedang menembus level {fp(w['level'])}</b> (harga {fp(px)}, "
                              f"skor terakhir {w['score']:.0f}).\nBelum sinyal beli: tunggu close harian (07:00 WIB) "
                              f"di atas level. Kalau terkonfirmasi & lolos penilaian, bot kirim SIAP BELI.")
            vol30 = w.get("vol30")
            vday = u["perp"]["vol_usd"] if u["perp"] else u["spot"]["vol_usd"]
            if vol30 and vday >= cfg["vol_spike_alert"] * vol30 and al.get("vol") != day:
                al["vol"] = day
                notifier.text(f"📢 <b>{h(w['name'])}</b>: volume 24 jam {money(vday)} = {vday / vol30:.1f}x "
                              f"rata-rata harian. Cek apakah ada berita (bisa juga pump sesaat).")
        if u["perp"]:
            hist_k = oi_snap.setdefault(k, [])
            if not hist_k or ms - hist_k[-1][0] >= 55 * 60_000:
                hist_k.append([ms, round(u["perp"]["oi_usd"])])
            oi_snap[k] = hist_k = [x for x in hist_k if ms - x[0] <= 30 * 3_600_000]
            old = [x for x in hist_k if ms - x[0] >= 22 * 3_600_000]
            if old and old[0][1] > 0:
                chg = u["perp"]["oi_usd"] / old[0][1] - 1
                tag = f"oi_{day}"
                store = (w or {}).setdefault("alerted", {}) if w else st.setdefault("oi_alerts", {}).setdefault(k, {})
                if chg >= cfg["oi_spike_alert"] and not store.get(tag):
                    store[tag] = 1
                    name = (w or {}).get("name") or u["name"]
                    notifier.text(f"📈 <b>{h(name)}</b>: open interest naik {chg:+.0%} dalam ± 24 jam "
                                  f"(sekarang {money(u['perp']['oi_usd'])}). Uang baru masuk, cek arah harga.")
    for k in list(oi_snap):
        if k not in keys:
            del oi_snap[k]
    st["last_monitor_ms"] = ms


def step(s, b, cfg, st, hist, notifier):
    """Proses 1 candle 15 menit untuk 1 sinyal (aturan di analysis.trade_step) → kirim pengingat ke Telegram."""
    reply = s.get("msg_id")
    sp = cfg["tp_sell_pct"]
    for ev in an.trade_step(s, b, cfg):
        if ev[0] == "fill":
            notifier.text(f"🔔 <b>{h(s['name'])}</b>: harga menyentuh cicilan {ev[1] + 1} di {fp(ev[2])}. "
                          f"Rata-rata beli kini ≈ {fp(avg_entry(s))}.", reply_to=reply)
        elif ev[0] == "near_sl":
            notifier.text(f"⚠️ <b>{h(s['name'])} mendekati SL</b>: harga {fp(ev[1])}, SL {fp(ev[2])}. "
                          f"Kalau tembus, jual — jangan averaging di bawah SL.", reply_to=reply)
        elif ev[0] == "tp":
            i = ev[1]
            extra = "\nCicilan yang belum terisi dibatalkan (jangan dikejar)." if ev[4] else ""
            notifier.text(f"🎯 <b>{h(s['name'])} TP{i + 1} kena</b> di {fp(ev[2])} → jual {sp[i]}% posisi.\n"
                          f"🔁 SL dinaikkan ke {fp(ev[3])} ({'harga beli' if i == 0 else 'TP1'}).{extra}",
                          reply_to=reply)
        elif ev[0] == "close":
            kind, px = ev[1], ev[2]
            close_signal(s, px, b[0], kind, st, cfg, hist)
            msg = {"SL": f"❌ <b>SL kena</b> di {fp(px)} → jual semua sisa posisi.",
                   "BE": f"➖ Harga kembali ke harga beli ({fp(px)}), SL sudah di modal → sisa posisi keluar impas.",
                   "TRAIL": f"🏁 Trailing stop kena di {fp(px)} → sisa posisi keluar dengan untung.",
                   "TP3": f"🎯🎯🎯 <b>TP3 kena</b> di {fp(px)} → jual sisa {sp[2]}%. Selesai!"}[kind]
            notifier.text(f"<b>{h(s['name'])}</b>: {msg}\n{result_line(s)}", reply_to=reply)
            return


def weekly_trail(s, hl, cfg, ms, notifier):
    """Setelah TP1: tiap minggu baru, SL naik ke low terendah 2 candle mingguan terakhir (jika lebih tinggi)."""
    if not s["tp_hit"][0] or s["status"] != "active":
        return
    wk_key = (ms - an.MONDAY_OFFSET) // an.WEEK_MS
    if s.get("trail_wk") == wk_key:
        return
    try:
        rows = hl.candles(s["candle_coin"], "1d", ms - 30 * DAY_MS, ms)
    except Exception:
        return
    s["trail_wk"] = wk_key
    lvl = an.trail_level(rows, s)
    if lvl:
        old, s["sl"] = s["sl"], lvl
        notifier.text(f"🔁 <b>{h(s['name'])}</b>: trailing mingguan → SL naik dari {fp(old)} ke <b>{fp(lvl)}</b> "
                      f"(low 2 minggu terakhir).", reply_to=s.get("msg_id"))


def time_rules(s, cfg, ms, st, hist, notifier):
    days = (ms - s["created_t"]) / DAY_MS
    px = s.get("last_px") or avg_entry(s)
    rule = an.time_rule(s, days, px, cfg)
    if not rule:
        return
    close_signal(s, px, ms, rule, st, cfg, hist)
    if rule == "TIME":
        msg = (f"⏳ <b>{h(s['name'])}: time stop</b> — sudah {days:.0f} hari belum ke TP1. "
               f"Saran: jual di sekitar {fp(px)} dan pindahkan modal ke peluang lain.")
    else:
        msg = f"📆 <b>{h(s['name'])}</b>: sudah {days:.0f} hari (batas holding). Saran: jual sisa posisi di sekitar {fp(px)}."
    notifier.text(msg + "\n" + result_line(s), reply_to=s.get("msg_id"))


def close_signal(s, px, t, result, st, cfg, hist):
    ret = an.settle(s, px)
    avg = avg_entry(s)
    risk = (avg - s["sl0"]) / avg if avg > s["sl0"] else None      # risiko nyata dari harga beli rata-rata
    s.update(status="closed", closed_t=t, result=result, exit_px=px, ret=ret, r=ret / risk if risk else None)
    btc_now = None
    try:
        btc_now = D.Hyperliquid(0).perps()["BTC"]["mark"]
    except Exception:
        pass
    s["btc_ret"] = (btc_now / s["btc_open"] - 1) if btc_now and s.get("btc_open") else None
    st.setdefault("closed_at", {})[s["key"]] = t
    journal_add(s)


def result_line(s):
    if s.get("ret") is None:
        return ""
    b = f" · BTC di periode sama {s['btc_ret']:+.1%}" if s.get("btc_ret") is not None else ""
    r = f" ({s['r']:+.2f}R)" if s.get("r") is not None else ""
    return f"📒 Hasil: <b>{s['ret']:+.1%}</b>{r}{b}"


def journal_add(s):
    os.makedirs(STATE_DIR, exist_ok=True)
    new = not os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=JOURNAL_COLS)
        if new:
            w.writeheader()
        w.writerow(dict(
            id=s["id"], coin=s["name"], grade=s["grade"], score=s["score"], sektor=s.get("sector") or "",
            setup=s["setup"], dibuat_wib=f"{wib(s['created_t']):%Y-%m-%d %H:%M}",
            ditutup_wib=f"{wib(s['closed_t']):%Y-%m-%d %H:%M}", hari=f"{(s['closed_t'] - s['created_t']) / DAY_MS:.1f}",
            cicilan_terisi=sum(s["filled"]), harga_rata2=fp(avg_entry(s)), sl_awal=fp(s["sl0"]),
            tp1=fp(s["tps"][0]), tp2=fp(s["tps"][1]), tp3=fp(s["tps"][2]),
            keluar=" | ".join(f"{p}%@{fp(x)}" for p, x in s["sold"]), hasil_pct=f"{s['ret'] * 100:.2f}",
            hasil_r=f"{s['r']:.2f}" if s.get("r") is not None else "",
            btc_pct=f"{s['btc_ret'] * 100:.2f}" if s.get("btc_ret") is not None else "", hasil=s["result"]))


def journal_rows():
    try:
        with open(JOURNAL) as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


# =============================================================================
# LAPORAN
# =============================================================================
def market_lines(ctx):
    reg = ctx["reg"]
    out = [f"🌍 <b>Kondisi pasar: {reg['label']}</b>"]
    btc = ctx["btc"]
    if btc and btc["rows"]:
        px = btc["rows"][-1][4]
        ma = reg.get("btc_ma50")
        out.append(f"• BTC {fp(px)}" + (f" · MA50 {fp(ma)}" if ma else "")
                   + (f" · MA200 {fp(reg['btc_ma200'])}" if reg.get("btc_ma200") else ""))
    for txt, ok in reg["items"]:
        out.append(f"• {'✅' if ok else '❌'} {h(txt)}")
    v, cls, v7 = ctx["fng"]
    if v is not None:
        out.append(f"• Fear & Greed {v} ({h(cls)}), seminggu lalu {v7}")
    if reg["riskoff"]:
        out.append("⚠️ Risk-off: skor dipotong 15% dan SIAP BELI butuh skor ≥ 75. Utamakan cadangan stablecoin.")
    return out


def sector_lines(ctx, top=5):
    sec = ctx["sec"]
    btc_r7 = 0.0
    rows = sorted(sec.items(), key=lambda kv: kv[1]["r7"] + kv[1]["r30"] / 3, reverse=True)
    out = ["🧭 <b>Peta sektor</b> (median koin di HL, 7h / 30h)"]
    for name, s in rows[:top]:
        tag = " 🆕" if name in ctx["new_cats"] else ""
        cg = ctx["cat_chg"].get(name)
        out.append(f"🔥 {h(name)}{tag}: {s['r7']:+.0%} / {s['r30']:+.0%} · {s['breadth']:.0%} di atas EMA20"
                   + (f" · MC sektor {cg:+.0%}" if cg is not None else ""))
    cold = [x for x in rows[::-1][:3] if x not in rows[:top]]
    for name, s in cold:
        out.append(f"🧊 {h(name)}: {s['r7']:+.0%} / {s['r30']:+.0%} · {s['breadth']:.0%} di atas EMA20")
    del btc_r7
    return out


def ranking_lines(ctx, n):
    out = [f"🏆 <b>Top {n} Explorer</b> (dari {ctx['cand']} kandidat MC kecil di HL)"]
    st_icon = {"ready": "🟢 SIAP", "watch": "👀 Pantau", None: "⚪ belum"}
    for i, r in enumerate(ctx["results"][:n], 1):
        extra = f" ({h(r['blocked'])})" if r.get("blocked") else ""
        out.append(f"{i}. <b>{h(r['name'])}</b> {r['score']:.0f} {r['grade']} · {st_icon[r['status']]}{extra} · "
                   f"{h(r['sector'] or '-')} · MC {money(r['mcap'])} · {SETUP_TXT[r['setup']['state']]}")
    if not ctx["results"]:
        out.append("Belum ada koin yang lolos penilaian.")
    return out


def positions_lines(st):
    act = [s for s in st["signals"].values() if s["status"] == "active"]
    out = [f"💼 <b>Posisi aktif ({len(act)})</b>"]
    for s in act:
        px = s.get("last_px") or s["entries"][0]
        avg = avg_entry(s)
        tp_next = next((f"TP{i + 1} {fp(tp)}" for i, tp in enumerate(s["tps"]) if not s["tp_hit"][i]), "-")
        out.append(f"• {h(s['name'])}: {(px / avg - 1):+.1%} · SL {fp(s['sl'])} · berikutnya {tp_next} · "
                   f"{(now_ms() - s['created_t']) / DAY_MS:.0f} hari")
    if not act:
        out.append("• Belum ada")
    return out


def perf_lines(ms):
    rows = journal_rows()
    out = ["📈 <b>Rekam jejak (paper trading)</b>"]
    if not rows:
        return out + ["• Belum ada posisi yang selesai"]

    def stat(rs, label):
        rets = [float(r["hasil_pct"]) for r in rs]
        btcs = [float(r["btc_pct"]) for r in rs if r.get("btc_pct")]
        wins = sum(1 for x in rets if x > 0)
        txt = (f"• {label}: {len(rs)} posisi · menang {wins}/{len(rs)} · rata-rata {stats.mean(rets):+.1f}%")
        if btcs:
            txt += f" · hold BTC rata-rata {stats.mean(btcs):+.1f}%"
            txt += " ✅ lebih baik" if stats.mean(rets) > stats.mean(btcs) else " ❌ kalah dari BTC"
        return txt

    week = [r for r in rows if r["ditutup_wib"] >= f"{wib(ms - 7 * DAY_MS):%Y-%m-%d %H:%M}"]
    if week:
        out.append(stat(week, "7 hari terakhir"))
    out.append(stat(rows, "Semua"))
    return out


def portfolio_lines(cfg):
    return ["🧠 <b>Aturan portofolio</b>",
            f"• Maks {cfg['max_active_signals']} posisi Explorer, maks {cfg['max_per_sector']} per sektor, "
            f"porsi 2–5% per koin",
            f"• Total semua koin (Inti + Explorer) maks 6–8 · sisakan {cfg['stable_reserve_pct']} stablecoin",
            "• Rencana keluar (SL, TP, time stop) sudah ditentukan SEBELUM beli · bot hanya sinyal, keputusan di kamu"]


def weekly_report(ctx, st, cfg, ms, notifier):
    d = wib(ms)
    parts = [f"📅 <b>LAPORAN MINGGUAN EXPLORER</b> · {HARI[d.weekday()]}, {tgl(ms)}", ""]
    parts += market_lines(ctx) + [""] + sector_lines(ctx) + [""] + ranking_lines(ctx, cfg["watchlist_size"])
    parts += [""] + positions_lines(st) + [""] + perf_lines(ms) + [""] + portfolio_lines(cfg)
    parts += ["", "<i>Not Financial Advice</i>"]
    notifier.text("\n".join(parts))
    st["last_weekly"] = today_wib(ms)


def daily_update(ctx, st, cfg, ms, notifier):
    d = wib(ms)
    parts = [f"🗓️ <b>Update harian Explorer</b> · {HARI[d.weekday()]}, {tgl(ms)}"]
    parts += [market_lines(ctx)[0]]
    if ctx["sent"]:
        parts.append(f"🟢 Sinyal baru: {', '.join(h(r['name']) for r in ctx['sent'])} (lihat pesan di atas)")
    else:
        parts.append("🟢 Tidak ada sinyal SIAP BELI baru hari ini")
    watch = [r for r in ctx["results"] if r["status"] == "watch"][:5]
    if watch:
        parts.append("👀 Pantau: " + " · ".join(f"{h(r['name'])} {r['score']:.0f} "
                                               f"({SETUP_TXT[r['setup']['state']].lower()})" for r in watch))
    act = [s for s in st["signals"].values() if s["status"] == "active"]
    if act:
        parts.append("💼 Aktif: " + " · ".join(
            f"{h(s['name'])} {((s.get('last_px') or s['entries'][0]) / avg_entry(s) - 1):+.0%}" for s in act))
    notifier.text("\n".join(parts))


# =============================================================================
# MAIN
# =============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="auto", choices=["auto", "scan", "monitor", "report"])
    ap.add_argument("--no-telegram", action="store_true")
    a = ap.parse_args()
    cfg = CONFIG
    notifier = Notifier(not a.no_telegram)
    if not notifier.enabled:
        print("(Telegram nonaktif: hasil hanya dicetak di layar)")
    st = load(STATE_FILE, {})
    st.setdefault("signals", {})
    hist = load(HIST_FILE, {})
    cache = load(CACHE_FILE, {})
    ms = now_ms()
    try:
        if a.mode in ("auto", "monitor"):
            monitor(cfg, st, hist, notifier)
        # scan harian = run pertama SETELAH jam 07:00 WIB (candle harian baru close), walau sudah ada scan manual
        # sebelum jam 07:00 di tanggal yang sama
        d = wib(ms)
        scan_time = int(d.replace(hour=cfg["scan_hour_wib"], minute=0, second=0, microsecond=0).timestamp() * 1000)
        due = ms >= scan_time and st.get("last_scan_ms", 0) < scan_time
        if a.mode in ("scan", "report") or (a.mode == "auto" and due):
            scan(cfg, st, hist, cache, notifier, force_report=a.mode == "report")
    finally:
        # bersihkan sinyal lama yang sudah ditutup (> 120 hari) dari state; jurnal tetap lengkap
        for sid in [k for k, s in st["signals"].items()
                    if s["status"] == "closed" and ms - s.get("closed_t", ms) > 120 * DAY_MS]:
            del st["signals"][sid]
        save(STATE_FILE, st)
        save(HIST_FILE, hist)
        save(CACHE_FILE, cache)


if __name__ == "__main__":
    main()
