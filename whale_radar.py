#!/usr/bin/env python3
"""🐋 WHALE RADAR — dấu vết TIỀN LỚN GOM THẦM + CANH REBOUND + SẮP BÙNG.

Tom lệnh 31/10/2026: "Điều hay nhất là tìm được dòng tiền lớn đang âm
thầm gom hàng mạnh." Script này chấm điểm từ NẾN NGÀY ĐÃ HOÀN TẤT
(Yahoo chart API, lọc date < hôm nay PT — luật bộ ba đóng cửa):

- GOM THẦM (whale): 20 phiên gần nhất phe mua thắng volume (ACC —
  tỉ lệ volume ròng có dấu), volume 5 phiên cao hơn TB 20 phiên,
  giá khỏe hơn SPY (RS dương) mà CHƯA chạy xa khỏi nền -> tay to
  đang đỡ giá trong im lặng, không phải đuổi đỉnh.
- CANH REBOUND: rớt sâu khỏi đỉnh 52w + volume cạn dần + giá ngóc
  lên khỏi đáy 10 phiên -> hàng chờ bật.
- SẮP BÙNG (coil): nền 20 phiên nén chặt (biên <=12%) + volume vào
  sớm + giá áp sát đỉnh nền -> chờ phá nền.

Kết quả ghi whale_radar.json + dựng khối tĩnh vào sec-hot (🐋/🚀) và
sec-radar (🎯 rebound — 02/12 thay sec-watch). Đây là DẤU VẾT thống kê từ nến ngày, không
phải băng giao dịch nội bộ — luôn ghi rõ bằng chứng số, không verdict.
Lỗi fetch từng mã: bỏ qua mã đó; lỗi toàn cục: giữ nguyên bảng.
"""
import concurrent.futures as cf
import datetime
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")
REPO_HTML = os.path.join(HERE, "index.html")
OUT = os.path.join(HERE, "whale_radar.json")
UA = {"User-Agent": "Mozilla/5.0 (bang-market-live whale radar)"}


def today_pt():
    tz = datetime.timezone(datetime.timedelta(hours=-7))
    return datetime.datetime.now(tz).date()


def fetch_candles(t):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
           "?range=3mo&interval=1d")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    res = d["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    today = today_pt()
    rows = []
    for i, tstamp in enumerate(ts):
        dt = datetime.datetime.fromtimestamp(
            tstamp, datetime.timezone(datetime.timedelta(hours=-7))).date()
        c, v = q["close"][i], q["volume"][i]
        if c is None or v is None or dt >= today:
            continue
        rows.append((dt, float(c), float(v)))
    return rows


def analyze(t, rows, spy_rows, hi52):
    if len(rows) < 40:
        return None
    closes = [r[1] for r in rows]
    vols = [r[2] for r in rows]
    px = closes[-1]
    c20, v20 = closes[-20:], vols[-20:]
    # ACC: tỉ lệ volume ròng có dấu 20 phiên (mua thắng = dương)
    signed = 0.0
    tot = 0.0
    for i in range(len(closes) - 20, len(closes)):
        dv = vols[i]
        tot += dv
        if closes[i] > closes[i - 1]:
            signed += dv
        elif closes[i] < closes[i - 1]:
            signed -= dv
    acc = signed / tot if tot else 0.0
    vtrend = (sum(vols[-5:]) / 5) / (sum(v20) / 20) if sum(v20) else 0.0
    rs = 0.0
    if spy_rows and len(spy_rows) >= 11:
        rs = (px / closes[-11] - 1) - (spy_rows[-1][1] / spy_rows[-11][1] - 1)
    flat = (max(c20) - min(c20)) / px if px else 1.0
    dist_top = px / max(c20) - 1  # <=0: cách đỉnh nền 20 phiên
    hi = hi52.get(t)
    disc = (px / hi - 1) if hi else None
    low10 = min(closes[-10:])
    sprout = px / low10 - 1 if low10 else 0.0
    dry = (sum(vols[-5:]) / 5) / (sum(vols[-20:]) / 20) if sum(vols[-20:]) else 1.0
    return {"t": t, "px": px, "acc": acc, "vtrend": vtrend, "rs": rs,
            "flat": flat, "dist_top": dist_top, "disc": disc,
            "sprout": sprout, "dry": dry,
            "date": rows[-1][0].isoformat()}


def score_whale(a):
    if a["acc"] < 0.20 or a["vtrend"] < 1.10 or a["rs"] < -0.01:
        return 0.0
    if a["dist_top"] < -0.12:  # đã rớt xa đỉnh nền = không phải gom êm
        return 0.0
    return (a["acc"] * 2 + (a["vtrend"] - 1) + a["rs"] * 3)


def score_coil(a):
    if a["flat"] > 0.12 or a["vtrend"] < 1.20 or a["dist_top"] < -0.03:
        return 0.0
    return ((0.12 - a["flat"]) * 5 + (a["vtrend"] - 1) + max(0.0, a["rs"]))


def score_rebound(a):
    if a["disc"] is None or a["disc"] > -0.25:
        return 0.0
    if a["sprout"] < 0.03:
        return 0.0
    return ((-a["disc"]) + a["sprout"] * 2
            + (0.3 if a["acc"] > 0 else 0.0)
            + (0.2 if a["dry"] < 0.9 else 0.0))


def fmt_px(p):
    return f"${p:,.2f}"


# Xe x2 của mã radar — CHỈ mã đã verify còn giao dịch thật (31/10):
# LMTL (Direxion, vol ~23k/ngày) + RTXG (Leverage Shares, ~27k/ngày)
# đều MỎNG -> gắn tem cảnh báo. ASTX/RKLX đã có sẵn trong mục đòn bẩy.
# NKE: NKEL có hồ sơ cũ (AXS) nhưng không còn giá hiện tại -> KHÔNG liệt
# kê như xe giao dịch được. RCL/AXON/SMMT/AVAV/VTV: không có xe đơn mã.
RADAR_VEHICLES = {
    "LMT": ("LMTL", "⚠️ Vol mỏng ~23k cp/ngày — lệnh nhỏ, spread rộng"),
    "RTX": ("RTXG", "⚠️ Vol mỏng ~27k cp/ngày — lệnh nhỏ, spread rộng"),
    "ASTS": ("ASTX", "✅ Đã có khối riêng trong mục bên dưới"),
    "RKLB": ("RKLX", "✅ Đã có khối riêng trong mục bên dưới"),
}

SI_CACHE = {}


def si_label(t):
    """Nhãn short từ cache Nasdaq (short_interest.py) — chỉ gắn khi
    short đáng kể (DTC >= 3); DTC >= 10 = cực nặng, dễ squeeze."""
    v = SI_CACHE.get(t)
    if not v or v.get("dtc", 0) < 3:
        return ""
    dtc = v["dtc"]
    tag = "🩳 SHORT CỰC NẶNG — dễ squeeze" if dtc >= 10 else "🩳 Short nặng"
    return (f'<br>{tag}: cần {dtc:,.1f} ngày mua lại hết vị thế short '
            f'(số Nasdaq {v["date"]})')


def _zone_txt(z):
    """Bộ 3 từ zones.json — số vùng là số TĨNH ĐÚNG NGUỒN (không phải giá)."""
    if not z or not z.get("entry"):
        return ""
    lo, hi = z["entry"]
    tg = z.get("targets") or z.get("tp") or []
    if isinstance(tg, (int, float)):
        tg = [tg]
    s = f" · Vùng ${lo:g}–${hi:g}"
    if tg:
        s += " · Chốt " + "→".join(f"${x:g}" for x in tg[:2])
    if z.get("cut"):
        s += f" · Cắt <${z['cut']:g}"
    return s


def _chip_cls(a, z):
    """Màu chip theo trạng thái giá ĐÓNG (nến radar) so với vùng."""
    if not z or not z.get("entry"):
        return "zchip-n"
    if "TAM VO HIEU" in (z.get("note") or "").upper():
        return "zchip-n"
    px = a["px"]
    lo, hi = z["entry"]
    if z.get("cut") and px < z["cut"]:
        return "zchip-r"
    if lo <= px <= hi:
        return "zchip-g"
    if px < lo:
        return "zchip-y"
    return "zchip-n"


def _veh_note(veh):
    return (f'<br>↳ Có xe x2 <b>{veh}</b> — dòng xe giá sống được hệ thống '
            'gắn tự động ở lượt refresh kế tiếp.' if veh else "")


def _radar_foot(day):
    return (f'<br><span class="t">📡 Radar nến ngày đã đóng '
            f'{day[8:10]}/{day[5:7]} — số trong khối là bằng chứng nến '
            'đóng, không phải giá sống</span>')


def block_whale(a, book, z=None, veh=None):
    t = a["t"]
    day = a["date"]
    return ('<div class="alert" data-ticker="' + t + '">'
            f'<b>🐋 {t} — TIỀN LỚN ĐANG GOM THẦM</b>'
            f'<div class="zchip {_chip_cls(a, z)}">'
            f'{t} · 🐋 ĐANG GOM · Đóng {day[8:10]}/{day[5:7]} '
            f'{fmt_px(a["px"])}{_zone_txt(z)}'
            f'{" · " + book if book else ""}</div>'
            f'20 phiên: volume phe mua thắng {a["acc"]*100:,.0f}% ròng · '
            f'vol 5 phiên {a["vtrend"]:,.1f}x TB20 · khỏe hơn SPY '
            f'{a["rs"]*100:+,.1f}% (10 phiên) · giá chưa chạy xa khỏi nền'
            '<br>'
            '📰 Cớ: chờ bản tin ngày — xem TIN LỚN/💎 EARNINGS cùng ngày.'
            + si_label(t) + _veh_note(veh) + _radar_foot(day) + '</div>')


def block_coil(a, book, z=None, veh=None):
    t = a["t"]
    day = a["date"]
    return ('<div class="alert" data-ticker="' + t + '">'
            f'<b>🚀 {t} — SẮP BÙNG, NỀN NÉN</b>'
            f'<div class="zchip {_chip_cls(a, z)}">'
            f'{t} · 🚀 SẮP BÙNG · Đóng {day[8:10]}/{day[5:7]} '
            f'{fmt_px(a["px"])}{_zone_txt(z)}'
            f'{" · " + book if book else ""}</div>'
            f'Nền 20 phiên chỉ rộng {a["flat"]*100:,.0f}% · vol 5 phiên '
            f'{a["vtrend"]:,.1f}x TB20 (tiền vào sớm) · giá áp sát đỉnh '
            f'nền ({a["dist_top"]*100:+,.1f}%)'
            '<br>'
            '👀 Canh phá đỉnh nền kèm vol — bung hụt thì quay đầu nhanh.'
            + si_label(t) + _veh_note(veh) + _radar_foot(day) + '</div>')


def block_rebound(a, book, z=None, veh=None):
    t = a["t"]
    day = a["date"]
    return ('<div class="alert" data-ticker="' + t + '">'
            f'<b>🎯 {t} — ĐIỂM REBOUND CAO</b>'
            f'<div class="zchip {_chip_cls(a, z)}">'
            f'{t} · 🎯 REBOUND · Đóng {day[8:10]}/{day[5:7]} '
            f'{fmt_px(a["px"])}{_zone_txt(z)}'
            f'{" · " + book if book else ""}</div>'
            f'Đang rẻ {a["disc"]*100:,.0f}% so với đỉnh 52 tuần · đã ngóc '
            f'{a["sprout"]*100:+,.1f}% khỏi đáy 10 phiên · '
            f'volume {"cạn dần (phe bán đuối)" if a["dry"] < 0.9 else "đang trở lại"}'
            '<br>'
            '⏳ Chờ xác nhận đảo chiều (đóng giữ trên đáy + vol vào) — '
            'chế độ 🔴 chỉ canh, không bắt dao rơi.'
            + si_label(t) + _veh_note(veh) + _radar_foot(day) + '</div>')


def splice(h, sec_id, marker_a, marker_b, content):
    pat = re.compile(re.escape(marker_a) + r'.*?' + re.escape(marker_b),
                     re.S)
    block = marker_a + content + marker_b
    if marker_a in h:
        return pat.sub(lambda _: block, h, count=1)
    i = h.find(f'id="{sec_id}"')
    if i == -1:
        return h
    j = h.find('</h2>', i)
    if j == -1:
        return h
    j += len('</h2>')
    return h[:j] + block + h[j:]


def main():
    zones = json.load(open(os.path.join(HERE, "zones.json"),
                           encoding="utf-8"))
    books = {t: (v.get("book") or "") for t, v in zones.items()
             if not t.startswith("_")}
    excluded = set(zones.get("_excluded", []))
    uni = set(books)
    sm = os.path.expanduser("~/workspace/smart-money-radar/universe.txt")
    if os.path.exists(sm):
        uni |= {ln.strip() for ln in open(sm) if ln.strip()}
    global SI_CACHE
    try:
        SI_CACHE = json.load(open(os.path.join(HERE,
                                               "short_interest.json")))
    except Exception:  # noqa: BLE001
        SI_CACHE = {}
    hi52 = {}
    cf52 = os.path.join(HERE, "highs52_cache.json")
    if os.path.exists(cf52):
        try:
            hi52 = json.load(open(cf52))
        except Exception:  # noqa: BLE001
            hi52 = {}
    tickers = sorted(uni)
    vehicles = sorted({v for v, _ in RADAR_VEHICLES.values()})
    print(f"whale radar: quét {len(tickers)} mã", flush=True)
    data = {}
    veh_px = {}
    spy_rows = None
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_candles, t): t
                for t in tickers + ["SPY"] + vehicles}
        for f in cf.as_completed(futs):
            t = futs[f]
            try:
                rows = f.result()
            except Exception:  # noqa: BLE001
                continue
            if t == "SPY":
                spy_rows = rows
            elif t in vehicles:
                if rows:
                    veh_px[t] = rows[-1][1]
            else:
                data[t] = rows
    if not data or not spy_rows:
        print("WHALE FAIL: không lấy được nến — giữ nguyên bảng",
              file=sys.stderr)
        return 1
    res = []
    for t, rows in data.items():
        if t in excluded:
            continue  # mã Tom đã loại khỏi mâm: không lên bảng (luật _excluded)
        a = analyze(t, rows, spy_rows, hi52)
        if a:
            a["whale"] = score_whale(a)
            a["coil"] = score_coil(a)
            a["rebound"] = score_rebound(a)
            res.append(a)
    whales = sorted([a for a in res if a["whale"] > 0],
                    key=lambda a: -a["whale"])[:4]
    coils = sorted([a for a in res if a["coil"] > 0 and a["whale"] == 0],
                   key=lambda a: -a["coil"])[:4]
    rebounds = sorted([a for a in res if a["rebound"] > 0],
                      key=lambda a: -a["rebound"])[:6]
    day = res[0]["date"] if res else ""
    print(f"whale: {len(whales)} gom · coil: {len(coils)} · "
          f"rebound: {len(rebounds)} (nến {day})", flush=True)
    json.dump({"date": day,
               "whales": [{k: a[k] for k in ("t", "px", "acc", "vtrend", "rs")}
                          for a in whales],
               "coils": [{k: a[k] for k in ("t", "px", "flat", "vtrend")}
                         for a in coils],
               "rebounds": [{k: a[k] for k in ("t", "px", "disc", "sprout")}
                            for a in rebounds]},
              open(OUT, "w"), ensure_ascii=False, indent=1)

    def bookof(a):
        b = str(books.get(a["t"], "") or "")
        if not b:
            return ""
        return b if b.startswith("Sổ") else f"Sổ {b}"

    hot = ('<div class="alert"><b>🐋🚀 TIỀN LỚN GOM + SẮP BÙNG — '
           f'quét nến ngày {day[8:10]}/{day[5:7]} (radar 31/10)</b><br>'
           'Dấu vết từ nến ngày đã hoàn tất — mã gom thầm/sắp bùng xếp '
           'trước, kèm bằng chứng số. Không phải tín hiệu mua.</div>')
    sys.path.insert(0, HERE)
    import quick_refresh as _qr
    comp_map = getattr(_qr, "COMP_MAP", {})

    def zoneof(a):
        z = zones.get(a["t"])
        return z if isinstance(z, dict) else None

    hot += ''.join(block_whale(a, bookof(a), zoneof(a),
                               comp_map.get(a["t"])) for a in whales)
    hot += ''.join(block_coil(a, bookof(a), zoneof(a),
                              comp_map.get(a["t"])) for a in coils)
    reb = ('<div class="alert"><b>🎯 ĐIỂM REBOUND CAO NHẤT — quét '
           f'{day[8:10]}/{day[5:7]}</b><br>Rớt sâu + bán đuối + ngóc đầu '
           'sớm. Chỉ là hàng chờ xác nhận, không phải điểm vào.</div>')
    reb += ''.join(block_rebound(a, bookof(a), zoneof(a),
                                 comp_map.get(a["t"])) for a in rebounds)

    # 🚀 XE ĐÒN BẨY CỦA MÃ RADAR -> sec-leverage (Tom lệnh 31/10):
    # mã radar nào có xe x2 đã verify thì gắn xe + giá đóng gần nhất;
    # mã chưa có xe thì ghi rõ — tuyệt đối không bịa mã xe.
    lev = ('<div class="alert"><b>🚀 XE ĐÒN BẨY CỦA MÃ ĐANG ĐƯỢC GOM / '
           f'SẮP BÙNG — theo radar {day[8:10]}/{day[5:7]}</b><br>'
           'Danh sách CHUẨN BỊ: xe chỉ phát huy khi mã gốc BUNG THẬT '
           '(phá nền kèm volume) — ôm xe lúc mã gốc còn nén là bị mài '
           'mòn hao hụt. Luật Sổ 3: daytrade/swing 1–3 phiên, cắt cứng '
           'theo phiên, không ôm qua earnings mã gốc.</div>')
    radar_all = ([(a, "🐋 GOM THẦM") for a in whales]
                 + [(a, "🚀 SẮP BÙNG") for a in coils]
                 + [(a, "🎯 REBOUND") for a in rebounds])
    for a, lab in radar_all:
        u = a["t"]
        if u in RADAR_VEHICLES:
            v, warn = RADAR_VEHICLES[u]
            vtxt = (f' · xe đóng {fmt_px(veh_px[v])}'
                    if v in veh_px else '')
            lev += ('<div class="alert"><div class="zchip zchip-y">'
                    f'{v} · ⚡ XE X2 CỦA {u} · {lab}</div>'
                    f'Mã gốc {u} {fmt_px(a["px"])} — radar gắn nhãn '
                    f'{lab}{vtxt}<br>{warn}</div>')
        else:
            lev += ('<div class="alert">'
                    f'· {u} ({lab}) — chưa có xe x2 đơn mã đã xác minh, '
                    'chỉ chơi mã gốc.</div>')

    for path in (CANON, REPO_HTML):
        h = open(path, encoding="utf-8").read()
        if "BOARD_PIN" in h:
            print(f"WHALE FAIL: {path} còn sót PIN gate (đã lệnh gỡ hẳn)", file=sys.stderr)
            return 2
        h = splice(h, "sec-hot", "<!-- WHALE-AUTO -->",
                   "<!-- /WHALE-AUTO -->", hot)
        h = splice(h, "sec-radar", "<!-- REBOUND-AUTO -->",
                   "<!-- /REBOUND-AUTO -->", reb)
        # Tom 02/11: mục ĐÒN BẨY chỉ còn KHỐI CẶP (quick_refresh
        # update_leverage_pairs) — radar KHÔNG ghi LEV-AUTO vào
        # sec-leverage nữa (khối cũ trùng mã + giá kẹt snapshot).
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fo:
            fo.write(h)
        os.replace(tmp, path)
    sys.path.insert(0, HERE)
    import quick_refresh as qr
    h = open(REPO_HTML, encoding="utf-8").read()
    h, v = qr.stamp_version(h, HERE)
    for path in (CANON, REPO_HTML):
        with open(path, "w", encoding="utf-8") as fo:
            fo.write(h)
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(HERE, "deploy.py")],
                       capture_output=True, text=True, timeout=300)
    print((r.stdout or r.stderr).strip().splitlines()[-1])
    print(f"WHALE OK version={v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
