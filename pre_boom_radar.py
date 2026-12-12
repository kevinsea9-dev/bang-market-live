#!/usr/bin/env python3
"""💣 PRE-BOOM RADAR v1 — Tom duyệt 09/12/2026 ~07:32 PT.

Bắt mã TRƯỚC khi bùng nổ (kiểu MRNA/SMMT/AVAV): quét SECTOR trước
(tiền vào cả ngành · nhiều mã cùng nén nền · sóng catalyst ngành),
ngành nào nóng mới chấm điểm từng mã trong ngành.

CHẤM 100 ĐIỂM:
  - Thuốc nổ / catalyst ... 30 (catalyst có ngày ≤30 ngày tới từ
    boom_watch.json + tinhhoa.json · short interest DTC từ
    short_interest.json · nhiệt ngành. FLOAT: NOT-SCORED — Yahoo
    chart API không có float đáng tin.)
  - Độ nén ................. 30 (nền ngang 5–15 phiên, biên ngày thu
    hẹp, volume khô, đáy sau ≥ đáy trước, ôm kháng cự — nến ngày Yahoo)
  - Tiền vào sớm ........... 25 (OBV 20 phiên đi lên · volume xanh/đỏ
    · volume build 1,15–1,8x mà giá chưa chạy xa · giữ trên MA20.
    OPTIONS FLOW + VWAP: NOT-SCORED ở v1.)
  - An toàn ................ 15 (có vùng duyệt + cắt cứng trong
    zones.json · ≤5% tới mốc kích hoạt · chưa chạy xa khỏi nền)

NẤC: 🌱 NẤU ≥55 · 🔥 CHẠM NGÒ ≥70 + cách trigger ≤2% + volume vào
     · 🚀 NỔ = xuyên trigger + volume pace ≥1,5x (trong phiên = tạm,
     phán quyết ở nến đóng).

Chạy: python3 pre_boom_radar.py [--date YYYY-MM-DD] [--out DIR]
Chỉ ĐỌC dữ liệu + ghi report/journal vào hidden_files. KHÔNG ghi
bảng, KHÔNG deploy, KHÔNG chạm zones.json.

--emit-section: render thêm mục 🚀 SẮP BÙNG NỔ — CANH NẠP TỪ TỪ
(khuôn 💎 Báu Vật / 🌙 Club 23/24) ra file fragment + trang preview
trong hidden_files — vẫn KHÔNG ghi bảng, KHÔNG deploy (bước gắn lên
bảng live làm riêng khi hết cooldown Pages).
"""
import argparse
import datetime
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
HF = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/hidden_files/")
PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# ---------------------------------------------------------------- sectors
SECTORS = {
    "defense_drones": {
        "label": "🛡️ Quốc phòng / Drone",
        "members": ["AVAV", "KTOS", "AXON", "RCAT", "ONDS", "UMAC",
                    "LMT", "NOC", "RTX", "LHX", "BA", "HII", "LDOS",
                    "SAIC", "CACI", "DRS", "BWXT"],
    },
    "biotech": {
        "label": "🧬 Biotech",
        "members": ["MRNA", "SMMT", "BCRX", "ARWR", "NTLA", "CRSP",
                    "BEAM", "EDIT", "RXRX", "VKTX", "MDGL", "INSM",
                    "HALO", "XENE", "KOD", "SRPT", "ALNY", "REGN",
                    "VRTX", "BIIB", "GILD", "AMGN", "TGTX", "PCVX",
                    "IONS", "ACAD", "JAZZ", "EXEL", "NBIX", "PTCT"],
    },
    "quantum": {
        "label": "⚛️ Quantum",
        "members": ["IONQ", "QBTS", "RGTI", "QUBT", "ARQQ"],
    },
    "nuclear_power": {
        "label": "☢️ Nuclear / Điện cho AI",
        "members": ["CCJ", "UUUU", "DNN", "NXE", "LEU", "SMR", "OKLO",
                    "NNE", "URA", "URNM", "CEG", "VST", "TLN", "GEV",
                    "NRG", "BE"],
    },
    "memory_semis": {
        "label": "💾 Memory / Bán dẫn",
        "members": ["MU", "SNDK", "WDC", "STX", "NVDA", "AMD", "AVGO",
                    "MRVL", "TSM", "ASML", "AMAT", "LRCX", "KLAC",
                    "ARM", "SMCI", "ALAB", "CRDO", "COHR", "LITE",
                    "CIEN", "ANET", "SMH", "SOXX", "ENTG", "GFS",
                    "WOLF", "AAOI", "INTC", "QCOM", "TXN", "ON"],
    },
    "space": {
        "label": "🚀 Space",
        "members": ["SPCX", "RKLB", "ASTS", "LUNR", "RDW", "PL",
                    "BKSY", "SATS", "IRDM", "VSAT", "MNTS"],
    },
    "crypto": {
        "label": "🪙 Crypto proxies",
        "members": ["COIN", "MSTR", "IBIT", "MARA", "RIOT", "CLSK",
                    "IREN", "CIFR", "WULF", "APLD", "CORZ", "HUT",
                    "CRCL", "GLXY", "BMNR", "SBET", "HOOD"],
    },
    "ai_infra": {
        "label": "🤖 AI Infra / Data",
        "members": ["PLTR", "CRWV", "NBIS", "APP", "DDOG", "SNOW",
                    "NET", "MDB", "BBAI", "SOUN", "TEM", "PATH",
                    "AI", "CRWD", "PANW", "NOW", "CRM", "ORCL",
                    "MSFT", "GOOGL", "AMZN", "META", "AAPL"],
    },
}
TICKER_SECTOR = {}
for skey, s in SECTORS.items():
    for t in s["members"]:
        TICKER_SECTOR.setdefault(t, skey)


# ---------------------------------------------------------------- loading
def load_json(name):
    with open(os.path.join(HERE, name)) as f:
        return json.load(f)


def load_lev_map():
    """Parse LEV_MAP (vehicle -> underlying) from quick_refresh.py."""
    src = open(os.path.join(HERE, "quick_refresh.py")).read()
    i = src.index("LEV_MAP = {")
    depth, j = 0, i
    while True:
        c = src[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    lev = eval(src[i:j + 1].split("=", 1)[1])
    inv = {}
    for veh, und in lev.items():
        inv.setdefault(und, []).append(veh)
    return inv


def load_catalysts():
    """{ticker: (event_date, label)} from boom_watch.json + tinhhoa.json."""
    cat = {}
    try:
        bw = load_json("boom_watch.json")
        for it in bw.get("items", []):
            t = it.get("ticker")
            d = it.get("event_date")
            if t and d:
                cat[t] = (d, (it.get("catalyst") or "")[:90])
    except Exception:
        pass
    try:
        th = load_json("tinhhoa.json")
        for e in th.get("entries", []):
            t, d = e.get("ticker"), e.get("date")
            if t and d and e.get("status") == "PENDING":
                if t not in cat or d < cat[t][0]:
                    cat[t] = (d, f"Earnings {e.get('when', d)}")
    except Exception:
        pass
    return cat


# ------------------------------------------------------- drug info layer
# Dòng THUỐC dễ hiểu cho khối biotech (Tom lệnh 09/12/2026 ~17:39
# PT: khối radar biotech chỉ có ticker + "PDUFA <ngày>" thì không
# ai hiểu — phải ghi rõ THUỐC GÌ, trị BỆNH GÌ). Dữ liệu curated ở
# biotech_drugs.json (thuốc chính + chỉ định tiếng Việt thuần + sự
# kiện/ngày đã xác minh từ nguồn chính thức — ghi ở field source).
# Mã KHÔNG có trong file = chưa xác minh được -> KHÔNG in dòng
# thuốc (không đoán, không in "chưa xác minh" lên bảng).
_DRUG_INFO = None


def load_drug_info():
    global _DRUG_INFO
    if _DRUG_INFO is None:
        try:
            d = load_json("biotech_drugs.json")
            _DRUG_INFO = {k: v for k, v in d.items()
                          if not k.startswith("_")}
        except Exception:
            _DRUG_INFO = {}
    return _DRUG_INFO


def _pb_drug_line(t):
    """1 dòng thuốc cho khối: '💊 <thuốc> — trị <bệnh> · <sự kiện>
    ngày <DD/MM/YYYY>' (không có ngày chốt thì '— <khi nào>'). Mã
    không có dữ liệu đã xác minh -> '' (khối giữ nguyên như cũ)."""
    info = load_drug_info().get(t)
    if not info:
        return ""
    txt = (f"💊 {info['drug']} — trị {info['treats']} · "
           f"{info['event']}")
    if info.get("date"):
        d = datetime.date.fromisoformat(info["date"])
        txt += f" ngày {d.strftime('%d/%m/%Y')}"
    elif info.get("when"):
        txt += f" — {info['when']}"
    return f'<div class="pb-drug">{_esc(txt)}</div>'


def _pb_drug_tag(t):
    """Tag thuốc NGẮN cho chip 👀 SẮP ĐẠT: ' · 💊 <tên thuốc>' —
    chỉ tên thuốc (chip đã chật), mã chưa xác minh -> ''."""
    info = load_drug_info().get(t)
    if not info:
        return ""
    return f" · 💊 {_esc(info['drug'])}"


# ---------------------------------------------------------------- fetch
def fetch_daily(t):
    """Daily candles 3mo from Yahoo chart API. Returns dict of arrays
    (completed sessions + today's in-progress candle last) or None."""
    for host in ("query1", "query2"):
        try:
            url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/"
                   f"{t}?interval=1d&range=3mo")
            req = Request(url, headers=UA)
            with urlopen(req, timeout=12) as r:
                res = json.load(r)["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            rows = []
            for o, h, l, c, v in zip(q["open"], q["high"], q["low"],
                                     q["close"], q["volume"]):
                if c is not None and v is not None:
                    rows.append((o, h, l, c, v))
            if len(rows) >= 25:
                return t, rows
            return t, None
        except Exception:
            continue
    return t, None


def elapsed_frac(now):
    """Fraction of regular session elapsed (06:30–13:00 PT)."""
    mins = now.hour * 60 + now.minute
    return max(0.1, min(1.0, (mins - 390) / 390.0))


# ---------------------------------------------------------------- metrics
def metrics(rows, live_px):
    closes = [r[3] for r in rows]
    highs = [r[1] for r in rows]
    lows = [r[2] for r in rows]
    vols = [r[4] for r in rows]
    px = live_px or closes[-1]
    avg20 = sum(vols[-21:-1]) / 20 if len(vols) >= 21 else sum(vols) / len(vols)
    ma20 = sum(closes[-20:]) / 20
    # trigger = highest high of last 20 sessions (resistance shelf)
    trigger = max(highs[-20:])
    dist_trig = (trigger - px) / px * 100
    # --- compression: tightest recent window 5..15 sessions
    best = None  # (range_pct, length)
    for w in range(5, 16):
        seg = closes[-w:]
        rp = (max(seg) - min(seg)) / min(seg) * 100
        if best is None or rp < best[0]:
            best = (rp, w)
    rng = [(h - l) / c * 100 for h, l, c in zip(highs, lows, closes)]
    narrow = (sum(rng[-5:]) / 5) < (sum(rng[-15:-5]) / 10) * 0.9
    lows_up = min(lows[-5:]) >= min(lows[-10:-5]) * 0.99
    dry = (sum(vols[-6:-1]) / 5) < (sum(vols[-21:-6]) / 15) * 0.9
    # --- OBV 20 sessions + up/down volume
    obv = 0.0
    up_v = dn_v = 0.0
    for i in range(max(1, len(closes) - 20), len(closes)):
        if closes[i] > closes[i - 1]:
            obv += vols[i]
            up_v += vols[i]
        elif closes[i] < closes[i - 1]:
            obv -= vols[i]
            dn_v += vols[i]
    obv_norm = obv / (sum(vols[-20:]) or 1)
    ud_ratio = up_v / dn_v if dn_v else 9.9
    # --- volume build: last 5 completed vs prior 15; today pace
    v5 = sum(vols[-6:-1]) / 5
    v_prior = sum(vols[-21:-6]) / 15
    build = v5 / v_prior if v_prior else 0
    return {
        "px": px, "ma20": ma20, "above_ma20": px >= ma20,
        "low20": min(lows[-20:]),
        "trigger": trigger, "dist_trig": dist_trig,
        "base_range_pct": best[0], "base_len": best[1],
        "narrowing": narrow, "lows_up": lows_up, "dry_vol": dry,
        "obv_norm": obv_norm, "ud_ratio": ud_ratio,
        "vol_build": build, "avg20_vol": avg20,
        "today_vol": vols[-1],
        "ext_pct": (px - max(closes[-20:])) / max(closes[-20:]) * 100,
    }


# ---------------------------------------------------------------- scoring
def score(t, m, zone, excluded, cat, si, sector_heat_pts, has_2x,
          today_pace):
    bd = {}
    # --- Catalyst 30: dated catalyst ≤12 · DTC ≤10 · sector heat ≤8
    c = 0
    cat_note = ""
    if t in cat:
        dstr, label = cat[t]
        days = (datetime.date.fromisoformat(dstr)
                - datetime.date.today()).days
        if 0 <= days <= 7:
            c += 12
        elif days <= 14:
            c += 10
        elif days <= 30:
            c += 7
        if 0 <= days <= 30:
            cat_note = f"{label} ({dstr}, {days}d)"
    dtc = None
    if t in si:
        dtc = si[t].get("dtc")
        if dtc is not None:
            if dtc >= 5:
                c += 10
            elif dtc >= 3:
                c += 7
            elif dtc >= 2:
                c += 4
            elif dtc >= 1.5:
                c += 2
    c += sector_heat_pts
    bd["catalyst"] = min(30, c)
    # --- Compression 30
    cp = 0
    rp = m["base_range_pct"]
    if rp <= 4:
        cp += 12
    elif rp <= 6:
        cp += 10
    elif rp <= 8:
        cp += 7
    elif rp <= 12:
        cp += 4
    if m["narrowing"]:
        cp += 6
    if m["lows_up"]:
        cp += 6
    if m["dry_vol"]:
        cp += 6
    bd["compression"] = min(30, cp)
    # --- Early money 25
    em = 0
    if m["obv_norm"] >= 0.25:
        em += 8
    elif m["obv_norm"] >= 0.10:
        em += 5
    elif m["obv_norm"] > 0:
        em += 2
    if m["ud_ratio"] >= 1.6:
        em += 7
    elif m["ud_ratio"] >= 1.3:
        em += 5
    elif m["ud_ratio"] >= 1.1:
        em += 3
    price_calm = m["dist_trig"] >= -3  # not already run away
    if 1.15 <= m["vol_build"] <= 1.9 and price_calm:
        em += 6
    elif m["vol_build"] > 1.9 and price_calm:
        em += 3
    if m["above_ma20"]:
        em += 4
    bd["early_money"] = min(25, em)
    # --- Safety 15 (chỉ vùng ĐÃ DUYỆT: có entry + cut; zone dạng
    # status=watch/obs = chờ dựng nền, không tính vùng duyệt)
    sf = 0
    if zone and not excluded and "entry" in zone and "cut" in zone:
        sf += 6
        d = m["dist_trig"]
        if 0 <= d <= 5:
            sf += 5
        elif -3 <= d < 0:
            sf += 3
        if m["ext_pct"] <= 10:
            sf += 4
    bd["safety"] = sf
    total = sum(bd.values())
    # --- Tier
    vol_in = (today_pace is not None and today_pace >= 1.3) \
        or m["vol_build"] >= 1.3
    broke = m["px"] > m["trigger"]
    if broke and today_pace is not None and today_pace >= 1.5:
        tier = "🚀 NỔ"
    elif total >= 70 and 0 <= m["dist_trig"] <= 2 and vol_in:
        tier = "🔥 CHẠM NGÒ"
    elif total >= 55:
        tier = "🌱 NẤU"
    else:
        tier = ""
    return total, bd, tier, cat_note, dtc


# ---------------------------------------------------------------- section
# Mục 🚀 SẮP BÙNG NỔ — CANH NẠP TỪ TỪ cho Bảng Live (Tom lệnh 09/12/2026
# ~07:42 PT): DÙNG ĐÚNG KHUÔN 💎 Báu Vật + 🌙 Club 23/24 — khung vàng
# phát sáng (gemblock), header gradient theo trạng thái (cn-hdr), chip
# mã vàng (cn-tk), dải pill Giá·Vùng mua·Bán·Target·Cắt (helper chung
# _zone_pills của quick_refresh), khối xe 2x NGUYÊN BẢN Club
# (club_night.veh_html: xe thật qua COMP_MAP + LEV_MAP xác nhận ngược,
# kèm vùng/chốt/cắt dịch của xe; không có xe thật thì đúng 1 dòng
# "Không có xe 2x"), thanh vị trí giá + dòng khoảng cách vàng
# (gem_section.build_price_bar), hàng chứng nhận điểm (gemcert),
# 1 dòng GHI CHÚ NGẮN dễ hiểu/mã (Tom bổ sung 09/12 ~07:48 PT), dòng
# trạng thái (cn-status). Phần riêng của radar chỉ thêm: dải nhiệt
# sector (cn-strip/cn-mover của Club) + dòng NẠP TỪ TỪ theo nấc
# (pb-stage) + THANG ĐỘ CHÍN 3 nấc trực quan ngay dưới dòng NẠP TỪ
# TỪ (pb-ladder: 🌱→🔥→🚀, nấc hiện tại sáng màu nấc — hổ phách/cam
# đỏ/xanh lá đúng gradient header — kèm 1 dòng chữ trạng thái ngắn
# pb-ladword; Tom bổ sung 09/12 ~07:58 PT). Render RA FILE — không
# ghi bảng.
from html import escape as _esc  # noqa: E402

TIER_RANK = {"🚀 NỔ": 0, "🔥 CHẠM NGÒ": 1, "🌱 NẤU": 2}
# Nhãn chữ thuần cho CHIP NẤC ở đầu khối mã (redesign dễ hiểu
# 09/12 — người không rành đọc "ĐANG TÍCH LŨY" hiểu ngay, "NẤU"
# thì không). Chỉ đổi chữ trên chip; tên nấc nội bộ (TIER_RANK,
# thang pb-ladder, dòng trạng thái) giữ nguyên.
TIER_CHIP_LABEL = {"🌱 NẤU": "🌱 ĐANG TÍCH LŨY",
                   "🔥 CHẠM NGÒ": "🔥 SẮP NỔ",
                   "🚀 NỔ": "🚀 ĐÃ NỔ"}
TIER_HDR = {"🚀 NỔ": "pb-hdr-boom", "🔥 CHẠM NGÒ": "pb-hdr-fire",
            "🌱 NẤU": "pb-hdr-cook"}
TIER_CHIP = {"🚀 NỔ": "pb-tc-boom", "🔥 CHẠM NGÒ": "pb-tc-fire",
             "🌱 NẤU": "pb-tc-cook"}
CHASE_PCT = 3.0  # giá đuổi tối đa = điểm kích hoạt + 3% (ghi rõ trên bảng)

SECDEF_PREBOOM = (
    "🚀 MỤC NÀY COI <b>MÃ ĐANG NÉN TRƯỚC KHI BÙNG NỔ</b>: quét "
    "<b>SECTOR</b> trước — tiền vào cả ngành + nhiều mã cùng nén nền + "
    "sóng catalyst — ngành nóng mới mở xuống từng mã, chấm 100 điểm: "
    "💊 Thuốc nổ · 🗜️ Độ nén · 💰 Tiền vào sớm · 🛡️ An toàn. "
    "🌱 <b>NẤU</b> = đang nén, mới canh · 🔥 <b>CHẠM NGÒ</b> = sát điểm "
    "kích hoạt + volume vào, nấc NẠP THÊM · 🚀 <b>NỔ</b> = phá kích "
    "hoạt kèm volume. Nạp theo nấc <b>1/3 – 1/3 – 1/3</b>, đuổi tối đa "
    "+3% trên điểm kích hoạt — qua đó là đã trễ, canh retest. "
    "⚠️ X2–X10 chỉ là khả năng <b>HIẾM</b>, KHÔNG phải lời hứa — phần "
    "lớn mã chỉ chạy ít hoặc không chạy; biotech là sự kiện nhị phân "
    "= Sổ 3 size nhỏ. Vùng/cắt là tham chiếu kỹ thuật — nến "
    "<b>ĐÓNG</b> mới là phán quyết.")

BOOMRADAR_CSS = """<style id="boomradar-css">
/* BOOMRADAR-CSS 09/12 - khuôn 💎 Báu Vật / 🌙 Club 23/24.
   GỘP MỤC (Tom duyệt 09/12 16:44 PT): radar X2–X10 không còn là mục
   sec-preboom riêng — nó là NHÓM .boomradar nằm ĐẦU mục sec-boom,
   giữa 2 marker BOOMRADAR-AUTO. CSS scope vào #sec-boom .boomradar,
   style block đứng ngay trước div sec-boom trong canon. */
#sec-boom .boomradar{background:linear-gradient(160deg,#0d1526 0%,#1a1408 55%,#241a06 100%);border:2px solid #f5c518;border-radius:14px;padding:10px 12px 12px;box-shadow:0 0 22px rgba(245,197,24,.28);margin:0 0 10px}
#sec-boom .boomradar .pb-group-h{color:#ffe066;font-size:19px;font-weight:900;text-shadow:0 0 14px rgba(255,201,60,.55);letter-spacing:.5px;margin:2px 0 8px}
.pb-near{display:flex;flex-wrap:wrap;gap:6px;border:1.5px dashed rgba(103,232,249,.55);border-radius:10px;padding:8px 10px;margin:0 0 8px;background:rgba(2,132,199,.07)}
.pb-near-chip{display:inline-block;font-size:13px;line-height:1.45;color:#dbe4f5;background:rgba(15,23,42,.55);border:1px solid rgba(125,211,252,.35);border-radius:999px;padding:3px 10px}
.pb-near-chip b{color:#7dd3fc;font-size:13.5px}
/* Chip nấc TO ở đầu khối — màu riêng từng nấc (Tom 09/12 16:54) */
.pb-tierchip{display:inline-block;font-size:16.5px;font-weight:900;letter-spacing:.3px;padding:2px 12px;border-radius:999px;color:#fff;vertical-align:middle}
.pb-tc-cook{background:linear-gradient(180deg,#b45309,#92600a);border:1.5px solid #f5c518;box-shadow:0 0 10px rgba(245,197,24,.5)}
.pb-tc-fire{background:linear-gradient(180deg,#ea580c,#9a3412);border:1.5px solid #fb923c;box-shadow:0 0 10px rgba(249,115,22,.55)}
.pb-tc-boom{background:linear-gradient(180deg,#16a34a,#065f3c);border:1.5px solid #4ade80;box-shadow:0 0 10px rgba(34,197,94,.55)}
/* Thanh điểm /100 nhỏ (Tom 09/12 16:54 — điểm dạng thanh, 4 thành
   phần vẫn để chữ nhỏ ở dòng gemcert ngay dưới) */
.pb-score{height:7px;border-radius:99px;background:rgba(148,163,184,.18);margin:7px 0 1px;overflow:hidden}
.pb-score-fill{height:100%;border-radius:99px;background:linear-gradient(90deg,#f59e0b,#f5c518 55%,#4ade80)}
/* Thanh ĐƯỜNG TỚI ĐIỂM NỔ (Tom 09/12 16:54): tiến trình vùng mua
   (hoặc đáy 20 phiên khi chưa có vùng) -> điểm kích hoạt, chấm giá
   hiện tại + nhãn cách kích hoạt — nhìn 1 giây hiểu mã tới đâu. */
.pb-road{margin:8px 0 2px}
.pb-road-lab{font-size:13px;color:#fcd34d;margin-bottom:4px;line-height:1.45}
.pb-road-lab b{color:#fff}
.pb-road-track{position:relative;height:10px;border-radius:99px;background:linear-gradient(90deg,rgba(245,158,11,.35),rgba(245,197,24,.45) 55%,rgba(239,68,68,.55));margin:0 9px}
.pb-road-fill{position:absolute;left:0;top:0;height:100%;border-radius:99px;background:linear-gradient(90deg,#f59e0b,#f5c518);box-shadow:0 0 8px rgba(245,197,24,.45)}
.pb-road-dot{position:absolute;top:50%;width:16px;height:16px;border-radius:50%;background:#67e8f9;border:2.5px solid #0e7490;box-shadow:0 0 9px 3px rgba(103,232,249,.8);transform:translate(-50%,-50%);z-index:2}
.pb-hdr-boom{background:linear-gradient(180deg,#0a7a4b,#065f3c)}
.pb-hdr-fire{background:linear-gradient(180deg,#c2410c,#9a3412)}
.pb-hdr-cook{background:linear-gradient(180deg,#92600a,#6e4705)}
.pb-stage{font-size:14.5px;line-height:1.6;background:rgba(2,132,199,.13);border:1px solid rgba(56,189,248,.55);border-radius:8px;padding:7px 10px;margin:7px 0 2px;color:#e0f2fe}
/* Dòng THUỐC dễ hiểu cho khối biotech (Tom 09/12 ~17:39 — ghi rõ
   thuốc gì + trị bệnh gì, dữ liệu biotech_drugs.json) */
.pb-drug{font-size:14.5px;line-height:1.55;background:rgba(168,85,247,.13);border:1px solid rgba(192,132,252,.55);border-radius:8px;padding:7px 10px;margin:7px 0 2px;color:#f3e8ff}
.pb-ladder{display:flex;align-items:center;gap:5px;margin:8px 0 0}
.pb-step{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;text-align:center;font-size:13px;font-weight:700;letter-spacing:.3px;line-height:1.15;padding:5px 2px;border-radius:999px;background:rgba(148,163,184,.08);border:1px solid rgba(148,163,184,.22);color:#7d8dab}
.pb-step-name{white-space:nowrap}
.pb-step-cap{font-size:10.5px;font-weight:600;letter-spacing:0;opacity:.85;white-space:nowrap}
.pb-arrow{color:#54678a;font-size:13px;flex:0 0 auto}
.pb-step.on-cook{background:linear-gradient(180deg,#b45309,#92600a);border-color:#f5c518;color:#fff3c4;box-shadow:0 0 12px rgba(245,197,24,.55)}
.pb-step.on-fire{background:linear-gradient(180deg,#ea580c,#9a3412);border-color:#fb923c;color:#ffe9d6;box-shadow:0 0 12px rgba(249,115,22,.6)}
.pb-step.on-boom{background:linear-gradient(180deg,#16a34a,#065f3c);border-color:#4ade80;color:#e6fff0;box-shadow:0 0 12px rgba(34,197,94,.6)}
.pb-ladword{font-size:13px;color:#fcd34d;margin:3px 0 1px}
/* Chấm vị trí giá kiểu Club 23/24 (cn-dot-night): cyan tương phản mạnh
   trên cả 3 đoạn (đỏ cắt · vàng vùng mua · xanh chốt). Chấm vàng gốc
   của gembar (#ffe066) chìm vào đoạn vùng VÀNG đúng lúc giá trong
   vùng — nấc 🌱 hay gặp nhất — nên mục này override sang cyan phát
   sáng như chấm giá đêm của Club: nhìn 1 giây biết giá ở đâu. */
#sec-boom .boomradar .gembar-dot{width:17px;height:17px;background:#67e8f9;border:2.5px solid #0e7490;box-shadow:0 0 10px 3px rgba(103,232,249,.85);z-index:3}
/* TẦNG SECTOR v2 (Tom bắt lỗi 09/12 ~09:56 — "sectors x2-x10 chưa
   thấy"): mỗi ngành 1 KHỐI riêng ở đầu mục, không phải dòng chữ nhỏ. */
.pb-sector{border:2px solid #f5c518;border-radius:12px;padding:9px 12px;margin:0 0 8px;background:linear-gradient(160deg,#141c30 0%,#241a06 100%);box-shadow:0 0 14px rgba(245,197,24,.20)}
.pb-sector-h{font-size:16.5px;font-weight:900;color:#ffe066;letter-spacing:.2px}
.pb-sector-h .pb-rank{color:#0b1220;background:linear-gradient(180deg,#ffe066,#f5c518);border-radius:6px;padding:0 7px;margin-right:6px}
.pb-sector-l{font-size:14px;color:#dbe4f5;margin-top:2px;line-height:1.5}
.pb-sector-l b{color:#fff}
/* THANH NHIỆT + NHÃN MỨC NHIỆT (redesign dễ hiểu 09/12 — thay số
   nhiệt thô "NHIỆT 365" bằng thanh ngang + chữ RẤT NÓNG/NÓNG/ẤM/
   NGUỘI; thang xem ở _pb_heat_word trong file này) */
.pb-heat-word{display:inline-block;float:right;font-size:12.5px;font-weight:900;letter-spacing:.4px;padding:2px 10px;border-radius:999px;color:#fff;margin-left:8px}
.pb-hw-4{background:#dc2626;box-shadow:0 0 9px rgba(239,68,68,.55)}
.pb-hw-3{background:#ea580c}
.pb-hw-2{background:#b45309}
.pb-hw-1{background:#475569}
.pb-heat-bar{height:9px;border-radius:99px;background:rgba(148,163,184,.16);margin:7px 0 3px;overflow:hidden}
.pb-heat-bar>div{height:100%;border-radius:99px}
.pb-hb-4{background:linear-gradient(90deg,#ef4444,#f97316)}
.pb-hb-3{background:linear-gradient(90deg,#f97316,#f59e0b)}
.pb-hb-2{background:linear-gradient(90deg,#f59e0b,#facc15)}
.pb-hb-1{background:linear-gradient(90deg,#64748b,#94a3b8)}
.pb-sector-cat{color:#fcd34d}
/* Dòng volume RIÊNG của xe 2x dưới dòng xe (Tom 17:26 PT 09/12 —
   chuẩn mục Đòn Bẩy: thanh inline .vbar veh của quick_refresh,
   phát sáng vàng khi pace của chính xe ≥1,5× TB20 của xe) */
.pb-vehvol{font-size:13px;color:#aeb9d6;margin:3px 0 1px 2px}
.pb-vehvol b{color:#7dd3fc}
</style>"""

# CSS nền tối thiểu cho trang PREVIEW độc lập (bản live đã có sẵn các
# class này trong CSS chung của bảng + gem-css + club-css).
PREVIEW_BASE_CSS = """<style id="preview-base">
body{background:#0b1220;color:#e8edf5;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:12px;max-width:900px;margin:0 auto;font-size:15px;line-height:1.55}
.wrap{max-width:900px;margin:0 auto}
.sec{background:#101829;border:1px solid #22304b;border-radius:14px;padding:14px;margin-bottom:14px}
.sec h2{margin:2px 0 8px;font-size:20px}
.alert{background:#131c2e;border-left:4px solid #facc15;border-radius:8px;padding:10px;margin-bottom:8px;font-size:15px}
.t{font-size:12.5px;color:#bccbe4}
.zchip{display:block;border-radius:10px;padding:9px 12px;font-size:16px;font-weight:800;color:#fff;line-height:1.35}
.zchip-g{background:#16a34a;animation:ltaChipG 3.2s steps(1,end) infinite}.zchip-r{background:#dc2626;animation:ltaChipR 2.8s steps(1,end) infinite}.zchip-y{background:#d97706}.zchip-n{background:#334155}
@keyframes ltaChipG{0%,55%{background:#16a34a;box-shadow:0 0 18px rgba(34,197,94,.65)}56%,100%{background:#14532d;box-shadow:none}}
@keyframes ltaChipR{0%,55%{background:#dc2626;box-shadow:0 0 20px rgba(239,68,68,.75)}56%,100%{background:#7f1d1d;box-shadow:none}}
.specpick{background:linear-gradient(90deg,#ffd94d,#ffb52e);color:#231a00;font-weight:800;text-align:center;padding:5px 8px;border-radius:8px;margin-bottom:6px;letter-spacing:.4px;animation:specBlink 2.8s steps(2,start) infinite}
@keyframes specBlink{50%{background:#fff3b0;box-shadow:0 0 14px 3px rgba(255,205,50,.85)}}
.levcomp{margin-top:6px;border:1px dashed #f59e0b;border-radius:8px;padding:6px 9px;font-size:14px;background:rgba(245,158,11,.08)}
.noveh{margin-top:6px;border:1.5px dashed #475569;background:rgba(71,85,105,.12);border-radius:8px;padding:6px 9px;font-size:14px;color:#aeb9d6}
</style>"""


def _pb_pct(x):
    """+1,5% kiểu VN (dấu trừ − U+2212 như gem_section.fmt_pct1)."""
    if x is None:
        return "?"
    return f"{x:+.1f}".replace(".", ",").replace("-", "−") + "%"


def _pb_x(v):
    """Hệ số volume kiểu 1,28x."""
    if v is None:
        return "?"
    return f"{v:.2f}".replace(".", ",") + "x"


def _pb_stage(tier, px, z, trigger, money):
    """Dòng NẠP TỪ TỪ theo nấc 1/3–1/3–1/3 + giá đuổi tối đa."""
    chase = trigger * (1 + CHASE_PCT / 100)
    trig_t, chase_t = money(trigger), money(chase)
    if not z:
        return ("🧩 NẠP TỪ TỪ: ⚪ chưa có vùng duyệt — CHỈ CANH, chưa "
                "nạp đồng nào. Có vùng duyệt + nền rõ mới bắt đầu nấc "
                "trinh sát 1/3.")
    lo, hi = float(z["entry"][0]), float(z["entry"][1])
    zone_t = f"{money(lo)}–{money(hi)}"
    tail = (f" Đóng dưới cắt {money(z['cut'])} = hủy kế hoạch, ra hết "
            f"phần đã nạp.")
    if tier == "🚀 NỔ":
        if px <= chase:
            head = (f"🧩 NẠP TỪ TỪ: ĐÃ NỔ — giá còn trong giá đuổi "
                    f"tối đa {chase_t} (kích hoạt {trig_t} +3%): nạp "
                    f"nốt theo nấc, không FOMO thêm.")
        else:
            head = (f"🧩 NẠP TỪ TỪ: ĐÃ NỔ nhưng giá đã QUA giá đuổi "
                    f"tối đa {chase_t} — ĐÃ TRỄ, không đuổi; canh "
                    f"retest quanh {trig_t}.")
        return head + tail
    if px < lo:
        pos = (f"giá đang DƯỚI vùng {zone_t} — chờ giá về vùng mới "
               f"trinh sát 1/3")
    elif px <= hi:
        pos = (f"giá đang TRONG vùng {zone_t} — trinh sát 1/3 ngay "
               f"trong vùng")
    else:
        pos = (f"giá đang TRÊN vùng {zone_t} — không đuổi ở đây; chờ "
               f"chỉnh về vùng để trinh sát 1/3, hoặc chờ nấc 🚀")
    mid = (f" · lên 🔥 CHẠM NGÒ (sát kích hoạt {trig_t} + volume vào) "
           f"nạp thêm 1/3 · 🚀 phá {trig_t} kèm volume, còn dưới giá "
           f"đuổi tối đa {chase_t} thì nạp nốt 1/3.")
    return f"🧩 NẠP TỪ TỪ: {pos}{mid}{tail}"


STEP_WORD = {
    "🌱 NẤU": "Đang nén nền — chưa tới điểm kích hoạt",
    "🔥 CHẠM NGÒ": "Sát điểm kích hoạt — volume đang vào",
    "🚀 NỔ": "Đã phá kích hoạt — đang chạy",
}
STEP_CAP = ["Mua từ từ · 1/3", "Mua thêm · tổng 2/3"]
STEP_ON = {0: "on-cook", 1: "on-fire", 2: "on-boom"}
STEP_IDX = {"🌱 NẤU": 0, "🔥 CHẠM NGÒ": 1, "🚀 NỔ": 2}


def _pb_step_cap(i, px=None, trigger=None):
    """Caption hành động theo % vị thế LŨY KẾ dưới từng nấc thang.
    Nấc 🚀 tính riêng từng khối theo giá đuổi tối đa (kích hoạt +3%,
    cùng mốc CHASE_PCT của dòng NẠP TỪ TỪ): còn trong giá đuổi thì
    nạp nốt 1/3 cho đủ 100%; đã qua giá đuổi thì KHÔNG gợi ý nạp —
    chỉ giữ phần đã có cho chạy."""
    if i < 2:
        return STEP_CAP[i]
    if px is None or not trigger:
        return "Giữ chạy · chốt dần"
    chase = float(trigger) * (1 + CHASE_PCT / 100)
    if float(px) <= chase:
        return "Nốt 1/3 · đủ 100%"
    return "Quá giá đuổi · giữ chạy"


def _pb_ladder(tier, px=None, trigger=None):
    """Thang độ chín 3 nấc 🌱→🔥→🚀 ngay dưới dòng NẠP TỪ TỪ: nấc
    hiện tại sáng phát sáng đúng màu nấc (khớp gradient pb-hdr),
    2 nấc còn lại mờ; kèm 1 dòng chữ trạng thái ngắn dễ hiểu."""
    steps = ["🌱 NẤU", "🔥 CHẠM NGÒ", "🚀 NỔ"]
    cur_idx = STEP_IDX.get(tier, 0)
    parts = []
    for i, s in enumerate(steps):
        cls = "pb-step" + (f" {STEP_ON[i]}" if i == cur_idx else "")
        parts.append(
            f'<span class="{cls}"><span class="pb-step-name">{s}</span>'
            f'<span class="pb-step-cap">'
            f'{_pb_step_cap(i, px, trigger)}</span></span>')
    lad = '<span class="pb-arrow">→</span>'.join(parts)
    return (f'<div class="pb-ladder">{lad}</div>'
            f'<div class="pb-ladword">'
            f'{_esc(STEP_WORD.get(tier, ""))}</div>')


def _pb_status(r):
    """1 dòng trạng thái tiếng Việt thuần từ số của chính lượt quét."""
    m, tier = r["m"], r["tier"]
    comp = (f"nền {m['base_len']} phiên, biên "
            f"{m['base_range_pct']:.1f}".replace(".", ",") + "%")
    traits = [x for x, ok in (("biên hẹp dần", m["narrowing"]),
                              ("đáy nâng", m["lows_up"]),
                              ("volume khô", m["dry_vol"])) if ok]
    if traits:
        comp += " (" + ", ".join(traits) + ")"
    vol_in = (m["today_pace"] or 0) >= 1.3 or m["vol_build"] >= 1.3
    if tier == "🚀 NỔ":
        s = (f"ĐÃ PHÁ điểm kích hoạt kèm volume trong phiên — tín "
             f"hiệu TẠM, phán quyết ở NẾN ĐÓNG. {comp}.")
    elif tier == "🔥 CHẠM NGÒ":
        s = (f"CHẠM NGÒ: giá sát điểm kích hoạt, volume đã vào — "
             f"{comp}. Đóng giữ trên kích hoạt = xác nhận sóng; đóng "
             f"thủng cắt = hủy.")
    else:
        miss = []
        if r["total"] < 70:
            miss.append(f"điểm {r['total']}/100 chưa đủ 70")
        if m["dist_trig"] > 2:
            miss.append(f"còn cách kích hoạt {_pb_pct(m['dist_trig'])}")
        if not vol_in:
            miss.append(f"volume chưa vào (pace "
                        f"{_pb_x(m['today_pace'])} TB20)")
        s = (f"Đang NẤU: {comp} — còn thiếu: "
             + ("; ".join(miss) if miss else "chờ nến đóng xác nhận")
             + ". Lên 🔥 là có chuông báo ngay.")
    if r["sector"] == "biotech":
        s += (" 🧬 Biotech = sự kiện nhị phân (thuốc/FDA) — Sổ 3, "
              "size nhỏ.")
    return s


def _pb_note(r):
    """ĐÚNG 1 dòng ghi chú ngắn, tiếng Việt thuần, không thuật ngữ —
    vì sao mã này có mặt: nén nền / catalyst / tiền vào sớm (Tom bổ
    sung 09/12 ~07:48 PT, kiểu dòng giải thích của Báu Vật / Club)."""
    m, bd = r["m"], r["bd"]
    bits = []
    if r["cat"]:
        bits.append(f"có sự kiện sắp tới: {r['cat']}")
    if bd["compression"] >= 24:
        bits.append(f"giá đi ngang nén rất chặt {m['base_len']} phiên "
                    f"mà chưa chạy — như lò xo đang nén")
    elif bd["compression"] >= 18:
        bits.append("giá đang đi ngang tích lũy, chưa chạy xa")
    if bd["early_money"] >= 19:
        bits.append("tiền đang vào sớm: volume tăng dần mà giá còn yên")
    elif m["vol_build"] >= 1.15:
        bits.append("volume mấy phiên gần đây đang tăng dần")
    if r["dtc"] is not None and r["dtc"] >= 5:
        bits.append("phe bán khống đang kẹt nhiều — có tin tốt là dễ "
                    "bị ép mua lại")
    if not bits:
        bits.append("đang nén nền, điểm radar đạt chuẩn theo dõi")
    return "📝 Vì sao canh mã này: " + " · ".join(bits[:2]) + "."


def _pb_road(r, z, money):
    """🛣️ THANH ĐƯỜNG TỚI ĐIỂM NỔ (Tom lệnh 09/12 16:54 PT): thanh
    tiến trình từ VÙNG MUA (chưa có vùng duyệt -> ĐÁY 20 PHIÊN, ghi
    rõ trên nhãn) tới ĐIỂM KÍCH HOẠT; chấm cyan = giá hiện tại trên
    thanh + nhãn 'cách kích hoạt +x,x%'. Mọi số từ dữ kiện chấm điểm
    có sẵn (giá · vùng · trigger · đáy 20 phiên) — không bịa."""
    m = r["m"]
    px = float(m["px"])
    trig = float(m["trigger"])
    if z:
        lo = float(z["entry"][0])
        lo_lab = f"Vùng mua {money(lo)}"
    else:
        lo = float(m.get("low20") or 0)
        lo_lab = f"Đáy 20 phiên {money(lo)}"
    if not lo or trig <= lo:
        return ""
    pos = (px - lo) / (trig - lo) * 100
    pos = max(0.0, min(100.0, pos))
    d = m["dist_trig"]
    if d > 0.05:
        lab = f"cách kích hoạt {_pb_pct(d)}"
    elif d < -0.05:
        lab = f"đã qua kích hoạt {_pb_pct(-d)}"
    else:
        lab = "đang ở điểm kích hoạt"
    return (
        f'<div class="pb-road"><div class="pb-road-lab">🛣️ '
        f'<b>ĐƯỜNG TỚI ĐIỂM NỔ</b> · {lo_lab} → Kích hoạt '
        f'{money(trig)} · <b>{lab}</b></div>'
        f'<div class="pb-road-track"><div class="pb-road-fill" '
        f'style="width:{pos:.0f}%"></div><div class="pb-road-dot" '
        f'style="left:{pos:.0f}%"></div></div></div>')


def _pb_block(r, ctx):
    """1 khối ứng viên — khuôn gemblock (Báu Vật) + header cn-hdr
    (Club). Trả '' nếu thiếu giá."""
    qr, gs = ctx["qr"], ctx["gs"]
    money = qr._lt_money
    t, m, tier = r["ticker"], r["m"], r["tier"]
    px = float(m["px"])
    zq = ctx["zones"].get(t)
    approved = bool(zq and not r["excluded"] and zq.get("entry")
                    and zq.get("cut"))
    z = zq if approved else None
    sec_label = SECTORS.get(r["sector"], {}).get(
        "label", "📦 Ngoài rổ sector")
    top = (f'<div class="specpick"><span class="pb-tierchip '
           f'{TIER_CHIP[tier]}">{TIER_CHIP_LABEL.get(tier, tier)}'
           f'</span> {r["total"]}đ/100 · '
           f'{sec_label}</div>')
    # --- header gradient theo nấc (khuôn cn-hdr của Club) ---
    pct_cls = "cn-up" if (m["day_pct"] or 0) >= 0 else "cn-dn"
    d = m["dist_trig"]
    if d > 0.05:
        trig_phrase = f"🎯 cách kích hoạt {_pb_pct(d)}"
    elif d < -0.05:
        trig_phrase = (f"🎯 đã qua kích hoạt {_pb_pct(-d)} "
                       f"(chờ volume/nến đóng xác nhận)")
    else:
        trig_phrase = "🎯 đang ở điểm kích hoạt"
    _crown = ""
    try:
        if t in qr._top_tickers():
            _crown = "👑 "
    except Exception:
        _crown = ""
    l1 = (f'<span class="cn-tk">{_crown}{_esc(t)}</span> · {tier} · Giá '
          f'<b>{money(px)}</b> <span class="cn-pct {pct_cls}">'
          f'{_pb_pct(m["day_pct"])}</span> · {trig_phrase}')
    if z:
        lo, hi = float(z["entry"][0]), float(z["entry"][1])
        tg = [float(x) for x in (z.get("targets") or [])]
        l2p = [f"Vùng mua {money(lo)}–{money(hi)}"]
        if tg:
            l2p.append(f"Bán {money(tg[0])}")
            l2p.append(f"Target {money(tg[0])}→{money(tg[1])}"
                       if len(tg) >= 2 else f"Target {money(tg[0])}")
        l2p.append(f"Cắt &lt;{money(z['cut'])}")
        if z.get("book"):
            l2p.append(_esc(str(z["book"])))
        l2 = " · ".join(l2p)
    else:
        l2 = ("⚪ Chưa có vùng duyệt — chỉ canh, chưa có mốc "
              "nạp/cắt" + (" (vùng cũ đã vô hiệu)" if r["excluded"]
                            else ""))
    hdr = (f'<div class="cn-hdr {TIER_HDR[tier]}">'
           f'<div class="cn-hdr-l1">{l1}</div>'
           f'<div class="cn-hdr-l2">{l2}</div></div>')
    # --- khối xe 2x NGUYÊN BẢN Club 23/24 (veh_html): xe thật qua
    # COMP_MAP + LEV_MAP xác nhận ngược -> khối xe kèm vùng/chốt/cắt
    # DỊCH của chính xe; không có xe thật -> đúng 1 dòng cn-noveh
    # "Không có xe 2x", không dòng xe. Giá xe lấy từ prices.json. ---
    cn = ctx["cn"]
    veh_name = cn.vehicle_of(t)
    vdata = None
    if veh_name:
        vq = ctx["prices_raw"].get(veh_name)
        if vq and vq[0]:
            vdata = (veh_name, float(vq[0]), ctx["epoch"])
    veh = cn.veh_html(t, zq, px, vdata)
    # THANH VOLUME RIÊNG CỦA XE 2x (Tom chốt 09/12 17:26 PT — MỌI
    # khối radar phải có xe đi kèm đầy đủ): ngay dưới dòng xe, gắn
    # thanh volume inline của CHÍNH XE như mục Đòn Bẩy
    # (qr._vbar_inline_html veh=True, dữ liệu qr._vol_data cùng
    # nguồn/cache toàn bảng; phát sáng vàng khi pace của xe ≥1,5×
    # TB20 của chính xe). Xe không lấy được volume -> không gắn
    # (không bịa số). Mã không có xe thật -> veh_html đã trả đúng
    # 1 dòng cn-noveh "Không có xe 2x", không thêm gì.
    if veh_name:
        try:
            _vb = qr._vbar_inline_html(
                veh_name, ctx.get("veh_vd") or {}, veh=True)
        except Exception:
            _vb = ""
        if _vb:
            veh += (f'<div class="pb-vehvol">↳ Volume xe '
                    f'<b>{_esc(veh_name)}</b>: {_vb}</div>')
    pills = qr._zone_pills(t, ctx["zones"], px) if z else ""
    # --- thanh vị trí giá + dòng khoảng cách (khuôn Báu Vật) ---
    # Chuẩn 09/12 ~09:52: chấm mờ ○ = giá đóng hôm qua (suy từ % ngày
    # của chính mã — cùng nguồn giá hiển thị).
    bar, dist = ("", "")
    if z:
        _dp = m.get("day_pct")
        _prev = None
        try:
            if _dp is not None and float(_dp) > -99.9:
                _prev = px / (1.0 + float(_dp) / 100.0)
        except Exception:
            _prev = None
        bar, dist = gs.build_price_bar(
            px, z["entry"], z.get("targets"), z.get("cut"),
            ghost=_prev, ghost_note="○ đóng qua")
    # --- thanh volume hiện đại (Tom duyệt 09/12 ~14:02: gắn THẲNG
    # trong builder radar, không chờ lớp phủ quick_refresh) — dùng
    # pace builder đã tính sẵn cho chấm điểm + renderer chung
    # qr._vol_line_html (cùng khuôn toàn web, phát sáng vàng khi
    # pace >=1,5x TB20). Thiếu dữ liệu -> '' (không bịa số). Lớp phủ
    # 5 phút sau đó thay bằng pace tươi hơn khi fetch được, và từ
    # 09/12 không còn gỡ thanh khi fetch hụt.
    vol_html = ""
    try:
        if m.get("today_pace") is not None and m.get("avg20_vol"):
            vol_html = qr._vol_line_html(
                t, {t: (float(m["today_pace"]),
                        int(m["today_vol"]),
                        int(m["avg20_vol"]))}, gold=True)
    except Exception:
        vol_html = ""
    road = _pb_road(r, z, money)
    # --- dòng THUỐC dễ hiểu (biotech — biotech_drugs.json; mã
    # chưa xác minh -> '' và khối giữ nguyên) ---
    drug = _pb_drug_line(t)
    # --- hàng điểm: thanh điểm /100 nhỏ + 4 thành phần chữ nhỏ ở
    # dòng gemcert ngay dưới (Tom 09/12 16:54) ---
    bd = r["bd"]
    obv_t = f"{m['obv_norm']:+.2f}".replace(".", ",")
    _tot = max(0, min(100, int(r["total"])))
    score_html = (
        f'<div class="pb-score"><div class="pb-score-fill" '
        f'style="width:{_tot}%"></div></div>'
        f'<div class="gemcert">📊 ĐIỂM {r["total"]}/100 — '
        f'💊 Thuốc nổ {bd["catalyst"]}/30 · 🗜️ Nén '
        f'{bd["compression"]}/30 · 💰 Tiền sớm {bd["early_money"]}/25 '
        f'(vol pace hôm nay {_pb_x(m["today_pace"])} TB20 · build 5 '
        f'phiên {_pb_x(m["vol_build"])} · OBV {obv_t}) · '
        f'🛡️ An toàn {bd["safety"]}/15 · 🎯 Kích hoạt '
        f'{money(m["trigger"])}</div>')
    reason = []
    if r["cat"]:
        reason.append(f"💊 Catalyst: {_esc(r['cat'])}")
    if r["dtc"] is not None:
        reason.append(f"🩳 Short interest DTC {r['dtc']:.1f} "
                      f"(số 13/11/2026)")
    reason_html = (f'<div class="gemreason">{" · ".join(reason)}</div>'
                   if reason else "")
    note_html = (f'<div class="gemreason">'
                 f'{_esc(_pb_note(r))}</div>')
    stage = _pb_stage(tier, px, z, m["trigger"], money)
    dattrs = ""
    if z and z.get("targets"):
        _tg = z["targets"]
        dattrs = (f' data-lo="{float(z["entry"][0])}"'
                  f' data-hi="{float(z["entry"][1])}"'
                  f' data-cut="{float(z["cut"])}"'
                  f' data-t1="{float(_tg[0])}"'
                  f' data-t2="{float(_tg[-1])}"')
    foot = (f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật '
            f'{ctx["stamp"]} </span>')
    return (f'<div class="alert gemblock pb-block" '
            f'data-ticker="{_esc(t)}"{dattrs}>'
            f'{top}{hdr}{drug}{veh}{pills}{bar}{dist}{road}{vol_html}'
            f'{score_html}'
            f'{reason_html}{note_html}'
            f'<div class="pb-stage">{_esc(stage)}</div>'
            f'{_pb_ladder(tier, px, m["trigger"])}'
            f'<div class="cn-status">{_esc(_pb_status(r))}</div>'
            f'{foot}</div>')


# ------------------------------------------------------------------
# THANG NHIỆT SECTOR (redesign dễ hiểu 09/12 — Tom chụp bản cũ chê
# "Rất khó xem. Ko ai hiểu hết": số thô kiểu "NHIỆT 365" không có
# thang nên vô nghĩa với người đọc).
# Điểm nhiệt thô (KHÔNG đổi công thức — tính ở main v1/v2):
#   heat = TB% hôm nay ×4 + tỉ lệ mã tăng ×20 + số mã đang nén ×4
#          + min(pace TB, 2) ×8 + số mã có catalyst có ngày ×4
# Trọng số thật của từng thành phần:
#   · tỉ lệ mã tăng: trần 20đ (100% mã tăng)
#   · pace TB: trần 16đ (pace 2,0x trở lên)
#   · TB% hôm nay: ngành mạnh một ngày bình quân +2..+4% → 8..16đ
#   · 2 thành phần ĐẾM MÃ (đang nén + catalyst) ×4đ/mã là phần chính
#     và tỉ lệ theo CỠ ngành: biotech 165 mã có 78 mã nén = 312đ,
#     trong khi quantum 7 mã trần nén chỉ 28đ. Một ngành "nóng thật"
#     theo đúng trọng số này (đa số mã tăng · ~15+ mã nén · pace
#     ≥1,2x · vài catalyst) rơi quanh 80–120đ.
# => Dịch sang 4 MỨC LỜI + thanh ngang, KHÔNG in số thô nữa:
#   ≥120 RẤT NÓNG · 55–119 NÓNG · 25–54 ẤM · <25 NGUỘI
#   Thanh: heat/150 × 100%, bão hòa 100% từ 150đ trở lên (ngành
#   nóng thật ~100đ → thanh ~2/3, nhìn là biết độ nóng tương đối).
HEAT_BAR_FULL = 150.0


def _pb_heat_word(heat):
    """(nhãn mức nhiệt, class màu) từ điểm nhiệt thô — thang ở
    comment HEAT_BAR_FULL ngay trên."""
    if heat >= 120:
        return "RẤT NÓNG", "4"
    if heat >= 55:
        return "NÓNG", "3"
    if heat >= 25:
        return "ẤM", "2"
    return "NGUỘI", "1"


def _pb_pace_word(pace):
    """Dịch pace volume TB (×TB20) sang lời thuần — không in số x
    nữa (redesign dễ hiểu 09/12)."""
    p = pace or 0
    if p < 0.8:
        return "tiền vào yếu"
    if p < 1.2:
        return "tiền vào bình thường"
    if p < 1.5:
        return "tiền vào mạnh"
    return "tiền vào rất mạnh"


def _pb_sector_blocks(sec_rows, waves=None):
    """TẦNG SECTOR — THẺ NGÀNH riêng ở ĐẦU nhóm radar, tối đa 3
    dòng/thẻ, tiếng Việt thuần (redesign dễ hiểu 09/12 — bản cũ là
    dòng chữ đặc thuật ngữ "NHIỆT 365 · mã xanh · TB · pace TB20"
    không ai hiểu):
      Dòng 1: hạng + tên ngành + NHÃN MỨC NHIỆT (chữ) và ngay dưới
              là THANH NHIỆT ngang theo thang _pb_heat_word.
      Dòng 2: ĐÚNG 1 câu: "X/Y mã tăng hôm nay · bình quân ±% ·
              tiền vào <mức lời> · Z mã đang tích lũy đi ngang".
      Dòng 3: CHỈ khi ngành có catalyst có ngày (waves[key] do
              caller soạn sẵn dạng dễ hiểu; thiếu thì suy từ cat_n).
    Số liệu + thứ tự (nhiệt giảm dần) giữ nguyên như sec_rows."""
    waves = waves or {}
    out = []
    for i, r in enumerate(sec_rows, 1):
        n = r.get("n") or 0
        green = r.get("green") or 0
        heat = float(r.get("heat") or 0)
        word, band = _pb_heat_word(heat)
        wdt = max(2.0, min(100.0, heat / HEAT_BAR_FULL * 100))
        sent = (f"{green}/{n} mã tăng hôm nay · bình quân "
                f"{_pb_pct(r.get('avg_pct') or 0)} · "
                f"{_pb_pace_word(r.get('avg_pace'))} · "
                f"{len(r.get('coiling') or [])} mã đang tích lũy "
                f"đi ngang")
        wave = waves.get(r.get("key")) or ""
        if not wave and r.get("cat_n"):
            wave = (f"💊 Sắp có {r['cat_n']} mã có sự kiện có "
                    f"ngày rõ")
        cat = (f'<div class="pb-sector-l pb-sector-cat">'
               f'{_esc(wave)}</div>' if wave else "")
        out.append(
            f'<div class="pb-sector">'
            f'<div class="pb-sector-h"><span class="pb-rank">#{i}</span>'
            f'🌋 {_esc(r.get("label", r.get("key", "")))}'
            f'<span class="pb-heat-word pb-hw-{band}">{word}</span>'
            f'</div>'
            f'<div class="pb-heat-bar"><div class="pb-hb-{band}" '
            f'style="width:{wdt:.0f}%"></div></div>'
            f'<div class="pb-sector-l">{_esc(sent)}</div>'
            f'{cat}</div>')
    return "".join(out)


def _pb_near_strip(near):
    """👀 SẮP ĐẠT (Tom duyệt gộp mục 09/12 16:44 PT): mã điểm 45–54 —
    dưới chuẩn 🌱 55 — hiện GỌN ở cuối nhóm radar để thấy đường ống
    mã sắp nổ đang hình thành thay vì biến mất lặng lẽ. Mỗi mã 1 dòng:
    mã · điểm/100 · còn thiếu gì — CHỈ từ dữ kiện chấm điểm có sẵn
    (thiếu điểm / cách kích hoạt / volume / vùng), KHÔNG bịa. Đầu dải
    ghi rõ chưa đạt chuẩn, chỉ canh, không phải điểm vào."""
    if not near:
        return ""
    # Xếp theo pace volume hôm nay giảm dần (Tom 09/12 16:51 PT —
    # cùng luật trong-nấc của nhóm radar); hòa pace thì điểm cao trước.
    near = sorted(near, key=lambda r: (-(r["m"].get("today_pace")
                                         or 0), -r["total"]))
    rows = []
    for r in near[:10]:
        m = r["m"]
        miss = [f"thiếu {55 - r['total']:.0f}đ tới 🌱"]
        d = m["dist_trig"]
        if d > 2:
            miss.append(f"cách kích hoạt {_pb_pct(d)}")
        elif d <= 0:
            miss.append("đã qua kích hoạt — chờ volume xác nhận")
        pace = m.get("today_pace")
        vol_in = (pace is not None and pace >= 1.3) \
            or m["vol_build"] >= 1.3
        if not vol_in:
            miss.append(f"volume chưa vào (pace {_pb_x(pace)})")
        z = r["zone"]
        if r.get("excluded"):
            miss.append("vùng đã vô hiệu")
        elif not (z and "entry" in z and "cut" in z):
            miss.append("chưa có vùng duyệt")
        bio = ""
        if r.get("binary") or r.get("sector") == "biotech":
            bio = " · 🧬 nhị phân — Sổ 3 size nhỏ"
        rows.append(
            f'<span class="pb-near-chip"><b>{_esc(r["ticker"])}</b> '
            f'{r["total"]:.0f}đ · pace {_pb_x(pace)} · '
            f'{_esc(", ".join(miss))}{bio}'
            f'{_pb_drug_tag(r["ticker"])}</span>')
    return ('<div class="cn-strip" style="margin-top:10px">👀 SẮP '
            'ĐẠT — chưa đạt chuẩn 🌱, chỉ canh, không phải điểm '
            'vào</div>'
            '<div class="pb-near">' + "".join(rows) + "</div>")


def render_section(sec_rows, sig, pdoc, now, waves=None, near=None):
    """Dựng NHÓM RADAR X2–X10 (div.boomradar) để splice vào đầu mục
    sec-boom giữa marker BOOMRADAR-AUTO (gộp mục 09/12 — không còn
    section sec-preboom riêng). Trả (html, n_blocks, counts). Giá
    (mã + xe) lấy từ prices.json CÙNG NGÀY (pdoc = nguyên văn
    prices.json)."""
    import quick_refresh as qr
    import gem_section as gs
    import club_night as cn
    qr.load_zones(HERE)
    zones_qr = dict(qr.ZONES)
    prices_raw = pdoc.get("q", {})
    prices_ts = pdoc.get("ts", "?")
    ctx = {"qr": qr, "gs": gs, "cn": cn, "zones": zones_qr,
           "prices_raw": prices_raw, "epoch": pdoc.get("ts_epoch"),
           "stamp": now.strftime("%H:%M PT %d/%m")}
    # Volume của các XE 2x trong danh sách (nạp 1 lần cho cả lượt —
    # qr._vol_data có cache 10 phút dùng chung toàn bảng) để mỗi
    # khối gắn thanh volume riêng của xe (Tom 09/12 17:26 PT).
    try:
        _vehs = [cn.vehicle_of(r["ticker"]) for r in sig]
        _vehs = [v for v in dict.fromkeys(_vehs) if v]
        ctx["veh_vd"] = qr._vol_data(_vehs) if _vehs else {}
    except Exception:
        ctx["veh_vd"] = {}
    # THỨ TỰ HIỂN THỊ (Tom chốt lại 09/12 17:22 PT — thay lệnh
    # 16:51 chia nhóm theo nấc): MÃ LÀ CHÍNH — TẤT CẢ mã đạt nấc
    # gộp 1 DANH SÁCH DUY NHẤT, xếp theo pace volume hôm nay
    # (×TB20) GIẢM DẦN, hòa pace thì điểm cao trước; KHÔNG chia
    # nhóm 🚀/🔥/🌱 nữa — giai đoạn của từng mã vẫn rõ nhờ chip
    # nấc chữ thuần trên đầu khối. Tầng sector là PHỤ: nằm SAU
    # danh sách mã, trước dải 👀 SẮP ĐẠT.
    sig_sorted = sorted(
        sig, key=lambda r: (-(r["m"].get("today_pace") or 0),
                            -r["total"]))
    counts = {k: 0 for k in TIER_RANK}
    for r in sig_sorted:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
    status = (
        f"📊 Hôm nay {now.strftime('%d/%m')} — {len(sig_sorted)} mã "
        f"đạt nấc: 🚀 {counts['🚀 NỔ']} · 🔥 {counts['🔥 CHẠM NGÒ']} "
        f"· 🌱 {counts['🌱 NẤU']} · cập nhật "
        f"{now.strftime('%H:%M')} PT")
    parts = [f'<div class="gemstatus">{status}</div>']
    # DANH SÁCH MÃ LÊN TRƯỚC (Tom 17:22 PT — mã là chính).
    blocks, any_bar = [], False
    for r in sig_sorted:
        b = _pb_block(r, ctx)
        if b:
            blocks.append(b)
            if "gembar" in b:
                any_bar = True
    if blocks:
        parts.append("".join(blocks))
    else:
        parts.append(
            '<div class="alert">Hôm nay chưa có mã nào đạt nấc 🌱 — '
            'radar giữ chuẩn cứng, không nới điểm để lấp mục.</div>')
    # TẦNG SECTOR = THẺ NGÀNH GỌN, nằm SAU danh sách mã (phụ —
    # Tom 17:22 PT), trước dải 👀 SẮP ĐẠT.
    _sec_html = _pb_sector_blocks(sec_rows, waves)
    if _sec_html:
        parts.append(
            '<div class="cn-strip">🌋 TẦNG SECTOR — ngành nào '
            'đang nóng lúc này:</div>' + _sec_html)
    _near_html = _pb_near_strip(near)
    if _near_html:
        parts.append(_near_html)
    if any_bar:
        parts.append(
            '<div class="gem-legend"><span style="color:#67e8f9">'
            '●</span> giá hiện tại trên thang '
            'Cắt — Vùng mua — Chốt (tỉ lệ thật theo giá).</div>')
    parts.append(
        f'<div class="cn-foot" style="margin-top:8px">🚀 Radar quét '
        f'sector → mã · điểm/nấc trong phiên là TẠM — phán quyết ở '
        f'nến đóng · giá đuổi tối đa = kích hoạt +3% · cập nhật '
        f'{now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</div>')
    inner = "".join(parts)
    region = (
        '<div class="boomradar">'
        '<div class="pb-group-h">🚀 RADAR X2–X10 — CANH NẠP TỪ '
        'TỪ</div>'
        '<div class="alert secdef" style="border-left:5px solid '
        '#f59e0b;background:rgba(245,158,11,.09);font-size:14px;'
        'line-height:1.5">'
        + SECDEF_PREBOOM + "</div>"
        + inner
        + "</div>")
    return region, len(blocks), counts


RADAR_OPEN = "<!-- BOOMRADAR-AUTO -->"
RADAR_CLOSE = "<!-- /BOOMRADAR-AUTO -->"


def _sec_span(h, sid):
    """(start, end) của <div class="sec" id="sid">…</div> bằng
    stack-walk cân bằng div; None nếu không thấy / không cân bằng."""
    s = h.find(f'<div class="sec" id="{sid}">')
    if s == -1:
        return None
    depth = 0
    for mm in re.finditer(r"<div\b|</div>", h[s:]):
        depth += 1 if mm.group(0) == "<div" else -1
        if depth == 0:
            return s, s + mm.end()
    return None


def _strip_legacy_preboom(h):
    """Dọn tàn dư cơ chế cũ sau gộp mục 09/12: <style id="preboom-css">,
    div sec-preboom và nút nav sec-preboom — idempotent, thiếu thì thôi.
    Lượt radar nào cũng chạy để canon tự lành nếu writer cũ ghi lại."""
    i = h.find('<style id="preboom-css">')
    if i != -1:
        j = h.find("</style>", i)
        if j != -1:
            h = h[:i] + h[j + len("</style>"):]
    span = _sec_span(h, "sec-preboom")
    if span:
        h = h[:span[0]] + h[span[1]:]
    h = re.sub(r'\s*<a href="muc\.html\?s=sec-preboom"[^>]*>[^<]*</a>',
               "", h)
    return h


def _splice_canon(region):
    """Splice NHÓM RADAR vào đầu mục sec-boom: thay nội dung giữa 2
    marker BOOMRADAR-AUTO bên trong sec-boom (gieo marker ngay sau
    </h2> nếu chưa có), đảm bảo <style id="boomradar-css"> đứng ngay
    trước div sec-boom, và dọn legacy sec-preboom nếu còn sót. Phần
    pick của boom_build nằm NGOÀI marker — không bao giờ bị đụng.
    Ghi qua board_io (flock + version guard + stamp cặp); STALE thì
    đọc lại và áp lại tối đa 3 vòng. KHÔNG deploy ở đây — deploy.py
    của lượt ghi bảng kế tiếp lo; hàm chỉ giữ canon tươi."""
    import board_io
    for _attempt in range(3):
        h, base = board_io.read_canon_guarded()
        span = _sec_span(h, "sec-boom")
        if span is None:
            print("RADAR splice: canon chưa có sec-boom — "
                  "chỉ ra fragment")
            return
        # CSS: có style boomradar-css thì thay nội dung cho khớp bản
        # mới nhất; chưa có thì chèn ngay trước div sec-boom.
        cs = h.find('<style id="boomradar-css">')
        if cs != -1:
            ce = h.find("</style>", cs)
            if ce == -1:
                print("RADAR splice: boomradar-css không đóng — bỏ")
                return
            h = h[:cs] + BOOMRADAR_CSS + h[ce + len("</style>"):]
        else:
            h = h[:span[0]] + BOOMRADAR_CSS + "\n" + h[span[0]:]
        span = _sec_span(h, "sec-boom")
        s, e = span
        seg = h[s:e]
        i = seg.find(RADAR_OPEN)
        j = seg.find(RADAR_CLOSE)
        if i != -1 and j != -1 and j > i:
            seg = (seg[:i + len(RADAR_OPEN)] + "\n" + region + "\n"
                   + seg[j:])
        else:
            k = seg.find("</h2>")
            if k == -1:
                print("RADAR splice: sec-boom không có h2 — bỏ")
                return
            k += len("</h2>")
            # Dòng mô tả đầu mục (secdef của boom_build) đứng ngay sau
            # h2 — gieo marker SAU nó để radar nằm dưới dòng mô tả.
            _m = re.match(r'\s*<div class="alert secdef"', seg[k:])
            if _m:
                _e = seg.find("</div>", k + _m.end())
                if _e != -1:
                    k = _e + len("</div>")
            seg = (seg[:k] + "\n" + RADAR_OPEN + "\n" + region + "\n"
                   + RADAR_CLOSE + seg[k:])
        h = h[:s] + seg + h[e:]
        h = _strip_legacy_preboom(h)
        ok, why = board_io.validate_html(h)
        if not ok:
            print(f"RADAR splice: validate fail ({why}) — bỏ")
            return
        okw, v = board_io.write_canon(h, base)
        if okw:
            print(f"RADAR splice OK version={v}")
            return
        print(f"RADAR splice write fail: {v}")
        if not str(v).startswith("STALE"):
            return
    print("RADAR splice: STALE 3 vòng — bỏ lượt này")


def build_preview(section, prices_ts, now, day):
    """Trang preview độc lập (mẫu PREVIEW_SHELL của Club) — kèm
    gem-css + club-css để hiển thị đúng khuôn; CHƯA phải bảng live."""
    import gem_section as gs
    club_css = ""
    try:
        import club_night as cn
        club_css = cn.CLUB_CSS
    except Exception:
        try:
            src = open(os.path.join(HERE, "club_night.py"),
                       encoding="utf-8").read()
            i = src.index('CLUB_CSS = """') + len('CLUB_CSS = """')
            club_css = ('<style id="club-css">'
                        + src[i:src.index('"""', i)] + "</style>")
        except Exception:
            club_css = ""
    stamp = now.strftime("%H:%M PT %d/%m/%Y")
    ver = now.strftime("%Y%m%d%H%M%S")
    return (
        "<!DOCTYPE html>\n<html lang=\"vi\"><head><meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width, '
        'initial-scale=1">\n'
        f'<meta name="board-v" content="{ver}">\n'
        f"<title>💥 SẮP BÙNG NỔ X2–X10 — NHÓM RADAR — Preview {day}</title>\n"
        + PREVIEW_BASE_CSS + "\n" + gs.GEM_CSS + "\n" + club_css
        + "\n</head>\n<body><!-- PIN-GATE-OFF --><div class=\"wrap\">\n"
        + f'<div style="color:#8fa3c8;font-size:13px;margin:4px 2px '
          f'10px">PREBOOM_PREVIEW — trang xem thử độc lập, CHƯA lên '
          f'bảng live · dựng {stamp} · giá prices.json {prices_ts}'
          f"</div>\n"
        + section
        + "\n</div></body></html>\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    ap.add_argument("--out", default=HF)
    ap.add_argument("--emit-section", action="store_true",
                    help="render mục sec-preboom ra fragment + preview "
                         "(KHÔNG ghi bảng, KHÔNG deploy)")
    ap.add_argument("--section-fragment", default=None,
                    help="đường dẫn fragment (mặc định: hidden_files/"
                         "pre_boom_section_fragment.html)")
    ap.add_argument("--preview", default=None,
                    help="đường dẫn trang preview (mặc định: "
                         "hidden_files/pre_boom_preview_<date>.html)")
    ap.add_argument("--skip-journal", action="store_true")
    ap.add_argument("--skip-report", action="store_true")
    args = ap.parse_args()
    now = datetime.datetime.now(PT)
    day = args.date or now.strftime("%Y-%m-%d")
    el = elapsed_frac(now)

    zones = load_json("zones.json")
    excluded = set(zones.get("_excluded", []))
    pdoc = load_json("prices.json")
    prices = pdoc.get("q", {})
    prices_ts = pdoc.get("ts", "?")
    si = load_json("short_interest.json")
    cats = load_catalysts()
    lev_inv = load_lev_map()

    universe = set(TICKER_SECTOR) | {
        t for t in zones if not t.startswith("_")}
    # Mã _excluded không bao giờ vào radar/SẮP ĐẠT (vụ BIIB 11/12).
    universe = {t for t in universe
                if t in prices and t not in excluded}
    print(f"universe={len(universe)} fetching daily candles...")
    data = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for t, rows in ex.map(fetch_daily, sorted(universe)):
            if rows:
                data[t] = rows
    print(f"candles ok={len(data)}")

    mets = {}
    for t, rows in data.items():
        live = prices.get(t, [None])[0]
        m = metrics(rows, live)
        m["day_pct"] = prices.get(t, [0, 0])[1]
        m["today_pace"] = (rows[-1][4] / el) / m["avg20_vol"] \
            if m["avg20_vol"] else None
        mets[t] = m

    # ---------------- sector aggregation
    sec_rows = []
    for skey, s in SECTORS.items():
        mem = [t for t in s["members"] if t in mets]
        if len(mem) < 2:
            continue
        green = sum(1 for t in mem if mets[t]["day_pct"] > 0)
        avg_pct = sum(mets[t]["day_pct"] for t in mem) / len(mem)
        coiling = [t for t in mem
                   if mets[t]["base_range_pct"] <= 8]
        paces = [mets[t]["today_pace"] for t in mem
                 if mets[t]["today_pace"]]
        avg_pace = sum(paces) / len(paces) if paces else 0
        cat_n = sum(1 for t in mem if t in cats)
        heat = (avg_pct * 4 + (green / len(mem)) * 20
                + len(coiling) * 4 + min(avg_pace, 2) * 8 + cat_n * 4)
        sec_rows.append({
            "key": skey, "label": s["label"], "n": len(mem),
            "green": green, "avg_pct": avg_pct, "coiling": coiling,
            "avg_pace": avg_pace, "cat_n": cat_n, "heat": heat,
        })
    sec_rows.sort(key=lambda r: -r["heat"])
    heat_pts = {}
    for i, r in enumerate(sec_rows):
        # top sector 8 pts, scaling down
        heat_pts[r["key"]] = max(0, 8 - i * 2)

    # ---------------- ticker scoring
    results = []
    for t, m in mets.items():
        skey = TICKER_SECTOR.get(t, "other")
        zone = zones.get(t)
        total, bd, tier, cat_note, dtc = score(
            t, m, zone, t in excluded, cats, si,
            heat_pts.get(skey, 0), t in lev_inv, m["today_pace"])
        results.append({
            "ticker": t, "sector": skey, "total": total, "bd": bd,
            "tier": tier, "m": m, "zone": zone,
            "excluded": t in excluded, "cat": cat_note, "dtc": dtc,
            "veh": lev_inv.get(t, []),
        })
    results.sort(key=lambda r: -r["total"])
    sig = [r for r in results if r["tier"] and not r["excluded"]]
    # 👀 SẮP ĐẠT: 45–54đ, chưa có nấc — dải canh ở cuối nhóm radar.
    near = [r for r in results
            if not r["tier"] and not r["excluded"]
            and 45 <= r["total"] < 55][:10]

    # ---------------- report
    ts = now.strftime("%H:%M PT %d/%m/%Y")
    lines = []
    lines.append(f"# 💣 PRE-BOOM RADAR — {day}")
    lines.append(f"_Quét lúc {ts} · giá prices.json cùng ngày · nến ngày "
                 f"Yahoo 3 tháng · vũ trụ {len(mets)} mã có nến_")
    lines.append("")
    lines.append("## 🌋 SECTOR (xếp theo nhiệt)")
    lines.append("| # | Sector | Mã | % xanh | TB % hôm nay | Mã đang nén "
                 "| Vol pace TB | Catalyst ≤30d | Nhiệt |")
    lines.append("|---|--------|----|--------|--------------|------"
                 "--------|-------------|---------------|-------|")
    for i, r in enumerate(sec_rows, 1):
        lines.append(
            f"| {i} | {r['label']} | {r['n']} | "
            f"{r['green']}/{r['n']} | {r['avg_pct']:+.2f}% | "
            f"{len(r['coiling'])} ({', '.join(r['coiling'][:6])}) | "
            f"{r['avg_pace']:.2f}x | {r['cat_n']} | {r['heat']:.0f} |")
    lines.append("")
    lines.append(f"## 🎯 TÍN HIỆU ({len(sig)} mã đạt nấc)")
    if not sig:
        lines.append("_Không mã nào đạt 🌱 hôm nay._")
    for r in sig:
        m, z = r["m"], r["zone"]
        ztxt = "⚪ chưa có vùng duyệt"
        if z and not r["excluded"] and "entry" in z and "cut" in z:
            tg = "→".join(f"${x:g}" for x in z.get("targets", []))
            ztxt = (f"Vùng ${z['entry'][0]:g}–${z['entry'][1]:g} · "
                    f"Chốt {tg} · Cắt đóng <${z['cut']:g} · {z.get('book','')}")
        elif z and not r["excluded"]:
            ztxt = "⏳ có trong zones.json nhưng dạng WATCH — chờ dựng nền, chưa phải vùng duyệt"
        elif r["excluded"]:
            ztxt = "⛔ trong _excluded (vùng chết)"
        lines.append(f"### {r['tier']} — {r['ticker']} · {r['total']}đ")
        lines.append(
            f"- Giá ${m['px']:,.2f} ({m['day_pct']:+.2f}% hôm nay) · "
            f"Trigger (đỉnh 20 phiên) ${m['trigger']:,.2f} · "
            f"cách {m['dist_trig']:+.2f}% · Vol pace hôm nay "
            f"{m['today_pace']:.2f}x TB20")
        lines.append(
            f"- Điểm: Thuốc nổ {r['bd']['catalyst']}/30 · "
            f"Nén {r['bd']['compression']}/30 (nền {m['base_len']} phiên, "
            f"biên {m['base_range_pct']:.1f}%"
            f"{', biên hẹp dần' if m['narrowing'] else ''}"
            f"{', đáy nâng' if m['lows_up'] else ''}"
            f"{', vol khô' if m['dry_vol'] else ''}) · "
            f"Tiền sớm {r['bd']['early_money']}/25 (OBV "
            f"{m['obv_norm']:+.2f} · vol xanh/đỏ {m['ud_ratio']:.2f} · "
            f"build 5p {m['vol_build']:.2f}x · "
            f"{'trên' if m['above_ma20'] else 'dưới'} MA20) · "
            f"An toàn {r['bd']['safety']}/15")
        lines.append(f"- {ztxt}")
        if r["cat"]:
            lines.append(f"- 💊 Catalyst: {r['cat']}")
        if r["dtc"] is not None:
            lines.append(f"- 🩳 Short interest: DTC {r['dtc']:.1f} "
                         f"(dữ liệu 13/11/2026)")
        if r["veh"]:
            lines.append(f"- 🚗 Xe 2x: {', '.join(r['veh'])}")
        lines.append("")
    lines.append("## ⚠️ ĐIỂM CHƯA CHẤM ĐƯỢC (NOT-SCORED)")
    lines.append("- Float shares: Yahoo chart API không trả float — "
                 "thành phần 'float thấp' của Thuốc nổ để trống.")
    lines.append("- Options/call flow: không có nguồn đáng tin trong "
                 "pipeline — không chấm, không bịa.")
    lines.append("- VWAP trong phiên: v1 chỉ dùng nến ngày + pace "
                 "volume hôm nay; chưa chấm VWAP.")
    lines.append("- Lịch catalyst mới có boom_watch.json (5 mục) + "
                 "tinhhoa.json (earnings) — PDUFA/hợp đồng chưa có "
                 "nguồn hệ thống, mã có catalyst ngoài 2 file này sẽ "
                 "bị chấm thiếu Thuốc nổ.")
    lines.append("- Short interest: dữ liệu 13/11/2026 (chậm ~4 tuần).")
    report = "\n".join(lines) + "\n"

    os.makedirs(args.out, exist_ok=True)
    rpath = os.path.join(args.out, f"pre_boom_radar_{day}.md")
    jpath = os.path.join(args.out, "pre_boom_journal.jsonl")
    if not args.skip_report:
        with open(rpath, "w") as f:
            f.write(report)
    if not args.skip_journal:
        with open(jpath, "a") as f:
            for r in sig:
                f.write(json.dumps({
                    "date": day, "ts_pt": now.strftime("%H:%M PT"),
                    "ticker": r["ticker"], "sector": r["sector"],
                    "tier": r["tier"], "score": r["total"],
                    "bd": r["bd"],
                    "price": round(r["m"]["px"], 2),
                    "trigger": round(r["m"]["trigger"], 2),
                    "dist_trig_pct": round(r["m"]["dist_trig"], 2),
                    "vol_pace": round(r["m"]["today_pace"], 2)
                    if r["m"]["today_pace"] else None,
                    "zone": r["zone"], "catalyst": r["cat"],
                    "outcome": None,
                }, ensure_ascii=False) + "\n")
    if args.emit_section:
        region, n_blocks, counts = render_section(
            sec_rows, sig, pdoc, now, near=near)
        # Fragment/preview: bọc region vào khung sec-boom mẫu (đúng
        # hình dạng trên bảng sau gộp mục) để xem thử.
        section = (
            BOOMRADAR_CSS + "\n"
            '<div class="sec" id="sec-boom">\n'
            "<h2>💥 SẮP BÙNG NỔ X2–X10</h2>\n"
            + RADAR_OPEN + "\n" + region + "\n" + RADAR_CLOSE
            + "\n</div>")
        frag = args.section_fragment or os.path.join(
            args.out, "pre_boom_section_fragment.html")
        prev = args.preview or os.path.join(
            args.out, f"pre_boom_preview_{day}.html")
        with open(frag, "w", encoding="utf-8") as f:
            f.write(section)
        with open(prev, "w", encoding="utf-8") as f:
            f.write(build_preview(section, prices_ts, now, day))
        print(f"SECTION blocks={n_blocks} counts={counts}")
        print(f"SECTION fragment -> {frag}")
        print(f"SECTION preview -> {prev}")
        # GẮN LÊN BẢNG (gộp mục 09/12): splice region vào đầu mục
        # sec-boom qua CỔNG GHI DUY NHẤT board_io — 3 mốc quét/ngày
        # tự giữ nhóm radar tươi. Lỗi splice KHÔNG làm chết lượt quét.
        try:
            _splice_canon(region)
        except Exception as e:  # noqa: BLE001
            print(f"SECTION splice-skip: {e}")
    print(f"report -> {rpath}")
    print(f"signals={len(sig)} journal -> {jpath}")
    for r in sig:
        print(f"  {r['tier']} {r['ticker']} {r['total']}đ "
              f"trig-cách {r['m']['dist_trig']:+.2f}% "
              f"pace {r['m']['today_pace']:.2f}x")
    print(f"near (👀 SẮP ĐẠT 45–54đ)={len(near)}: "
          + ", ".join(f"{r['ticker']} {r['total']}đ" for r in near))


if __name__ == "__main__":
    main()
