#!/usr/bin/env python3
"""DRIFT WATCH — chó canh lệch giá cho bảng Live (Tom lệnh 04/11 ~08:53 PT:
'web phải giám sát 100%, lo là 5-10 phút là nó chạy tào lao liền').

NÂNG CẤP v2 — 26/11/2026 (Tom nhắc lại lần nữa: bạn bè phàn nàn giá giữa
các mục chênh nhau quá nhiều; lệnh mở rộng ~100 mã từ 24/11 chưa làm):
- LỚP 1 (gốc 04/11): ĐỘ TƯƠI + ĐỘ ĐÚNG của prices.json (nguồn giá trực
  tiếp) — tuổi file > 420s trong giờ giao dịch = ngừng bơm; giá lệch
  > 0,5% so với nến 1m Yahoo TẠI CÙNG THỜI ĐIỂM = số sai thật.
  Vũ trụ mở rộng: 14 mã lõi CỘNG mọi mã đang thật sự hiển thị trên bảng
  (trích từ data-achip của zchip + id lta-chip trên live HTML, trần 160)
  — canh đúng những giá người xem nhìn thấy. Fetch song song + cửa sổ
  period quanh ts cho nhẹ.
- LỚP 2 (mới): LỆCH GIỮA CÁC MỤC — giá in cứng trong các khối trên trang
  (zchip "Giá $X", lta-chip "Giá $X") so với giá trực tiếp trong
  prices.json tại cùng lượt: lệch > 1,0% = một mục đang hiển thị giá cũ
  so với phần còn lại của bảng (đây là thứ bạn bè Tom nhìn thấy). Chỉ
  chạy khi prices.json còn tươi (<= 420s) để mốc so là giá hiện hành.
  data-px (xe đòn bẩy) KHÔNG kiểm ở lớp này: span được JS cập nhật
  phía trình duyệt nên HTML thô không phản ánh giá hiển thị.

Chỉ chạy T2–T6 04:30–13:05 PT + holiday guard. Dòng đầu output là hợp
đồng cho cron: OK / ALERT / SUPPRESSED / OUTSIDE. Chống spam: cùng 1
khóa alert trong 30 phút không lặp trừ khi tệ hơn rõ (max_dev +0,3
điểm % hoặc age +300 giây).
State: ~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/hidden_files/drift_watch_state.json
"""
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36"}
CORE = ["SPY", "QQQ", "NVDA", "AVGO", "TSM", "AMD", "MU", "SNDK",
        "HOOD", "MRVL", "VST", "COIN", "MSTR", "CRDO"]
MAX_TICKERS = 160
AGE_LIMIT = 420        # giây
DEV_LIMIT = 0.5        # % lệch prices.json vs Yahoo cùng thời điểm
XDEV_LIMIT = 1.0       # % lệch giữa giá in trên mục vs giá trực tiếp
STATE = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/hidden_files/"
    "drift_watch_state.json")
LIVE = "https://kevinsea9-dev.github.io/bang-market-live"


def get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def get_text(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read().decode(
        "utf-8", "ignore")


def in_window(now):
    if now.weekday() > 4:
        return False
    mins = now.hour * 60 + now.minute
    return 4 * 60 + 30 <= mins <= 13 * 60 + 5


def parse_vi_price(s):
    """'$1.234,56' / '$658,87' / '$73.61' -> float (định dạng bảng: phẩy
    là thập phân, chấm là phân cách nghìn khi có phẩy)."""
    s = s.strip().lstrip("$")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)


def extract_rendered(html):
    """Trả (tickers hiển thị, {ticker: [(nguồn, giá in trên trang)]})."""
    pairs = {}
    tickers = set()

    def add(t, src, raw):
        try:
            v = parse_vi_price(raw)
        except Exception:
            return
        tickers.add(t)
        pairs.setdefault(t, []).append((src, v))

    # Balanced achip extraction + ``Giá <b>$…</b>`` (khuôn hiện tại).
    # Regex cũ ``Giá \$`` chỉ thấy 14/184 chip — lớp 2 gần như mù.
    for m in re.finditer(r'<div class="zchip[^"]*" data-achip="'
                         r'([A-Z0-9.\-]+)"[^>]*>', html):
        tickers.add(m.group(1))
        depth, end = 0, None
        for dm in re.finditer(r'</?div\b[^>]*>', html[m.start():]):
            depth += -1 if dm.group(0).startswith("</") else 1
            if depth == 0:
                end = m.start() + dm.end()
                break
        seg = html[m.start():end] if end else html[m.start():m.start() + 600]
        g = re.search(r'Giá (?:<b[^>]*>)?\$([0-9.,]+)', seg)
        if g:
            add(m.group(1), "zchip", g.group(1))
    for m in re.finditer(r'id="lta-chip-([A-Z0-9.\-]+)">(.*?)</div>', html):
        tickers.add(m.group(1))
        g = re.search(r'Giá (?:<b[^>]*>)?\$([0-9.,]+)', m.group(2))
        if g:
            add(m.group(1), "lta-chip", g.group(1))
    # data-px vehicle spans: HTML tĩnh cũng phải khớp prices.json
    # (JS poller sửa phía trình duyệt không cứu được bản in cũ khi
    # poller hỏng/chưa chạy).
    for m in re.finditer(r'data-px="([A-Z0-9.\-]+)"[^>]*>'
                         r'[A-Z0-9.\-]+ \$([0-9.,]+)</span>', html):
        add(m.group(1), "data-px", m.group(2))
    return tickers, pairs


def yahoo_at(ticker, ts_epoch):
    """Close của nến 1m Yahoo đóng tại hoặc ngay trước ts_epoch (±150s).
    Cửa sổ period quanh ts cho payload nhẹ (v2)."""
    d = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
            f"?period1={int(ts_epoch) - 1200}&period2={int(ts_epoch) + 180}"
            f"&interval=1m&includePrePost=true", timeout=12)
    r = d["chart"]["result"][0]
    stamps = r.get("timestamp") or []
    closes = r["indicators"]["quote"][0]["close"]
    best = None
    for s, c in zip(stamps, closes):
        if c is None:
            continue
        if s <= ts_epoch + 60 and (best is None or s > best[0]):
            best = (s, c)
    if best is None or ts_epoch - best[0] > 150:
        return None
    return best[1]


def verify_close(html_path=None, prices_path=None):
    """Weekend/close-freeze verification: rendered prices vs prices.json.

    Explicit opt-in (``--verify-close``); default cron contract
    (OK/ALERT/SUPPRESSED/OUTSIDE) is unchanged.  Reads local files by
    default so a Saturday repair can be proven before Monday open.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    html_path = html_path or os.path.join(here, "index.html")
    prices_path = prices_path or os.path.join(here, "prices.json")
    html = open(html_path, encoding="utf-8").read()
    pj = json.load(open(prices_path, encoding="utf-8"))
    q = pj.get("q") or {}
    _shown, rendered = extract_rendered(html)
    bad, checked = [], 0
    for t, lst in rendered.items():
        bv = (q.get(t) or [None])[0]
        if bv is None:
            continue
        for src, v in lst:
            checked += 1
            dev = (v - bv) / bv * 100
            if abs(dev) > XDEV_LIMIT:
                bad.append((t, src, v, bv, round(dev, 2)))
    bad.sort(key=lambda x: -abs(x[4]))
    if bad:
        print(f"ALERT — verify-close: {len(bad)}/{checked} giá in "
              f"lệch >{XDEV_LIMIT}% vs prices.json "
              f"(ts {pj.get('ts')}): " +
              ", ".join(f"{t} [{s}] ${v:,.2f} vs ${bv:,.2f} "
                        f"({d:+.2f}%)" for t, s, v, bv, d in bad[:12]))
        return 1
    print(f"OK — verify-close: {checked} giá in khớp prices.json "
          f"trong {XDEV_LIMIT}% (ts {pj.get('ts')})")
    return 0


def main():
    if "--verify-close" in sys.argv:
        return verify_close()
    now = datetime.now(PT)
    if not in_window(now):
        print("OUTSIDE — ngoài giờ giao dịch, bỏ qua")
        return 0
    # 26/11/2026 — NGÀY LỄ (Thanksgiving): thị trường nghỉ, giá đóng băng
    # theo thiết kế (close-freeze) nên tuổi file >420s là bình thường, không
    # phải ngừng bơm — alert tuổi ngày lễ 07:45 (693s) là báo oan. Danh sách
    # lễ đồng bộ gap_scan.py + bounce_radar.py + quick_refresh.py +
    # trigger_watch.py + price_pump.py + ma20_reclaim_watch.py + yahoo_live.py.
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if now.strftime("%Y-%m-%d") in _HOL:
        print("OUTSIDE — ngày lễ, thị trường nghỉ, bỏ qua")
        return 0
    try:
        pj = get(f"{LIVE}/prices.json?cb={int(time.time())}")
    except Exception as e:
        print(f"ALERT — không fetch được prices.json trên live: {e}")
        return 0
    ts = pj.get("ts_epoch")
    if not ts:
        print("ALERT — prices.json trên live thiếu ts_epoch")
        return 0
    age = time.time() - ts
    q = pj.get("q", {})

    # Vũ trụ hiển thị trên bảng (cho cả 2 lớp)
    shown, rendered = set(), {}
    try:
        html = get_text(f"{LIVE}/?cb={int(time.time())}")
        shown, rendered = extract_rendered(html)
    except Exception:
        shown, rendered = set(), {}
    universe = list(CORE) + sorted(t for t in shown if t not in CORE)
    universe = universe[:MAX_TICKERS]

    # ---- LỚP 1: prices.json vs Yahoo cùng thời điểm (song song) ----
    def check1(t):
        bv = q.get(t, [None])[0]
        if bv is None:
            return None
        try:
            yv = yahoo_at(t, ts)
        except Exception:
            yv = None
        if yv is None:
            return None
        dev = (bv - yv) / yv * 100
        return (t, bv, round(yv, 2), round(dev, 2))

    offenders = []
    checked = 0
    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        for r in ex.map(check1, universe):
            if r is None:
                continue
            checked += 1
            if abs(r[3]) > DEV_LIMIT:
                offenders.append(r)

    # ---- LỚP 2: giá in trên các mục vs giá trực tiếp ----
    xoffenders = []
    xchecked = 0
    # Lớp 2 chạy KỂ CẢ khi prices.json già: tuổi file báo riêng ở
    # problems, còn lệch giữa các mục vẫn phải thấy đúng lúc giá cũ.
    for t, lst in rendered.items():
        bv = q.get(t, [None])[0]
        if bv is None:
            continue
        for src, v in lst:
            xchecked += 1
            dev = (v - bv) / bv * 100
            if abs(dev) > XDEV_LIMIT:
                xoffenders.append((t, src, v, bv, round(dev, 2)))
    xoffenders.sort(key=lambda x: -abs(x[4]))

    problems = []
    if age > AGE_LIMIT:
        problems.append(f"prices.json GIÀ {int(age)} giây (> {AGE_LIMIT})")
    if offenders:
        problems.append("lệch tại cùng thời điểm: " + ", ".join(
            f"{t} bảng ${bv} vs Yahoo ${yv} ({dev:+.2f}%)"
            for t, bv, yv, dev in offenders))
    if xoffenders:
        problems.append("lệch GIỮA CÁC MỤC: " + ", ".join(
            f"{t} [{src}] in ${v:,.2f} vs trực tiếp ${bv:,.2f} ({dev:+.2f}%)"
            for t, src, v, bv, dev in xoffenders[:8]))
    max_dev = max([abs(o[3]) for o in offenders] +
                  [abs(o[4]) for o in xoffenders], default=0.0)
    state = {}
    try:
        state = json.load(open(STATE))
    except Exception:
        state = {}
    stamp = now.strftime("%H:%M:%S")
    if not problems:
        state.update({"alert_key": None, "last_ok_pt": stamp})
        json.dump(state, open(STATE, "w"))
        print(f"OK — {stamp} PT · prices.json tuổi {int(age)}s · "
              f"lớp 1 đối chiếu {checked}/{len(universe)} mã, "
              f"lớp 2 đối chiếu {xchecked} giá in trên mục, "
              f"lệch tối đa {max_dev:.2f}%")
        return 0
    key = "|".join(sorted([p.split(" ")[0] for p in problems] +
                          [o[0] for o in offenders] +
                          [o[0] for o in xoffenders]))
    last_ts = state.get("alert_ts_epoch", 0)
    worsened = (max_dev - state.get("alert_max_dev", 0) >= 0.3
                or age - state.get("alert_age", 0) >= 300)
    if (state.get("alert_key") == key and time.time() - last_ts < 1800
            and not worsened):
        print(f"SUPPRESSED — alert cũ chưa đổi sau 30 phút: "
              f"{'; '.join(problems)}")
        return 0
    state.update({"alert_key": key, "alert_ts_epoch": time.time(),
                  "alert_max_dev": max_dev, "alert_age": age})
    json.dump(state, open(STATE, "w"))
    print(f"ALERT — {stamp} PT · " + "; ".join(problems))
    return 0


if __name__ == "__main__":
    sys.exit(main())
