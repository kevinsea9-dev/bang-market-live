#!/usr/bin/env python3
"""🧲 CANH ĐÁY XẢ — Tom duyệt 03/12/2026 ~11:49 PT ("Ok làm luôn").

Vấn đề nó sửa: radar hồi (bounce_radar) nhìn "% đã hồi từ đáy" — số của quá
khứ. Đáy chỉ biết khi giá đã rời đáy, nhịp V bật nhanh thì chuông tới lúc
giá đã +3–8% (đu đỉnh). Cơ chế này nhìn CÁI ĐỠ ĐANG XẢY RA Ở HIỆN TẠI:
bắn ngay tại đáy xả, khi giá còn nằm sát đáy.

ĐIỀU KIỆN BẮN (đủ cả 3 — Tom chốt 03/12):
  1. XẢ + KỆ: mã CHẤT LƯỢNG (có vùng duyệt còn sống trong zones.json —
     nến ĐÓNG hôm qua chưa thủng cắt, chưa chạy qua chốt 2) đang đỏ ≥5%
     và đáy phiên chạm KỆ HỖ TRỢ MẠNH: đáy capitulation gần nhất ·
     mép dưới vùng mua · đáy 52 tuần · hoặc đáy xả của chính phiên nay.
  2. ĐỠ: đáy phiên NGỪNG THỦNG ≥2 phút (không có nến 1m nào phá đáy sâu
     hơn trong 2 phút gần nhất; retest chạm lại đáy mà không thủng = giữ).
  3. NHÍCH CÓ VOLUME: giá nhích ≥+0,3% khỏi đáy (nhưng chưa quá +2,5% —
     quá đó là radar hồi lo, báo ở đây là đã trễ) và volume nến nhích
     ≥1,2x TB 15 nến liền trước (tay to kê vào nhịp đỡ; nhích không
     volume = bẫy hồi yếu). Từ lúc lập đáy tới giờ giá CHƯA từng chạy
     quá +2,5% khỏi đáy — nhịp quay đầu phải còn nguyên, chưa bị lỡ.
Mỗi (mã, nhịp đáy) bắn 1 lần. Thủng đáy sâu hơn ≥1% so với đáy lúc bắn:
  → 🔻 GÃY KỆ (báo 1 lần, nêu kệ dưới kế tiếp nếu biết) + MỞ LẠI chuông
  cho nhịp đỡ ở kệ dưới.
Kế hoạch đính kèm sẵn trong signal: vào quanh đáy · cắt ngay dưới kệ ·
chốt theo vùng. Chuông = canh đáy TRINH SÁT (khung 25/11), KHÔNG phải
tín hiệu mua; nến ĐÓNG vẫn là phán quyết.
KHÔNG viết bảng, KHÔNG git — chỉ in signal để worker báo parent → chat ngay.

🔕 ÍT CHUÔNG — CHẮC TAY (Tom chốt 12/12/2026, hiệu lực T2 14/12): trong 🔴,
🧲 chỉ còn chuông chat khi đủ chuẩn loại 2 — đáy xả nằm TRONG/SÁT vùng duyệt
(mép dưới −2% tới mép trên +2%, trên cắt) + xả cạn + volume đỡ. Đáy đỡ
ngoài vùng → "WASHOUT BOARD-ONLY", chỉ lên bảng. 🔻 GÃY KỆ luôn chuông.
Cổng chung: bell_gate.py.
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

PC_GATE = -5.0        # đỏ ≥5% mới là "đang xả"
HELD_MIN = 2.0        # đáy ngừng thủng ≥2 phút
UPTICK_MIN = 0.3      # nhích ≥+0,3% khỏi đáy
UPTICK_MAX = 2.5      # quá +2,5% = đã chạy, radar hồi lo
VOL_RATIO_MIN = 1.2   # volume nến nhích ≥1,2x TB 15 nến liền trước
REARM_DROP = 0.99     # thủng sâu hơn ≥1% = gãy kệ + mở lại


def now_pt():
    return datetime.now(PT)


def _get(url, timeout=10):
    req = Request(url, headers=UA)
    with urlopen(req, timeout=timeout) as r:
        return json.load(r)


def fetch_intraday(t):
    """Nến 1m hôm nay: (px, day_low, phút từ lúc đáy hiện tại được lập,
    giá cao nhất kể từ lúc lập đáy, tỉ lệ volume nến hoàn tất gần nhất /
    TB 15 nến hoàn tất liền trước nó)."""
    try:
        d = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                 f"?interval=1m&range=1d")
        res = d["chart"]["result"][0]
        meta = res["meta"]
        px = float(meta["regularMarketPrice"])
        ts = res.get("timestamp") or []
        q = res["indicators"]["quote"][0]
        lows = q.get("low") or []
        closes = q.get("close") or []
        vols = q.get("volume") or []
        bars = [(ts[i], lows[i], closes[i], vols[i]) for i in range(len(ts))
                if lows[i] is not None]
        if not bars:
            return t, None
        day_low = min(b[1] for b in bars)
        # thời điểm đáy hiện tại được LẬP (lần cuối mức thấp nhất bị phá xuống
        # tới giá trị hiện tại) — chạm lại đáy mà không thủng không reset
        run_min = None
        low_set_ts = bars[0][0]
        low_idx = 0
        for i, (bts, bl, _bc, _bv) in enumerate(bars):
            if run_min is None or bl < run_min - 1e-9:
                run_min = bl
                if abs(bl - day_low) < 1e-9:
                    low_set_ts = bts
                    low_idx = i
        n = now_pt()
        held_min = (n.timestamp() - low_set_ts) / 60.0
        # giá đóng cao nhất KỂ TỪ lúc lập đáy — đã từng chạy xa chưa?
        since = [b[2] for b in bars[low_idx:] if b[2] is not None]
        max_since = max(since) if since else px
        # volume: nến hoàn tất gần nhất (nến cuối là nến đang chạy dở) so
        # với TB 15 nến hoàn tất liền trước — bắt nhịp volume NỞ RA tại
        # điểm đỡ, không so với TB cả phiên (nến mở cửa phình to làm méo)
        comp = [bv for _bts, _bl, _bc, bv in bars if bv is not None]
        vol_ratio = None
        if len(comp) >= 17:
            last_done = comp[-2]
            prev15 = comp[-17:-2]
            avg15 = sum(prev15) / len(prev15)
            if avg15 > 0:
                vol_ratio = last_done / avg15
        return t, {"px": px, "low": day_low, "held": held_min,
                   "max_since": max_since, "vol_ratio": vol_ratio}
    except Exception as e:
        print(f"  ! {t}: {e}", file=sys.stderr)
        return t, None


def fetch_daily(t):
    """Nến ngày 1y: (đóng hôm qua, kệ capitulation 20 phiên, đáy 52w).
    Đóng hôm trước đọc từ NẾN NGÀY gần nhất — không dùng meta
    chartPreviousClose (bài học 19/10: meta có lúc stale)."""
    try:
        d = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                 f"?interval=1d&range=1y")
        res = d["chart"]["result"][0]
        ts = res.get("timestamp") or []
        q = res["indicators"]["quote"][0]
        rows = [(ts[i], q["low"][i], q["close"][i]) for i in range(len(ts))
                if q["low"][i] is not None and q["close"][i] is not None]
        if len(rows) < 25:
            return t, None
        today_str = now_pt().strftime("%Y-%m-%d")
        past = [r for r in rows
                if datetime.fromtimestamp(r[0], PT).strftime("%Y-%m-%d")
                != today_str]
        if len(past) < 25:
            return t, None
        prev_close = past[-1][2]
        low20 = min(past[-20:], key=lambda r: r[1])
        low52 = min(past, key=lambda r: r[1])

        def _fmt(r):
            return {"level": float(r[1]),
                    "date": datetime.fromtimestamp(r[0], PT).strftime("%d/%m")}
        return t, {"prev_close": float(prev_close),
                   "cap": _fmt(low20), "w52": _fmt(low52)}
    except Exception as e:
        print(f"  ! daily {t}: {e}", file=sys.stderr)
        return t, None


def f(x):
    try:
        v = float(x)
    except Exception:
        return str(x)
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"


def main():
    n = now_pt()
    if n.weekday() >= 5:
        return
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if n.strftime("%Y-%m-%d") in _HOL:
        return
    hm = n.hour * 60 + n.minute
    if not (390 <= hm <= 780):  # 06:30–13:00 PT
        return
    zones = {}
    try:
        zones = json.load(open(os.path.join(REPO, "zones.json")))
    except Exception:
        pass
    excluded = set(zones.get("_excluded") or [])
    quality = {k for k, v in zones.items()
               if not k.startswith("_") and isinstance(v, dict)
               and v.get("entry") and k not in excluded}
    # ứng viên từ prices.json (512 mã, bản local tươi nhất của đường bơm):
    # chất lượng + đỏ ≥5% theo bản giá mới nhất
    cands = []
    try:
        pj = json.load(open(os.path.join(REPO, "prices.json")))
        for t, v in (pj.get("q") or {}).items():
            if t in quality and isinstance(v, list) and len(v) == 2 \
                    and v[1] is not None and v[1] <= PC_GATE:
                cands.append(t)
    except Exception:
        pass
    if not cands:
        print("washout: không có mã chất lượng nào đang xả ≥5%")
        return
    today = n.strftime("%Y-%m-%d")
    st_path = os.path.join(REPO, "washout_state.json")
    state = {}
    try:
        if os.path.exists(st_path):
            state = json.load(open(st_path))
    except Exception:
        pass
    if state.get("date") != today:
        state = {"date": today, "fired": {}, "broken": {}}
    fired = state["fired"]
    broken = state["broken"]
    with ThreadPoolExecutor(max_workers=10) as ex:
        intra = dict(ex.map(fetch_intraday, cands))
    need_daily = [t for t in cands if intra.get(t)]
    with ThreadPoolExecutor(max_workers=10) as ex:
        daily = dict(ex.map(fetch_daily, need_daily))
    sigs = []        # chuông chat (WASHOUT SIGNAL)
    board_sigs = []  # chỉ lên bảng trong 🔴 (WASHOUT BOARD-ONLY)
    _red = False
    try:
        import bell_gate
        _red = bell_gate.regime(REPO) == "RED"
    except Exception:
        pass
    checked = 0
    for t in cands:
        d1 = intra.get(t)
        d2 = daily.get(t)
        if not d1 or not d2:
            continue
        z = zones[t]
        cut = float(z["cut"]) if z.get("cut") else None
        tg = [float(x) for x in (z.get("targets") or [])]
        prev_close = d2["prev_close"]
        # VÙNG CÒN SỐNG? — phán quyết theo nến ĐÓNG hôm qua (không dùng giá
        # trong phiên: mã đang xả thủng cắt trong phiên chính là đối tượng
        # canh; vùng chỉ chết khi ĐÓNG đã thủng cắt hoặc đã chạy qua chốt 2)
        if cut and prev_close < cut:
            continue
        if tg and prev_close > tg[-1]:
            continue
        px = d1["px"]
        pc = (px - prev_close) / prev_close * 100 if prev_close else 0
        if pc > PC_GATE:
            continue
        checked += 1
        low = d1["low"]
        held = d1["held"]
        vr = d1["vol_ratio"]
        up = (px - low) / low * 100 if low else 0
        # danh sách kệ: (mức, tên, độ ưu tiên khi trùng — capitulation trước)
        shelves = []
        e = z.get("entry") or []
        if len(e) == 2:
            shelves.append((float(e[0]), f"mép dưới vùng mua ${f(e[0])}"))
        shelves.append((d2["cap"]["level"],
                        f"đáy capitulation ${f(d2['cap']['level'])}"
                        f" ({d2['cap']['date']})"))
        shelves.append((d2["w52"]["level"],
                        f"đáy 52 tuần ${f(d2['w52']['level'])}"
                        f" ({d2['w52']['date']})"))
        # kệ khớp nhất với đáy phiên (đáy nằm trong [kệ×0,995 ; kệ×1,02])
        best = None
        for lvl, name in shelves:
            if lvl * 0.995 <= low <= lvl * 1.02:
                dist = abs(low - lvl) / lvl
                if best is None or dist < best[2]:
                    best = (lvl, name, dist)
        if best:
            shelf_lvl, shelf_name = best[0], best[1]
        else:
            shelf_lvl, shelf_name = low, "đáy xả của chính phiên nay"
        # GÃY KỆ: đã bắn ở nhịp đáy trước, nay thủng sâu hơn ≥1%
        fl = fired.get(t)
        if fl and low < fl["low"] * REARM_DROP:
            if broken.get(t) != round(low, 4):
                broken[t] = round(low, 4)
                below = [s for s in shelves if s[0] < low * 0.999]
                nxt = (f" · kệ dưới kế tiếp: {below[-1][1]}"
                       if below else "")
                sigs.append(
                    f"🔻 {t} GÃY KỆ — thủng đáy ${f(low)} "
                    f"(kệ đã đỡ: {fl['shelf']}) — dao còn rơi, đứng ngoài"
                    f"{nxt}")
            fired.pop(t, None)
            fl = None
        if fl:
            continue  # nhịp đáy này đã báo rồi
        if held < HELD_MIN:
            continue
        # nhịp quay đầu phải còn nguyên: từ lúc lập đáy, giá chưa từng
        # chạy quá +2,5% khỏi đáy (đã chạy rồi = tin này là tin trễ)
        if d1["max_since"] > low * (1 + UPTICK_MAX / 100.0):
            continue
        if not (UPTICK_MIN <= up <= UPTICK_MAX):
            continue
        if vr is not None and vr < VOL_RATIO_MIN:
            continue
        cut_plan = shelf_lvl * 0.99
        vrs = f" · vol nến nhích {vr:.1f}x TB 15 nến trước" if vr else ""
        tgs = (" · Chốt " + "→".join("$" + f(x) for x in tg)) if tg else ""
        _msg = (
            f"🧲 {t} ĐÁY XẢ ĐANG ĐƯỢC ĐỠ — ${f(px)} ({pc:+.1f}%), "
            f"đáy phiên ${f(low)} giữ nguyên {held:.0f} phút trên "
            f"{shelf_name}, nhích +{up:.1f}% khỏi đáy{vrs} · "
            f"Kế hoạch trinh sát 1/3: vào quanh ${f(low)}–${f(px)} · "
            f"Cắt ngay dưới kệ <${f(cut_plan)}{tgs} · {z.get('book', '')}"
            f" — chuông canh đáy, không phải tín hiệu mua; "
            f"nến đóng là phán quyết")
        # 🔕 ÍT CHUÔNG trong 🔴: chỉ chuông khi đáy trong/sát vùng duyệt
        _in_zone = True
        if _red:
            try:
                import bell_gate
                _in_zone = bell_gate.quality_in_zone(t, low, zones)
            except Exception:
                _in_zone = False
        if _in_zone:
            sigs.append(_msg)
        else:
            board_sigs.append(_msg + " — 🔴 ÍT CHUÔNG: đáy ngoài vùng, chỉ lên bảng")
        fired[t] = {"low": round(low, 4), "shelf": shelf_name,
                    "ts": n.isoformat()}
    state["fired"] = fired
    state["broken"] = broken
    json.dump(state, open(st_path, "w"))
    if board_sigs:
        print("WASHOUT BOARD-ONLY (🔴 ít chuông — KHÔNG nhắn chat):")
        for s in board_sigs:
            print(" ", s)
    if sigs:
        print("WASHOUT SIGNAL:")
        for s in sigs:
            print(" ", s)
    elif not board_sigs:
        print(f"washout: {checked} mã chất lượng đang xả, "
              f"chưa mã nào đủ 3 điều kiện đỡ đáy")


if __name__ == "__main__":
    main()
