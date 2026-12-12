#!/usr/bin/env python3
"""📡 BOUNCE RADAR 3 PHÚT — Tom lệnh 15/10: signal chậm = đu đỉnh.
Quét nhẹ các mã đang yếu trong radar_watchlist.json (đỏ ≥3%), bắt tier SỚM:
  🌱 NGÓC ĐẦU: đang đỏ ≥3% + hồi ≥1.0% từ đáy (SỚM, chưa xác nhận — rủi ro cao hơn;
     ngưỡng hạ 03/12 theo lệnh Tom: báo ngay nhịp ngóc đầu đầu tiên, chờ hồi rồi mới báo = đu đỉnh)
  🔄 XÁC NHẬN: hồi ≥3% từ đáy
  🚨 MẠNH: hồi ≥5% từ đáy
  🔥 RẤT MẠNH: hồi ≥8% từ đáy
Mỗi ticker mỗi tier báo 1 lần/ngày (watermark radar_state.json).
🌊 CHẾ ĐỘ DUMP (16/10): VIX>25 hoặc ≥4 mã gãy cắt/giờ → hạ ngưỡng thêm (hồi ≥0.8%),
   thêm tier 🌊 SÓNG HỒI — săn nhịp rebounce trong phiên dump để ăn ngắn.
🔕 ÍT CHUÔNG — CHẮC TAY (Tom chốt 12/12/2026, hiệu lực T2 14/12; audit tuần
   7–11/12: bounce đúng 23,2%, bình quân −0,92% tới đóng): trong 🔴, mọi tier
   bounce/ngóc đầu KHÔNG còn chuông chat — chỉ in "RADAR BOARD-ONLY" để lên
   bảng/handoff im lặng. Chỉ 🔻 GÃY ĐÁY (bảo vệ vốn) còn "RADAR SIGNAL".
   Ngoài 🔴 giữ nguyên hành vi cũ. Cổng chung: bell_gate.py.
KHÔNG viết bảng, KHÔNG git — chỉ in signal để worker báo chat Tom ngay lập tức.
Trade-off trung thực: tier sớm bắt được giá tốt nhưng có false start;
tier xác nhận chắc hơn nhưng giá xấu hơn. Báo rõ tier để Tom tự cân.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Mozilla/5.0"}
REPO = os.path.expanduser("~/workspace/market-board")


def now_pt():
    return datetime.now(PT)


def fetch_one(ticker):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1m&range=1d"
    try:
        req = Request(url, headers=UA)
        with urlopen(req, timeout=8) as r:
            d = json.load(r)["chart"]["result"][0]["meta"]
        px = float(d["regularMarketPrice"])
        prev = float(d.get("chartPreviousClose") or d.get("previousClose") or px)
        pc = (px - prev) / prev * 100 if prev else 0
        low = float(d.get("regularMarketDayLow") or 0)
        return ticker, px, pc, low
    except Exception as e:
        print(f"  ! {ticker}: {e}", file=sys.stderr)
        return ticker, None, None, None


def fetch_vol_one(ticker):
    """Volume hôm nay (annualized) / TB 20 phiên. Chỉ dùng cho mã ứng viên sprout."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1mo"
        req = Request(url, headers=UA)
        with urlopen(req, timeout=8) as r:
            res = json.load(r)["chart"]["result"][0]
        vols = [v for v in res["indicators"]["quote"][0]["volume"] if v]
        if len(vols) < 22:
            return None
        avg = sum(vols[-21:-1]) / 20
        today = vols[-1]
        n = now_pt()
        el = max(0.1, min((n.hour * 60 + n.minute - 390) / 390, 1.0))
        return round((today / el) / avg, 1) if avg else None
    except Exception:
        return None


def main():
    n = now_pt()
    if n.weekday() >= 5:
        return
    # 26/11/2026: Thanksgiving — thị trường NGHỈ, Yahoo không có nến hôm nay;
    # gap-scan cùng lỗi đã tạo 8 gap GIẢ sáng nay (đã vá guard ở đó). Radar quét
    # nến stale sẽ tạo tier bounce GIẢ → thoát im lặng ngày lễ. Danh sách đồng
    # bộ với gap_scan.py + check 8c board_healthcheck.py.
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if n.strftime("%Y-%m-%d") in _HOL:
        return
    hm = n.hour * 60 + n.minute
    if not (390 <= hm <= 780):  # 06:30–13:00 PT
        return
    wl_path = os.path.join(REPO, "radar_watchlist.json")
    if not os.path.exists(wl_path):
        print("radar: chưa có watchlist (chờ lượt full)")
        return
    tickers = json.load(open(wl_path)).get("tickers", [])[:25]
    if not tickers:
        print("radar: watchlist rỗng — market không có mã yếu")
        return
    today = n.strftime("%Y-%m-%d")
    st_path = os.path.join(REPO, "radar_state.json")
    state = {}
    try:
        if os.path.exists(st_path):
            state = json.load(open(st_path))
    except Exception:
        pass
    if state.get("date") != today:
        state = {"date": today, "seen": {}}
    seen = state["seen"]
    lows_hist = state.get("lows", {})
    sprout_low = state.get("sprout_low", {})
    # 🌊 CHẾ ĐỘ DUMP (Tom 16/10: "lúc dump sẽ có nhịp rebounce, ăn được 1 chút còn hơn không")
    # Khi VIX >25 hoặc ≥4 mã gãy cắt trong 1 giờ → hạ ngưỡng, săn sóng hồi ngắn
    crash_mode = False
    try:
        _t, _v = fetch_one("^VIX")
        _vix = _v[0] if _v else 0
        if _vix and _v[0] >= 25:
            crash_mode = True
    except Exception:
        _vix = 0
    try:
        _zs = json.load(open(os.path.join(REPO, "zone_state.json")))
        _n = now_pt()
        _broken = 0
        for _t2, _s2 in _zs.items():
            if _s2.get("state") == "BROKEN":
                try:
                    _tt = datetime.fromisoformat(_s2.get("time", ""))
                    if (_n - _tt).total_seconds() < 3600:
                        _broken += 1
                except Exception:
                    pass
        if _broken >= 4:
            crash_mode = True
    except Exception:
        pass
    if crash_mode:
        _reason = f"VIX {_vix:.1f}" if _vix else f"{_broken} mã gãy cắt/giờ"
        print(f"radar: 🌊 CHẾ ĐỘ DUMP ({_reason}) — hạ ngưỡng săn sóng hồi")
    # ngưỡng thường vs crash — 03/12 hạ theo lệnh Tom ("báo khi nó vừa mới ngóc
    # đầu lên"): ngóc đầu thường ≥1,0% từ đáy + đỏ ≥3% (trước: ≥1,5% + đỏ ≥4%)
    _pc_thr = -3.0
    _b_thr = 0.8 if crash_mode else 1.0
    # Tom 16/10: chế độ dump CHỈ săn hàng chất lượng — có vùng duyệt hoặc blue-chip,
    # không săn rác (penny, pre-revenue, meme)
    _BLUECHIP = {
        "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "AVGO", "TSM",
        "JPM", "V", "MA", "JNJ", "UNH", "XOM", "PG", "COST", "HD",
        "SPY", "QQQ", "DIA", "SMH", "SOXX", "XLE", "XLF",
    }
    _zones = {}
    try:
        _zones = json.load(open(os.path.join(REPO, "zones.json")))
        # 24/11: zones.json có entry watch-only KHÔNG có key "entry" (merge sáng 24/11) —
        # chỉ mã CÓ entry (vùng duyệt) mới được tính chất lượng; entry thiếu key = watch-only.
        _quality = {k for k, v in _zones.items() if not k.startswith("_") and isinstance(v, dict) and v.get("entry")} | _BLUECHIP
    except Exception:
        _quality = set(_BLUECHIP)
    # 🔔 Cổng chế độ 🔴 (Tom duyệt 08/11): đọc đèn chế độ từ regime_state.json
    # (quick_refresh ghi từ nến ngày đã hoàn tất — cùng nguồn với bảng Live).
    _regime = None
    try:
        _regime = json.load(open(os.path.join(REPO, "regime_state.json"))).get("regime")
    except Exception:
        pass
    _red = _regime == "RED"
    if _red:
        print("radar: 🔴 ÍT CHUÔNG — tier bounce chỉ lên bảng, chuông chat chỉ còn 🔻 gãy đáy")

    def _zfmt(t):
        """Chuỗi ' · Vùng $X–$Y · Chốt $A→$B · Cắt đóng <$Z' từ zones.json (rỗng nếu chưa có vùng)."""
        z = _zones.get(t)
        if not z:
            return ""

        def f(x):
            try:
                v = float(x)
            except Exception:
                return str(x)
            return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"

        parts = []
        e = z.get("entry") or []
        if len(e) == 2:
            parts.append(f"Vùng ${f(e[0])}–{f(e[1])}")
        tg = z.get("targets") or []
        if tg:
            parts.append("Chốt " + "→".join("$" + f(x) for x in tg))
        if z.get("cut"):
            parts.append(f"Cắt đóng <${f(z['cut'])}")
        return (" · " + " · ".join(parts)) if parts else ""
    sigs = []        # chuông chat (RADAR SIGNAL)
    board_sigs = []  # chỉ lên bảng trong 🔴 (RADAR BOARD-ONLY)
    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(fetch_one, tickers))
    # ứng viên ngóc đầu → kiểm tra volume (chỉ mã này mới cần, tiết kiệm request)
    sprout_cands = []
    rows = []
    for t, px, pc, low in results:
        if px is None or not low:
            continue
        b = (px - low) / low * 100
        rows.append((t, px, pc, low, b))
        # 🔻 GÃY ĐÁY — phá đáy mới trong ngày = dao đang rơi (bảo quản vốn)
        prev_low = lows_hist.get(t)
        if prev_low and low < prev_low * 0.99:
            mark = f"{t}:breakdown"
            if mark not in seen:
                seen[mark] = n.isoformat()
                sigs.append(f"🔻 <b>{t} GÃY ĐÁY MỚI</b> ${low:.2f} (đáy cũ ${prev_low:.2f}) — dao đang rơi, đứng ngoài")
        # 03/12 (lệnh Tom — bắt nhịp retest): mã đã báo ngóc đầu mà rơi thủng đáy
        # sâu hơn ≥1% so với đáy lúc báo → MỞ LẠI chuông ngóc đầu cho mã đó,
        # để nhịp retest ngóc lên lần sau vẫn báo từ nhịp đầu, không câm cả ngày.
        if t in sprout_low and low < sprout_low[t] * 0.99:
            for _k in ("sprout", "sprout_vol", "wave"):
                seen.pop(f"{t}:{_k}", None)
            sprout_low[t] = low
        lows_hist[t] = low
        if pc <= _pc_thr and b >= _b_thr and b < 3.0:
            sprout_cands.append(t)
    vol_map = {}
    if sprout_cands:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for t, r in zip(sprout_cands, ex.map(fetch_vol_one, sprout_cands)):
                if r:
                    vol_map[t] = r
    for t, px, pc, low, b in rows:
        # chỉ báo tier CAO NHẤT đạt được — tránh spam 3-4 tin cho cùng 1 mã
        tier = None
        if b >= 8.0:
            tier = ("verystrong",
                    f"🔥 <b>{t} RẤT MẠNH</b> +{b:.1f}% từ đáy (đang {pc:+.1f}%)")
        elif b >= 5.0:
            tier = ("strong",
                    f"🚨 <b>{t} MẠNH</b> +{b:.1f}% từ đáy (đang {pc:+.1f}%)")
        elif b >= 3.0:
            tier = ("confirm",
                    f"🔄 <b>{t} XÁC NHẬN</b> +{b:.1f}% từ đáy (đang {pc:+.1f}%)")
        elif pc <= _pc_thr and b >= _b_thr:
            r = vol_map.get(t)
            # 🌱💰 ngóc đầu CÓ VOLUME = tín hiệu bắt đáy chất lượng cao
            if r and r >= 1.5:
                tier = ("sprout_vol",
                        f"🌱💰 <b>{t} NGÓC ĐẦU CÓ VOLUME</b> +{b:.1f}% từ đáy, vol {r}x (đang {pc:+.1f}%) — tay to vào sớm")
            elif crash_mode and t in _quality:
                tier = ("wave",
                        f"🌊 <b>{t} SÓNG HỒI</b> +{b:.1f}% từ đáy (đang {pc:+.1f}%) — CHẾ ĐỘ DUMP, ăn nhanh chốt nhanh")
            else:
                tier = ("sprout",
                        f"🌱 <b>{t} NGÓC ĐẦU</b> +{b:.1f}% từ đáy (đang {pc:+.1f}%) — SỚM, chưa xác nhận")
        if tier:
            key, html = tier
            # 🔕 Cổng 🔴 ÍT CHUÔNG (12/12): mọi tier bounce trong RED chỉ lên
            # bảng, không chuông chat — kể cả mã chất lượng. (🔻 GÃY ĐÁY ở
            # vòng trước không qua cổng này — bảo vệ vốn luôn báo.)
            html += _zfmt(t)
            mark = f"{t}:{key}"
            if mark not in seen:
                seen[mark] = n.isoformat()
                if key in ("sprout", "sprout_vol", "wave"):
                    sprout_low[t] = low
                if _red:
                    board_sigs.append(html + " — 🔴 ÍT CHUÔNG: chỉ lên bảng, không nhắn chat")
                else:
                    sigs.append(html)
    state["seen"] = seen
    state["lows"] = lows_hist
    state["sprout_low"] = sprout_low
    json.dump(state, open(st_path, "w"))
    if board_sigs:
        print("RADAR BOARD-ONLY (🔴 ít chuông — KHÔNG nhắn chat):")
        for s in board_sigs:
            print(" ", s)
    if sigs:
        print("RADAR SIGNAL:")
        for s in sigs:
            print(" ", s)
    elif not board_sigs:
        print(f"radar: quét {len(tickers)} mã yếu, không có tier mới")


if __name__ == "__main__":
    main()
