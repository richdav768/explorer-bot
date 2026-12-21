"""
KONFIGURASI BOT EXPLORER (koin market cap kecil, holding 1 minggu – 1 bulan)
============================================================================
Semua aturan bisa diubah di sini tanpa menyentuh kode lain.
Penjelasan lengkap tiap aturan ada di STRATEGI.md.
"""

CONFIG = dict(
    # ---------------- Universe koin ----------------
    # Hanya koin yang bisa dibeli di app Hyperliquid (spot ATAU perp long 1x).
    mcap_min_usd=10e6,            # market cap minimal $10 juta
    mcap_max_usd=300e6,           # market cap maksimal $300 juta
    min_volume_usd=500e3,         # volume 24 jam (semua exchange, CoinGecko) minimal $500 ribu
    min_listing_days=90,          # minimal 90 candle harian di Hyperliquid (± 3 bulan)
    min_hl_perp_volume_usd=150e3, # volume perp HL 24 jam minimal (supaya bisa dibeli tanpa slippage besar)
    min_hl_spot_volume_usd=50e3,  # untuk koin yang HANYA ada di spot HL
    thin_oi_usd=1.0e6,            # OI perp < $1 juta = rawan dimanipulasi → peringatan + skor dikurangi
    thin_volume_usd=400e3,        # volume perp HL < $400 ribu → peringatan + skor dikurangi
    exclude_categories=[          # kategori CoinGecko yang BUKAN proyek (dibuang dari universe)
        "Stablecoins", "USD Stablecoin", "Tokenized Stock", "Tokenized Gold", "Tokenized Commodities",
        "Wrapped-Tokens", "Bridged-Tokens", "Liquid Staking Tokens", "Liquid Staking", "Fiat-backed Stablecoin",
        "Yield-Bearing Stablecoins", "xStocks Ecosystem", "Tokenized Assets",
    ],
    # Kategori CoinGecko yang terlalu umum / bukan "sektor" (tidak dipakai untuk menilai sektor)
    generic_category_words=[
        "Ecosystem", "Portfolio", "Index", "GMCI", "Made in", "Alleged SEC", "FTX Holdings", "HODLer",
        "Launchpool", "Launchpad", "Binance Alpha", "Coinbase 50", "Proof of Work", "Proof of Stake",
        "Native", "Holdings", "Airdropped", "Mineable", "Exchange-based", "Centralized Exchange",
        "Decentralized Finance (DeFi)", "Smart Contract Platform", "Layer 1 (L1)", "Meme", "Governance",
        "Delisted", "Seed Round", "Series A", "Series B", "Labs", "Capital", "Ventures", "Wallets",
        "Pantera", "Polychain", "a16z", "Paradigm", "Multicoin", "DWF", "Delphi", "Galaxy", "Animoca",
        "Dragonfly", "Coinbase Ventures", "YZi", "Binance Labs", "Sequoia", "Hashkey", "OKX Ventures",
        "Spartan", "Jump", "Alameda", "Three Arrows", "Big Brain", "Robinhood", "Bitcoin Fork",
    ],
    # Koin yang simbolnya dipakai banyak token lain di CoinGecko → id ditetapkan manual.
    coingecko_overrides={
        "HYPE": "hyperliquid", "PURR": "purr-2", "S": "sonic-3", "W": "wormhole", "ME": "magic-eden",
        "IO": "io", "ZK": "zksync", "POL": "polygon-ecosystem-token", "kPEPE": "pepe",
        "kSHIB": "shiba-inu", "kBONK": "bonk", "kFLOKI": "floki", "kLUNC": "terra-luna",
        "MON": "monad", "2Z": "doublezero", "CC": "canton-network", "TRUMP": "official-trump",
        "SPX": "spx6900", "PUMP": "pump-fun", "MEGA": "megaeth", "XPL": "plasma",
    },
    # Token Unit/bridge di spot HL → koin perp yang sama (dicek ulang dengan harga, maks beda 3%)
    spot_aliases={
        "UBTC": "BTC", "UETH": "ETH", "USOL": "SOL", "UFART": "FARTCOIN", "UPUMP": "PUMP", "UUUSPX": "SPX",
        "UDZ": "2Z", "UVIRT": "VIRTUAL", "UMEGA": "MEGA", "UMON": "MON", "UBONK": "kBONK", "UAVAX": "AVAX",
        "UDOGE": "DOGE", "UWLD": "WLD", "UXPL": "XPL", "UENA": "ENA", "UZEC": "ZEC",
    },
    price_match_tolerance=0.25,   # harga CoinGecko vs Hyperliquid maksimal beda 25% (cek salah-koin)

    # ---------------- Data ----------------
    daily_bars=420,               # ± 14 bulan candle harian dari Hyperliquid
    coingecko_detail_max_calls=70,  # maks panggilan detail koin CoinGecko per scan (batas gratis)
    detail_cache_days=7,          # detail koin (kategori, link, listing) di-refresh tiap 7 hari
    github_cache_days=7,
    goplus_cache_days=7,
    request_pause=0.35,           # jeda antar request Hyperliquid (detik)

    # ---------------- Teknikal: dasar (base) & breakout ----------------
    base_weeks=[26, 20, 16, 12, 10, 8],  # panjang dasar yang dicoba (minggu), diambil yang TERPANJANG yang valid
    base_max_depth=0.70,          # tinggi dasar maksimal 70% dari harga terendahnya (koin kecil memang lebar)
    base_gap_days=3,              # 3 hari terakhir tidak dihitung sebagai bagian dasar (untuk deteksi breakout)
    breakout_buffer=0.01,         # close harian minimal 1% di atas level baru dianggap breakout
    breakout_max_age_days=21,     # breakout masih "segar" maksimal 21 hari
    breakout_vol_mult=1.5,        # volume hari breakout minimal 1.5x rata-rata 30 hari
    retest_zone_atr=0.75,         # harga dalam 0.75x ATR dari level = sedang retest
    pre_breakout_pct=0.08,        # harga dalam 8% di bawah level = "hampir breakout" (Pantau)
    max_extension_pct=0.25,       # harga > 25% di atas level = sudah terlalu jauh, jangan kejar
    max_gain_7d=0.40,             # naik > 40% dalam 7 hari = jangan beli di pucuk
    ema_fast=20, ema_slow=50,
    atr_len=14,

    # ---------------- Aliran uang ----------------
    vol_ratio_strong=1.5,         # volume rata-rata 7 hari / 30 hari
    vol_ratio_ok=1.2,
    vol_gradual_days=4,           # minimal 4 dari 7 hari terakhir volume di atas median 30 hari
    vol_spike_share=0.45,         # 1 hari menyumbang > 45% volume 7 hari = lonjakan sesaat (curiga goreng)
    taker_buy_strong=0.55,        # porsi taker-buy (Binance) 7 hari
    taker_buy_ok=0.52,
    funding_crowded=0.00005,      # funding > 0.005%/jam (± 44%/tahun) = long terlalu ramai
    oi_up_7d=0.10,                # OI naik > 10% dalam 7 hari

    # ---------------- Fundamental ----------------
    commits_tiers=[(150, 8), (50, 6), (15, 3), (1, 1)],  # commit GitHub 90 hari → poin
    major_exchanges=["binance", "coinbase", "gdax", "okex", "okx", "bybit_spot", "upbit", "kraken"],

    # ---------------- Penilaian & status ----------------
    min_score_ready=65,           # skor minimal untuk "SIAP BELI"
    min_score_watch=50,           # skor minimal untuk "PANTAU"
    riskoff_score_mult=0.85,      # pasar risk-off: semua skor dikali 0.85
    riskoff_min_score_ready=75,   # pasar risk-off: "SIAP BELI" butuh skor 75
    grade_aa=70, grade_aaa=80,    # grade A / AA / AAA (label kualitas)
    watchlist_size=10,            # jumlah koin di laporan

    # ---------------- Level beli / SL / TP ----------------
    sl_atr=1.5,                   # SL = level breakout − 1.5x ATR harian (atau di bawah swing low 5 hari)
    sl_buffer_atr=0.25,
    min_risk_pct=0.08,            # jarak SL minimal 8% (koin kecil wajar bergerak lebar)
    max_risk_pct=0.30,            # jarak SL > 30% → terlalu berisiko, tidak jadi "SIAP BELI"
    tp_r=[1.5, 3.0, 5.0],         # TP1 / TP2 / TP3 dalam kelipatan risiko (R)
    tp_sell_pct=[30, 30, 40],     # jual 30% di TP1, 30% di TP2, sisa 40% di TP3 / trailing
    near_sl_r=0.3,                # peringatan dini saat harga tinggal 0.3R dari SL
    time_stop_days=14,            # 2 minggu belum ke TP1 & belum untung +0.5R → saran keluar
    time_stop_min_r=0.5,
    max_hold_days=45,             # di atas 45 hari: pengingat evaluasi (holding maks ± 1 bulan)
    signal_cooldown_days=14,      # koin yang baru ditutup tidak disinyalkan ulang selama 14 hari

    # ---------------- Aturan portofolio ----------------
    max_active_signals=5,         # maksimal posisi Explorer aktif sekaligus
    max_per_sector=2,             # maksimal 2 koin dari sektor yang sama
    max_new_per_day=3,            # maksimal sinyal "SIAP BELI" baru per hari
    position_tiers=[(80, 5.0), (70, 3.5), (0, 2.0)],  # skor → % modal per koin (Explorer 2–5%)
    equity_usd=0,                 # isi modalmu (USD) supaya nominal dihitung. 0 = tampilkan % saja
    stable_reserve_pct="20–30%",  # pengingat cadangan stablecoin

    # ---------------- Pemantauan 15 menit ----------------
    vol_spike_alert=3.0,          # volume 24 jam ≥ 3x rata-rata harian 30 hari → peringatan
    oi_spike_alert=0.25,          # OI naik ≥ 25% dibanding ± 24 jam lalu → peringatan
    scan_hour_wib=7,              # pemindaian penuh harian mulai jam 07:00 WIB
    weekly_report_weekday=0,      # 0 = Senin (laporan mingguan)
)
