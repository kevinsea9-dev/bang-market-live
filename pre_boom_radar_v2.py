#!/usr/bin/env python3
"""💣 PRE-BOOM RADAR v2 — vũ trụ MỞ RỘNG toàn sector + tầng catalyst FDA.

Tom lệnh 09/12/2026 ~08:24 PT: v1 chỉ quét 219 mã bảng, sót biotech
x2–x10 (MRNA/SMMT/MBX...). V2:
  1. Vũ trụ từ sector_universe.json (holdings ETF công khai: XBI/IBB,
     ITA/XAR/ARKX, QTUM, NLR/URA, WGMI) ∪ keys zones.json — KHÔNG lọc
     theo prices.json nữa (mã ngoài bảng lấy giá từ nến ngày Yahoo).
  2. Tầng catalyst FDA cho biotech: PDUFA ≤90 ngày tới, ngày đã đối
     chiếu trên trang nguồn được ghi kèm. Ngày không xác minh được =
     "chưa xác minh", KHÔNG chấm điểm, KHÔNG bịa ngày.
  3. Chấm ĐÚNG mô hình 100đ của v1 (import pre_boom_radar, không sửa
     v1): Thuốc nổ 30 · Nén 30 · Tiền sớm 25 · An toàn 15. Mở rộng duy
     nhất: catalyst FDA có ngày 31–90 ngày tới được cộng bậc thang
     +5/+4/+3 vào ô Thuốc nổ (v1 chỉ tính ≤30 ngày) — trần vẫn 30.
  4. Mã KHÔNG có vùng duyệt = ỨNG VIÊN CANH (ghi chú quan sát: nền +
     trigger từ nến), nói rõ KHÔNG phải vùng duyệt.

Chỉ ĐỌC dữ liệu + ghi report/journal vào hidden_files. KHÔNG ghi bảng,
KHÔNG deploy, KHÔNG chạm zones.json. --emit-section của v1 không đổi.
"""
import datetime
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pre_boom_radar as v1  # noqa: E402

PT = v1.PT
HF = v1.HF
DAY = datetime.datetime.now(PT).strftime("%Y-%m-%d")
TODAY = datetime.date.fromisoformat(DAY)

# ---------------------------------------------------------------- universe
SU = v1.load_json("sector_universe.json")
SECTORS_V2 = SU["sectors"]
TICKER_SECTOR_V2 = {}
for skey, s in SECTORS_V2.items():
    for t in s["members"]:
        TICKER_SECTOR_V2.setdefault(t, skey)

# ------------------------------------------------------- FDA catalyst layer
# (ticker, date, label, source) — ngày đã đối chiếu trên trang nguồn
# lúc crawl 09/12/2026. Nguồn chính: BiopharmaWatch "FDA Calendar
# Q4 2026" (biopharmawatch.com); CORT + VRTX: 2 Minute Medicine
# "Upcoming FDA decisions" (2minutemedicine.com).
FDA_CATALYSTS = [
    ("VNDA", "2026-12-12", "PDUFA imsidolimab", "BiopharmaWatch"),
    ("CORT", "2026-12-17", "PDUFA relacorilant (Cushing)",
     "2 Minute Medicine"),
    ("MLYS", "2026-12-22", "PDUFA lorundrostat (tăng huyết áp)",
     "BiopharmaWatch"),
    ("GILD", "2026-12-23", "PDUFA anito-cel (đa u tủy)",
     "BiopharmaWatch"),
    ("PRAX", "2026-12-27", "PDUFA relutrigine (động kinh/SCN2A)",
     "BiopharmaWatch"),
    ("COGT", "2026-12-30", "PDUFA bezuclastinib (NonAdvSM)",
     "BiopharmaWatch"),
    ("DYN", "2027-01-21", "PDUFA z-rostudirsen (DMD)", "BiopharmaWatch"),
    ("INSM", "2027-01-28", "PDUFA ARIKAYCE mở rộng nhãn (MAC)",
     "BiopharmaWatch"),
    ("PRAX", "2027-01-29", "PDUFA ulixacaltamide (run vô căn)",
     "BiopharmaWatch"),
    ("GILD", "2027-02-02", "PDUFA Yeztugo mở rộng nhãn",
     "BiopharmaWatch"),
    ("BBIO", "2027-02-04", "PDUFA infigratinib uống (achondroplasia)",
     "BiopharmaWatch"),
    ("ARQT", "2027-02-23", "PDUFA ZORYVE mở rộng nhãn",
     "BiopharmaWatch"),
    ("CGEM", "2027-02-27", "PDUFA zipalertinib (NSCLC)",
     "BiopharmaWatch"),
    ("VRTX", "2027-02-28", "PDUFA povetacicept (IgAN) — gia hạn từ "
     "30/11/2026", "2 Minute Medicine"),
    ("BMRN", "2027-02-28", "PDUFA VOXZOGO mở rộng nhãn",
     "BiopharmaWatch"),
    ("EXEL", "2027-03-03", "PDUFA zanzalintinib + atezolizumab (CRC)",
     "BiopharmaWatch"),
]
# Catalyst dạng CỬA SỔ (không ngày cụ thể) — ghi nhận, KHÔNG chấm điểm.
WINDOW_CATALYSTS = {
    "SMMT": "Readout HARMONi-3 (ivonescimab, cánh squamous — PFS): "
            "hướng dẫn Q4/2026, không có ngày cụ thể → CHƯA XÁC MINH "
            "ngày. ⚠️ FDA đã ra CRL cho ivonescimab ngày 15/11/2026 "
            "(PDUFA 14/11 trượt: PFS đạt nhưng OS chưa ý nghĩa thống "
            "kê) — nguồn: FDA CRL BLA 761524 + bioradar.io.",
    "MBX": "Dữ liệu Phase 1 MBX 4291 (GLP-1/GIP) cohort đầu: hướng "
           "dẫn Q4/2026 (báo cáo Q3 ngày 09/11/2026), không ngày cụ "
           "thể → CHƯA XÁC MINH ngày. Readout chính canvuparatide "
           "Phase 3 (oPTimize): tuyển xong H2/2027, số liệu đầu 2028.",
    "MRNA": "KHÔNG có catalyst nhị phân có ngày xác minh được trong "
            "90 ngày: các mốc trên Biolyst là mốc tiến độ thử nghiệm "
            "(không phải readout); Accel Financials ghi 'readout kế "
            "tiếp 02/2027 Phase 3'; earnings dự kiến ~12/02/2027 CHƯA "
            "được công ty xác nhận.",
}
# Có ngày nhưng KHÔNG dùng chấm điểm (xung đột/mơ hồ) — liệt kê ở mục gaps.
UNVERIFIED_CATALYSTS = [
    ("AGIO", "2027-02-01", "PDUFA mitapivat sNDA (thalassemia) — "
     "XUNG ĐỘT NGUỒN: Agios công bố 30/10/2026 ghi 01/02/2027, "
     "BiopharmaWatch ghi 01/11/2026 (đã qua) → chưa xác minh, không "
     "chấm điểm."),
    ("IBRX", "2027-01-06", "sBLA Anktiva — BiopharmaWatch ghi "
     "ANKTIVA đã được duyệt sớm và đã rời lịch → chưa xác minh, "
     "không chấm điểm."),
    ("NTLA", "2027-03-10", "PDUFA lonvo-z — 91 ngày, NGOÀI cửa sổ "
     "90 ngày → chỉ ghi nhận, không chấm điểm."),
]
FDA_BY_TICKER = {}
for t, d, label, src in FDA_CATALYSTS:
    FDA_BY_TICKER.setdefault(t, []).append((d, label, src))


def fda_points(days):
    """Bậc thang mở rộng cho catalyst FDA 31–90 ngày (v1 dừng ở 30)."""
    if days <= 45:
        return 5
    if days <= 60:
        return 4
    if days <= 90:
        return 3
    return 0


def tier_of(total, m, pace):
    vol_in = (pace is not None and pace >= 1.3) or m["vol_build"] >= 1.3
    if m["px"] > m["trigger"] and pace is not None and pace >= 1.5:
        return "🚀 NỔ"
    if total >= 70 and 0 <= m["dist_trig"] <= 2 and vol_in:
        return "🔥 CHẠM NGÒ"
    if total >= 55:
        return "🌱 NẤU"
    return ""


# ------------------------------------------------------------- PDUFA bell
# Tom duyệt 09/12/2026 ~08:52 PT: chuông cho mã đạt nấc (≥55đ) có
# catalyst FDA CÓ NGÀY ĐÃ XÁC MINH (PDUFA/readout trong FDA_BY_TICKER)
# còn ≤14 ngày. Catalyst dạng cửa sổ quý (WINDOW_CATALYSTS) KHÔNG có
# trong FDA_BY_TICKER → không bao giờ chuông. Watermark: mỗi mã chuông
# tối đa 1 lần khi vào cửa sổ ≤14 ngày + 1 lần khi lên nấc (🌱→🔥→🚀)
# trong cùng cửa sổ/catalyst.
WM_PATH = os.path.join(HF, "pre_boom_pdufa_watermark.json")
TIER_RANK = {"🌱 NẤU": 1, "🔥 CHẠM NGÒ": 2, "🚀 NỔ": 3}
BELL_WINDOW_DAYS = 14


def bell_zone_txt(r):
    z = r["zone"]
    if z and not r["excluded"] and "entry" in z and "cut" in z:
        return f"vùng duyệt ${z['entry'][0]:g}–${z['entry'][1]:g}"
    return "chưa có vùng — ứng viên canh"


def run_bell(results):
    try:
        with open(WM_PATH) as f:
            wm = json.load(f)
    except Exception:
        wm = {}
    fired = []
    for r in results:
        if r.get("excluded"):
            continue
        rank = TIER_RANK.get(r["tier"], 0)
        if rank == 0 or r["total"] < 55:
            continue
        best = None  # catalyst có ngày xác minh sớm nhất trong cửa sổ
        for d, label, _src in FDA_BY_TICKER.get(r["ticker"], []):
            days = (datetime.date.fromisoformat(d) - TODAY).days
            if 0 <= days <= BELL_WINDOW_DAYS and (
                    best is None or d < best[0]):
                best = (d, label, days)
        if not best:
            continue
        d, label, days = best
        rec = wm.get(r["ticker"])
        if rec and rec.get("catalyst_date") == d \
                and rec.get("rank", 0) >= rank:
            continue  # đã chuông cho cửa sổ này ở nấc bằng/cao hơn
        drug = label[len("PDUFA "):] if label.startswith("PDUFA ") \
            else label
        dd = datetime.date.fromisoformat(d).strftime("%d/%m/%Y")
        m = r["m"]
        print(f"PDUFA-BELL: {r['ticker']} · {r['tier']} {r['total']}đ · "
              f"{drug} PDUFA {dd} (còn {days} ngày) · "
              f"giá ${m['px']:,.2f} · trigger ${m['trigger']:,.2f} · "
              f"{bell_zone_txt(r)}")
        fired.append(r["ticker"])
        wm[r["ticker"]] = {"catalyst_date": d, "tier": r["tier"],
                           "rank": rank, "belled_on": DAY}
    os.makedirs(HF, exist_ok=True)
    with open(WM_PATH, "w") as f:
        json.dump(wm, f, ensure_ascii=False, indent=1)
    print(f"PDUFA-BELL count={len(fired)} · watermark -> {WM_PATH}")
    return fired


def main():
    now = datetime.datetime.now(PT)
    el = v1.elapsed_frac(now)
    zones = v1.load_json("zones.json")
    excluded = set(zones.get("_excluded", []))
    pdoc = v1.load_json("prices.json")
    prices = pdoc.get("q", {})
    prices_ts = pdoc.get("ts", "?")
    si = v1.load_json("short_interest.json")
    lev_inv = v1.load_lev_map()

    # merged catalysts: v1 (boom_watch + tinhhoa) + FDA layer (earliest)
    cats = v1.load_catalysts()
    cat_src = {t: "boom_watch/tinhhoa" for t in cats}
    for t, entries in FDA_BY_TICKER.items():
        d, label, src = min(entries)
        if t not in cats or d < cats[t][0]:
            cats[t] = (d, f"[FDA] {label}")
            cat_src[t] = src

    universe = set(TICKER_SECTOR_V2) | {
        t for t in zones if not t.startswith("_")}
    # Mã _excluded không bao giờ vào radar/SẮP ĐẠT/PDUFA bell.
    universe = {t for t in universe if t not in excluded}
    print(f"universe={len(universe)} (sector members="
          f"{len(TICKER_SECTOR_V2)}) fetching daily candles...")
    data = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        for t, rows in ex.map(v1.fetch_daily, sorted(universe)):
            if rows:
                data[t] = rows
    print(f"candles ok={len(data)}")

    mets = {}
    for t, rows in data.items():
        live = prices.get(t, [None])[0]
        m = v1.metrics(rows, live)
        if t in prices:
            m["day_pct"] = prices[t][1]
        else:  # ngoài bảng: % ngày từ 2 nến cuối (nến nay đang chạy)
            m["day_pct"] = (rows[-1][3] / rows[-2][3] - 1) * 100 \
                if len(rows) >= 2 and rows[-2][3] else 0.0
        m["today_pace"] = (rows[-1][4] / el) / m["avg20_vol"] \
            if m["avg20_vol"] else None
        # nền quan sát (cho mã chưa có vùng duyệt)
        seg = rows[-m["base_len"]:]
        m["base_lo"] = min(r[2] for r in seg)
        m["base_hi"] = max(r[1] for r in seg)
        mets[t] = m

    # ---------------- sector aggregation (công thức nhiệt như v1)
    sec_rows = []
    for skey, s in SECTORS_V2.items():
        mem = [t for t in s["members"] if t in mets]
        if len(mem) < 2:
            continue
        green = sum(1 for t in mem if mets[t]["day_pct"] > 0)
        avg_pct = sum(mets[t]["day_pct"] for t in mem) / len(mem)
        coiling = [t for t in mem if mets[t]["base_range_pct"] <= 8]
        paces = [mets[t]["today_pace"] for t in mem
                 if mets[t]["today_pace"]]
        avg_pace = sum(paces) / len(paces) if paces else 0
        cat_n = sum(1 for t in mem if t in cats)
        heat = (avg_pct * 4 + (green / len(mem)) * 20
                + len(coiling) * 4 + min(avg_pace, 2) * 8 + cat_n * 4)
        sec_rows.append({
            "key": skey, "label": s["label"], "n": len(mem),
            "n_declared": len(s["members"]), "green": green,
            "avg_pct": avg_pct, "coiling": coiling,
            "avg_pace": avg_pace, "cat_n": cat_n, "heat": heat,
        })
    sec_rows.sort(key=lambda r: -r["heat"])
    heat_pts = {r["key"]: max(0, 8 - i * 2)
                for i, r in enumerate(sec_rows)}

    # ---------------- ticker scoring
    results = []
    for t, m in mets.items():
        skey = TICKER_SECTOR_V2.get(t, "other")
        zone = zones.get(t)
        total, bd, _tier, cat_note, dtc = v1.score(
            t, m, zone, t in excluded, cats, si,
            heat_pts.get(skey, 0), t in lev_inv, m["today_pace"])
        # mở rộng FDA 31–90 ngày
        fda_note = ""
        if t in FDA_BY_TICKER and cat_src.get(t) in (
                "BiopharmaWatch", "2 Minute Medicine"):
            d = cats[t][0]
            days = (datetime.date.fromisoformat(d) - TODAY).days
            if 31 <= days <= 90:
                add = fda_points(days)
                new_cat = min(30, bd["catalyst"] + add)
                total += new_cat - bd["catalyst"]
                bd["catalyst"] = new_cat
                fda_note = f" (+{add}đ FDA {days}d)"
        tier = tier_of(total, m, m["today_pace"])
        results.append({
            "ticker": t, "sector": skey, "total": total, "bd": bd,
            "tier": tier, "m": m, "zone": zone,
            "excluded": t in excluded, "cat": cat_note,
            "cat_src": cat_src.get(t, ""), "fda_note": fda_note,
            "dtc": dtc, "veh": lev_inv.get(t, []),
            "binary": (t in FDA_BY_TICKER or t in WINDOW_CATALYSTS)
                      and t != "MRNA",  # MRNA: ghi chú 'không có ngày'
            "window_cat": WINDOW_CATALYSTS.get(t, ""),
        })
    results.sort(key=lambda r: -r["total"])
    sig = [r for r in results if r["tier"] and not r["excluded"]]
    by_t = {r["ticker"]: r for r in results if not r["excluded"]}

    def zone_txt(r):
        z = r["zone"]
        if z and not r["excluded"] and "entry" in z and "cut" in z:
            tg = "→".join(f"${x:g}" for x in z.get("targets", []))
            return (f"✅ VÙNG DUYỆT {z.get('book', '')} "
                    f"${z['entry'][0]:g}–${z['entry'][1]:g} · Chốt {tg}"
                    f" · Cắt đóng <${z['cut']:g}")
        if r["excluded"]:
            return "⛔ vùng CHẾT (_excluded) — không tính an toàn"
        if z:
            return ("⏳ có dòng trong zones.json dạng WATCH — chờ dựng "
                    "nền, CHƯA phải vùng duyệt")
        m = r["m"]
        return (f"⚪ CHƯA CÓ VÙNG DUYỆT — ứng viên canh, ghi chú quan "
                f"sát (KHÔNG phải vùng duyệt): nền {m['base_len']} "
                f"phiên ${m['base_lo']:,.2f}–${m['base_hi']:,.2f} · "
                f"trigger ${m['trigger']:,.2f}")

    def block(r, show_sector=False):
        m = r["m"]
        out = []
        head = f"### {r['tier'] or '—'} {r['ticker']} · {r['total']}đ"
        if show_sector:
            head += f" · {SECTORS_V2.get(r['sector'], {}).get('label', r['sector'])}"
        out.append(head)
        out.append(
            f"- Giá ${m['px']:,.2f} ({m['day_pct']:+.2f}% hôm nay) · "
            f"Trigger ${m['trigger']:,.2f} · cách "
            f"{m['dist_trig']:+.2f}% · Vol pace "
            f"{m['today_pace']:.2f}x TB20" if m["today_pace"] else
            f"- Giá ${m['px']:,.2f} ({m['day_pct']:+.2f}% hôm nay) · "
            f"Trigger ${m['trigger']:,.2f} · cách "
            f"{m['dist_trig']:+.2f}%")
        out.append(
            f"- Điểm: Thuốc nổ {r['bd']['catalyst']}/30{r['fda_note']}"
            f" · Nén {r['bd']['compression']}/30 (nền "
            f"{m['base_len']} phiên, biên {m['base_range_pct']:.1f}%"
            f"{', hẹp dần' if m['narrowing'] else ''}"
            f"{', đáy nâng' if m['lows_up'] else ''}"
            f"{', vol khô' if m['dry_vol'] else ''}) · Tiền sớm "
            f"{r['bd']['early_money']}/25 (OBV {m['obv_norm']:+.2f} · "
            f"xanh/đỏ {m['ud_ratio']:.2f} · build "
            f"{m['vol_build']:.2f}x · "
            f"{'trên' if m['above_ma20'] else 'dưới'} MA20) · An toàn "
            f"{r['bd']['safety']}/15")
        out.append(f"- {zone_txt(r)}")
        if r["cat"]:
            out.append(f"- 💊 Catalyst: {r['cat']} "
                       f"[nguồn: {r['cat_src']}]")
        for d, label, src in FDA_BY_TICKER.get(r["ticker"], []):
            days = (datetime.date.fromisoformat(d) - TODAY).days
            out.append(f"- 💊 FDA: {label} — {d} ({days} ngày) "
                       f"[nguồn: {src}]")
        if r["window_cat"]:
            out.append(f"- 💊 Catalyst cửa sổ: {r['window_cat']}")
        if r["sector"] == "biotech":
            si_e = si.get(r["ticker"])
            si_txt = (f"DTC {si_e['dtc']:.1f} (13/11/2026)"
                      if si_e else "không có trong short_interest.json")
            out.append(f"- ⚠️ Rủi ro biotech: sự kiện nhị phân = "
                       f"{'CÓ' if r['binary'] else 'không thấy ≤90d'}"
                       f" · short interest: {si_txt} · Sổ 3 size nhỏ "
                       f"nếu xét")
        if r["dtc"] is not None and r["sector"] != "biotech":
            out.append(f"- 🩳 Short interest: DTC {r['dtc']:.1f} "
                       f"(13/11/2026)")
        if r["veh"]:
            out.append(f"- 🚗 Xe 2x: {', '.join(r['veh'])}")
        out.append("")
        return out

    def miss_reason(r):
        m = r["m"]
        why = []
        if r["bd"]["catalyst"] < 10:
            why.append(f"Thuốc nổ chỉ {r['bd']['catalyst']}/30 "
                       f"(thiếu catalyst có ngày gần)")
        if r["bd"]["compression"] < 18:
            why.append(f"nền chưa nén đủ ({r['bd']['compression']}/30, "
                       f"biên {m['base_range_pct']:.1f}%/"
                       f"{m['base_len']} phiên)")
        if r["bd"]["early_money"] < 12:
            why.append(f"tiền sớm yếu ({r['bd']['early_money']}/25, "
                       f"OBV {m['obv_norm']:+.2f}, build "
                       f"{m['vol_build']:.2f}x)")
        if r["bd"]["safety"] == 0:
            why.append("An toàn 0/15 (chưa có vùng duyệt)")
        if m["dist_trig"] < -3:
            why.append(f"đã chạy xa khỏi trigger "
                       f"({m['dist_trig']:+.1f}% — qua điểm, không "
                       f"phải 'sắp nổ' nữa)")
        if m["dist_trig"] > 8:
            why.append(f"còn xa trigger {m['dist_trig']:+.1f}%")
        return "; ".join(why) if why else "tổng điểm dưới 55"

    # ---------------- report
    L = []
    L.append(f"# 💣 PRE-BOOM RADAR v2 — {DAY} (vũ trụ mở rộng)")
    L.append(f"_Quét lúc {now.strftime('%H:%M PT %d/%m/%Y')} · giá "
             f"prices.json ts {prices_ts} (mã ngoài bảng: nến ngày "
             f"Yahoo) · nến 3 tháng · vũ trụ {len(mets)} mã có nến "
             f"(v1: 217) · mô hình 100đ như v1 + tầng FDA ≤90d_")
    L.append("")
    L.append("## 🌋 A) SECTOR — xếp theo nhiệt (breadth đầy đủ)")
    L.append("| # | Sector | Mã có nến/tổng | % xanh | TB % hôm nay "
             "| Mã đang nén | Vol pace TB | Catalyst có ngày | Nhiệt |")
    L.append("|---|--------|------|--------|--------------|------"
             "--------|-------------|---------------|-------|")
    for i, r in enumerate(sec_rows, 1):
        L.append(
            f"| {i} | {r['label']} | {r['n']}/{r['n_declared']} | "
            f"{r['green']}/{r['n']} | {r['avg_pct']:+.2f}% | "
            f"{len(r['coiling'])} | {r['avg_pace']:.2f}x | "
            f"{r['cat_n']} | {r['heat']:.0f} |")
    L.append("")
    L.append("Mã đang nén theo sector: " + " · ".join(
        f"{r['label']}: {', '.join(r['coiling'][:10])}"
        for r in sec_rows if r["coiling"]))
    L.append("")
    L.append("## 🧬 B) BIOTECH — ứng viên đạt nấc (🌱 ≥55 / 🔥)")
    bio_sig = [r for r in sig if r["sector"] == "biotech"]
    L.append(f"_{len(bio_sig)} mã biotech đạt nấc trên tổng "
             f"{sum(1 for r in results if r['sector'] == 'biotech')} "
             f"mã biotech có nến._")
    L.append("")
    if not bio_sig:
        L.append("_Không mã biotech nào đạt 🌱 hôm nay._")
        L.append("")
    for r in bio_sig:
        L += block(r)
    L.append("### 🔍 4 mã Tom nêu đích danh — điểm hiện tại")
    for t in ("MRNA", "SMMT", "MBX", "AVAV"):
        r = by_t.get(t)
        if r is None:
            L.append(f"### — {t}: KHÔNG lấy được nến Yahoo hôm nay")
            L.append("")
            continue
        L += block(r, show_sector=True)
        if not r["tier"]:
            L.append(f"- ❌ Chưa đạt nấc — lý do: {miss_reason(r)}")
            L.append("")
    L.append("## 🎯 C) CÁC SECTOR CÒN LẠI — tín hiệu 🌱/🔥/🚀")
    rest = [r for r in sig if r["sector"] != "biotech"]
    L.append(f"_{len(rest)} mã._")
    L.append("")
    if not rest:
        L.append("_Không có tín hiệu ngoài biotech._")
        L.append("")
    for r in rest:
        L += block(r, show_sector=True)
    L.append("## ⚠️ D) KHOẢNG TRỐNG DỮ LIỆU (nói thẳng)")
    L.append("- Tầng FDA: lịch PDUFA lấy từ BiopharmaWatch + 2 Minute "
             "Medicine (crawl 09/12/2026) — 16 dòng có ngày đã đối "
             "chiếu trên trang nguồn. Readout Phase 2/3 không có "
             "ngày công khai chính xác cho phần lớn mã (chỉ có cửa "
             "sổ quý) → các mã như SMMT/MBX chỉ ghi cửa sổ, KHÔNG "
             "chấm điểm catalyst theo ngày.")
    for t, d, note in UNVERIFIED_CATALYSTS:
        L.append(f"- {t} {d}: {note}")
    L.append("- JPM Healthcare Conference 11–14/01/2027 = sóng "
             "catalyst TOÀN NGÀNH biotech (trình bày + M&A thường "
             "công bố ở đây) — ghi nhận bối cảnh, không chấm điểm "
             "từng mã.")
    L.append("- Float shares: Yahoo chart API không trả float → "
             "thành phần 'float thấp' của Thuốc nổ vẫn NOT-SCORED "
             "(như v1). Short interest chỉ có DTC, dữ liệu "
             "13/11/2026 (chậm ~4 tuần), 103 mã — phần lớn biotech "
             "mới mở rộng KHÔNG có trong file (kể cả MBX).")
    L.append("- Options/call flow + VWAP: không có nguồn đáng tin "
             "trong pipeline — không chấm (như v1).")
    L.append("- IBB: chỉ bổ sung các mã lớn ngoài XBI (file đầy đủ "
             "244 mã không trích xuất hết) — XBI 157 là xương sống "
             "biotech. ITA chỉ có top qua snippet. QTUM chỉ thêm 2 "
             "mã quantum thuần. SOXX/SMH dùng lại danh sách v1.")
    L.append(f"- {len(universe) - len(mets)} mã trong vũ trụ không "
             f"lấy được ≥25 nến ngày (mã mới IPO/ngừng giao dịch/"
             f"ticker đổi) — đã loại khỏi chấm điểm.")
    L.append("- Giá mã ngoài prices.json = close nến ngày đang chạy "
             "của Yahoo (có thể chậm hơn giá bảng vài phút); pace "
             "đầu phiên còn nhiễu.")
    report = "\n".join(L) + "\n"

    os.makedirs(HF, exist_ok=True)
    rpath = os.path.join(HF, f"pre_boom_radar_v2_{DAY}.md")
    jpath = os.path.join(HF, "pre_boom_journal.jsonl")
    with open(rpath, "w") as f:
        f.write(report)
    with open(jpath, "a") as f:
        for r in sig:
            f.write(json.dumps({
                "date": DAY, "ts_pt": now.strftime("%H:%M PT"),
                "run": "v2", "ticker": r["ticker"],
                "sector": r["sector"], "tier": r["tier"],
                "score": r["total"], "bd": r["bd"],
                "price": round(r["m"]["px"], 2),
                "trigger": round(r["m"]["trigger"], 2),
                "dist_trig_pct": round(r["m"]["dist_trig"], 2),
                "vol_pace": round(r["m"]["today_pace"], 2)
                if r["m"]["today_pace"] else None,
                "zone": r["zone"], "catalyst": r["cat"],
                "outcome": None,
            }, ensure_ascii=False) + "\n")
    print(f"report -> {rpath}")
    print(f"signals={len(sig)} (biotech={len(bio_sig)}) "
          f"journal appended -> {jpath}")
    for r in sig:
        print(f"  {r['tier']} {r['ticker']} [{r['sector']}] "
              f"{r['total']}đ trig {r['m']['dist_trig']:+.2f}% "
              f"pace {r['m']['today_pace']:.2f}x")
    for t in ("MRNA", "SMMT", "MBX", "AVAV"):
        r = by_t.get(t)
        if r:
            print(f"  FOCUS {t}: {r['total']}đ tier='{r['tier']}' "
                  f"bd={r['bd']}")
    # DỰNG LẠI NHÓM RADAR TỪ QUÉT v2 (Tom bắt lỗi 09/12 ~09:56:
    # kết quả v2 chỉ nằm trong chat/report, bảng đứng ở bản v1 08:16).
    # Mỗi lượt chạy v2 (3 mốc chấm 06:07/09:42/12:07 + chuông) đều
    # render lại CẢ tầng sector (khối ngành) + danh sách mã + dải
    # 👀 SẮP ĐẠT rồi splice vào đầu mục sec-boom (gộp mục 09/12 —
    # marker BOOMRADAR-AUTO) qua board_io — không để bản cũ đứng yên.
    try:
        waves = {}
        for skey, s in SECTORS_V2.items():
            ds = sorted(cats[t][0] for t in s["members"] if t in cats)
            if ds:
                def _dm(iso):
                    d = datetime.date.fromisoformat(iso)
                    return d.strftime("%d/%m")
                # Dòng 3 thẻ ngành — viết dễ hiểu, viết rõ chữ
                # viết tắt ngay lần đầu (redesign 09/12).
                lbl = ("sóng ngày FDA quyết định duyệt thuốc (PDUFA)"
                       if skey == "biotech" else "sóng sự kiện")
                w = (f"💊 Sắp có {len(ds)} sự kiện có ngày rõ — "
                     f"{lbl} {_dm(ds[0])}–{_dm(ds[-1])}")
                if skey == "biotech":
                    w += " · hội nghị JPM Healthcare 11–14/01/2027"
                waves[skey] = w
        # 👀 SẮP ĐẠT: 45–54đ chưa có nấc (gộp mục 09/12 — dải canh
        # ở cuối nhóm radar trong sec-boom).
        near = [r for r in results
                if not r["tier"] and not r["excluded"]
                and 45 <= r["total"] < 55][:10]
        region, n_blocks, counts = v1.render_section(
            sec_rows, sig, pdoc, now, waves=waves, near=near)
        section = (
            v1.BOOMRADAR_CSS + "\n"
            '<div class="sec" id="sec-boom">\n'
            "<h2>💥 SẮP BÙNG NỔ X2–X10</h2>\n"
            + v1.RADAR_OPEN + "\n" + region + "\n" + v1.RADAR_CLOSE
            + "\n</div>")
        frag = os.path.join(HF, "pre_boom_section_fragment.html")
        with open(frag, "w", encoding="utf-8") as f:
            f.write(section)
        print(f"SECTION v2 blocks={n_blocks} counts={counts} "
              f"near={len(near)} sectors={len(sec_rows)} -> {frag}")
        v1._splice_canon(region)
    except Exception as e:  # noqa: BLE001
        print(f"SECTION v2 render/splice-skip: {e}")
    if "--bell" in sys.argv:
        run_bell(results)


if __name__ == "__main__":
    main()
