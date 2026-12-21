"""
SUMBER DATA bot Explorer. Semuanya data pasar PUBLIK (tanpa login, tanpa wallet):
- Hyperliquid  : daftar koin spot & perp, harga, candle, funding, open interest
- CoinGecko    : market cap, FDV, supply, kategori (sektor), link proyek, jumlah exchange
- DefiLlama    : TVL, fee & pendapatan protokol, total stablecoin
- GitHub       : aktivitas developer (jumlah commit)
- GoPlus       : keamanan kontrak token (honeypot, mint tersembunyi, dll)
- Binance      : porsi taker-buy (pembelian agresif) dari data publik data-api.binance.vision
- alternative.me: Fear & Greed Index
"""
from __future__ import annotations

import datetime as dt
import os
import time

import requests

HL_API = "https://api.hyperliquid.xyz/info"
CG_API = "https://api.coingecko.com/api/v3"
LLAMA_API = "https://api.llama.fi"
STABLES_API = "https://stablecoins.llama.fi/stablecoincharts/all"
GOPLUS_API = "https://api.gopluslabs.io/api/v1"
BINANCE_API = "https://data-api.binance.vision/api/v3/klines"
GITHUB_API = "https://api.github.com"
FNG_API = "https://api.alternative.me/fng/?limit=30"

DAY_MS = 86_400_000
UA = {"User-Agent": "explorer-bot/1.0"}


def _get(session, url, params=None, headers=None, retries=3, timeout=30, wait_429=20):
    """GET dengan retry. Mengembalikan JSON atau None (tidak pernah melempar error)."""
    for attempt in range(retries):
        try:
            r = session.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 429:
                time.sleep(wait_429 * (attempt + 1))
                continue
            if r.status_code >= 500:
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code != 200:
                return None
            return r.json()
        except (requests.RequestException, ValueError):
            time.sleep(3 * (attempt + 1))
    return None


# =============================================================================
# HYPERLIQUID
# =============================================================================
class Hyperliquid:
    def __init__(self, pause=0.35):
        self.pause = pause
        self.s = requests.Session()
        self.s.headers.update(UA)

    def post(self, payload, retries=4):
        for attempt in range(retries):
            try:
                r = self.s.post(HL_API, json=payload, timeout=30)
                if r.status_code == 429:
                    time.sleep(5 * (attempt + 1))
                    continue
                r.raise_for_status()
                time.sleep(self.pause)
                return r.json()
            except (requests.RequestException, ValueError):
                if attempt == retries - 1:
                    raise
                time.sleep(2 * (attempt + 1))
        raise RuntimeError("Rate limit Hyperliquid")

    def perps(self):
        """Semua perp (dex utama). Koin yang sudah delist ditandai delisted=True."""
        meta, ctxs = self.post({"type": "metaAndAssetCtxs"})
        out = {}
        for a, c in zip(meta["universe"], ctxs):
            mark = float(c.get("markPx") or c.get("oraclePx") or 0)
            out[a["name"]] = dict(
                coin=a["name"], delisted=bool(a.get("isDelisted")), max_lev=int(a.get("maxLeverage", 1)),
                only_isolated=bool(a.get("onlyIsolated")), mark=mark,
                prev_day=float(c.get("prevDayPx") or 0), funding=float(c.get("funding") or 0),
                oi_usd=float(c.get("openInterest") or 0) * mark, vol_usd=float(c.get("dayNtlVlm") or 0),
            )
        return out

    def spots(self):
        """
        Pasar spot HL. Untuk tiap TOKEN diambil pasangan (pair) dengan volume terbesar.
        Hasil: {nama_token: dict(token, full_name, pair, mark, vol_usd, quote)}
        """
        meta, ctxs = self.post({"type": "spotMetaAndAssetCtxs"})
        toks = {t["index"]: t for t in meta["tokens"]}
        cx = {c.get("coin"): c for c in ctxs}
        out = {}
        for u in meta["universe"]:
            c = cx.get(u["name"])
            if not c:
                continue
            b, q = u["tokens"]
            base, quote = toks.get(b), toks.get(q)
            if not base or not quote or quote["name"] not in ("USDC", "USDT0", "USDH", "USDE"):
                continue
            row = dict(token=base["name"], full_name=base.get("fullName") or "", pair=u["name"],
                       quote=quote["name"], mark=float(c.get("markPx") or c.get("midPx") or 0),
                       vol_usd=float(c.get("dayNtlVlm") or 0))
            if row["mark"] <= 0:
                continue
            old = out.get(base["name"])
            if old is None or row["vol_usd"] > old["vol_usd"]:
                out[base["name"]] = row
        return out

    def candles(self, coin, interval, start_ms, end_ms=None):
        """Candle yang SUDAH close. coin = nama perp (mis. 'PENDLE') atau pair spot (mis. '@107')."""
        end = end_ms or int(time.time() * 1000)
        data = self.post({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": interval, "startTime": int(start_ms), "endTime": int(end)}})
        rows = {}
        for d in data or []:
            if int(d["T"]) < end:
                rows[int(d["t"])] = (int(d["t"]), float(d["o"]), float(d["h"]), float(d["l"]),
                                     float(d["c"]), float(d["v"]))
        return [rows[k] for k in sorted(rows)]

    def mids(self):
        """Harga tengah semua koin (perp: 'BTC', spot: '@107', 'PURR/USDC')."""
        return {k: float(v) for k, v in (self.post({"type": "allMids"}) or {}).items()}


# =============================================================================
# COINGECKO (gratis; API key "Demo" opsional tapi disarankan → lebih cepat & stabil)
# =============================================================================
class CoinGecko:
    def __init__(self):
        self.key = os.getenv("COINGECKO_API_KEY", "").strip()
        self.s = requests.Session()
        self.s.headers.update(UA)
        if self.key:
            self.s.headers["x-cg-demo-api-key"] = self.key
        self.pause = 2.2 if self.key else 7.0     # batas: Demo ± 30/menit, tanpa key jauh lebih rendah
        self.calls = 0
        self.hits_429 = 0
        self.limited = False

    def get(self, path, params=None):
        """GET ke CoinGecko. Kena batas (429) 2x berturut-turut → self.limited=True (panggilan opsional dihentikan)."""
        for attempt in range(3):
            self.calls += 1
            try:
                r = self.s.get(f"{CG_API}{path}", params=params, timeout=30)
            except requests.RequestException:
                time.sleep(5)
                continue
            if r.status_code == 429:
                self.hits_429 += 1
                if attempt >= 1:
                    self.limited = True
                    return None
                time.sleep(35 if self.key else 30)
                continue
            time.sleep(self.pause)
            if r.status_code != 200:
                return None
            try:
                return r.json()
            except ValueError:
                return None
        return None

    def coin_list(self):
        return self.get("/coins/list") or []

    def markets_by_ids(self, ids):
        out = []
        ids = list(dict.fromkeys(ids))
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            d = self.get("/coins/markets", dict(vs_currency="usd", ids=",".join(chunk), per_page=250, page=1,
                                                price_change_percentage="7d,30d"))
            out.extend(d or [])
        return out

    def categories(self):
        return self.get("/coins/categories") or []

    def global_data(self):
        d = self.get("/global")
        return (d or {}).get("data") or {}

    def detail(self, cid):
        d = self.get(f"/coins/{cid}", dict(localization="false", tickers="true", market_data="false",
                                           community_data="false", developer_data="false", sparkline="false"))
        if not d or "id" not in d:
            return None
        links = d.get("links") or {}
        tickers = d.get("tickers") or []
        exch = sorted({(t.get("market") or {}).get("identifier", "") for t in tickers
                       if not t.get("is_anomaly") and not t.get("is_stale")} - {""})
        desc = ((d.get("description") or {}).get("en") or "").strip().replace("\r", " ").replace("\n", " ")
        first = desc.split(". ")[0][:220] + ("." if desc else "")
        return dict(
            id=d["id"], name=d.get("name"), symbol=(d.get("symbol") or "").upper(),
            categories=[c for c in (d.get("categories") or []) if c],
            homepage=next((u for u in links.get("homepage") or [] if u), ""),
            twitter=links.get("twitter_screen_name") or "",
            github=[u for u in ((links.get("repos_url") or {}).get("github") or []) if u],
            platforms={k: v for k, v in (d.get("platforms") or {}).items() if k and v},
            exchanges=exch, n_tickers=len(tickers), about=first if desc else "",
            fetched=int(time.time()),
        )


# =============================================================================
# DEFILLAMA
# =============================================================================
class DefiLlama:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(UA)

    def tvl_by_gecko(self):
        """{gecko_id: dict(tvl, tvl_7d, tvl_30d, category, n)} — dijumlah untuk semua protokol 1 token."""
        d = _get(self.s, f"{LLAMA_API}/lite/protocols2", timeout=90)
        if not d:
            return {}, {}
        parents = {p["id"]: p.get("gecko_id") for p in d.get("parentProtocols") or []}
        out, id2g = {}, {}
        for p in d.get("protocols") or []:
            g = p.get("geckoId") or parents.get(p.get("parentProtocol"))
            if not g:
                continue
            id2g[str(p.get("defillamaId"))] = g
            if p.get("parentProtocol"):
                id2g[p["parentProtocol"]] = g
            tvl = p.get("tvl") or 0
            row = out.setdefault(g, dict(tvl=0.0, tvl_7d=0.0, tvl_30d=0.0, category=p.get("category"), n=0))
            row["tvl"] += tvl or 0
            row["tvl_7d"] += p.get("tvlPrevWeek") or 0
            row["tvl_30d"] += p.get("tvlPrevMonth") or 0
            row["n"] += 1
        for pid, g in parents.items():
            if g:
                id2g[pid] = g
        return out, id2g

    def fees_by_gecko(self, id2g, data_type="dailyFees"):
        """{gecko_id: dict(d30, prev30, d7, prev7)} dari ringkasan fee/pendapatan DefiLlama."""
        d = _get(self.s, f"{LLAMA_API}/overview/fees", params=dict(
            excludeTotalDataChart="true", excludeTotalDataChartBreakdown="true", dataType=data_type), timeout=90)
        out = {}
        for p in (d or {}).get("protocols") or []:
            g = id2g.get(str(p.get("defillamaId"))) or id2g.get(p.get("parentProtocol") or "")
            if not g:
                continue
            row = out.setdefault(g, dict(d30=0.0, prev30=0.0, d7=0.0, prev7=0.0))
            row["d30"] += p.get("total30d") or 0
            row["prev30"] += p.get("total60dto30d") or 0
            row["d7"] += p.get("total7d") or 0
            row["prev7"] += p.get("total14dto7d") or 0
        return out

    def stablecoins(self):
        """Total stablecoin beredar (USD): (sekarang, 30 hari lalu)."""
        d = _get(self.s, STABLES_API, timeout=60)
        if not d or len(d) < 31:
            return None, None
        val = lambda x: float((x.get("totalCirculatingUSD") or {}).get("peggedUSD") or 0)
        return val(d[-1]), val(d[-31])


# =============================================================================
# GOPLUS (keamanan kontrak)
# =============================================================================
GOPLUS_CHAINS = {
    "ethereum": "1", "binance-smart-chain": "56", "base": "8453", "arbitrum-one": "42161",
    "polygon-pos": "137", "optimistic-ethereum": "10", "avalanche": "43114", "linea": "59144",
    "sonic": "146", "berachain": "80094", "mantle": "5000", "zksync": "324", "scroll": "534352",
    "blast": "81457", "hyperevm": "999",
}


class GoPlus:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(UA)

    def check(self, platforms):
        """
        Cek kontrak token di chain pertama yang didukung. Hasil dict(chain, hard=[...], warn=[...]) atau None.
        hard = tanda bahaya berat (koin DIBUANG), warn = peringatan.
        """
        if not platforms:
            return None
        order = [p for p in GOPLUS_CHAINS if p in platforms] + (["solana"] if "solana" in platforms else [])
        for plat in order[:2]:
            addr = platforms[plat]
            if plat == "solana":
                d = _get(self.s, f"{GOPLUS_API}/solana/token_security", params={"contract_addresses": addr})
            else:
                d = _get(self.s, f"{GOPLUS_API}/token_security/{GOPLUS_CHAINS[plat]}",
                         params={"contract_addresses": addr})
            time.sleep(1.0)
            res = ((d or {}).get("result") or {})
            r = res.get(addr) or res.get(addr.lower()) or (next(iter(res.values())) if res else None)
            if not r:
                continue
            return dict(chain=plat, **self._judge(r, plat))
        return None

    @staticmethod
    def _judge(r, plat):
        hard, warn = [], []
        flag = lambda k: str(r.get(k, "0")) == "1"
        if plat == "solana":
            st = lambda k: str(((r.get(k) or {}).get("status")) or "0") == "1"
            if st("balance_mutable_authority"):
                hard.append("saldo holder bisa diubah pemilik kontrak")
            if st("freezable"):
                warn.append("token bisa dibekukan (freeze authority)")
            if st("mintable"):
                warn.append("supply masih bisa dicetak (mint authority aktif)")
            if st("closable"):
                warn.append("akun token bisa ditutup pemilik")
            if st("transfer_fee_upgradable") or st("transfer_hook_upgradable"):
                warn.append("biaya/aturan transfer bisa diubah")
            holders = r.get("holders") or []
        else:
            if flag("is_honeypot") or flag("cannot_sell_all") or flag("cannot_buy"):
                hard.append("honeypot / tidak bisa dijual")
            if flag("owner_change_balance"):
                hard.append("pemilik bisa mengubah saldo holder")
            if flag("hidden_owner"):
                hard.append("ada pemilik tersembunyi")
            if flag("selfdestruct"):
                hard.append("kontrak bisa dihancurkan (selfdestruct)")
            if flag("can_take_back_ownership"):
                warn.append("kepemilikan kontrak bisa diambil kembali")
            try:
                if max(float(r.get("sell_tax") or 0), float(r.get("buy_tax") or 0)) > 0.10:
                    hard.append("pajak jual/beli > 10%")
            except ValueError:
                pass
            if flag("transfer_pausable"):
                warn.append("transfer bisa dihentikan pemilik")
            if flag("is_blacklisted"):
                warn.append("ada fungsi blacklist")
            if flag("slippage_modifiable"):
                warn.append("pajak bisa diubah pemilik")
            if flag("is_mintable"):
                warn.append("supply masih bisa dicetak (mint)")
            if flag("is_proxy"):
                warn.append("kontrak proxy (bisa di-upgrade)")
            holders = r.get("holders") or []
        # Konsentrasi: 10 holder teratas yang BUKAN kontrak & tidak terkunci
        try:
            top = sum(float(h.get("percent") or 0) for h in holders[:10]
                      if not h.get("is_contract") and not h.get("is_locked"))
            if top > 1:      # beberapa respons memakai persen (0-100)
                top /= 100
        except (TypeError, ValueError):
            top = 0.0
        if top > 0.5:
            warn.append(f"10 dompet teratas memegang {top:.0%} supply")
        return dict(hard=hard, warn=warn, top10=round(top, 3))


# =============================================================================
# GITHUB (aktivitas developer)
# =============================================================================
class GitHub:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({**UA, "Accept": "application/vnd.github+json"})
        tok = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
        if tok:
            self.s.headers["Authorization"] = f"Bearer {tok}"
        self.calls = 0

    def _get(self, path, params=None):
        self.calls += 1
        try:
            r = self.s.get(f"{GITHUB_API}{path}", params=params, timeout=20)
        except requests.RequestException:
            return None, None
        if r.status_code != 200:
            return None, r.status_code
        try:
            return r.json(), 200
        except ValueError:
            return None, None

    def commits_90d(self, urls, max_repos=3):
        """Jumlah commit 90 hari terakhir (maks 100 per repo) di repo paling aktif. None = tidak bisa dicek."""
        repos = []
        for u in urls[:4]:
            parts = [p for p in u.replace("https://", "").replace("http://", "").split("/")[1:] if p]
            if not parts:
                continue
            if len(parts) >= 2:
                repos.append((parts[0], parts[1].replace(".git", ""), None))
            else:
                org = parts[0]
                data, code = self._get(f"/orgs/{org}/repos", dict(sort="pushed", per_page=6))
                if code == 404:
                    data, code = self._get(f"/users/{org}/repos", dict(sort="pushed", per_page=6))
                if code == 403:
                    return None              # rate limit habis → jangan dihukum
                for r in sorted(data or [], key=lambda x: x.get("pushed_at") or "", reverse=True):
                    if not r.get("fork") and not r.get("archived"):
                        repos.append((org, r["name"], r.get("pushed_at")))
        seen, total, checked = set(), 0, 0
        since = (dt.datetime.utcnow() - dt.timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for o, n, pushed in repos:
            if (o, n) in seen or checked >= max_repos:
                continue
            seen.add((o, n))
            if pushed and pushed < since:
                checked += 1
                continue
            data, code = self._get(f"/repos/{o}/{n}/commits", dict(since=since, per_page=100))
            if code == 403:
                return None if checked == 0 else total
            checked += 1
            total += len(data or [])
        return total if checked else (0 if urls else None)


# =============================================================================
# BINANCE (taker-buy), FEAR & GREED
# =============================================================================
def taker_buy_ratio(session, coin, days=7):
    """Porsi volume taker-buy 7 hari di Binance spot ({COIN}USDT). None jika tidak listing di Binance."""
    sym = coin[1:] if coin.startswith("k") and coin[1:].isupper() else coin
    d = _get(session, BINANCE_API, params=dict(symbol=f"{sym.upper()}USDT", interval="1d", limit=days + 1),
             retries=2, timeout=15)
    if not d or not isinstance(d, list) or len(d) < 3:
        return None
    rows = d[:-1]                                # buang candle hari ini (belum close)
    vol = sum(float(r[5]) for r in rows)
    buy = sum(float(r[9]) for r in rows)
    return buy / vol if vol > 0 else None


def fear_greed(session):
    d = _get(session, FNG_API, retries=2, timeout=15)
    try:
        rows = d["data"]
        return int(rows[0]["value"]), rows[0]["value_classification"], int(rows[min(6, len(rows) - 1)]["value"])
    except (TypeError, KeyError, IndexError, ValueError):
        return None, None, None
