#!/usr/bin/env python3
"""quick_refresh.py — làm tươi GIÁ + phát hiện VÀO VÙNG cho bảng Live trong ~30 giây.

Dùng Yahoo Finance API (nhanh, không cần key) thay vì quét tay từng mã.
Chạy: every 5-15 phút trong giờ giao dịch (GitHub Action + cron agent).

Usage:
  python3 quick_refresh.py --html PATH --repo-dir PATH [--mode price|full]

  --mode price: chỉ sửa giá/% + badge giờ (cho GitHub Action 5 phút)
  --mode full:  thêm phát hiện vào vùng/gãy cắt/reclaim (cho cron 15 phút)
"""
import argparse, json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen
import board_io  # CỔNG GHI DUY NHẤT (single-writer 1/12)

PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

# ticker -> Yahoo symbol suffix (mặc định .us không cần cho Yahoo, dùng symbol trần)
TICKER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "refresh-tickers.txt")

# zones.json là NGUỒN CHÂN LÝ DUY NHẤT (29 vùng đã duyệt, Tom cấp quyền tự động 14/10).
# Dict cứng bên dưới chỉ là fallback khi file mất.
ZONES_FALLBACK = {
    "AMZN": {"entry": (246, 250), "book": "Sổ 2"},
    "MRVL": {"entry": (260, 270), "reclaim": (275, 285), "cut": 240, "book": "Sổ 2",
             "pos": "2 shares @ ~$266–267"},
    "RKLB": {"entry": (64, 66), "reclaim": (70, 72), "cut": 61.50, "book": "Sổ 3"},
    "NFLX": {"entry": (65, 70), "cut": 63, "book": "Sổ 3"},
    "HIMS": {"entry": (27, 28.50), "cut": 26, "book": "Sổ 3"},
    "CRDO": {"entry": (185, 195), "cut": 178, "targets": (220, 240), "book": "Sổ 2"},
    "JPM":  {"entry": (323, 333), "cut": 315.70, "book": "Sổ 2"},
    "SNDK": {"entry": (1700, 1740), "cut": 1650, "book": "Sổ 2"},
    "NOC":  {"entry": (480, 505), "book": "Sổ 1"},
    "KLAC": {"entry": (170, 185), "book": "Sổ 1"},
    "HWM":  {"entry": (200, 220), "book": "Sổ 1"},
}

ZONES = {}


def load_zones(repo_dir):
    """Đọc zones.json; rớt về fallback nếu file mất."""
    global ZONES
    zp = os.path.join(repo_dir, "zones.json")
    try:
        raw = json.load(open(zp, encoding="utf-8"))
        ZONES = {t: v for t, v in raw.items() if not t.startswith("_")}
        print(f"zones: {len(ZONES)} vùng từ zones.json", flush=True)
    except Exception as e:
        ZONES = dict(ZONES_FALLBACK)
        print(f"zones: dùng fallback ({e})", file=sys.stderr, flush=True)
    return ZONES

# Còi báo động market — Tom lệnh 14/10: tự phát hiện market pump/dump, không chờ ai nhắc
MARKET_ETFS = ["SPY", "QQQ", "DIA"]
MKT_DUMP_AT = -1.5   # S&P 500 <= -1.5% trong ngày -> banner đỏ
MKT_PUMP_AT = 1.5    # S&P 500 >= +1.5% trong ngày -> banner xanh

BADGES = {
    "IN":     '<span class="badge b-in">🟢 TRONG VÙNG</span>',
    "BELOW":  '<span class="badge b-near">🟡 DƯỚI VÙNG</span>',
    "BROKEN": '<span class="badge b-cut">🔴 GÃY VÙNG</span>',
    "ABOVE":  '<span class="badge b-out">⚪ TRÊN VÙNG</span>',
}
STATE_VN = {"IN": "vào vùng", "BELOW": "dưới vùng", "BROKEN": "gãy cắt", "ABOVE": "trên vùng"}


def now_pt():
    return datetime.now(PT)


def in_window():
    n = now_pt()
    if n.weekday() >= 5:  # T7, CN
        return False
    hm = n.hour * 60 + n.minute
    # 01:00–13:00 PT (nới premarket 31/10 theo lệnh Tom "nối tiếp Á -> Mỹ":
    # phiên Á khép ~01:00 PT cũng là lúc premarket Mỹ mở 04:00 ET — làn
    # LITE chạy từ 01:00 để giá không đứt quãng; 04:30–13:00 như cũ, phần
    # 01:00–04:30 chỉ lite giá/futures, TUYỆT ĐỐI không scanner)
    return 1 * 60 <= hm <= 13 * 60


def fetch_one(ticker):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1m&range=1d"
    try:
        req = Request(url, headers=UA)
        with urlopen(req, timeout=10) as r:
            d = json.load(r)["chart"]["result"][0]["meta"]
        price = float(d["regularMarketPrice"])
        prev = float(d.get("chartPreviousClose") or d.get("previousClose") or price)
        pct = (price - prev) / prev * 100 if prev else 0.0
        low = float(d.get("regularMarketDayLow") or 0)
        high52 = float(d.get("fiftyTwoWeekHigh") or 0)
        return ticker, (round(price, 2), round(pct, 2), round(low, 2), round(high52, 2))
    except Exception as e:
        print(f"  ! {ticker}: {e}", file=sys.stderr)
        return ticker, None


def fetch_prices(tickers):
    """Trả về (prices, daylows, highs52): prices[t]=(giá, %) giữ nguyên để code cũ không vỡ;
    daylows[t]=đáy ngày phục vụ dò bounce; highs52[t]=đỉnh 52 tuần phục vụ săn hàng giảm giá."""
    out, lows, highs = {}, {}, {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for t, v in ex.map(fetch_one, tickers):
            if v:
                out[t] = (v[0], v[1])
                if v[2]:
                    lows[t] = v[2]
                if len(v) > 3 and v[3]:
                    highs[t] = v[3]
    return out, lows, highs


def _prev_trading_day(d):
    """Ngày giao dịch liền trước d (bỏ T7/CN; lễ không biết trước —
    caller phải chịu được kích hoạt thừa)."""
    from datetime import timedelta as _td
    d = d - _td(days=1)
    while d.weekday() >= 5:
        d -= _td(days=1)
    return d


def _recover_close_1m(t, d):
    """Đóng cửa phiên thường ngày d từ print 1m cuối <16:00 ET.
    Dùng khi nến ngày d bị Yahoo trả null (23/12: nến 22/12 null toàn
    thị trường). Không có print phiên thường (lễ/mã chưa giao dịch)
    -> None, caller giữ prev cũ, không đoán."""
    try:
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
               f"?interval=1m&range=5d&includePrePost=true")
        with urlopen(Request(url, headers=UA), timeout=15) as r:
            res = json.load(r)["chart"]["result"][0]
        ny = ZoneInfo("America/New_York")
        last = None
        for tsx, cx in zip(res.get("timestamp") or [],
                           res["indicators"]["quote"][0]["close"]):
            if cx is None:
                continue
            dt1 = datetime.fromtimestamp(tsx, ny)
            if dt1.date() == d and (dt1.hour, dt1.minute) < (16, 0):
                last = float(cx)
        return last
    except Exception:
        return None


def fetch_close_map(tickers):
    """Bản đồ giá ĐÓNG chính thức {ticker: (giá đóng, %)} từ nến ngày đã
    hoàn tất — xây trên fetch_daily_closes(ticker) có sẵn (luật 23/10:
    sau 13:05 PT nến hôm nay đã là giá đóng cuối cùng, tính luôn).
    % so với nến ngày trước đó; KHÔNG dùng meta chartPreviousClose
    (stale, bài học 19/10) và KHÔNG dính giá AH.
    Dùng cho CỔNG ĐÓNG CỬA 13:00 PT (vá gốc 13/11): sau giờ đóng cửa,
    prices.json phải giữ giá đóng, không ghi giá AH — giá AH chỉ sống
    trong mục After Hours (AH hunt fetch trực tiếp, không qua file này)."""
    def one(t):
        try:
            dc = fetch_daily_closes(t)
            if len(dc) < 1:
                return t, None
            n = now_pt()
            today = n.date()
            # VÁ GỐC 01/12 13:10 PT — ngưỡng cũ (13,5) để lọt cửa sổ
            # 13:00–13:05: lượt bơm giá 13:01/13:04 chạy nhánh else với
            # nến hôm nay chưa có trong series -> ghi giá đóng HÔM QUA
            # lên live (SPY $732,92 = đóng 30/11 thay vì $738,95 đóng
            # 01/12). Chuông đóng là 13:00 PT — sau giờ đó nến hôm nay
            # hoặc đã có (dùng luôn) hoặc chưa có/null (rơi vào nhánh
            # RMP bên dưới). Ngưỡng 13:05 chỉ nói nến "đã chắc chắn
            # cuối cùng", không phải lúc bắt đầu dùng nhánh an toàn.
            closed_today = n.weekday() < 5 and (n.hour, n.minute) >= (13, 0)
            if closed_today and dc[-1][0] < today:
                # VÁ GỐC 13/11 17:30 PT — NẾN HÔM NAY CLOSE=None: Yahoo
                # trả nến ngày hôm nay với close null sau giờ đóng (nến
                # 13/11 còn số lúc 16:46, null từ ~17:08; cả query1 +
                # query2), fetch_daily_closes bỏ qua nến null nên dc[-1]
                # lùi về HÔM QUA — map âm thầm ghi giá đóng hôm qua làm
                # giá đóng hôm nay (NVDA $166,19 thay vì $162,85; AMD
                # $585,30 thay vì $534,06; cả file 335 mã nhiễm). Sửa:
                # lấy regularMarketPrice từ chart range=1d — sau 13:00 PT
                # đây CHÍNH LÀ giá đóng chính thức; % tính vs dc[-1]
                # (đóng hôm qua). TUYỆT ĐỐI không dùng chartPreviousClose
                # (stale — NVDA 186,64). Fetch hụt -> None để writer lấp
                # bằng fetch_prices, không đoán giá.
                prev = dc[-1][1]
                try:
                    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                           f"?interval=1d&range=1d")
                    req = Request(url, headers=UA)
                    with urlopen(req, timeout=15) as r:
                        meta = json.load(r)["chart"]["result"][0]["meta"]
                    rmp = meta.get("regularMarketPrice")
                    if not rmp:
                        return t, None
                    price = float(rmp)
                except Exception:
                    return t, None
            else:
                price = dc[-1][1]
                prev = dc[-2][1] if len(dc) >= 2 else price
                # VÁ GỐC 23/12 (kiểm số 13:45 bắt): nến ngày 22/12 NULL
                # toàn thị trường, dc[-2] lùi về 21/12 — khoảng cách chỉ
                # 2 ngày nên cổng cũ (>3) không kích hoạt, % đóng 23/12
                # tính so 21/12: 393/518 mã sai >0,5pp, 137 mã sai dấu
                # (MRVL in -5,9% thật +1,9%). Cổng mới: dc[-2] cũ hơn
                # NGÀY GIAO DỊCH liền trước dc[-1] (bỏ T7/CN; ngày lễ
                # kích hoạt thừa vẫn an toàn — series 5d không có nến
                # lễ thì prev giữ nguyên, nến lễ null thì 1m không có
                # print phiên thường nên prev cũng giữ nguyên).
                _exp_prev = dc[-1][0]
                from datetime import timedelta as _td
                while True:
                    _exp_prev -= _td(days=1)
                    if _exp_prev.weekday() < 5:
                        break
                if len(dc) >= 2 and dc[-2][0] < _exp_prev:
                    # VÁ GỐC 23/11 (SNDK — ngày tách cp 20/11): nến ngày
                    # trước có close=None (có timestamp nhưng không có giá
                    # đóng), fetch_daily_closes bỏ qua nến null nên dc[-2]
                    # lùi về ngày xa hơn, % tính sai cả dấu (-7,08% thay
                    # vì +10,69%). Chỉ kích hoạt khi khoảng cách nến >3
                    # ngày (thứ Hai thường = 3 ngày) — kiểm tra nến ngày
                    # ngay trước dc[-1] trong series 5d; nếu close null,
                    # lấy đóng cửa từ nến 1m cuối phiên thường của ngày đó.
                    # Lỗi mạng/dữ liệu -> giữ prev cũ, không đoán giá.
                    try:
                        url5 = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                                f"?interval=1d&range=5d")
                        with urlopen(Request(url5, headers=UA), timeout=15) as r5:
                            res5 = json.load(r5)["chart"]["result"][0]
                        ts5 = res5["timestamp"]
                        cl5 = res5["indicators"]["quote"][0]["close"]
                        ny = ZoneInfo("America/New_York")
                        idx = None
                        for k, tsx in enumerate(ts5):
                            if datetime.fromtimestamp(tsx, ny).date() == dc[-1][0]:
                                idx = k
                                break
                        if idx is not None and idx >= 1:
                            if cl5[idx - 1] is not None:
                                # VÁ GỐC 01/12 14:20 PT (kiểm số 13:45 bắt):
                                # series 1y của SNDK VẪN THIẾU nến 20–30/11
                                # sau tách (dc[-2] lùi về 19/11 $94,39) trong
                                # khi series 5d đã đủ nến (30/11 $89,83) →
                                # % tính sai cả dấu (−0,56% thay vì +4,50%).
                                # Nhánh cũ chỉ xử lý khi nến trước là null;
                                # khi 5d có đóng cửa thật thì lấy luôn làm
                                # prev — đó mới là đóng cửa ngày giao dịch
                                # ngay trước. (Null thì vẫn rơi xuống đường
                                # 1m bên dưới như cũ.)
                                prev = float(cl5[idx - 1])
                            else:
                                dprev = datetime.fromtimestamp(ts5[idx - 1], ny).date()
                                url1 = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                                        f"?interval=1m&range=5d")
                                with urlopen(Request(url1, headers=UA), timeout=15) as r1:
                                    res1 = json.load(r1)["chart"]["result"][0]
                                ts1 = res1["timestamp"]
                                cl1 = res1["indicators"]["quote"][0]["close"]
                                last = None
                                for tsx, cx in zip(ts1, cl1):
                                    if cx is None:
                                        continue
                                    dt1 = datetime.fromtimestamp(tsx, ny)
                                    if dt1.date() == dprev and (dt1.hour, dt1.minute) < (16, 0):
                                        last = float(cx)
                                if last:
                                    prev = last
                    except Exception:
                        pass
            pct = (price - prev) / prev * 100 if prev else 0.0
            return t, (round(price, 2), round(pct, 2))
        except Exception:
            return t, None

    out = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for t, v in ex.map(one, tickers):
            if v:
                out[t] = v
    return out


def fmt_price(p):
    return f"${p:,.2f}"


def fmt_pct(p):
    s = f"{abs(p):.1f}%"
    return ("−" if p < 0 else "+" if p > 0 else "") + s


def update_hot_entries(h, prices):
    """<b>TICKER ~$X (−Y%)</b> -> số mới. Update TẤT CẢ occurrence."""
    n = 0
    for t, (px, pc) in prices.items():
        pat = re.compile(r"(<b>" + re.escape(t) + r"\s+~?\$)[\d,]+(?:\.\d+)?(\s*\()([^)]*%)(\))",
                         re.S)
        def rep(m):
            return f"{m.group(1)}{px:,.2f}{m.group(2)}{fmt_pct(pc)}{m.group(4)}"
        h, c = pat.subn(rep, h)
        n += c
    return h, n


def discover_tickers(h):
    """Tự quét TẤT CẢ mã trong các bảng của board — board thêm mã nào, script theo mã đó.
    Fix 14/10: trước đây chỉ 15 mã cố định nên các mã hunt (PCVX, RCL...) nằm lì."""
    found = re.findall(r"<tr><td><b>([A-Z]{2,5})</b></td>", h)
    out = set(found) | set(ZONES.keys())
    # 30/11/2026 (lệnh Tom 10:51 PT): cộng vũ trụ WATCH-ONLY watch_extra.json
    # để lượt refresh cũng fetch giá cho ~120 mã giám sát mở rộng -> chúng vào
    # prices_cache + all_px (quét capitulation/đảo chiều/khẩn + radar đỏ ≥3%).
    # Mã watch-only KHÔNG có vùng trong ZONES -> không sinh tín hiệu vùng.
    try:
        _we = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "watch_extra.json")))
        _we_t = _we.get("tickers", []) if isinstance(_we, dict) else _we
        out |= {x for x in _we_t if isinstance(x, str) and x}
    except Exception:
        pass
    return sorted(out)


def update_tables(h, prices):
    """<tr><td><b>TICKER</b></td><td>$X <span class=down/up>Y%</span> — sửa số + class."""
    n = 0
    for t, (px, pc) in prices.items():
        pat = re.compile(
            r"(<tr><td><b>" + re.escape(t) + r"</b></td>\s*<td>~?\$?)[\d,]+(?:\.\d+)?"
            r"(\s*<span class=\")(down|up)(\">)[^<]*(</span>)", re.S)
        cls = "down" if pc < 0 else "up"
        def rep(m):
            return f"{m.group(1)}{px:,.2f}{m.group(2)}{cls}{m.group(4)}{fmt_pct(pc)}{m.group(5)}"
        h, c = pat.subn(rep, h)
        n += c
        # ô giá không có % (vd HOOD $110.60) — chỉ thay số
        pat2 = re.compile(
            r"(<tr><td><b>" + re.escape(t) + r"</b></td>\s*<td>~?\$?)([\d,]+(?:\.\d+)?)(</td>)")
        h, c2 = pat2.subn(lambda m: f"{m.group(1)}{px:,.2f}{m.group(3)}", h)
        n += c2
    return h, n


def fmt_price_vn(p):
    """$1.234,56 kiểu VN (dấu chấm nghìn, phẩy thập phân) — khớp khuôn dòng giá
    sec-ltalloc/sec-lt9. Giá <1000: $706,11."""
    s = f"{p:,.2f}"  # 1,234.56
    return "$" + s.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def fmt_pct_vn(p):
    """−0,53% / +0,05% / 0,00% — 2 số lẻ, phẩy thập phân, dấu trừ Unicode −."""
    s = f"{abs(p):.2f}".replace(".", ",")
    return ("−" if p < 0 else "+" if p > 0 else "") + s + "%"


# Khuôn dòng giá "<b>TICKER</b> — $X (Y%)" — dùng ở sec-ltalloc + sec-lt9
# (ô kiểu SWING của mục LONG TERM). Hai updater cũ không phủ khuôn này:
# update_hot_entries chỉ ăn "<b>T ~$X (%)</b>", update_tables chỉ ăn hàng <tr>.
DASH_PRICE_PAT = re.compile(
    r"(<b>([A-Z]{2,6})</b>\s*—\s*)\$[\d.,]+(\s*\()[^)]*%(\))")


def update_dash_prices(h, prices):
    """<b>TICKER</b> — $X (Y%) -> giá + % ngày mới. Chỉ thay đúng số giá và số %
    trong ngoặc; tên quỹ, % vốn, span lãi lta-ret-* và mọi phần còn lại của
    dòng giữ nguyên. Ticker không có trong prices (fetch lỗi) -> giữ nguyên
    dòng, tuyệt đối không xóa. Idempotent: chạy lại với cùng prices = 0 đổi."""
    n = 0

    def rep(m):
        nonlocal n
        t = m.group(2)
        if t not in prices:
            return m.group(0)
        px, pc = prices[t]
        n += 1
        return (f"{m.group(1)}{fmt_price_vn(px)}{m.group(3)}"
                f"{fmt_pct_vn(pc)}{m.group(4)}")

    h = DASH_PRICE_PAT.sub(rep, h)
    return h, n


# === LẬT MÀU TÍN HIỆU LONG TERM THEO GIÁ REALTIME (Tom chốt 29/10 20:56) ===
# Span lta-zone-<MÃ> mang data-gom/data-cao (ltalloc_update ghi mỗi sáng).
# Mỗi lượt refresh, giá mới nhất của ô nào chạm dải nào thì ô đó tự đổi
# câu tín hiệu 3 trạng thái: 🟢 MUA ĐỊNH KỲ / 🔵 MUA NHIỀU THÊM / 🔴 BÁN BỚT 20%.
# Khuôn câu chữ KHỚP HỆT zone_text() trong ltalloc_update.py.
LT_SIG_PAT = re.compile(
    r'<span id="lta-zone-([A-Z]{2,6})"(?: class="lta-blink-[wrgb]")? '
    r'data-gom="([\d.]+)-([\d.]+)" '
    r'data-cao="([\d.]+)-([\d.]+)">(.*?)</span>(?=<br>)', re.S)
# FIX 30/10: lookahead </span>(?=<br>) — span zone luôn kết thúc ngay trước
# <br> trong ô quỹ; bản cũ dừng ở </span> lồng đầu tiên (chấm lta-dot) làm
# update_ltalloc_signals NHÂN ĐÔI câu tín hiệu mỗi lượt lật màu.


def _lt_signal_class(px, glo, ghi, tlo):
    """3 trạng thái LONG TERM (Tom chốt 30/10): px >= tlo → đỏ BÁN BỚT 20%
    (lta-blink-r); px < glo → xanh dương MUA NHIỀU THÊM (lta-blink-b);
    còn lại → xanh lá MUA ĐỊNH KỲ (lta-blink-g). Không còn trạng thái trắng."""
    if px >= tlo:
        return "lta-blink-r"
    if px < glo:
        return "lta-blink-b"
    return "lta-blink-g"


def _lt_money(x):
    s = fmt_price_vn(x)[1:]
    if s.endswith(",00"):
        s = s[:-3]
    elif "," in s and s.endswith("0"):
        s = s[:-1]
    return "$" + s


def _lt_pct1(x):
    return f"{x:.1f}".replace(".", ",") + "%"


def _lt_ruler_html(px, glo, tlo, thi):
    # Thước đo 3 vùng: lo = glo x0,90 ; hi = thi x1,02. KHỚP _ruler_html()
    # trong ltalloc_update.py.
    lo = glo * 0.90
    hi = thi * 1.02
    span = hi - lo
    wb = (glo - lo) / span * 100
    wg = (tlo - glo) / span * 100
    wr = (hi - tlo) / span * 100
    mp = min(max((px - lo) / span, 0.0), 1.0) * 100
    return (f'<div class="lta-ruler">'
            f'<div class="lta-seg-b" style="width:{wb:.1f}%"></div>'
            f'<div class="lta-seg-g" style="width:{wg:.1f}%"></div>'
            f'<div class="lta-seg-r" style="width:{wr:.1f}%"></div>'
            f'<div class="lta-mark" style="left:{mp:.1f}%">▼</div></div>')


def _lt_chip_html(t, px, glo, ghi, tlo, thi):
    """KHUNG CHỚP ĐẦU HÀNG quỹ (Tom chốt 30/10 08:47): element riêng nằm
    TRÊN CÙNG mỗi hàng lta-row, trên mọi chi tiết — tên mã + tín hiệu +
    giá realtime + vùng, ai mở hàng là thấy đầu tiên.
    KHỚP HỆT _chip_html() trong ltalloc_update.py.
    5/11 (thống nhất kiểu khối toàn bảng): khung ghi ĐỦ 2 dải —
    Vùng gom $glo–$ghi · Bán bớt $tlo–$thi (quỹ LT không cắt cứng)."""
    px_s = fmt_price_vn(px)
    glo_s, ghi_s = _lt_money(glo), _lt_money(ghi)
    tlo_s, thi_s = _lt_money(tlo), _lt_money(thi)
    if px >= tlo:
        cls, lab = "lta-chip-r", "🔴 BÁN BỚT 20%"
    elif px < glo:
        cls, lab = "lta-chip-b", "🔵 MUA NHIỀU THÊM"
    else:
        cls, lab = "lta-chip-g", "🟢 MUA ĐỊNH KỲ"
    return (f'<div class="lta-chip {cls}" id="lta-chip-{t}">'
            f'<span class="ai36tk">{t}</span> · {lab} · Giá {px_s} · Vùng gom {glo_s}–{ghi_s} '
            f'· Bán bớt {tlo_s}–{thi_s}</div>')


def _lt_signal_text(t, px, glo, ghi, tlo, thi, prev=None):
    """Nội dung span lta-zone (VÙNG CHI TIẾT, nằm dưới khung chớp đầu hàng):
    THANH VỊ TRÍ HIỆN ĐẠI (Tom duyệt 09/12 12:00 — khuôn Báu Vật/Club:
    chấm màu theo trạng thái + chấm mờ đóng qua) + dòng giá + khoảng cách
    tới màu kế tiếp. KHỚP HỆT _sig_text() trong ltalloc_update.py."""
    glo_s, tlo_s = _lt_money(glo), _lt_money(tlo)
    plan = (f'<span class="lta-zb">🔵 Mua nhiều: dưới {glo_s}</span> · '
            f'<span class="lta-zg">🟢 Định kỳ: {glo_s}–{tlo_s}</span> · '
            f'<span class="lta-zr">🔴 Bán 20%: trên {tlo_s}</span>')
    rt = (f"Mua ~{glo_s} → bán ~{tlo_s} = "
          f"+{_lt_pct1((tlo / glo - 1) * 100)} một vòng")
    ruler = _lt_modern_bar_html(px, glo, ghi, tlo, thi, prev)
    if px >= tlo:
        dist = f"Rớt −{_lt_pct1((px - tlo) / px * 100)} về 🟢"
    elif px < glo:
        dist = f"Hồi +{_lt_pct1((glo - px) / px * 100)} về 🟢"
    else:
        dist = (f"Còn −{_lt_pct1((px - glo) / px * 100)} nữa sang 🔵 / "
                f"+{_lt_pct1((tlo - px) / px * 100)} nữa sang 🔴")
    return f"{ruler}{plan}<br>{rt}<br>{dist}"


def _lt_count_text(n_r, n_b, n_g):
    return f"📊 CẢ RỔ BÂY GIỜ: 🔴 {n_r} · 🔵 {n_b} · 🟢 {n_g}"


def _balanced_span_end(h, start):
    """Index ngay sau </span> ĐÓNG ĐÚNG của <span> mở tại start (stack-scan).
    GỐC RỄ vụ lặp dòng ltalloc (ảnh Tom 31/10: cặp dòng 'Mua ~.../Còn...'
    lặp ~40 lần trong ô VOO): LT_SIG_PAT cũ dừng ở </span> lồng đầu tiên
    có <br> theo sau (chính là span lta-zr) nên mỗi lượt refresh chỉ thay
    nửa đầu span, chừa đuôi cũ + thêm 1 cặp dòng mới. Mọi thay thế span
    lta-zone PHẢI đi qua hàm này."""
    depth, j = 0, start
    while True:
        o = h.find('<span', j)
        c = h.find('</span>', j)
        if c == -1:
            return len(h)
        if o != -1 and o < c:
            depth += 1
            j = o + 5
        else:
            depth -= 1
            j = c + 7
            if depth == 0:
                return j


_LTA_FOSSIL = re.compile(
    r'\s*<br>Mua ~[^<]*?một vòng<br>(?:Còn|Rớt) [^<]*?</span>')


def _strip_lta_fossils(h):
    """Dọn fossil ltalloc: các cặp dòng 'Mua ~.../Còn...' MỒ CÔI nằm NGOÀI
    span lta-zone — di tích lỗi thay-nửa-span trước 31/10/2026 mà các lần
    restore/clobber kéo theo nguyên vẹn (Tom bắt lỗi 02/11: 39 cặp/ô quỹ,
    mỗi cặp 1 giá realtime cũ khác nhau). Writer hiện tại thay span bằng
    stack-scan nên không tự dọn phần ngoài span; hàm này quét sau mỗi lượt
    update_ltalloc_signals để fossil không bao giờ tích lại được nữa."""
    pat = re.compile(r'<span id="lta-zone-([A-Z]{2,6})"[^>]*>')
    for m in reversed(list(pat.finditer(h))):
        end = _balanced_span_end(h, m.start())
        if end >= len(h):
            # Span lta-zone mất cân bằng (thẻ đóng hỏng/mất): stack-scan
            # chạy tới cuối file — bỏ qua, tuyệt đối không cắt bảng.
            continue
        j = end
        while True:
            fm = _LTA_FOSSIL.match(h, j)
            if not fm:
                break
            j = fm.end()
        if j > end:
            h = h[:end] + h[j:]
    return h


def update_ltalloc_signals(h, prices):
    # Khuôn hiện đại 09/12: gỡ lớp volume/nhãn góp CŨ trong mục này
    # trước khi dựng lại (idempotent — mỗi lượt refresh dựng tươi).
    h = _strip_div_class(h, 'ltavol')
    _lb = _sec_bounds(h, 'sec-ltalloc')
    if _lb:
        _seg = re.sub(r'<div class="ltaplan">.*?</div>', '',
                      h[_lb[0]:_lb[1]])
        h = h[:_lb[0]] + _seg + h[_lb[1]:]
    h = ensure_volmod_css(h)
    n = 0
    tally = {"lta-blink-r": 0, "lta-blink-b": 0, "lta-blink-g": 0}
    row_cls = {}
    chip_map = {}
    _vd_all = {}

    def rep(m):
        nonlocal n
        t = m.group(1)
        if t not in prices:
            return m.group(0)
        px = prices[t][0]
        glo, ghi, tlo, thi = (float(m.group(i)) for i in (2, 3, 4, 5))
        n += 1
        cls = _lt_signal_class(px, glo, ghi, tlo)
        tally[cls] += 1
        row_cls[t] = "lta-row-" + cls.rsplit("-", 1)[1]
        chip_map[t] = _lt_chip_html(t, px, glo, ghi, tlo, thi)
        _prev = _prev_close(px, prices[t][1])
        out = (f'<span id="lta-zone-{t}" '
               f'data-gom="{m.group(2)}-{m.group(3)}" '
               f'data-cao="{m.group(4)}-{m.group(5)}">'
               f'{_lt_signal_text(t, px, glo, ghi, tlo, thi, _prev)}</span>')
        # Thanh volume PHÁT SÁNG VÀNG (gold) ngay dưới span vùng.
        _vl = _vol_line_html(t, _vd_all, gold=True)
        if _vl:
            out += f'<div class="ltavol">{_vl}</div>'
        return out

    # Thay span lta-zone bằng stack-scan CÂN BẰNG (bản cũ LT_SIG_PAT.sub
    # dừng ở </span> lồng đầu tiên -> lặp dòng mỗi lượt, xem _balanced_span_end).
    _open_pat = re.compile(
        r'<span id="lta-zone-([A-Z]{2,6})"(?: class="lta-blink-[wrgb]")? '
        r'data-gom="([\d.]+)-([\d.]+)" data-cao="([\d.]+)-([\d.]+)">')
    # Volume TB20 cho mọi hàng quỹ (+ SGOV két tiền) — 1 lượt fetch.
    _vd_all = _vol_data([m.group(1) for m in _open_pat.finditer(h)]
                          + ['SGOV'])
    _out, _i = [], 0
    while True:
        _m = _open_pat.search(h, _i)
        if not _m:
            _out.append(h[_i:])
            break
        _end = _balanced_span_end(h, _m.start())
        if _end >= len(h):
            # VÁ 25/12/2026: span lta-zone-DFAW trong canon hỏng thẻ đóng
            # ("</span</span>") -> stack-scan không bao giờ về depth 0,
            # _balanced_span_end trả len(h) và vòng thay thế nuốt sạch
            # mọi mục sau DFAW (validate "thẻ div lệch", refresh chết).
            # Span mất cân bằng = giữ nguyên phần còn lại của bảng,
            # chỉ bỏ cập nhật span đó + các span sau trong lượt này.
            print(f"  ! ltalloc: span lta-zone-{_m.group(1)} mất cân "
                  f"bằng — giữ nguyên bảng, bỏ qua cập nhật span này",
                  file=sys.stderr, flush=True)
            _out.append(h[_i:])
            break
        _out.append(h[_i:_m.start()])
        _out.append(rep(_m))
        _i = _end
    h = ''.join(_out)
    # Khung chớp ĐẦU HÀNG: thay element lta-chip-<T> theo giá realtime;
    # chưa có (bảng cũ) thì chèn ngay sau thẻ mở hàng lta-row-<T>.
    for t, chip in chip_map.items():
        cpat = re.compile(r'<div class="lta-chip[^"]*" id="lta-chip-'
                          + t + r'">.*?</div>', re.S)
        h, cn = cpat.subn(chip, h, count=1)
        if not cn:
            opat = re.compile(r'(<div class="alert lta-row[^"]*" id="lta-row-'
                              + t + r'">)')
            h = opat.sub(lambda mm: mm.group(1) + chip, h, count=1)
    # NHÃN GÓP THÁNG (Tom duyệt 09/12 12:02): hàng quỹ thuộc kế hoạch
    # $1.000/tháng gắn nhãn số tiền góp ngay dưới khung chớp đầu hàng.
    for t in chip_map:
        if t in LT_PLAN_AMOUNTS:
            _lab = (f'<div class="ltaplan">💰 Góp tháng: '
                    f'${LT_PLAN_AMOUNTS[t]}</div>')
            h = h.replace(chip_map[t], chip_map[t] + _lab, 1)
    # SGOV (két tiền — span không có data-gom/cao nên không qua rep):
    # vẫn gắn thanh volume + nhãn góp $50 vào khối két.
    _sm = re.search(r'<span id="lta-zone-SGOV">', h)
    if _sm and 'SGOV' in prices:
        _sv = _vol_line_html('SGOV', _vd_all, gold=True)
        if _sv:
            _send = _balanced_span_end(h, _sm.start())
            if _send < len(h):
                h = (h[:_send] + f'<div class="ltavol">{_sv}</div>'
                     + h[_send:])
    h = h.replace('<div class="alert"><b>SGOV</b>',
                  '<div class="alert"><b>SGOV</b>'
                  f'<div class="ltaplan">💰 Góp tháng: '
                  f'${LT_PLAN_AMOUNTS["SGOV"]}</div>', 1)
    # Cả hàng quỹ cũng lật màu theo cùng trạng thái (Tom chốt 30/10):
    # <div class="alert lta-row" id="lta-row-<T>"> mang class lta-row-g/b/r.
    for t, rc in row_cls.items():
        rpat = re.compile(r'(<div class="alert lta-row)(?: lta-row-[gbr])?'
                          r'(" id="lta-row-' + t + r'")')
        h = rpat.sub(lambda mm: mm.group(1) + " " + rc + mm.group(2),
                     h, count=1)
    if n:
        ct = _lt_count_text(tally["lta-blink-r"], tally["lta-blink-b"],
                            tally["lta-blink-g"])
        h = re.sub(r'(<span id="lta-count">)[^<]*(</span>)',
                   lambda mm: mm.group(1) + ct + mm.group(2), h, count=1)
    h = _strip_lta_fossils(h)
    return h, n


def _alert_ticker(full):
    """Mã của 1 khối alert: ưu tiên data-achip (khung đầu khối) →
    data-ticker → token HOA đầu tiên trong <b> đầu → token HOA đầu
    trong text. None nếu không tách được (alert không theo mã)."""
    m = re.search(r'data-achip="([A-Z]{2,6})"', full)
    if m:
        return m.group(1)
    m = re.search(r'data-ticker="([A-Z]{2,6})"', full)
    if m:
        return m.group(1)
    m = re.search(r"<b>(.*?)</b>", full, re.S)
    if m:
        mt = re.search(r"\b([A-Z]{2,6})\b", m.group(1))
        if mt:
            return mt.group(1)
    txt = re.sub(r"<[^>]+>", " ", full)
    mt = re.search(r"\b([A-Z]{2,6})\b", txt)
    return mt.group(1) if mt else None


def _alert_sig(full, ticker):
    """Chữ ký sự kiện của 1 alert: text đã bỏ thẻ, bỏ MÃ, bỏ mọi con số
    (giá/%/giờ/ngày) — 2 alert trùng THẬT (cùng sự kiện, chèn lại với số
    cập nhật) cho cùng chữ ký; 2 alert khác sự kiện của cùng 1 mã (strip
    daytrade + tín hiệu vùng, bounce + capitulation...) cho chữ ký khác
    nhau nên đều được giữ. BÀI HỌC 30/10 ~09:24: dedup theo mã đơn thuần
    đã xóa 61 alert hợp lệ khắp bảng trong 1 lượt refresh."""
    txt = re.sub(r"<[^>]+>", " ", full)
    if ticker:
        txt = txt.replace(ticker, " ")
    txt = re.sub(r"\$?\d[\d.,]*%?", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip().lower()
    return txt[:80]


def _sec_span_containing(h, pos):
    """(start, end) của mục <div class="sec"> chứa vị trí pos: từ thẻ mở
    .sec gần nhất ở trước pos tới thẻ mở .sec kế tiếp. BÀI HỌC 30/10:
    bản cũ tìm '<div class="sec">' (thừa dấu >) không bao giờ khớp thẻ
    thật có id → span tràn tới cuối file, dedup xuyên mục xóa alert của
    các mục sau."""
    starts = [m.start() for m in re.finditer(r'<div class="sec"[^>]*>', h)]
    s0 = None
    for s in starts:
        if s <= pos:
            s0 = s
        else:
            break
    if s0 is None:
        return None
    s1 = next((s for s in starts if s > s0), len(h))
    return s0, s1


def dedup_section_alerts(h, section_marker):
    """Dedup TRONG ĐÚNG 1 mục chứa marker: chỉ xóa alert trùng THẬT
    (cùng mã + cùng chữ ký sự kiện), giữ cái mới nhất (đầu tiên)."""
    i = h.find(section_marker)
    if i == -1:
        return h, []
    span = _sec_span_containing(h, i)
    if not span:
        return h, []
    s0, s1 = span
    j = h.find("</h2>", i) + len("</h2>")
    if j < s0 or j > s1:
        j = s0
    sec = h[j:s1]
    seen = set()
    removed = []

    def keep_first(full, inner):
        t = _alert_ticker(full)
        key = (t, _alert_sig(full, t))
        if key in seen:
            removed.append(f"{t}(alert trùng)")
            return ""
        seen.add(key)
        return full

    sec2 = sub_balanced_alerts(sec, keep_first)
    return h[:j] + sec2 + h[s1:], removed


def dedup_alert_section(h, sec_id):
    """Xóa alert trùng THẬT trong 1 mục (cùng mã + cùng chữ ký sự kiện —
    Tom bắt lỗi trùng 30/10: cùng alert lặp 2–3 lần trong swing/daytrade/
    dram). Alert khác sự kiện của cùng mã thì GIỮ (bài học 09:24 30/10:
    dedup theo mã đơn thuần xóa cả strip daytrade hợp lệ). Quét cân bằng,
    an toàn với khung zchip."""
    m = re.search(r'<div class="sec" id="' + sec_id + r'"[^>]*>', h)
    if not m:
        return h, []
    start = m.start()
    nxt = h.find('<div class="sec"', start + 10)
    end = nxt if nxt != -1 else len(h)
    seg = h[start:end]
    seen = set()
    removed = []

    def keep_first(full, inner):
        t = _alert_ticker(full)
        key = (t, _alert_sig(full, t))
        if key in seen:
            removed.append(t)
            return ""
        seen.add(key)
        return full

    seg2 = sub_balanced_alerts(seg, keep_first)
    return h[:start] + seg2 + h[end:], removed


def dedup_urgentbox(h):
    """Tom lệnh 15/10 (~11:25): bảng KHẨN bị trùng lặp — mỗi mã một alert mới nhất.
    Urgent alert không bọc <b> quanh ticker (🔥 TTD BOUNCE...) nên regex cũ
    của dedup_section_alerts không bắt được. Hàm này tách ticker = token
    HOA đầu tiên trong alert, giữ cái mới nhất (alert mới chèn lên đầu)."""
    i = h.find('id="urgentBox"')
    if i == -1:
        return h, []
    j = h.find(">", i) + 1
    k = h.find('<div class="sec"', j)
    if k == -1:
        k = len(h)
    box = h[j:k]
    seen_tk = set()
    seen_no_tk = set()
    removed = []

    # 30/10: quét CÂN BẰNG — regex non-greedy cũ dừng ở </div> đầu tiên
    # (chính là thẻ đóng của KHUNG zchip trong alert) nên khi dedup quyết
    # xóa 1 alert trùng, nó chỉ xóa được phần đầu + khung, để lại phần
    # thân alert mồ côi trên bảng. Mã đọc qua _alert_ticker (khung trước).
    def keep_first(full, inner):
        if 'class="alert urgent"' not in full.split(">", 1)[0]:
            return full
        t = _alert_ticker(full)
        # 30/10: dedup theo (mã + chữ ký sự kiện) — KHÔNG theo mã đơn thuần:
        # capitulation/moneyflow/reversal của cùng 1 mã là các sự kiện KHÁC
        # nhau, phải giữ cả; chỉ alert chèn lại cùng sự kiện mới là trùng.
        key = (t, _alert_sig(full, t))
        if key in seen_tk:
            removed.append(f"{t}(khẩn trùng)")
            return ""
        seen_tk.add(key)
        return full

    box2 = sub_balanced_alerts(box, keep_first)
    return h[:j] + box2 + h[k:], removed


STALE_STATUS_PAT = re.compile(
    r'\s*—\s*[🟢🟡🔴⚪⏸️]+\s*'
    r'(?:TRONG VÙNG|DƯỚI VÙNG|TRÊN VÙNG|QUANH MÉP(?:\s+TRÊN|\s+DƯỚI)?\s+VÙNG|'
    r'GÃY VÙNG(?:\s+—\s+THỦNG CẮT)?|SÁT\s+(?:TRÊN|DƯỚI)\s+VÙNG)'
    r'\s*\$[\d,]+–\$?[\d,]+'
    r'(?:\s*·\s*Cắt\s*&lt;\$[\d,]+)?')


def clean_shark_layers(h):
    """DỌN LỚP MỤC 🦈 CÁ MẬP + CÂU TRẠNG THÁI CŨ (Tom bắt lỗi 2/11 ~19:28:
    mục cá mập trùng lặp triền miên + trạng thái/giá không khớp Yahoo).
    3 gốc rễ, sửa 1 lần cho mọi lượt sau:
    (1) Alert tin thường (class 'alert') của mã đã có khối 👑 FOCUS trong
        cùng mục → 1 mã hiện 2 lần. FOCUS là khối chuẩn của mã đó (Tom
        chốt 20/10) → bỏ bản alert thường; GIỮ NGUYÊN 'alert urgent'
        (sự kiện tín hiệu thật, không phải bản tin lặp).
    (2) Hóa thạch: alert mang ngày cũ trong <span class="t"> (vd WDC
        22/10) được chip gắn giá mới mỗi lượt nên trông như tin mới và
        thoát mọi vòng dọn theo tuổi → xóa khi ngày đầu trong span.t
        khác hôm nay. Chỉ áp cho alert thường, không đụng alert urgent.
    (3) Câu trạng thái CŨ trong thân alert ('— 🟢 TRONG VÙNG $205–218'
        ghi lúc 08:40) nằm cạnh chip MỚI (giá Yahoo hiện tại) → 1 khối
        2 trạng thái ngược nhau. Alert đã có chip (data-achip) thì chip
        là nguồn số DUY NHẤT → cắt câu trạng thái cũ, giữ phần tin.
    Idempotent — chạy cuối pipeline, sau update_alert_chips."""
    notes = []
    today = now_pt()

    def _strip(full, inner):
        if 'data-achip="' not in full:
            return full
        new = STALE_STATUS_PAT.sub("", full)
        if new != full:
            notes.append("bỏ câu trạng thái cũ")
        return new

    for sec in ALERT_CHIP_SECS:
        m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
        if not m:
            continue
        s0 = m.start()
        nxt = h.find('<div class="sec"', s0 + 10)
        s1 = nxt if nxt != -1 else len(h)
        h = h[:s0] + sub_balanced_alerts(h[s0:s1], _strip) + h[s1:]

    m = re.search(r'<div class="sec" id="sec-urgent"[^>]*>', h)
    if m:
        s0 = m.start()
        nxt = h.find('<div class="sec"', s0 + 10)
        s1 = nxt if nxt != -1 else len(h)
        focus_tks = {t for t, _tier, _ev in SHARK_FOCUS}

        def _drop(full, inner):
            cls = full.split(">", 1)[0]
            if 'alert urgent' in cls or 'sharkfocus' in full \
                    or 'sharkday' in full:
                return full
            mt = re.search(r'<span class="t">(.*?)</span>', full, re.S)
            if mt:
                dates = re.findall(r'(\d{1,2})/(\d{1,2})', mt.group(1))
                if dates:
                    d0, m0 = int(dates[0][0]), int(dates[0][1])
                    if (m0, d0) != (today.month, today.day):
                        notes.append(
                            f"hóa thạch {_alert_ticker(full) or '?'} {d0}/{m0}")
                        return ""
            t = _alert_ticker(full)
            if t in focus_tks:
                notes.append(f"trùng FOCUS {t}")
                return ""
            return full

        h = h[:s0] + sub_balanced_alerts(h[s0:s1], _drop) + h[s1:]
    return h, notes


def _hot_catalyst_today(t):
    """Dấu vết catalyst/tin CỦA HÔM NAY cho mã t — nguồn theo thứ tự:
    (a) earnings hôm nay (tinhhoa.json), (b) catalyst có ngày hôm nay
    (boom_watch.json), (c) signal journal hôm nay (money_flow/bounce/
    gap/capitulation/reversal — pipeline tự ghi khi sự kiện xảy ra).
    Trả chuỗi lý do ngắn hoặc None. Fail-soft: lỗi đọc -> None."""
    here = os.path.dirname(os.path.abspath(__file__))
    today = now_pt().strftime("%Y-%m-%d")
    try:
        th = json.load(open(os.path.join(here, "tinhhoa.json"),
                            encoding="utf-8"))
        for e in th.get("entries", []):
            if e.get("ticker") == t and e.get("date") == today:
                return f"📊 Earnings hôm nay ({e.get('when', '')})"
    except Exception:
        pass
    try:
        bw = json.load(open(os.path.join(here, "boom_watch.json"),
                            encoding="utf-8"))
        for it in bw.get("items", []):
            if (it.get("ticker") == t
                    and it.get("event_date") == today):
                cat = re.sub(r"\s+", " ", str(it.get("catalyst", "")))
                return f"💥 Catalyst hôm nay: {cat[:80]}"
    except Exception:
        pass
    try:
        jp = os.path.join(here, "signal_journal.jsonl")
        best = None
        with open(jp, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or f'"{t}"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if (d.get("ticker") == t
                        and str(d.get("date", "")) == today
                        and d.get("type") in (
                            "money_flow", "bounce", "gap",
                            "capitulation", "reversal", "accumulation",
                            "broad_rebound")):
                    best = d
        if best:
            lab = {"money_flow": "💰 Dòng tiền vào",
                   "bounce": "🌱 Bounce từ đáy",
                   "gap": "🕳️ Gap phiên",
                   "capitulation": "😱 Capitulation",
                   "reversal": "🔄 Đảo chiều",
                   "accumulation": "🦈 Gom hàng",
                   "broad_rebound": "🌊 Rebound toàn thị trường"
                   }.get(best.get("type"), "Sự kiện phiên")
            ex = re.sub(r"\s+", " ", str(best.get("extra", "")))[:70]
            return f"{lab} hôm nay" + (f" — {ex}" if ex else "")
    except Exception:
        pass
    return None


def _shark_stage_map():
    """CẦU NỐI CÁ MẬP -> HOT (Tom chốt 09/12 ~09:22 PT): {ticker:
    nhãn nấc gom} cho ứng viên accumulation_registry còn SỐNG
    (status watching/triggered/confirmed + stage 1–3 do shark_rank
    chấm). Mã Cá Mập bùng nổ sang HOT mang huy hiệu 🦈 kèm nấc;
    mã không có trong registry -> không dấu, để trơn."""
    out = {}
    try:
        p = os.path.expanduser(
            "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/"
            "hidden_files/accumulation_registry.json")
        reg = json.load(open(p, encoding="utf-8"))
        for c in reg.get("candidates", []):
            if c.get("status") not in ("watching", "triggered",
                                       "confirmed"):
                continue
            st = c.get("stage")
            if st not in (1, 2, 3):
                continue
            lab = c.get("stage_label") or {
                1: "🌱 ĐANG GOM", 2: "🎯 SẮP KÍCH HOẠT",
                3: "🚀 ĐÃ KÍCH HOẠT"}[st]
            out[c.get("ticker")] = lab
    except Exception:
        pass
    return out


def build_hot_feed(h, prices):
    """Dựng TĨNH nội dung #hotFeed (Tom bắt lỗi 30/10: mục HOT trên trang
    riêng trống trơn — bản cũ chỉ có JS buildHotFeed chạy trên bảng
    chính, trang riêng trích HTML tĩnh nên #hotFeed mãi kẹt ở dòng chờ
    'Đang gom tin hot…'). Bảng chính vẫn được JS làm tươi thêm khi mở;
    trang riêng đọc bản tĩnh này là có mã ngay.

    🔥 HOT ĐÚNG DANH (Tom chốt 09/12/2026 ~09:22 PT) — 2 làn:
    (1) headline của alert gắn HOT (class hot / badge b-hot) khắp bảng,
        trừ sec-hot + sec-cudem — headline chính là lý do nóng;
    (2) MÃ CHẠY TRONG PHIÊN: chỉ mã đủ CẢ 3 — biến động |%| ≥ 3% hôm
        nay · volume pace ≥ 2x TB20 (fetch_vol_ratio) · có catalyst/
        tin CỦA HÔM NAY (_hot_catalyst_today). Xếp hạng theo ĐIỂM
        NÓNG = |%| × vol_x; top 5. Mỗi khối 1 dòng lý do cụ thể
        (biến động · volume · catalyst). Feed dựng lại từ đầu mỗi
        lượt refresh -> mã nguội (rớt đà/volume/catalyst) TỰ RỚT ở
        lượt kế, không treo mã nóng của phiên trước. Mã đang ở mục
        🦈 Cá Mập mà bùng sang HOT mang huy hiệu 🦈 + nấc gom
        (_shark_stage_map); mã không có dấu thì để trơn."""
    m = re.search(r'<div id="hotFeed">', h)
    if not m:
        return h, 0
    depth, j = 0, m.start()
    end = None
    while True:
        o = h.find('<div', j)
        c = h.find('</div>', j)
        if c == -1:
            return h, 0
        if o != -1 and o < c:
            depth += 1
            j = o + 4
        else:
            depth -= 1
            j = c + 6
            if depth == 0:
                end = j
                break
    entries = []
    seen = set()
    sec_starts = [(mm.start(), mm.group(1)) for mm in
                  re.finditer(r'<div class="sec" id="(sec-[a-z0-9]+)"', h)]
    for idx, (s0, sid) in enumerate(sec_starts):
        if sid in ("sec-hot", "sec-cudem"):
            continue
        s1 = sec_starts[idx + 1][0] if idx + 1 < len(sec_starts) else len(h)
        seg = h[s0:s1]
        hm = re.search(r'<h2>(.*?)</h2>', seg, re.S)
        sname = re.sub(r'<[^>]+>', '', hm.group(1)).strip() if hm else sid

        def _grab(full, inner, _sname=sname):
            open_tag = full.split('>', 1)[0]
            if 'hot' in open_tag or 'b-hot' in full:
                bm = re.search(r'<b>(.*?)</b>', full, re.S)
                if bm:
                    txt = re.sub(r'<[^>]+>', '', bm.group(1)).strip()
                    key = txt[:60]
                    if txt and key not in seen:
                        seen.add(key)
                        entries.append(
                            '<div class="alert hot" style="padding:8px 10px">'
                            f'🔥 <b>{txt[:90]}</b> '
                            '<span style="font-size:12px;color:#9fc5ff">'
                            f'— ở mục {_sname}</span></div>')
            return full

        sub_balanced_alerts(seg, _grab)
    # --- làn (2): mã chạy trong phiên, ĐỦ CẢ 3 chuẩn nóng ---
    cand = []
    for t, v in prices.items():
        try:
            pct = v[1]
        except Exception:
            continue
        if pct is not None and abs(pct) >= 3:
            cand.append(t)
    cand.sort(key=lambda t: -abs(prices[t][1]))
    cand = cand[:30]
    volmap = {}
    if cand:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for t, r in ex.map(fetch_vol_ratio, cand):
                if r:
                    volmap[t] = r
    shark = _shark_stage_map()
    scored = []
    for t in cand:
        vr = volmap.get(t)
        if not vr or vr < 2.0:
            continue  # thiếu volume bùng -> chưa đúng danh HOT
        cat = _hot_catalyst_today(t)
        if not cat:
            continue  # thiếu catalyst/tin hôm nay -> chưa đúng danh
        pct = prices[t][1]
        scored.append((abs(pct) * vr, t, pct, vr, cat))
    scored.sort(key=lambda x: -x[0])
    now = now_pt()
    for _score, t, pct, vr, cat in scored[:5]:
        cls = 'up' if pct > 0 else 'down'
        badge = ""
        if t in shark:
            badge = (f' · 🦈 <b>CÁ MẬP {shark[t]}</b> '
                     f'(đang gom bên mục 🦈)')
        entries.append(
            f'<div class="alert hot"><b>🔥 {t} chạy <span class="{cls}">'
            f'{pct:+.1f}%</span></b> · vol {vr:.1f}x TB20 · {cat}'
            f'{badge}<br>'
            f'<span class="t">Giá trực tiếp • cập nhật '
            f'{now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</span>'
            f'</div>')
    inner = ''.join(entries) if entries else \
        '<div class="note">Chưa có tin/mã HOT nào lúc này.</div>'
    return h[:m.end()] + inner + h[end - 6:], len(entries)


LIVE_STRIP_SYMS = ['SPY', 'QQQ', 'NVDA', 'TSM', 'MU', 'MRVL', 'RKLB', 'DRAM']


def _fmt_px(n):
    return f"{n:,.0f}" if n >= 1000 else f"{n:.2f}"


def build_live_strip(h, prices):
    """Dung TINH #liveStrip — cung benh voi #hotFeed 30/10: JS chi chay tren
    bang chinh (fetch Yahoo qua proxy), trang rieng muc.html?s=sec-live chi
    trich HTML tinh nen ket 'Dang tai gia live...' vinh vien (Tom kiem tra
    1/11: 26/27 muc OK, rieng LIVE loi). Chip theo dung format JS: ma, gia,
    % so voi dong cua hom truoc; |%| >= 3 gan HOT."""
    m = re.search(r'<div id="liveStrip"[^>]*>', h)
    if not m:
        return h, 0
    depth, j, end = 0, m.start(), None
    while True:
        o = h.find('<div', j)
        c = h.find('</div>', j)
        if c == -1:
            return h, 0
        if o != -1 and o < c:
            depth += 1
            j = o + 4
        else:
            depth -= 1
            j = c + 6
            if depth == 0:
                end = j
                break
    chips = []
    for sym in LIVE_STRIP_SYMS:
        v = prices.get(sym)
        if not v:
            continue
        try:
            px, pct = float(v[0]), float(v[1])
        except Exception:
            continue
        cls = 'up' if pct > 0.05 else ('down' if pct < -0.05 else 'flat')
        arrow = '▲' if pct > 0.05 else ('▼' if pct < -0.05 else '●')
        hot = ' <span class="badge b-hot">🔥 HOT</span>' if abs(pct) >= 3 else ''
        chips.append(
            f'<div class="livechip"><div class="lt">{sym}{hot}</div>'
            f'<div class="lp">{_fmt_px(px)}</div>'
            f'<div class="lc {cls}">{arrow} {abs(pct):.2f}%</div></div>')
    if not chips:
        return h, 0
    return h[:m.end()] + ''.join(chips) + h[end - 6:], len(chips)


def zone_tp_line(t):
    """Dòng vùng/Chốt/Cắt gọn cho alert khẩn + HOT feed.
    Tom góp ý 15/10 (~13:00): alert nào cũng phải thấy ngay chốt ở đâu.
    -> '🎯 Chốt $613→$658 · Cắt <$520' (Sổ 2)"""
    z = ZONES.get(t)
    if not z or not isinstance(z, dict):
        return ""
    parts = []
    ent = z.get("entry")
    if ent:
        parts.append(f"Vùng mua ${ent[0]:g}–${ent[1]:g}")
    tg = z.get("targets") or []
    if len(tg) >= 2:
        parts.append(f"Bán ${tg[0]:g} · Target ${tg[0]:g}→${tg[1]:g}")
    elif len(tg) == 1:
        parts.append(f"Bán ${tg[0]:g} · Target ${tg[0]:g}")
    cut = z.get("cut")
    if cut:
        parts.append(f"Cắt <${cut:g}")
    if not parts:
        return ""
    book = z.get("book", "")
    suffix = f" ({book})" if book else ""
    return f"🎯 {' · '.join(parts)}{suffix}"


def attach_zone_tp(h):
    """Tom lệnh 15/10 (~13:00): gắn vùng giá + TP vào mọi alert khẩn.
    Chạy SAU dedup để không phá logic trùng. HOT feed (JS buildHotFeed)
    clone alert nên tự có dòng này theo. Alert đã có dòng thì bỏ qua."""
    i = h.find('id="urgentBox"')
    if i == -1:
        return h
    j = h.find(">", i) + 1
    k = h.find('<div class="sec"', j)
    if k == -1:
        k = len(h)
    box = h[j:k]

    def add_tp(full, inner):
        if 'class="alert urgent"' not in full.split(">", 1)[0]:
            return full
        t = _alert_ticker(full)
        if not t:
            return full
        out = full
        # 05/11 (audit 27 mục, điểm 6): alert cá mập về KHỐI MẪU như
        # sec-special — (a) CHIP ĐẦU KHỐI màu theo trạng thái (giá lấy
        # từ data-sig-px của chính alert; companion pass sẽ gắn dòng xe
        # nhờ data-achip này), (b) CHÂN KHỐI riêng từng alert.
        # THỨ TỰ QUAN TRỌNG: chip chèn TRƯỚC; có chip rồi thì KHÔNG gắn
        # dòng 🎯 nữa (chip đã đủ Chốt/Cắt — luật chống trùng 30/10).
        chipped = "data-achip" in out
        if not chipped:
            z = ZONES.get(t)
            sig = re.search(r'data-sig-px="([\d.]+)"', full)
            if z and isinstance(z, dict) and z.get("entry") and sig:
                try:
                    spx = float(sig.group(1))
                    cls, txt = _zone_chip_text(
                        t, spx, _zone_state_of(z, spx), z)
                    gt = out.find(">") + 1
                    out = (out[:gt]
                           + f'<div class="zchip {cls}" '
                             f'data-achip="{t}">{txt}</div>'
                           + out[gt:])
                    chipped = True
                except Exception:
                    pass
        # Dòng 🎯 Chốt/Cắt (luật 15/10) — chỉ khi alert chưa có khung số.
        if not chipped and "🎯" not in inner:
            line = zone_tp_line(t)
            if line:
                out = out[:-len("</div>")] + \
                    f'<br><span class="zt">{line}</span></div>'
        if "blkfoot" not in inner:
            _n = now_pt()
            out = out[:-len("</div>")] + (
                f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật '
                f'{_n.strftime("%H:%M")} PT {_n.strftime("%d/%m")}'
                f'</span></div>')
        return out

    box2 = sub_balanced_alerts(box, add_tp)
    return h[:j] + box2 + h[k:]


# ============================================================================
# 🦈 CÁ MẬP x3 — Tom duyệt tối 15/10 ("Ok em"):
#   1. 🔔 ĐÃ VỀ ĐIỂM CHỜ — mã 🟡 CHỜ PULLBACK quay về ±1% giá signal -> badge
#   2. 🔢 Sóng thứ mấy — đếm alert cá mập/mã/ngày, sóng ≥3 cảnh báo đu đỉnh
#   3. 👑 Cá mập của ngày — top 3 theo tier × tin cậy × độ tươi
# ============================================================================
SHARK_CSS = (
    ".backwait{display:inline-block;font-size:12.5px;font-weight:800;border-radius:8px;"
    "padding:3px 10px;margin:2px 4px 2px 0;background:rgba(34,211,238,.18);color:#67e8f9;"
    "border:1px solid #22d3ee;animation:heatBlink 1.2s infinite}"
    ".wave{display:inline-block;font-size:12px;font-weight:700;border-radius:8px;"
    "padding:2px 9px;margin:2px 4px 2px 0;background:rgba(167,139,250,.15);color:#c4b5fd;"
    "border:1px solid #8b5cf6}"
    ".wave.warn{background:rgba(220,38,38,.18);color:#fca5a5;border-color:#dc2626}"
    ".sharkday{border:2px solid #ffc94d;border-radius:12px;padding:10px 12px;margin:8px 0;"
    "background:linear-gradient(135deg,rgba(255,201,77,.14),rgba(20,16,7,.6))}"
    ".sharkday h3{margin:0 0 6px;font-size:15px;color:#ffd76a}"
    ".sharkday .sd-row{font-size:13.5px;padding:3px 0;color:#e8eefc}"
    ".sharkday .sd-why{color:#9fb3d9;font-size:12.5px}"
)


def ensure_shark_css(h):
    """Chèn CSS 3 tính năng cá mập nếu chưa có (idempotent).
    Check '.backwait{' (khai báo CSS), không phải 'backwait' (trùng class trong badge HTML)."""
    if ".backwait{" in h or "</style>" not in h:
        return h
    return h.replace("</style>", SHARK_CSS + "\n</style>", 1)


GATE_CSS = (
    ".gate-open{border:2px solid #ffc94d !important;border-radius:12px;"
    "animation:gatePulse 1.6s ease-in-out infinite}"
    "@keyframes gatePulse{0%,100%{box-shadow:0 0 6px rgba(255,201,77,.35)}"
    "50%{box-shadow:0 0 22px rgba(255,201,77,.9)}}"
)

DEAL_CSS = (
    ".alert.special-deal{border:2px solid #7ee7f5 !important;border-radius:10px;"
    "background:linear-gradient(135deg,rgba(126,231,245,.12),rgba(255,201,77,.10));"
    "animation:dealPulse 1.4s ease-in-out infinite}"
    "@keyframes dealPulse{0%,100%{box-shadow:0 0 5px rgba(126,231,245,.3)}"
    "50%{box-shadow:0 0 20px rgba(126,231,245,.85)}}"
)

def ensure_gate_css(h):
    """Tom 19/10: CSS chớp nháy cho đồng hồ cổng săn (idempotent)."""
    if "</style>" not in h:
        return h
    if ".gate-open{" not in h:
        h = h.replace("</style>", GATE_CSS + "\n</style>", 1)
    # 💎 CSS tín hiệu đặc biệt — thêm riêng để không chớp trùng với bản cũ
    if ".special-deal{" not in h:
        h = h.replace("</style>", DEAL_CSS + "\n</style>", 1)
    return h


def _journal_latest(repo_dir, ticker, today):
    """(sig_px, sig_ts) mới nhất của ticker hôm nay từ journal — fallback cho alert cũ."""
    jp = os.path.join(repo_dir, "signal_journal.jsonl")
    px, ts = None, None
    try:
        with open(jp, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("ticker") != ticker or str(d.get("date", "")) != today:
                    continue
                try:
                    if d.get("price"):
                        px = float(d["price"])
                except Exception:
                    pass
                if d.get("ts"):
                    ts = d["ts"]
    except Exception:
        pass
    return px, ts


def mark_back_to_wait(h, prices, repo_dir):
    """🔔 ĐÃ VỀ ĐIỂM CHỜ — Tom duyệt 15/10 tối.
    Alert 🟡 CHỜ PULLBACK nào có giá hiện tại quay về trong ±1% giá lúc
    alert -> gắn badge '🔔 ĐÃ VỀ ĐIỂM CHỜ'. Mỗi mã 1 lần/ngày (state file)."""
    today = now_pt().strftime("%Y-%m-%d")
    sp = os.path.join(repo_dir, "back_to_wait_state.json")
    state = {}
    try:
        if os.path.exists(sp):
            state = json.load(open(sp, encoding="utf-8"))
    except Exception:
        state = {}
    if state.get("date") != today:
        state = {"date": today, "ticked": []}
    ticked = set(state.get("ticked", []))

    i = h.find('id="urgentBox"')
    if i == -1:
        return h, "về điểm chờ: thiếu #urgentBox"
    j = h.find(">", i) + 1
    k = h.find('<div class="sec"', j)
    if k == -1:
        k = len(h)
    box = h[j:k]
    n = [0]

    def check(m):
        full, inner = m.group(0), m.group(1)
        if "heat-yellow" not in inner or "ĐÃ VỀ ĐIỂM CHỜ" in inner:
            return full
        mt = re.search(r'data-ticker="([A-Z]{1,6})"', full)
        if not mt:
            return full
        t = mt.group(1)
        if t in ticked:
            return full
        ms = re.search(r'data-sig-px="([\d.]+)"', full)
        sig_px = float(ms.group(1)) if ms else None
        if not sig_px:
            sig_px, _ = _journal_latest(repo_dir, t, today)
        if not sig_px:
            return full
        px = (prices.get(t) or (0, 0))[0]
        if not px or abs(px - sig_px) / sig_px > 0.01:
            return full
        ticked.add(t)
        n[0] += 1
        badge = '<span class="backwait">🔔 ĐÃ VỀ ĐIỂM CHỜ</span>'
        full2 = re.sub(r'(<span class="heat heat-yellow">.*?</span>)',
                       r"\1" + badge, full, count=1, flags=re.S)
        return full2 if full2 != full else full.replace("</div>", badge + "</div>", 1)

    box2 = re.sub(r'<div class="alert urgent"[^>]*>(.*?)</div>', check, box, flags=re.S)
    if n[0]:
        state["ticked"] = sorted(ticked)
        try:
            json.dump(state, open(sp, "w", encoding="utf-8"))
        except Exception as e:
            print(f"  ! back_to_wait_state: {e}", file=sys.stderr)
    h = ensure_shark_css(h[:j] + box2 + h[k:])
    return h, f"về điểm chờ: {n[0]} mã" if n[0] else "về điểm chờ: chưa mã nào về"


def mark_wave_count(h, repo_dir):
    """🔢 Sóng thứ mấy — Tom duyệt 15/10 tối.
    Đếm số alert cá mập (journal type=urgent) của mỗi mã trong ngày
    -> badge '🌊 Sóng N'; sóng ≥3 thêm '⚠️ coi chừng đu đỉnh'."""
    today = now_pt().strftime("%Y-%m-%d")
    waves = {}
    jp = os.path.join(repo_dir, "signal_journal.jsonl")
    try:
        with open(jp, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if str(d.get("date", "")) != today or d.get("type") != "urgent":
                    continue
                t = d.get("ticker")
                if t:
                    waves[t] = waves.get(t, 0) + 1
    except Exception as e:
        return h, f"sóng: không đọc được journal ({e})"
    if not waves:
        return h, "sóng: journal hôm nay trống"

    i = h.find('id="urgentBox"')
    if i == -1:
        return h, "sóng: thiếu #urgentBox"
    j = h.find(">", i) + 1
    k = h.find('<div class="sec"', j)
    if k == -1:
        k = len(h)
    box = h[j:k]
    n = [0]

    def check(m):
        full, inner = m.group(0), m.group(1)
        mt = re.search(r'data-ticker="([A-Z]{1,6})"', full)
        if not mt:
            return full
        wv = waves.get(mt.group(1), 0)
        if wv < 2:
            new_full = re.sub(r'<span class="wave[^"]*">.*?</span>', "", full, flags=re.S)
            return new_full
        warn = wv >= 3
        badge = (f'<span class="wave{" warn" if warn else ""}">🌊 Sóng {wv}'
                 + (" ⚠️ coi chừng đu đỉnh" if warn else "") + "</span>")
        if re.search(r'<span class="wave[^"]*">', full):
            # đã có badge: chỉ thay nội dung (sóng có thể tăng), không chèn thêm
            new_full = re.sub(r'<span class="wave[^"]*">.*?</span>', badge, full, flags=re.S)
        else:
            new_full = re.sub(r'(<span class="heat[^"]*">.*?</span>)',
                              r"\1" + badge, full, count=1, flags=re.S)
            if new_full == full:
                new_full = full.replace("<b>", badge + "<b>", 1)
        if new_full != full:
            n[0] += 1
        return new_full

    box2 = re.sub(r'<div class="alert urgent"[^>]*>(.*?)</div>', check, box, flags=re.S)
    h = ensure_shark_css(h[:j] + box2 + h[k:])
    return h, f"sóng: đã gắn {n[0]} alert"


def _remove_balanced_div(box, marker):
    """Xóa cả khối <div ...marker...>...</div> cân bằng (kể cả div lồng nhau)."""
    i = box.find(marker)
    if i == -1:
        return box
    j = box.find(">", i) + 1
    depth, k = 1, j
    while depth > 0:
        no, nc = box.find("<div", k), box.find("</div>", k)
        if nc == -1:
            return box
        if no != -1 and no < nc:
            depth += 1
            k = no + 4
        else:
            depth -= 1
            k = nc + 6
    return box[:i] + box[k:].lstrip()


def shark_of_day(h, repo_dir):
    """👑 Cá mập của ngày — Tom duyệt 15/10 tối.
    Top 3 alert trong #urgentBox theo điểm = tier_weight × tin cậy × độ tươi.
    tier: 🦈🦈🦈=3, 🦈🦈=2, 🦈=1 (đếm ở headline). Tin cậy: parse 'Đúng X%'.
    Tươi: từ data-ts (fallback journal), decay theo giờ."""
    today = now_pt().strftime("%Y-%m-%d")
    i = h.find('id="urgentBox"')
    if i == -1:
        return h, "cá mập của ngày: thiếu #urgentBox"
    j = h.find(">", i) + 1
    k = h.find('<div class="sec"', j)
    if k == -1:
        k = len(h)
    box = h[j:k]
    # 21/10: xóa placeholder "chưa có tín hiệu cá mập" rác tích tụ từ daily_reset các
    # ngày trước (không phải alert urgent nên vòng dọn cũ bỏ sót — Tom phàn nàn
    # "cài cron mọi nơi vẫn chưa bay được cá mập" trong khi bảng ghi chưa có tín hiệu).
    box = box.replace('<div class="alert" style="opacity:.75">🦈 Chưa có tín hiệu cá mập hôm nay — radar đang quét, có là báo ngay.</div>', "")
    now = now_pt()
    # 19/10: mã trong _excluded (Tom xóa khỏi bảng) không được lên cá mập của ngày
    try:
        excluded_sd = set(json.load(open(os.path.join(repo_dir, "zones.json"))).get("_excluded", []))
    except Exception:
        excluded_sd = set()
    cands = []
    for m in re.finditer(r'<div class="alert urgent"[^>]*>(.*?)</div>', box, flags=re.S):
        full, inner = m.group(0), m.group(1)
        mt = re.search(r'data-ticker="([A-Z]{1,6})"', full)
        if not mt:
            continue
        t = mt.group(1)
        if t in excluded_sd:
            continue
        # 21/10: alert GẤU (gap xuống, coi chừng, gãy/thủng...) KHÔNG được lên ngôi
        # cá mập của ngày — vụ NFLX gap -5.8% bị xếp 🥇 sáng 21/10.
        _mh0 = re.search(r"<b>(.*?)</b>", inner, flags=re.S)
        _head = re.sub(r"<[^>]+>", "", _mh0.group(1)).lower() if _mh0 else ""
        if any(w in _head for w in ("coi chừng", "🔴", "gãy", "thủng", "dump", "gap xuống", "gap down", "lao dốc")):
            continue
        mh_tier = re.search(r"<b>(🦈+)", inner)
        tier_n = len(mh_tier.group(1)) if mh_tier else 1
        tier_w = 3 if tier_n >= 3 else (2 if tier_n == 2 else 1)
        mtr = re.search(r"Đúng (\d+)%", inner)
        trust = (int(mtr.group(1)) / 100) if mtr else 0.5
        age_h = None
        mts = re.search(r'data-ts="([^"]+)"', full)
        if mts:
            try:
                age_h = max(0, (now - datetime.fromisoformat(mts.group(1))).total_seconds() / 3600)
            except Exception:
                age_h = None
        if age_h is None:
            # 21/10: alert không có data-ts (kiểu cũ, vd gap premarket) -> mặc định 6h.
            # BỎ fallback journal: journal ghi mọi tín hiệu của mã trong ngày nên alert
            # cũ buổi sáng mượn được độ tươi "0p trước" và leo top oan (vụ NFLX 21/10).
            age_h = 6.0
        fresh = 1 / (1 + age_h)
        score = tier_w * trust * fresh
        mh = re.search(r"<b>(.*?)</b>", inner, flags=re.S)
        why = re.sub(r"<[^>]+>", "", mh.group(1)).strip()[:70] if mh else ""
        # 2/11: dòng tóm tắt chỉ giữ NHÃN sự kiện (trước dấu — đầu tiên) —
        # bản cũ chép nguyên headline nên mã hiện 2 lần trong cùng mục
        # (1 ở dòng Cá Mập Của Ngày, 1 ở alert gốc ngay dưới).
        why = re.sub(r"^🦈+\s*", "", why.split(" — ")[0]).strip()
        cands.append((score, t, tier_w, trust, age_h, why))
    # 10/12: gỡ MỌI khối sharkday cũ (không chỉ khối đầu trong
    # urgentBox) — bản placeholder "chưa có tín hiệu" nằm NGOÀI
    # urgentBox (trước nó, trong sec-urgent) từng sống sót cạnh bản
    # thật -> mục Cá Mập hiện 2 khối "CÁ MẬP CỦA NGÀY". Gỡ cả trong
    # box lẫn phần sec-urgent trước urgentBox, rồi mới chèn 1 bản.
    while '<div class="sharkday" id="sharkOfDay"' in box:
        _b2 = _remove_balanced_div(
            box, '<div class="sharkday" id="sharkOfDay"')
        if _b2 == box:
            break
        box = _b2
    _pre = h[:j]
    _sm = re.search(r'<div class="sec" id="sec-urgent"[^>]*>', _pre)
    if _sm:
        _head, _tail = _pre[:_sm.start()], _pre[_sm.start():]
        while '<div class="sharkday" id="sharkOfDay"' in _tail:
            _t2 = _remove_balanced_div(
                _tail, '<div class="sharkday" id="sharkOfDay"')
            if _t2 == _tail:
                break
            _tail = _t2
        # placeholder alert "chưa có tín hiệu cá mập" ngoài box cũng
        # là bản trùng khi đã có alert thật — gỡ luôn ở đây.
        _tail = _tail.replace(
            '<div class="alert" style="opacity:.75">🦈 Chưa có tín '
            'hiệu cá mập hôm nay — radar đang quét, có là báo '
            'ngay.</div>', "")
        h = _head + _tail + box + h[k:]
        # j/k đã lệch sau khi cắt _pre — tính lại vị trí urgentBox.
        i = h.find('id="urgentBox"')
        j = h.find(">", i) + 1
        k = h.find('<div class="sec"', j)
        if k == -1:
            k = len(h)
        box = h[j:k]
    if not cands:
        h = ensure_shark_css(h[:j] + box + h[k:])
        return h, "cá mập của ngày: chưa có alert"
    cands.sort(reverse=True, key=lambda x: x[0])
    medals = ["🥇", "🥈", "🥉"]
    rows = []
    for idx, (score, t, tier_w, trust, age_h, why) in enumerate(cands[:3]):
        age_txt = f"{int(age_h * 60)}p trước" if age_h < 1 else f"{age_h:.1f}h trước"
        rows.append(
            f'<div class="sd-row">{medals[idx]} <b>{t}</b> {"🦈" * tier_w} '
            f'<span class="sd-why">— {why} (tin cậy {trust:.0%}, {age_txt})</span></div>')
    sd = ('<div class="sharkday" id="sharkOfDay">'
          "<h3>👑 CÁ MẬP CỦA NGÀY — top 3 dòng tiền mạnh nhất</h3>"
          + "".join(rows) + "</div>\n")
    box = sd + box
    h = ensure_shark_css(h[:j] + box + h[k:])
    return h, "cá mập của ngày: " + ", ".join(t for _, t, *_ in cands[:3])



def sweep_stale_tickers(h, repo_dir):
    """Tom lệnh 16/10 (~09:35): MÃ CŨ KHÔNG ĐỦ ĐIỀU KIỆN TỰ ĐỘNG XÓA.
    Không đủ điều kiện (luật 3 chân của Tom):
    - ABOVE vùng >15% suốt 3 lượt (chạy xa, không còn rẻ/đẹp), hoặc
    - BROKEN >5 ngày không reclaim (setup chết),
    VÀ không có signal khẩn nào trong 24h qua,
    VÀ KHÔNG trong danh sách bảo vệ (vị thế Tom đang giữ + mã Tom chỉ định).
    3 lượt stale liên tiếp mới xóa (tránh xóa nhầm lúc biến động).
    Xóa = thêm vào zones.json["_excluded"] -> auto_cleanup() xóa dòng."""
    import datetime
    removed = []
    try:
        zones = json.load(open(os.path.join(repo_dir, "zones.json")))
        zs = json.load(open(os.path.join(repo_dir, "zone_state.json")))
    except Exception:
        return h, removed
    # BẢO VỆ: vị thế thật + mã Tom đang theo dõi sát — không bao giờ tự xóa
    # 23/10: thêm SPCX — Tom lệnh 19/10 gỡ SPCX khỏi _excluded; stale-cleanup 22/10
    # từng tự add lại (override lệnh Tom). SPCX có vùng LT duyệt + cron watch riêng.
    protected = {"MRVL", "IREN", "CTVA", "CRDO", "COHR", "GEV", "AMD",
                 "QQQ", "QQQM", "TSLA", "NVDA", "SOXL", "OII", "CMBT", "SPCX"}
    tracker_path = os.path.join(repo_dir, "stale_tracker.json")
    try:
        tracker = json.load(open(tracker_path)) if os.path.exists(tracker_path) else {}
    except Exception:
        tracker = {}
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-7)))
    # signal khẩn 24h qua theo data-ticker
    recent_sig = set()
    for m in re.finditer(r'<div class="alert urgent" data-ticker="([A-Z]{2,6})"[^>]*data-ts="([^"]*)"',
                         h):
        t, ts = m.group(1), m.group(2)
        try:
            dt = datetime.datetime.fromisoformat(ts)
            if (now - dt).total_seconds() < 86400:
                recent_sig.add(t)
        except Exception:
            recent_sig.add(t)
    excluded = list(zones.get("_excluded", []))
    _orig_excl = list(excluded)  # snapshot trước khi sweep append (11/11)
    for t, v in zs.items():
        if t in protected or t in excluded:
            tracker.pop(t, None)
            continue
        # 11/11 (vụ ô nhiễm _excluded tái diễn 2 lần trong ngày — MU/SNDK/RKLB/
        # AVGO/ANET/BE/DOCN bị sweep tự loại vì chạy ABOVE vùng >15%): mã CÓ
        # VÙNG DUYỆT trong zones.json KHÔNG BAO GIỜ tự vào _excluded. Chạy xa
        # vùng = đang ở dải chốt, không phải mã chết. Loại mã có vùng chỉ do
        # Tom lệnh tay. Sweep chỉ còn áp cho mã KHÔNG có vùng duyệt.
        if (zones.get(t) or {}).get("entry"):
            tracker.pop(t, None)
            continue
        state = v.get("state")
        stale = False
        reason = ""
        if state == "ABOVE":
            entry = (zones.get(t) or {}).get("entry", [0, 0])
            px = v.get("price") or 0
            if entry and entry[1] and px:
                over = (px - entry[1]) / entry[1]
                if over > 0.15:
                    stale, reason = True, f"chạy xa vùng +{over*100:.0f}%"
        elif state == "BROKEN":
            try:
                bt = datetime.datetime.fromisoformat(v.get("time", ""))
                if (now - bt).days >= 5:
                    stale, reason = True, f"gãy { (now-bt).days } ngày không reclaim"
            except Exception:
                pass
        if stale and t in recent_sig:
            stale, reason = False, ""  # có signal mới -> còn sống
        if stale:
            tracker[t] = tracker.get(t, 0) + 1
            if tracker[t] >= 3:
                excluded.append(t)
                removed.append(f"{t}({reason})")
                tracker.pop(t, None)
        else:
            tracker.pop(t, None)
    if removed:
        # Chốt chặn cuối (11/11): chỉ lọc các mã MỚI THÊM lượt này — mã có
        # vùng duyệt không được bị sweep thêm vào. Các mã Tom đã loại TAY từ
        # trước (vẫn nằm trong _excluded gốc, kể cả mã còn entry zones.json
        # như SKHY/ABNB) GIỮ NGUYÊN, sweep không có quyền gỡ lệnh của Tom.
        _added = [t for t in excluded if t not in _orig_excl]
        zones["_excluded"] = _orig_excl + [
            t for t in _added if not (zones.get(t) or {}).get("entry")]
        json.dump(zones, open(os.path.join(repo_dir, "zones.json"), "w"), indent=1)
    json.dump(tracker, open(tracker_path, "w"))
    return h, removed

def auto_cleanup(h, prices, tickers, repo_dir):
    """Tom lệnh 14/10: mã nào trùng / chết (không update được) thì TỰ BIẾN MẤT cho đúng Live.
    - Chết: fetch fail 3 lượt liên tiếp -> xóa dòng.
    - Trùng: giữ dòng đầu, xóa các dòng sau.
    - Tom lệnh 15/10: mã trong zones.json["_excluded"] (trung lập) -> xóa dòng,
      không cho cron/worker phục hồi lại."""
    removed = []
    try:
        excluded = json.load(open(os.path.join(repo_dir, "zones.json"))).get("_excluded", [])
    except Exception:
        excluded = []
    for t in excluded:
        h, c = re.subn(r'\s*<tr><td><b>' + re.escape(t) + r'</b></td>.*?</tr>',
                       '', h, flags=re.S)
        if c:
            removed.append(f"{t}(loại theo lệnh Tom)")
    fail_path = os.path.join(repo_dir, "fetch_failures.json")
    try:
        fails = json.load(open(fail_path)) if os.path.exists(fail_path) else {}
    except Exception:
        fails = {}
    for t in tickers:
        if t not in prices:
            fails[t] = fails.get(t, 0) + 1
        else:
            fails.pop(t, None)
    for t, n in list(fails.items()):
        if n >= 3:
            h, c = re.subn(r'\s*<tr><td><b>' + re.escape(t) + r'</b></td>.*?</tr>',
                           '', h, flags=re.S)
            if c:
                removed.append(f"{t}(chết)")
            fails.pop(t, None)
    json.dump(fails, open(fail_path, "w"))
    seen = set()

    def dedup_row(m):
        t = m.group(1)
        if t in seen:
            removed.append(f"{t}(trùng)")
            return ""
        seen.add(t)
        return m.group(0)

    h = re.sub(r'<tr><td><b>([A-Z]{2,5})</b></td>.*?</tr>', dedup_row, h, flags=re.S)
    return h, removed


def sub_balanced_alerts(h, fn):
    """Thay thế từng khối <div class="alert...">...</div> CÂN BẰNG bằng fn(full, inner).

    GỐC RỄ vụ kẹt VALIDATE FAIL từ 12:48 29/10: regex non-greedy
    `<div class="alert[^"]*">(.*?)</div>` dừng ở thẻ </div> ĐẦU TIÊN nên CẮT ĐÔI
    alert chứa div lồng nhau (ô ltalloc: thanh % = 2 div lồng trong alert).
    Hàm xóa sau đó ăn mất 3 thẻ mở mà chỉ trừ 1 thẻ đóng -> mỗi ô lệch -2,
    13 ô = -26, validate 'thẻ div lệch' chặn mọi lượt ghi/push.
    Hàm này dùng stack-scan nên khối cân bằng luôn được xử nguyên vẹn; vùng
    <script> (JS chứa literal '<div class="alert...') được bỏ qua nguyên trạng."""
    script_spans = [(m.start(), m.end())
                    for m in re.finditer(r'<script[^>]*>.*?</script>', h, re.S)]

    def _in_script(pos):
        return any(s <= pos < e for s, e in script_spans)

    pat = re.compile(r'<div class="alert[^>]*>')
    out, i = [], 0
    while True:
        m = pat.search(h, i)
        if not m:
            out.append(h[i:])
            break
        if _in_script(m.start()):
            e = next(e for s, e in script_spans if s <= m.start() < e)
            out.append(h[i:e])
            i = e
            continue
        start = m.start()
        depth, j = 0, start
        while True:
            o = h.find('<div', j)
            c = h.find('</div>', j)
            if c == -1:  # không còn thẻ đóng: giữ nguyên phần còn lại
                out.append(h[i:])
                return ''.join(out)
            if o != -1 and o < c:
                depth += 1
                j = o + 4
            else:
                depth -= 1
                j = c + 6
                if depth == 0:
                    break
        full = h[start:j]
        inner = h[m.end():j - 6]
        out.append(h[i:start])
        out.append(fn(full, inner))
        i = j
    return ''.join(out)


# Khối cấu trúc (không phải tin): prune/dedup không bao giờ được xóa —
# chính các khối này từng bị xóa oan mỗi lượt (FWMMX/VCSP "biến mất" bí ẩn).
_STRUCT_KEEP = ('VỐN', 'lta-ret-', 'NAV', 'CollegeAmerica',
                'ĐỌC TRONG 10 GIÂY', 'ĐỌC TRANG NÀY TRONG 10 GIÂY',
                'TÂM ĐIỂM', 'chưa phải tâm điểm')


def prune_old_alerts(h):
    """Tom lệnh 15/10: tin cũ TỰ BIẾN MẤT — chạy mỗi 5 phút, không chờ daily reset.
    - Xóa alert có ngày KHÔNG phải hôm nay (trừ Cú Đêm — xử riêng).
    - Cú Đêm: chỉ giữ 3 entry mới nhất.
    - Xóa alert không có ngày nào (tin rác, trừ mô tả ngắn)."""
    import datetime
    now = now_pt()
    today = now.strftime("%d/%m")
    removed = [0]

    # VÁ 10/11 ~07:05 PT (gốc vụ mất mục AI 36 2 lần trong ngày 10/11 — thí
    # nghiệm tái hiện: prune xóa cả 15 khối sec-ai36 vì chứa ngày 09/11;
    # ngày trong khối là ngày nghiên cứu/vẽ vùng, không phải ngày hết hạn
    # của alert): sec-ai36 là mục NGHIÊN CỨU — KHÔNG BAO GIỜ quét theo
    # ngày/dedup (miễn trừ cùng họ boom-item/lta-row đã có). Tách cả mục ra
    # khỏi mọi lượt quét trong hàm này rồi gắn lại nguyên vẹn trước khi trả.
    _ai_s = h.find('<div class="sec" id="sec-ai36">')
    _ai_seg = ''
    if _ai_s != -1:
        _ai_e = h.find('<div class="sec" id=', _ai_s + 10)
        if _ai_e == -1:
            _ai_e = h.find('<div class="footer"', _ai_s + 10)
        if _ai_e == -1:
            _ai_e = len(h)
        _ai_seg = h[_ai_s:_ai_e]
        h = h[:_ai_s] + '@@SEC-AI36-KEEP@@' + h[_ai_e:]


    # VÁ 11/11 ~09:57 PT (mục 💥 SẮP BÙNG NỔ — Tom lệnh 09:54 PT: pick nhanh
    # mã + xe x2 có khả năng bùng nổ, lên web): sec-boom là mục PICK theo
    # CATALYST — ngày trong khối là ngày sự kiện TƯƠNG LAI (earnings/PDUFA),
    # không phải ngày hết hạn của alert — miễn trừ quét theo ngày như
    # sec-ai36: tách cả mục ra khỏi lượt quét rồi gắn lại nguyên vẹn.
    _bm_s = h.find('<div class="sec" id="sec-boom">')
    _bm_seg = ''
    if _bm_s != -1:
        _bm_e = h.find('<div class="sec" id=', _bm_s + 10)
        if _bm_e == -1:
            _bm_e = h.find('<div class="footer"', _bm_s + 10)
        if _bm_e == -1:
            _bm_e = len(h)
        _bm_seg = h[_bm_s:_bm_e]
        h = h[:_bm_s] + '@@SEC-BOOM-KEEP@@' + h[_bm_e:]

    # VÁ 23/11 ~09:00 PT (vụ sec-dividend mất 32/38 khối lúc 06:42 —
    # prune ăn sạch vì khối chứa "trả 3/6/9/12"/ex-div + mô tả dài ≥200 ký
    # tự; chỉ 6 khối chứa "NAV" sống sót nhờ miễn trừ _STRUCT_KEEP):
    # sec-dividend là mục NGHIÊN CỨU tĩnh (giá = ảnh tĩnh đóng 20/11) —
    # ngày trong khối là ngày trả cổ tức, KHÔNG phải ngày hết hạn của
    # alert — miễn trừ quét theo ngày như sec-ai36/sec-boom: tách cả mục
    # ra khỏi lượt quét rồi gắn lại nguyên vẹn.
    _dv_s = h.find('<div class="sec" id="sec-dividend">')
    _dv_seg = ''
    if _dv_s != -1:
        _dv_e = h.find('<div class="sec" id=', _dv_s + 10)
        if _dv_e == -1:
            _dv_e = h.find('<div class="footer"', _dv_s + 10)
        if _dv_e == -1:
            _dv_e = len(h)
        _dv_seg = h[_dv_s:_dv_e]
        h = h[:_dv_s] + '@@SEC-DIVIDEND-KEEP@@' + h[_dv_e:]

    # VÁ 02/12 (mục 💎 KHO BÁU VẬT thay sec-watch — Tom chốt 14:16):
    # sec-bauvat mang ngày NGHIÊN CỨU (dòng 🏆 thành tích 01/12, ngày
    # đạt 💎, mốc chấm) + sec-radar mang ngày nến đóng (REBOUND 01/12,
    # SEMI-WATCH đóng 02/12) — KHÔNG phải ngày hết hạn alert. Miễn trừ
    # quét theo ngày như sec-ai36/sec-boom/sec-dividend: tách cả 2 mục
    # ra rồi gắn lại nguyên vẹn.
    _gv_seg = ''
    _gv_s = h.find('<div class="sec" id="sec-bauvat">')
    if _gv_s != -1:
        _gv_e = h.find('<div class="sec" id=', _gv_s + 10)
        if _gv_e == -1:
            _gv_e = h.find('<div class="footer"', _gv_s + 10)
        if _gv_e == -1:
            _gv_e = len(h)
        _gv_seg = h[_gv_s:_gv_e]
        h = h[:_gv_s] + '@@SEC-BAUVAT-KEEP@@' + h[_gv_e:]

    # VÁ 12/12 (🎰 sec-loto mục riêng — ngày trong khối là ngày sự kiện
    # TƯƠNG LAI FDA/earnings + giá đóng 11/12, không phải hạn alert —
    # miễn trừ quét theo ngày như sec-boom. Tách SAU sec-bauvat (sec-loto
    # nằm ngay sau bauvat; tách trước thì đoạn bauvat nuốt placeholder),
    # gắn lại TRƯỚC bauvat — ngược thứ tự tách.)
    _lt_seg = ''
    _lt_s = h.find('<div class="sec" id="sec-loto">')
    if _lt_s != -1:
        _lt_e = h.find('<div class="sec" id=', _lt_s + 10)
        if _lt_e == -1:
            _lt_e = h.find('<div class="footer"', _lt_s + 10)
        if _lt_e == -1:
            _lt_e = len(h)
        _lt_seg = h[_lt_s:_lt_e]
        h = h[:_lt_s] + '@@SEC-LOTO-KEEP@@' + h[_lt_e:]
    # VÁ 18/12 (🌳 sec-lt17 mục riêng 17 mã Long Term — ngày trong khối là
    # ngày đóng/lợi tức nghiên cứu, không phải hạn alert): miễn trừ quét
    # theo ngày như sec-loto, tách cả mục ra rồi gắn lại nguyên vẹn.
    _l17_seg = ''
    _l17_s = h.find('<div class="sec" id="sec-lt17">')
    if _l17_s != -1:
        _l17_e = h.find('<div class="sec" id=', _l17_s + 10)
        if _l17_e == -1:
            _l17_e = h.find('<div class="footer"', _l17_s + 10)
        if _l17_e == -1:
            _l17_e = len(h)
        _l17_seg = h[_l17_s:_l17_e]
        h = h[:_l17_s] + '@@SEC-LT17-KEEP@@' + h[_l17_e:]
    # VÁ 18/12 (👑 sec-lt-tinhhoa rổ Long Term Tinh Hoa — ngày trong khối là
    # ngày đóng nghiên cứu, không phải hạn alert): miễn trừ quét theo ngày.
    _lth_seg = ''
    _lth_s = h.find('<div class="sec" id="sec-lt-tinhhoa">')
    if _lth_s != -1:
        _lth_e = h.find('<div class="sec" id=', _lth_s + 10)
        if _lth_e == -1:
            _lth_e = h.find('<div class="footer"', _lth_s + 10)
        if _lth_e == -1:
            _lth_e = len(h)
        _lth_seg = h[_lth_s:_lth_e]
        h = h[:_lth_s] + '@@SEC-LTTH-KEEP@@' + h[_lth_e:]
    _rd_seg = ''
    _rd_s = h.find('<div class="sec" id="sec-radar">')
    if _rd_s != -1:
        _rd_e = h.find('<div class="sec" id=', _rd_s + 10)
        if _rd_e == -1:
            _rd_e = h.find('<div class="footer"', _rd_s + 10)
        if _rd_e == -1:
            _rd_e = len(h)
        _rd_seg = h[_rd_s:_rd_e]
        h = h[:_rd_s] + '@@SEC-RADAR-KEEP@@' + h[_rd_e:]

    # VÁ 03/12 (khối 🐋 WHALE-AUTO trong sec-hot — radar chạy sáng trên nến
    # ngày ĐÃ ĐÓNG HÔM QUA nên khối luôn mang ngày 02/12 trong khi hôm nay
    # 03/12: prune ăn sạch header + cả 2 khối whale mỗi lượt 5 phút (chỉ
    # chừa khối coil AVMC nhờ lẫn timestamp 03/12 của dòng chip kề bên),
    # trong khi 6 khối rebound ở sec-radar đã được miễn trừ từ 02/12.
    # Ngày trong khối là ngày NẾN ĐÓNG, KHÔNG phải ngày hết hạn alert —
    # miễn trừ như sec-ai36/sec-boom/sec-dividend/sec-bauvat/sec-radar:
    # tách span marker ra rồi gắn lại nguyên vẹn.)
    _wh_seg = ''
    _wh_s = h.find('<!-- WHALE-AUTO -->')
    if _wh_s != -1:
        _wh_e = h.find('<!-- /WHALE-AUTO -->', _wh_s)
        if _wh_e != -1:
            _wh_e += len('<!-- /WHALE-AUTO -->')
            _wh_seg = h[_wh_s:_wh_e]
            h = h[:_wh_s] + '@@WHALE-AUTO-KEEP@@' + h[_wh_e:]

    # VÁ 04/12 (khối 🏆 SHARKRANK-AUTO trong sec-urgent — shark_rank.py
    # dựng từ nến ĐÃ ĐÓNG, chấm lại mỗi ngày; ngày trong khối là ngày
    # nến đóng + ngày vào registry, KHÔNG phải ngày hết hạn alert —
    # cùng gốc WHALE-AUTO: tách span marker ra rồi gắn lại nguyên vẹn.)
    _srk_seg = ''
    _srk_s = h.find('<!-- SHARKRANK-AUTO -->')
    if _srk_s != -1:
        _srk_e = h.find('<!-- /SHARKRANK-AUTO -->', _srk_s)
        if _srk_e != -1:
            _srk_e += len('<!-- /SHARKRANK-AUTO -->')
            _srk_seg = h[_srk_s:_srk_e]
            h = h[:_srk_s] + '@@SHARKRANK-AUTO-KEEP@@' + h[_srk_e:]

    # VÁ 04/12 (khối 🌙 CLUB-AUTO trong sec-club — club_night.py dựng từ
    # tick đêm + nến đóng đã chốt; ngày/giờ trong khối là giờ TICK đêm,
    # KHÔNG phải ngày hết hạn alert — cùng gốc SHARKRANK-AUTO: tách span
    # marker ra rồi gắn lại nguyên vẹn.)
    _club_seg = ''
    _club_s = h.find('<!-- CLUB-AUTO -->')
    if _club_s != -1:
        _club_e = h.find('<!-- /CLUB-AUTO -->', _club_s)
        if _club_e != -1:
            _club_e += len('<!-- /CLUB-AUTO -->')
            _club_seg = h[_club_s:_club_e]
            h = h[:_club_s] + '@@CLUB-AUTO-KEEP@@' + h[_club_e:]

    def check_alert(full, inner):
        # 💥 MÃ SẮP BUNG: khối sự kiện nhị phân do boom_block.py sở hữu —
        # KHÔNG quét theo ngày (ngày trong thân là ngày SỰ KIỆN tương lai,
        # không phải "ngày đăng tin"). Không có miễn trừ này, prune xóa cả
        # 5 mã mỗi lượt vì "5/11" (không đệm 0) ≠ today "05/11" — đúng vụ
        # 5/11: render 13:39 xong bị quick_refresh 13:39/13:40 ăn sạch.
        # (Mirror miễn trừ boom-item đã có trong board_healthcheck.old_alert.)
        if 'boom-item' in full:
            return full
        # Khối cấu trúc (ô phân bổ/tài khoản): không phải tin, không đụng
        if any(k in inner for k in _STRUCT_KEEP):
            return full
        # Cú Đêm: để hàm riêng xử, không đụng ở đây
        if 'Cú Đêm' in inner:
            return full
        # Giữ tin hôm nay
        if today in inner:
            return full
        # Xóa tin có ngày cũ
        if re.search(r'\d{1,2}/\d{1,2}', inner):
            removed[0] += 1
            return ''
        # Tin không ngày: giữ nếu là mô tả ngắn, xóa nếu dài (tin rác)
        if len(inner) < 200:
            return full
        removed[0] += 1
        return ''

    h = sub_balanced_alerts(h, check_alert)

    # 📰 TIN TỨC <li> — Tom lệnh 15/10: tin cũ tự động xóa.
    # LUẬT MỚI (Tom lệnh 21/10): mục TIN LỚN chỉ giữ tin TRONG NGÀY — "News hot,
    # trong ngày". Mọi <li> mà stamp không phải hôm nay đều xóa, kể cả tin
    # KHÔNG ghi ngày (luật cũ giữ tin không ngày -> ứ đọng tồn kho vĩnh viễn;
    # và regex '<li>' trơn bỏ sót <li class="newsold"> -> tin mờ thoát dọn).
    try:
        def check_news_li(m):
            full, inner = m.group(0), m.group(1)
            # ngày của tin = stamp <span class="t"> (ngày đăng), fallback ngày đầu trong nội dung
            tm = re.search(r'<span class="t">(\d{1,2})/(\d{1,2})', inner)
            dm = tm if tm else re.search(r'(\d{1,2})/(\d{1,2})', inner)
            if not dm:
                removed[0] += 1
                return ''  # không ngày -> xóa
            d, mo = int(dm.group(1)), int(dm.group(2))
            if f"{d:02d}/{mo:02d}" != today:
                removed[0] += 1
                return ''  # không phải hôm nay -> xóa
            # tin hôm nay: gỡ class mờ newsold sót lại
            return full.replace(' class="newsold"', '')

        # chỉ xử <li> trong mục tin (sec-news), không đụng list khác
        ni = h.find('id="sec-news"')
        if ni != -1:
            nj = h.find('</div>', h.find('</ul>', ni))
            if nj != -1:
                news_sec = h[ni:nj]
                news_sec2 = re.sub(r'<li[^>]*>(.*?)</li>', check_news_li, news_sec, flags=re.S)
                # Quét MẢNH MỒ CÔI (Tom phát hiện 21/10): entry mất thẻ <li> mở
                # do các lần dọn trước -> thân tin nằm trơ ngoài mọi <li>, regex
                # theo cặp thẻ không bắt được. Trong <ul> tin, mọi nội dung nằm
                # ngoài <li>...</li> đều là rác -> dựng lại body chỉ gồm các <li>.
                _ul_m = re.search(r'<ul>(.*)</ul>', news_sec2, flags=re.S)
                if _ul_m:
                    _body = _ul_m.group(1)
                    _residue = re.sub(r'<li[^>]*>.*?</li>', '', _body, flags=re.S)
                    if _residue.strip():
                        _clean = '\n'.join(re.findall(r'<li[^>]*>.*?</li>', _body, flags=re.S))
                        news_sec2 = (news_sec2[:_ul_m.start(1)] + '\n' + _clean +
                                     '\n' + news_sec2[_ul_m.end(1):])
                        removed[0] += 1
                h = h[:ni] + news_sec2 + h[nj:]
    except Exception as e:
        print(f"  ! prune news li: {e}", file=sys.stderr)

    # Tom 16/10: TRẦN CỨNG tin tức — tối đa 30 tin mới nhất, xóa tin cũ nhất khi vượt.
    # (tin mới thêm nhanh hơn tin cũ hết hạn -> ứ đọng 80+ tin)
    try:
        ni2 = h.find('id="sec-news"')
        if ni2 != -1:
            nj2 = h.find('</div>', h.find('</ul>', ni2))
            if nj2 != -1:
                sec = h[ni2:nj2]
                lis = list(re.finditer(r'<li[^>]*>.*?</li>', sec, re.S))
                if len(lis) > 30:
                    for m in reversed(lis[30:]):
                        sec = sec[:m.start()] + sec[m.end():]
                        removed[0] += 1
                    h = h[:ni2] + sec + h[nj2:]
    except Exception as e:
        print(f"  ! news cap: {e}", file=sys.stderr)

    # Chống TRÙNG LẶP nội dung — Tom lệnh 15/10: "đừng để bị trùng lặp"
    seen_text = set()
    def dedup_content(full, inner):
        # Khối cấu trúc có quyền lặp mã giữa các mục (vd VTV ở cả ltalloc lẫn
        # lt9): không dedup — xóa nguyên khối cân bằng thì không lệch div
        # nhưng vẫn mất nội dung.
        if any(k in inner for k in _STRUCT_KEEP):
            return full
        # Chuẩn hóa: lấy 80 ký tự đầu của text thuần
        txt = re.sub(r'<[^>]+>', '', inner).strip()[:80].lower()
        txt = re.sub(r'\s+', ' ', txt)
        if txt in seen_text:
            removed[0] += 1
            return ''
        seen_text.add(txt)
        return full
    h = sub_balanced_alerts(h, dedup_content)

    # Cú Đêm: chỉ giữ entry của ĐÊM HIỆN TẠI (Tom 21/10: Cú Đêm cũng phải tự
    # dọn, không giữ tin cũ) — tối đa 3 entry mới nhất VÀ không entry nào cũ
    # hơn entry mới nhất 12 giờ (1 chu kỳ đêm = 17:37 + 20:37 + 01:37).
    def trim_cudem(m):
        header, body = m.group(1), m.group(2)
        alerts = re.findall(r'(<div class="alert[^"]*">.*?</div>)\s*', body, re.S)
        if not alerts:
            return m.group(0)

        def _entry_dt(a):
            tm = re.search(r'<span class="t">(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2}) PT', a)
            if not tm:
                return None
            d, mo, hh, mm = map(int, tm.groups())
            try:
                return datetime.datetime(now.year, mo, d, hh, mm)
            except ValueError:
                return None

        dts = [_entry_dt(a) for a in alerts]
        known = [x for x in dts if x]
        keep = alerts
        if known:
            newest = max(known)
            keep = [a for a, x in zip(alerts, dts)
                    if x is None or (newest - x).total_seconds() <= 12 * 3600]
        keep = keep[:3]
        if len(keep) != len(alerts):
            removed[0] += len(alerts) - len(keep)
            return header + '\n'.join(keep) + '\n</div>\n'
        return m.group(0)

    h = re.sub(r'(<div class="sec"[^>]*>\s*<h2>🌙 CÚ ĐÊM.*?</h2>)(.*?)(?=<div class="sec"|<div class="footer")',
               trim_cudem, h, flags=re.S)
    # VÁ 08/12 ~09:00 PT (GỐC RỄ vụ mất mục AI 36 tái diễn — cùng lỗi
    # như board_healthcheck.py: tách ai36 TRƯỚC, boom SAU thì đoạn boom
    # nuốt placeholder @@SEC-AI36-KEEP@@; gắn ai36 TRƯỚC thì replace
    # trượt vì placeholder còn giấu trong _bm_seg. Prune này được cứu
    # bởi self-heal cuối hàm, nhưng các lượt khác dùng cùng pattern
    # thì không. GẮN LẠI NGƯỢC THỨ TỰ TÁCH: đoạn tách sau gắn trước.)
    if _club_seg:
        h = h.replace('@@CLUB-AUTO-KEEP@@', _club_seg, 1)
    if _srk_seg:
        h = h.replace('@@SHARKRANK-AUTO-KEEP@@', _srk_seg, 1)
    if _wh_seg:
        h = h.replace('@@WHALE-AUTO-KEEP@@', _wh_seg, 1)
    if _rd_seg:
        h = h.replace('@@SEC-RADAR-KEEP@@', _rd_seg, 1)
    if _l17_seg:
        h = h.replace('@@SEC-LT17-KEEP@@', _l17_seg, 1)
        h = h.replace('@@SEC-LTTH-KEEP@@', _lth_seg, 1)
    if _lt_seg:
        h = h.replace('@@SEC-LOTO-KEEP@@', _lt_seg, 1)
    if _gv_seg:
        h = h.replace('@@SEC-BAUVAT-KEEP@@', _gv_seg, 1)
    if _dv_seg:
        h = h.replace('@@SEC-DIVIDEND-KEEP@@', _dv_seg, 1)
    if _bm_seg:
        h = h.replace('@@SEC-BOOM-KEEP@@', _bm_seg, 1)
    if _ai_seg:
        h = h.replace('@@SEC-AI36-KEEP@@', _ai_seg, 1)
    # VÁ 08/12 ~08:35 PT (mục sec-ai36 bị commit tinhhoa update 05:43 PT
    # xóa cả mục; khôi phục tay bị lượt full đọc bản cũ ghi đè lại 2 lần;
    # gắn giữa hàm KHÔNG bền vì placeholder @@SEC-AI36-KEEP@@ bị một lượt
    # quét sau đó xóa mất): TỰ CHỮA CUỐI HÀM — thiếu mục thì chèn template
    # trước sec-news. Fail-soft: thiếu template/neo thì bỏ qua, healthcheck
    # vẫn gắn cờ NGUY HIỂM.
    if '@@SEC-AI36-KEEP@@' in h:
        # placeholder sót từ lượt prune trước (mục bị xóa nhưng marker còn)
        h = h.replace('@@SEC-AI36-KEEP@@', '')
    if 'id="sec-ai36"' not in h:
        try:
            _tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'sec_ai36_template.html')
            _ai_seg0 = open(_tpl, encoding='utf-8').read()
            _nw = h.find('<div class="sec" id="sec-news">')
            if _ai_seg0.strip() and _nw != -1:
                h = h[:_nw] + _ai_seg0 + '\n' + h[_nw:]
        except Exception:
            pass
    return h, removed[0]


def zone_state(t, px):
    z = ZONES[t]
    if not z.get("entry"):
        # 24/11: watch-only (chỉ có obs, không entry) -> WATCH, không crash
        # (vụ merge 19 watch entry 08:34 làm mọi lượt refresh gãy KeyError).
        return "WATCH"
    lo, hi = z["entry"]
    if z.get("cut") and px < z["cut"]:
        return "BROKEN"
    if lo <= px <= hi:
        return "IN"
    if px < lo:
        return "BELOW"
    return "ABOVE"


def update_zone_badges(h, prices, state_path):
    """So state mới vs state cũ -> update badge bảng + signal entry nếu đổi."""
    try:
        if os.path.exists(state_path):
            old, _zs_fp = board_io.read_json_guarded(state_path)
        else:
            old, _zs_fp = {}, None
    except Exception:
        old, _zs_fp = {}, None
    new_state = dict(old)
    events = []
    try:
        excluded = set(json.load(open(os.path.join(os.path.dirname(state_path), "zones.json"))).get("_excluded", []))
    except Exception:
        excluded = set()
    for t in ZONES:
        if t in excluded:
            new_state.pop(t, None)
            continue
        if t not in prices:
            continue
        px, pc = prices[t]
        st = zone_state(t, px)
        if st == "WATCH":
            # Mã watch-only: không badge, không event, không ghi state.
            continue
        new_state[t] = {"state": st, "price": px, "time": now_pt().isoformat()}
        prev = (old.get(t) or {}).get("state")
        if prev and prev != st:
            events.append((t, prev, st, px, pc))
        # update badge trong table row của ticker này
        row_pat = re.compile(
            r"(<tr><td><b>" + re.escape(t) + r"</b></td>.*?<span class=\"badge )[^\"<>]*(\">)[^<]*(</span>)",
            re.S)
        h = row_pat.sub(lambda m: f"{m.group(1)}{badge_class(st)}{m.group(2)}{badge_text(st)}{m.group(3)}", h, count=1)
    # 1/12 (single-writer): ghi zone_state qua version guard (sha) —
    # vụ sáng 1/12 writer cầm bản cũ ghi đè mất entry UAL/APP.
    okz, _zw = board_io.write_json_guarded(state_path, new_state, _zs_fp)
    if not okz:
        print(f"  ! zone_state KHÔNG ghi ({_zw}) — giữ bản cũ, lượt sau "
              "thử lại", file=sys.stderr)
    return h, events


def _big_px(px):
    """Giá hiện tại IN ĐẬM + TO trong khung đầu khối (Tom lệnh 01/12
    13:39 — 'anh đâu thấy giá hiện tại, rất quan trọng'): giá phải
    là thứ mắt thấy đầu tiên, không chìm giữa dòng chữ thường."""
    return (f'<b style="font-size:1.3em;font-weight:900">'
            f'{_lt_money(px)}</b>')


def _note_cur(note):
    """Phần HIỆN TẠI của note (trước '| CŨ:' = lịch sử vẽ lại).
    07/12: note vẽ lại 4/12 giữ '| CŨ: TAM VO HIEU 30/10...' làm lịch
    sử — check TẠM TREO trên toàn note nhận nhầm vùng ĐÃ VẼ LẠI thành
    treo (VLO/NOW/SLV/MRVL/META/SOXL)."""
    return ((note or "").split("| CŨ:")[0]).upper()


def _zone_paused(note):
    """Vùng đang tạm treo? Chỉ xét phần HIỆN TẠI của note (trước '| CŨ:').
    Vùng chết thật (IOVA/NVDA/COIN...) KHÔNG dùng cờ này — chúng mang
    nhãn theo trạng thái như mọi mã (🔴 GÃY khi dưới cắt), đồng nhất với
    cách các writer khác đã hiển thị; chỉ sửa lỗi nhận nhầm LỊCH SỬ
    '| CŨ: TAM VO HIEU 30/10...' thành treo hiện tại."""
    cur = _note_cur(note)
    return "TAM VO HIEU" in cur or "TEMP-INVALID" in cur


def _zone_chip_text(t, px, st, z, bare=False):
    """(cls, text) của khung vùng: tên mã + trạng thái + giá + vùng + cắt.
    Dùng chung cho hàng bảng (tr) và khối FOCUS (div).
    bare=True: chip chỉ ghi mã + trạng thái + giá. Từ 5/11 (Tom duyệt
    mẫu khối 🔥 HOT áp toàn bảng): sec-special KHÔNG còn bare — khung
    đầu khối ghi ĐỦ Vùng/Chốt/Cắt như mọi mục; tham số giữ cho tương
    thích, không caller nào truyền True nữa."""
    if not z or not z.get("entry"):
        # 24/11: watch-only (không entry) -> chip chờ dựng nền, không crash.
        _obs = z.get("obs") if isinstance(z, dict) else None
        _obstr = f" · Quan sát ${_obs:g}" if _obs else ""
        return ("zchip-n", f'<span class="ai36tk">{t}</span> · ⏳ CHỜ DỰNG NỀN'
                f' · Giá {_big_px(px)}{_obstr}')
    lo, hi = z["entry"]
    note = (z.get("note") or "").upper()
    if _zone_paused(note):
        # Luật 5/11 (Tom bắt lỗi lần 2 ở sec-special/sec-watch): chip tạm
        # treo vẫn phải đủ bộ 3 THAM CHIẾU — nhánh cũ nuốt mất Vùng/Chốt/
        # Cắt dù zones.json còn đủ số (vụ STX/MRVL/SOXL). Số lấy từ chính
        # entry của mã, ghi rõ là vùng cũ chỉ tham chiếu.
        _ref = [f'<span class="ai36tk">{t}</span> · ⏸️ VÙNG TẠM TREO — '
                f'CHỜ DỰNG NỀN',
                f"Giá {_big_px(px)}",
                f"Vùng tham chiếu {_lt_money(lo)}–{_lt_money(hi)}"]
        _tg = z.get("targets") or z.get("tp") or []
        if len(_tg) >= 2:
            _ref.append(f"Bán {_lt_money(_tg[0])} · Target "
                        f"{_lt_money(_tg[0])}→{_lt_money(_tg[1])}")
        elif len(_tg) == 1:
            _ref.append(f"Bán {_lt_money(_tg[0])} · Target "
                        f"{_lt_money(_tg[0])}")
        if z.get("cut"):
            _ref.append(f"Cắt <{_lt_money(z['cut'])}")
        return ("zchip-n", " · ".join(_ref)
                + " (vùng cũ — chỉ tham chiếu)")
    lab = badge_text(st)
    if st == "BROKEN":
        lab = "🔴 GÃY VÙNG — THỦNG CẮT"
    # LUẬT HIGHLIGHT ĐỦ BỘ (Tom 11/11): mã gốc = chip VÀNG ai36tk như AI 36;
    # dải đủ 4 nhãn Vùng mua · Bán · Target · Cắt ngay tại khối (trước đây
    # Target chìm trong chuỗi "Chốt $A→$B", không nhãn riêng).
    parts = [f'<span class="ai36tk">{t}</span>', lab, f"Giá {_big_px(px)}"]
    if not bare:
        parts.append(f"Vùng mua {_lt_money(lo)}–{_lt_money(hi)}")
        tg = z.get("targets") or []
        if len(tg) >= 2:
            parts.append(f"Bán {_lt_money(tg[0])} · Target "
                         f"{_lt_money(tg[0])}→{_lt_money(tg[1])}")
        elif len(tg) == 1:
            parts.append(f"Bán {_lt_money(tg[0])} · Target "
                         f"{_lt_money(tg[0])}")
        if z.get("cut"):
            parts.append(f"Cắt <{_lt_money(z['cut'])}")
        if st == "BELOW":
            parts.append(f"Còn +{_lt_pct1((lo / px - 1) * 100)} tới vùng")
    cls = {"IN": "zchip-g", "BROKEN": "zchip-r",
           "BELOW": "zchip-y", "ABOVE": "zchip-n", "WATCH": "zchip-n"}[st]
    return cls, " · ".join(parts)


def _zone_chip_row(t, px, st, z, colspan=4):
    cls, txt = _zone_chip_text(t, px, st, z)
    return (f'<tr class="zchip-row" data-t="{t}"><td colspan="{colspan}">'
            f'<div class="zchip {cls}">{txt}</div></td></tr>')


def _zone_state_of(z, px):
    if not z or not z.get("entry"):
        # 24/11: watch-only -> WATCH (mọi caller đã guard, đây là lưới cuối).
        return "WATCH"
    lo, hi = z["entry"]
    if z.get("cut") and px < z["cut"]:
        return "BROKEN"
    if lo <= px <= hi:
        return "IN"
    if px < lo:
        return "BELOW"
    return "ABOVE"


def _zones_local():
    """(zones, excluded) — ưu tiên ZONES global của pipeline, rớt về
    đọc zones.json cạnh script (test/tay).
    Chuẩn hoá (5/11): một số vùng lưu targets dưới key 'tp' (AXON...)
    trong khi các hàm dựng khung chỉ đọc 'targets' -> khung mất Chốt.
    Bổ sung 'targets' từ 'tp' ngay tại nguồn cho mọi consumer."""
    zones = ZONES
    excluded = set()
    try:
        raw = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "zones.json"), encoding="utf-8"))
        excluded = set(raw.get("_excluded", []))
        if not zones:
            zones = {t: v for t, v in raw.items()
                     if not t.startswith("_")}
    except Exception:
        pass
    if isinstance(zones, dict):
        for _v in zones.values():
            if isinstance(_v, dict) and not _v.get("targets") \
                    and _v.get("tp"):
                _v["targets"] = _v["tp"]
    return zones, excluded


def _heal_chip_placement(seg, t):
    """VÁ 09/11 — GOM LẠI KHỐI BỊ XÉ: hàng data của mã nằm ở đầu bảng (do
    ensure_zone_rows chèn sau header) trong khi zchip-row của nó rơi ở vị
    trí khác trong mục (vụ URA/KLAC/LRCX 09/11: chip + chân nằm giữa mục,
    hàng data trơ trọi trên cùng — các pass sau đều giữ nguyên tại chỗ nên
    xé là VĨNH VIỄN). Hàm này dời zchip về ngay trên hàng data và blkfoot
    về ngay dưới hàng data của ĐÚNG mã đó. Khối đã đúng mẫu (chip ngay
    trên data, hoặc chip trên levcomp ngay trên data) thì không đụng.
    Mã không có hàng data hoặc chưa có chip thì bỏ qua (pass chip lo)."""
    row_m = re.search(r"<tr><td><b>" + re.escape(t) + r"</b></td>.*?</tr>",
                      seg, re.S)
    if not row_m:
        return seg
    chip_m = re.search(r'<tr class="zchip-row" data-t="' + re.escape(t)
                       + r'">.*?</tr>', seg, re.S)
    if not chip_m:
        return seg
    if chip_m.end() <= row_m.start():
        # chip ở trên hàng data: chỉ đúng mẫu khi dính sát (hoặc cách
        # đúng 1 dòng levcomp) — có khối khác chen giữa là khối đã xé.
        between = seg[chip_m.end():row_m.start()]
        if between.strip() == "" or re.fullmatch(
                r'\s*<tr class="levcomp-row">.*?</tr>\s*', between, re.S):
            return seg
    # chip nằm DƯỚI hàng data (hàng data bị đẩy lên đầu bảng, chip ở
    # giữa mục) cũng là khối xé — rơi xuống đây để gom lại.
    chip_html = chip_m.group(0)
    foot_m = re.search(r'<tr class="blkfoot-row" data-t="' + re.escape(t)
                       + r'">.*?</tr>', seg, re.S)
    foot_html = foot_m.group(0) if foot_m else None
    spans = [(chip_m.start(), chip_m.end())]
    if foot_m:
        spans.append((foot_m.start(), foot_m.end()))
    for a, b in sorted(spans, reverse=True):
        seg = seg[:a] + seg[b:]
    row_m = re.search(r"<tr><td><b>" + re.escape(t) + r"</b></td>.*?</tr>",
                      seg, re.S)
    if not row_m:
        return seg
    seg = seg[:row_m.start()] + chip_html + seg[row_m.start():]
    if foot_html:
        row_m = re.search(r"<tr><td><b>" + re.escape(t)
                          + r"</b></td>.*?</tr>", seg, re.S)
        seg = seg[:row_m.end()] + foot_html + seg[row_m.end():]
    return seg


def update_zone_chips(h, prices):
    """KHUNG CHỚP ĐẦU HÀNG cho bảng Sổ 1/2/3 (Tom chốt 30/10 08:51 — áp
    khuôn khung LONG TERM cho mọi mục): mỗi mã có vùng có 1 hàng khung
    ngay TRÊN dòng của nó — tên mã + trạng thái vùng + giá realtime +
    vùng + cắt. Chớp theo mức khẩn: IN xanh 1,9s · BROKEN đỏ 1,1s ·
    BELOW vàng 2,6s · ABOVE tĩnh không chớp. Chỉ chạy trong 3 section
    Sổ; mã excluded / không có giá / không có dòng thì bỏ qua."""
    zones, excluded = _zones_local()
    n = 0
    for sec, colspan in (("sec-longterm", 4), ("sec-so2", 4),
                         ("sec-so3", 4), ("sec-etf", 4),
                         ("sec-etf16", 4), ("sec-steelnet", 5),
                         ("sec-radar", 4)):
        m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
        if not m:
            continue
        start = m.start()
        nxt = h.find('<div class="sec"', start + 10)
        end = nxt if nxt != -1 else len(h)
        seg = h[start:end]
        for t in zones:
            if t in excluded or t not in prices:
                continue
            z = zones[t]
            if not z.get("entry"):
                continue
            row_pat = re.compile(r"<tr><td><b>" + re.escape(t)
                                 + r"</b></td>")
            if not row_pat.search(seg):
                continue
            seg = _heal_chip_placement(seg, t)
            px = prices[t][0]
            chip = _zone_chip_row(t, px, _zone_state_of(z, px), z,
                                  colspan=colspan)
            cpat = re.compile(r'<tr class="zchip-row" data-t="'
                              + re.escape(t) + r'">.*?</tr>', re.S)
            seg, cn = cpat.subn(chip, seg, count=1)
            if not cn:
                seg = row_pat.sub(lambda mm: chip + mm.group(0),
                                  seg, count=1)
            n += 1
        # Hàng KHÔNG có vùng (watch-only / chờ dựng nền): vẫn có khung
        # tĩnh trên đầu cho đồng nhất toàn bảng (Tom chốt 30/10 09:05 —
        # TẤT CẢ các mục): 👁️ THEO DÕI / ⏸️ CHỜ DỰNG NỀN, không chớp.
        for t in re.findall(r"<tr><td><b>([A-Z]{2,6})</b></td>", seg):
            if t in excluded or f'data-t="{t}"' in seg:
                continue
            if t in prices:
                px = prices[t][0]
            else:
                pm = re.search(r"<tr><td><b>" + re.escape(t)
                               + r"</b></td><td>(?:NAV )?\$([\d,]+\.?\d*)",
                               seg)
                if not pm:
                    continue
                px = _parse_num_sync(pm.group(1))
                if px is None:
                    continue
            if t in zones or t == "NFLX":
                txt = f"{t} · ⏸️ CHỜ DỰNG NỀN · Giá {_lt_money(px)}"
            else:
                txt = f"{t} · 👁️ THEO DÕI · Giá {_lt_money(px)}"
            chip = (f'<tr class="zchip-row" data-t="{t}">'
                    f'<td colspan="{colspan}">'
                    f'<div class="zchip zchip-n">{txt}</div></td></tr>')
            row_pat = re.compile(r"<tr><td><b>" + re.escape(t)
                                 + r"</b></td>")
            seg = row_pat.sub(lambda mm: chip + mm.group(0), seg, count=1)
            n += 1
        h = h[:start] + seg + h[end:]
    return h, n


FOCUS_BLOCK_PAT = re.compile(
    r'(<div style="border-top:1px solid rgba\(212,175,55,\.45\);'
    r'padding:7px 0;word-break:break-word">)'
    r'(<div class="zchip[^"]*" data-fchip="[A-Z]{2,6}">.*?</div>)?'
    r'(🦈+ <b>([A-Z]{2,6})</b> \$([\d,]+\.?\d*))', re.S)


def update_focus_chips(h, prices):
    """KHUNG CHỚP ĐẦU KHỐI cho 👑 FOCUS (chặng 2, Tom 30/10): mỗi khối
    cá mập được 1 khung zchip ngay trên dòng 🦈🦈🦈 — cùng khuôn Sổ:
    tên mã + trạng thái vùng + giá + vùng + cắt, chớp theo mức khẩn.
    Giá lấy từ prices, rớt về giá in sẵn trong khối."""
    zones, excluded = _zones_local()
    n = 0

    def rep(m):
        nonlocal n
        t = m.group(4)
        if t in excluded or t not in zones or not zones[t].get("entry"):
            return m.group(0)
        if t in prices:
            px = prices[t][0]
        else:
            px = _parse_num_sync(m.group(5))
            if px is None:
                return m.group(0)
        cls, txt = _zone_chip_text(t, px, _zone_state_of(zones[t], px),
                                   zones[t])
        n += 1
        return (m.group(1)
                + f'<div class="zchip {cls}" data-fchip="{t}">{txt}</div>'
                + m.group(3))

    h = FOCUS_BLOCK_PAT.sub(rep, h)
    return h, n


ALERT_CHIP_PAT = re.compile(
    r'(<div class=["\']alert[^"\']*["\'][^>]*>)'
    r'(?:(<div class="zchip[^"]*" data-achip="([A-Z]{2,6})">.*?</div>))?'
    r'(\s*<b>(.{0,120}?)</b>)?'
    r'(.{0,60})', re.S)

# Bản RỘNG (thống nhất kiểu khối 5/11): alert mở đầu bằng <b> chứa nhãn
# baseflash (style dài ~200 ký tự — ahshark/lt9) thì bản 120 ký tự không
# bắt được -> không gắn được khung đầu khối. Chỉ dùng cho 2 mục đó.
ALERT_CHIP_PAT_WIDE = re.compile(
    r'(<div class=["\']alert[^"\']*["\'][^>]*>)'
    r'(?:(<div class="zchip[^"]*" data-achip="([A-Z]{2,6})">.*?</div>))?'
    r'(\s*<b>(.{0,400}?)</b>)?'
    r'(.{0,60})', re.S)
ALERT_CHIP_WIDE_SECS = {"sec-ahshark", "sec-lt9"}

# Mục KHÔNG bỏ tiêu đề alert khi gắn khung: khối kim cương ĐẶC BIỆT —
# tiêu đề mang thứ hạng TÂM ĐIỂM SỐ 1/2/3, là nội dung chứ không trùng.
NO_STRIP_SECS = {"sec-special"}

ALERT_CHIP_SECS = ("sec-special", "sec-topfocus", "sec-news",
                   "sec-ahshark", "sec-asia", "sec-urgent",
                   "sec-tinhhoa", "sec-chinam", "sec-hot", "sec-live",
                   "sec-plan", "sec-daytrade", "sec-cudem", "sec-radar",
                   "sec-bauvat",
                   "sec-swing", "sec-dram", "sec-lt9")


def update_alert_chips(h, prices):
    """KHUNG ĐẦU KHỐI cho MỌI mục dạng alert (Tom chốt 30/10 09:01 — cả
    daytrade / swing / long-t9 / tin / earnings cũng như vậy): alert nào
    mở đầu bằng <b> chứa mã có vùng thì gắn 1 khung zchip ngay đầu khối —
    cùng khuôn: tên mã + trạng thái vùng + giá realtime + vùng + cắt,
    chớp theo mức khẩn. Alert không dẫn bằng mã có vùng thì giữ nguyên.
    Giá: prices trước, rớt về giá in sẵn sau tiêu đề alert."""
    zones, excluded = _zones_local()
    n = 0
    for sec in ALERT_CHIP_SECS:
        m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
        if not m:
            continue
        start = m.start()
        nxt = h.find('<div class="sec"', start + 10)
        end = nxt if nxt != -1 else len(h)
        seg = h[start:end]

        def rep(mm):
            nonlocal n
            # Mã: khung cũ (data-achip) trước — alert đã bỏ tiêu đề ở lượt
            # trước vẫn làm mới được khung; chưa có khung thì đọc tiêu đề.
            t = mm.group(3)
            if t is None and mm.group(5):
                for tok in re.findall(r"[A-Z]{2,6}", mm.group(5)):
                    if tok in zones and tok not in excluded \
                            and zones[tok].get("entry"):
                        t = tok
                        break
            if t is not None and t in excluded \
                    and sec not in ("sec-news", "sec-tinhhoa"):
                # Khối giao dịch của mã excluded: gỡ hẳn, không giữ
                # nguyên để normalize dựng lại (vụ APP/NET 11/12).
                return ""
            if t is None or t in excluded \
                    or not zones.get(t, {}).get("entry"):
                return mm.group(0)
            if t in prices:
                px = prices[t][0]
            else:
                # Thứ tự nguồn giá in sẵn (5/11 — bẫy vốn hóa lt9):
                # (a) khung cũ của chính alert (đáng tin nhất);
                # (b) mục wide (lt9/ahshark): giá in ngay sau nhãn mã
                #     trong tiêu đề <b>; (c) số $ đầu tiên ở phần đuôi.
                pm = None
                if mm.group(2):
                    pm = re.search(r"Giá \$([\d,]+\.?\d*)", mm.group(2))
                if not pm and sec in ALERT_CHIP_WIDE_SECS and mm.group(5):
                    pm = re.search(r"</span>\s*\$([\d.,]+)", mm.group(5))
                if not pm:
                    pm = re.search(r"\$([\d,]+\.?\d*)", mm.group(6) or "")
                if not pm:
                    return mm.group(0)
                px = _parse_num_sync(pm.group(1))
                if px is None:
                    return mm.group(0)
            cls, txt = _zone_chip_text(t, px,
                                       _zone_state_of(zones[t], px),
                                       zones[t],
                                       bare=False)
            n += 1
            tail = mm.group(6) or ""
            if mm.group(4):
                # Tin Yahoo: tiêu đề là nội dung tin, KHÔNG được bỏ dù
                # mã có vùng (lỗi 02/11: tiêu đề AMD bị chip nuốt mất).
                nxt = seg.find('<div class="alert"', mm.end())
                blk = seg[mm.start(): nxt if nxt != -1 else len(seg)]
                if "Yahoo Finance qua" in blk:
                    return (mm.group(1)
                            + f'<div class="zchip {cls}" data-achip="{t}">'
                            + txt + "</div>"
                            + mm.group(4) + tail)
            if mm.group(4) and sec not in NO_STRIP_SECS:
                # KHUNG THAY TIÊU ĐỀ (Tom bắt lỗi trùng 30/10): bỏ headline
                # <b>...</b> vì khung đã ghi mã + trạng thái + giá + vùng +
                # cắt; dọn dấu nối + đoạn giá/giờ lặp ở đầu phần còn lại.
                tail = re.sub(r"^\s*(—|–|-)\s*", "", tail)
                tail = re.sub(
                    r"^\$[\d,]+\.?\d*\s*\([−+\-][\d.,]+%\)\s*"
                    r"lúc\s*[\d:]{4,5}\s*PT\.?\s*", "", tail)
                tail = re.sub(r"^(<br\s*/?>)+", "", tail)
                tail = re.sub(r"^\s*(—|–|-)\s*", "", tail)
                return (mm.group(1)
                        + f'<div class="zchip {cls}" data-achip="{t}">'
                        + txt + "</div>" + tail)
            return (mm.group(1)
                    + f'<div class="zchip {cls}" data-achip="{t}">{txt}</div>'
                    + (mm.group(4) or "") + tail)

        _pat = (ALERT_CHIP_PAT_WIDE if sec in ALERT_CHIP_WIDE_SECS
                else ALERT_CHIP_PAT)
        seg = _pat.sub(rep, seg)
        h = h[:start] + seg + h[end:]
    return h, n


# =====================================================================
# ĐỒNG BỘ SỐ TĨNH + LÀM GIÀU DAYTRADE — Tom bắt lỗi 04/11/2026 05:36 PT:
# daytrade/swing/long/leverage mỗi mục một số khác nhau vì mỗi writer
# đóng băng giá/%/trạng thái/vùng tại thời điểm NÓ chạy; chỉ chip
# data-px mới sống nhờ poller. Từ nay MỌI lượt refresh (lite premarket
# + full) chạy pass đồng bộ CUỐI pipeline: mọi số IN trên bảng trong
# các mục đích tính lại từ CÙNG 1 bộ giá (ngoài giờ = fetch_pm_prices,
# trong phiên = giá intraday) + zones.json. Một công thức dịch vùng xe
# duy nhất (_comp_line / _lev_pair_block đều dùng r = giá xe / giá gốc
# trong CÙNG dict giá của lượt) — cấm trộn giá premarket với giá đóng
# cửa trong cùng 1 lượt (gốc vụ AMDL 2 nơi 2 vùng dịch).
# =====================================================================
SYNC_SECS = ("sec-daytrade", "sec-swing", "sec-longterm", "sec-so2",
             "sec-so3", "sec-leverage", "sec-special", "sec-topfocus",
             "sec-plan", "sec-hot", "sec-radar", "sec-bauvat",
             "sec-steelnet", "sec-top", "sec-boom", "sec-ai36",
             "sec-dividend", "sec-urgent", "sec-ltalloc",
             "sec-etf", "sec-etf16", "sec-dram")
# 06/11: sec-ahshark BỊ LOẠI khỏi SYNC_SECS — pass sync dùng giá phiên
# chính (tính % vs đóng hôm trước) đã ghi đè khối AH status của afterhours
# hunt (% vs đóng HÔM NAY), tự mâu thuẫn ngay trong khối (vụ 13:30 06/11).
# Khối AH do AH hunt viết lại mỗi 10 phút buổi tối, là nguồn duy nhất.
_STATUS_LAB = {"IN": "🟢 TRONG VÙNG", "ABOVE": "⚪ TRÊN VÙNG",
               "BELOW": "🟡 DƯỚI VÙNG", "WATCH": "⏳ CHỜ DỰNG NỀN",
               "BROKEN": "🔴 GÃY VÙNG — THỦNG CẮT"}
_ZONE_PHRASES = [
    "🔴 GÃY VÙNG — THỦNG CẮT", "Vượt lên trên vùng", "vượt lên trên vùng",
    "Vượt khỏi vùng", "vượt khỏi vùng", "Sát mép trên vùng",
    "Sát mép dưới vùng", "sát mép trên vùng", "sát mép dưới vùng",
    "Ngay mép dưới vùng", "Ngay mép trên vùng", "🟢 TRONG VÙNG",
    "🟡 DƯỚI VÙNG", "⚪ TRÊN VÙNG", "🔴 GÃY VÙNG", "TRONG VÙNG",
    "DƯỚI VÙNG", "TRÊN VÙNG", "GÃY VÙNG", "TRONG vùng", "DƯỚI vùng",
    "TRÊN vùng", "Trên vùng", "Dưới vùng", "Trong vùng"]


def _parse_num_sync(s):
    """'1.234,56' VN / '1,234.56' US / '483,9' VN / '855.10' US -> float."""
    s = s.strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):
        return float(s.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", s):
        return float(s.replace(",", ""))
    if re.fullmatch(r"\d+,\d{1,2}", s):
        return float(s.replace(",", "."))
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    return None


def _fmt_like(old, v):
    """Format tiền khớp khuôn chuỗi cũ: thập phân phẩy kiểu VN ($511,29)
    -> VN; còn lại US 2 số lẻ ($855.10)."""
    if re.search(r",\d{1,2}$", old):
        return fmt_price_vn(v)[1:]
    return f"{v:,.2f}"


def _zone_vals(z):
    vals = [float(x) for x in (z.get("entry") or [])]
    vals += [float(x) for x in (z.get("targets") or [])]
    if z.get("cut"):
        vals.append(float(z["cut"]))
    return vals


def _alert_spans(seg):
    """(start, end) của từng khối <div class="alert..."> bằng stack-walk
    div (bài học cân bằng div 19/10 — không regex non-greedy)."""
    out = []
    for m in re.finditer(r'<div class="alert[^"]*">', seg):
        depth, end = 0, None
        for dm in re.finditer(r"</?div\b[^>]*>", seg[m.start():]):
            depth += -1 if dm.group(0).startswith("</") else 1
            if depth == 0:
                end = m.start() + dm.end()
                break
        if end:
            out.append((m.start(), end))
    return out


def _mask_blocks(seg):
    """Che các khối con đã có updater riêng (zchip/levcomp/levmap +
    span data-px/data-pct) để pass văn xuôi không đụng vào; trả
    (bản che, kho khôi phục)."""
    store = []

    def _put(txt):
        store.append(txt)
        return f"\x01{len(store) - 1}\x02"

    # xử lý từ cuối về đầu để offset không lệch
    spans = []
    for m in re.finditer(r'<div class="(?:zchip|levcomp|levmap)[^"]*">',
                         seg):
        depth, end = 0, None
        for dm in re.finditer(r"</?div\b[^>]*>", seg[m.start():]):
            depth += -1 if dm.group(0).startswith("</") else 1
            if depth == 0:
                end = m.start() + dm.end()
                break
        if end:
            spans.append((m.start(), end))
    for s0, s1 in reversed(spans):
        seg = seg[:s0] + _put(seg[s0:s1]) + seg[s1:]
    seg = re.sub(r'<span[^>]*data-(?:px|pct)="[^"]*"[^>]*>.*?</span>',
                 lambda m: _put(m.group(0)), seg, flags=re.S)
    return seg, store


def _unmask(seg, store):
    for i, txt in enumerate(store):
        seg = seg.replace(f"\x01{i}\x02", txt)
    return seg


def _prose_price_sub(txt, prices, zones):
    """Giá trong VĂN XUÔI (alert/kế hoạch): 'AMD premarket $511,29
    (+5,66%, 03:39 PT)' -> giá + % + giờ HIỆN TẠI. Pattern chỉ khớp mã
    CÓ trong dict giá (tránh mã giả 'PT' trong '03:39 PT' nuốt mất
    match của mã thật đứng sau). Bỏ qua: số vùng/chốt/cắt của chính mã
    (chỉ khi KHÔNG kèm '(+x%)' — số kèm % luôn là giá), số gắn nhãn
    'đóng cửa'/'Giá hiện tại', mốc kệ/đáy/MA trong ghi chú, đầu một
    khoảng giá, số doanh thu $X tỷ, số lệch >35% (mốc lịch sử)."""
    ticks = sorted((t for t in prices if len(t) >= 2),
                   key=len, reverse=True)
    if not ticks:
        return txt
    _alt = "|".join(map(re.escape, ticks))
    # mid không được chứa mã khác có giá (tránh gán nhầm giá của mã
    # đứng sau cho mã đứng trước trong câu nhiều mã — vụ RTX/RCL).
    pat = re.compile(
        r"\b(" + _alt + r")\b"
        r"((?:(?![$%]|\b(?:" + _alt + r")\b).){0,30}?)\$\s*([\d][\d.,]*)"
        r"(\s*\([−+\-]?\s*[\d.,]+%(?:\s*,\s*(\d{1,2}:\d{2})\s*PT)?\))?"
        r"(?!\s*tỷ)")

    def rep(m):
        t, mid, num, pctpart, _tm = m.groups()
        low = mid.lower()
        if "hiện tại" in low or "đóng" in low:
            return m.group(0)
        if any(w in low for w in ("kệ", "đáy", "đỉnh", "hỗ trợ",
                                  "kháng cự", "ma20", "ma50", "ma200",
                                  "đồng thuận", "52 tuần", "52w")):
            return m.group(0)
        if re.match(r"\s*[–\-]\s*\$?[\d.,]+", txt[m.end():m.end() + 14]):
            return m.group(0)  # đầu một KHOẢNG (kệ/vùng) — là MỐC
        val = _parse_num_sync(num)
        if val is None:
            return m.group(0)
        z = zones.get(t)
        if z and not pctpart:
            for zv in _zone_vals(z):
                if abs(val - zv) <= max(0.51, abs(zv) * 0.003):
                    return m.group(0)
            tail = re.sub(r"[\s·•|]+$", "", low)[-16:]
            if re.search(r"(vùng|vào|chốt|cắt|target|trong|trên|dưới|"
                         r"mép|sát|tới)\s*<?$", tail):
                return m.group(0)
        px, pc = prices[t]
        if not px or abs(val - px) / px > 0.35:
            return m.group(0)
        out = f"{t}{mid}${_fmt_like(num, px)}"
        if pctpart:
            if _tm:
                out += (f" ({fmt_pct_vn(pc)}, "
                        f"{now_pt().strftime('%H:%M')} PT)")
            else:
                out += f" ({fmt_pct_vn(pc)})"
        return out
    return pat.sub(rep, txt)


def _sync_data_px(h, prices):
    """Mọi <span data-px="T">T $X</span> + <span data-pct="T">(Y%)</span>
    trên TOÀN bảng -> giá/% hiện tại (khuôn _lt_money như lúc render).
    Trước đây bản HTML thô kẹt giá lúc render — khối cặp đòn bẩy đóng
    băng giá ĐÓNG CỬA suốt premarket vì lite không render lại."""
    n = 0

    def _px(m):
        nonlocal n
        t = m.group(2)
        if t not in prices:
            return m.group(0)
        n += 1
        return f"{m.group(1)}{t} {_lt_money(prices[t][0])}{m.group(3)}"

    h = re.sub(r'(<span[^>]*data-px="([A-Z]{1,6})"[^>]*>)[A-Z]{1,6} '
               r"\$[\d.,]+(</span>)", _px, h)

    def _pc(m):
        nonlocal n
        t = m.group(2)
        if t not in prices:
            return m.group(0)
        n += 1
        return f"{m.group(1)}({fmt_pct_vn(prices[t][1])}){m.group(3)}"

    h = re.sub(r'(<span[^>]*data-pct="([A-Z]{1,6})"[^>]*>)\([−+\-]?'
               r"[\d.,]+%\)(</span>)", _pc, h)
    return h, n


def _sync_zchips(seg, prices, zones, bare=False):
    """Dựng lại MỌI zchip (data-achip / zchip-row / data-lchip) trong 1
    section bằng _zone_chip_text — 1 khuôn duy nhất: giá + trạng thái +
    vùng + chốt + cắt đều từ prices/zones.json HIỆN TẠI. Kể cả mã thuộc
    _excluded (vd SKHY ở daytrade theo lệnh Tom 04/11): các updater cũ
    bỏ qua excluded nên chip của chúng đóng băng."""
    n = 0

    def _mk(t):
        z = zones.get(t)
        if not z or not z.get("entry") or t not in prices:
            return None
        return _zone_chip_text(t, prices[t][0],
                               _zone_state_of(z, prices[t][0]), z,
                               bare=bare)

    def _achip(m):
        nonlocal n
        r = _mk(m.group(1))
        if not r:
            return m.group(0)
        n += 1
        return (f'<div class="zchip {r[0]}" data-achip="{m.group(1)}">'
                f"{r[1]}</div>")

    seg = re.sub(r'<div class="zchip[^"]*" data-achip="([A-Z]{2,6})">'
                 r".*?</div>", _achip, seg, flags=re.S)

    def _row(m):
        nonlocal n
        r = _mk(m.group(1))
        if not r:
            return m.group(0)
        n += 1
        return (f'<tr class="zchip-row" data-t="{m.group(1)}">'
                f'<td colspan="{m.group(2)}">'
                f'<div class="zchip {r[0]}">{r[1]}</div></td></tr>')

    seg = re.sub(r'<tr class="zchip-row" data-t="([A-Z]{2,6})">'
                 r'<td colspan="(\d+)"><div class="zchip[^"]*">.*?</div>'
                 r"</td></tr>", _row, seg, flags=re.S)

    def _lchip(m):
        nonlocal n
        v = m.group(1)
        u = LEV_MAP.get(v)
        if not u or v not in prices or u not in prices:
            return m.group(0)
        vpx, vpct = prices[v]
        head = f"{v} {_lt_money(vpx)} ({fmt_pct_vn(vpct)}) · NEO "
        z = zones.get(u)
        if z and z.get("entry"):
            cls, txt = _zone_chip_text(
                u, prices[u][0], _zone_state_of(z, prices[u][0]), z)
        else:
            cls = "zchip-n"
            txt = (f"{u} · ⚪ CHƯA CÓ VÙNG · "
                   f"Giá gốc {_lt_money(prices[u][0])}")
        n += 1
        return (f'<div class="zchip {cls}" data-lchip="{v}">'
                f"{head}{txt}</div>")

    seg = re.sub(r'<div class="zchip[^"]*" data-lchip="([A-Z]{1,6})">'
                 r".*?</div>", _lchip, seg, flags=re.S)

    # Chip tĩnh 👁️ THEO DÕI / ⏸️ CHỜ DỰNG NỀN (mã không có vùng):
    # update_zone_chips chỉ TẠO khi thiếu, không bao giờ cập nhật lại
    # giá trong chip đã có -> chip kẹt giá cũ (vụ VFLO $53,57 trong
    # khi giá dòng đã $54,40).
    def _watch(m):
        nonlocal n
        t = m.group(2)
        if t not in prices or _mk(t):
            return m.group(0)
        n += 1
        return (f"{m.group(1)}{t} · {m.group(3)} · "
                f"Giá {_lt_money(prices[t][0])}{m.group(4)}")

    seg = re.sub(r'(<div class="zchip[^"]*">)([A-Z]{2,6}) · '
                 r"((?:👁️ THEO DÕI|⏸️ CHỜ DỰNG NỀN)) · Giá "
                 r"\$[\d.,]+(</div>)", _watch, seg)
    return seg, n


_ROW_ZONE_PAT = re.compile(
    r"Vào\s*\$[\d.,]+[–\-]\$?[\d.,]+\s*•\s*Chốt\s*\$[\d.,]+"
    r"(?:→\$?[\d.,]+)?\s*•\s*(?:<span class=\"cut\">\s*)?"
    r"Cắt(?:\s*dưới)?\s*<?\$[\d.,]+(?:\s*</span>)?")


def _us_money(v):
    f = float(v)
    return f"${f:,.0f}" if f == int(f) else f"${f:,.2f}"


def _sync_rows(seg, prices, zones):
    """Hàng bảng <tr><td><b>T</b></td>...: (1) khuôn vùng trong
    span.zone viết lại từ zones.json (bắt vụ MU swing còn vùng cũ
    $890–920/cắt $870 sau khi zones.json đã vẽ lại $840–870);
    (2) badge trạng thái vùng của hàng tính lại từ giá hiện tại —
    lite premarket trước đây KHÔNG chạy update_zone_badges nên badge
    kẹt từ lượt full hôm trước."""
    n = 0

    def _row(m):
        nonlocal n
        t, body = m.group(1), m.group(2)
        z = zones.get(t)
        if not z or not z.get("entry"):
            return m.group(0)
        changed = False

        def _zone(_mz):
            lo, hi = z["entry"]
            tg = z.get("targets") or []
            s = f"Vào {_us_money(lo)}–{_us_money(hi)} • Chốt "
            s += "→".join(_us_money(x) for x in tg[:2]) if tg else "—"
            if z.get("cut"):
                s += f" • Cắt dưới {_us_money(z['cut'])}"
            return s

        body2, cn = _ROW_ZONE_PAT.subn(_zone, body, count=1)
        if cn and body2 != body:
            body, changed = body2, True
        if t in prices:
            st = _zone_state_of(z, prices[t][0])

            def _badge(mb):
                cur = re.sub(r"<[^>]+>", "", mb.group(4))
                if not any(w in cur for w in ("VÙNG", "CẮT")):
                    return mb.group(0)
                return (f"{mb.group(1)}{badge_class(st)}{mb.group(3)}"
                        f"{badge_text(st)}{mb.group(5)}")

            body2, cn = re.subn(
                r'(<span class="badge )(b-[a-z]+)(">)(.*?)(</span>)',
                _badge, body, count=1, flags=re.S)
            if cn and body2 != body:
                body, changed = body2, True
        if changed:
            n += 1
            return f"<tr><td><b>{t}</b></td>" + body + "</tr>"
        return m.group(0)

    seg = re.sub(r"<tr><td><b>([A-Z]{2,6})</b></td>(.*?)</tr>", _row,
                 seg, flags=re.S)
    return seg, n


def _sync_alerts(seg, prices, zones):
    """Trong từng alert: giá văn xuôi -> giá hiện tại; CỤM TỪ trạng
    thái vùng trong văn xuôi (vd 'Vượt lên trên vùng' viết lúc giá
    $511) -> nhãn trạng thái tính từ giá HIỆN TẠI của mã chính của
    alert (bắt vụ AMD: chip ghi GÃY mà văn xuôi ghi VƯỢT VÙNG trong
    cùng 1 khối). Chỉ thay cụm từ trên dòng không nhắc mã vùng khác."""
    spans = _alert_spans(seg)
    for s0, s1 in reversed(spans):
        blk = seg[s0:s1]
        t = None
        m = re.search(r'data-achip="([A-Z]{2,6})"', blk)
        if m:
            t = m.group(1)
        if not t:
            t = _comp_alert_ticker(blk)
        masked, store = _mask_blocks(blk)
        masked = _prose_price_sub(masked, prices, zones)
        if t and t in prices and zones.get(t, {}).get("entry"):
            lab = _STATUS_LAB[_zone_state_of(zones[t], prices[t][0])]
            # thay cụm từ trong MỘT lượt regex (dài trước) — thay tuần
            # tự từng cụm sẽ tự thay cả vào nhãn vừa chèn (vụ nhãn
            # 'GÃY VÙNG' bị nhân ba 04/11).
            phrase_re = re.compile("|".join(
                re.escape(p) for p in
                sorted(_ZONE_PHRASES, key=len, reverse=True)))
            lines = masked.split("<br>")
            for i, ln in enumerate(lines):
                toks = set(re.findall(r"\b([A-Z]{2,6})\b",
                                      re.sub(r"<[^>]+>", " ", ln)))
                if any(x in zones and x != t for x in toks):
                    continue
                lines[i] = phrase_re.sub(lab, ln)
            masked = "<br>".join(lines)
        seg = seg[:s0] + _unmask(masked, store) + seg[s1:]
    return seg


def _sync_plan(seg, prices, zones):
    """Khối '📍 VÙNG ĐANG MỞ' trong sec-plan: dựng lại 3 dòng trạng
    thái (TRONG VÙNG / VƯỢT VÙNG / SÁT-DƯỚI VÙNG) từ giá HIỆN TẠI cho
    đúng các mã khối đang nêu (bản 04:00 đóng băng giá premarket mỏng
    03:39 PT — AMD $511,29 'vượt vùng' trong khi giá thật đã về $486).
    Khối earnings cùng tiêu đề (không có dòng TRONG VÙNG) giữ nguyên."""
    n = 0
    pat = re.compile(r'<div class="alert"><b>📍 VÙNG ĐANG MỞ — SÁNG '
                     r"(\d{2}/\d{2}) \(giá [^)]*\)</b><br>(.*?)</div>",
                     re.S)
    for m in reversed(list(pat.finditer(seg))):
        body = m.group(2)
        if "TRONG VÙNG" not in body:
            continue
        ticks = []
        for tm in re.finditer(r"\b([A-Z]{2,6})\s*\$[\d.,]+", body):
            t = tm.group(1)
            if t in zones and zones[t].get("entry") and t in prices \
                    and t not in ticks:
                ticks.append(t)
        if not ticks:
            continue
        g_in, g_ab, g_near = [], [], []
        for t in ticks:
            z = zones[t]
            px = prices[t][0]
            lo, hi = z["entry"]
            st = _zone_state_of(z, px)
            if st == "IN":
                g_in.append(f"{t} {_lt_money(px)} trong "
                            f"{_lt_money(lo)}–{_lt_money(hi)}")
            elif st == "ABOVE":
                g_ab.append(f"{t} {_lt_money(px)} trên "
                            f"{_lt_money(lo)}–{_lt_money(hi)}")
            elif st == "BROKEN":
                g_near.append(f"{t} {_lt_money(px)} dưới cắt "
                              f"{_lt_money(z['cut'])}")
            else:
                g_near.append(f"{t} {_lt_money(px)} dưới vùng "
                              f"{_lt_money(lo)}–{_lt_money(hi)}, còn "
                              f"trên cắt {_lt_money(z['cut'])}"
                              if z.get("cut") else
                              f"{t} {_lt_money(px)} dưới vùng "
                              f"{_lt_money(lo)}–{_lt_money(hi)}")
        lines = []
        if g_in:
            lines.append("· TRONG VÙNG: " + " · ".join(g_in))
        if g_ab:
            lines.append("· VƯỢT VÙNG LÊN TRÊN: " + " · ".join(g_ab))
        if g_near:
            lines.append("· SÁT VÙNG / DƯỚI VÙNG: " + " · ".join(g_near))
        new = (f'<div class="alert"><b>📍 VÙNG ĐANG MỞ — SÁNG '
               f"{m.group(1)} (giá cập nhật "
               f"{now_pt().strftime('%H:%M')} PT)</b><br>"
               + "<br>\n".join(lines) + "</div>")
        seg = seg[:m.start()] + new + seg[m.end():]
        n += 1
    return seg, n


def _sync_tinhhoa(seg, prices):
    """Entry earnings: 'Giá hiện tại $X (+Y% hôm nay) · cập nhật
    HH:MM PT' -> số + giờ hiện tại (mã lấy từ <b> đầu entry)."""
    n = 0
    pat = re.compile(r"(Giá hiện tại )\$([\d.,]+)(\s*\()([−+\-]?"
                     r"[\d.,]+%)(\) hôm nay · cập nhật )"
                     r"(\d{1,2}:\d{2} PT)")
    for s0, s1 in reversed(_alert_spans(seg)):
        blk = seg[s0:s1]
        if "Giá hiện tại" not in blk:
            continue
        bm = re.search(r"<b>([A-Z]{2,6})</b>", blk)
        if not bm or bm.group(1) not in prices:
            continue
        px, pc = prices[bm.group(1)]

        def _rep(m):
            return (f"{m.group(1)}${_fmt_like(m.group(2), px)}"
                    f"{m.group(3)}{pc:+.1f}%{m.group(5)}"
                    f"{now_pt().strftime('%H:%M')} PT")

        blk2, cn = pat.subn(_rep, blk)
        if cn:
            seg = seg[:s0] + blk2 + seg[s1:]
            n += cn
    return seg, n


def sync_static_numbers(h, prices):
    """PASS ĐỒNG BỘ SỐ TĨNH — chạy CUỐI mọi lượt refresh (lite + full).
    Trả (h, tổng chỗ sửa). Fail-soft từng section: lỗi 1 mục không
    được làm chết cả lượt."""
    zones, _excl = _zones_local()
    total = 0
    # bổ sung giá cho mã chỉ xuất hiện trong các mục đích (vd ANET ở
    # topfocus — không có vùng, không có dòng bảng nên prices của
    # pipeline chính không chứa) bằng fetch_pm_prices (prepost-aware:
    # đúng cả ngoài giờ lẫn trong phiên); thiếu nữa thì giữ nguyên số.
    try:
        cand = set()
        for sid in SYNC_SECS:
            b = _sec_bounds(h, sid)
            if b:
                cand |= set(re.findall(r"\b([A-Z]{2,6})\b",
                                       re.sub(r"<[^>]+>", " ",
                                              h[b[0]:b[1]])))
        db = _dayplan_bounds(h)
        if db:
            cand |= set(re.findall(r"\b([A-Z]{2,6})\b",
                                   re.sub(r"<[^>]+>", " ",
                                          h[db[0]:db[1]])))
        miss = [t for t in sorted(cand) if t not in prices]
        if miss:
            got = fetch_pm_prices(miss)
            prices = {**prices, **got}
    except Exception as e:
        print(f"  ! sync prices bổ sung: {e}", file=sys.stderr)
    h, nd = _sync_data_px(h, prices)
    total += nd
    for sid in SYNC_SECS:
        try:
            # Khoảng section = tới section kế tiếp (khuôn update_zone_
            # chips) — stack-walk có thể kết thúc SỚM ở section vỡ lồng
            # nhau (sec-ahshark: div đầu không đóng, 4 alert nằm ngoài
            # bounds) làm pass không với tới. Section cuối dùng
            # stack-walk để tránh nuốt footer/script.
            ms = re.search(r'<div class="sec" id="' + sid + r'"[^>]*>', h)
            if not ms:
                continue
            s0 = ms.start()
            nxt = h.find('<div class="sec"', s0 + 10)
            if nxt != -1:
                b = (s0, nxt)
            else:
                b = _sec_bounds(h, sid)
                if not b:
                    continue
            seg = h[b[0]:b[1]]
            seg, n1 = _sync_zchips(seg, prices, zones,
                                   bare=False)
            seg, n2 = _sync_rows(seg, prices, zones)
            seg = _sync_alerts(seg, prices, zones)
            if sid == "sec-plan":
                seg, n3 = _sync_plan(seg, prices, zones)
                total += n3
            total += n1 + n2
            h = h[:b[0]] + seg + h[b[1]:]
        except Exception as e:
            print(f"  ! sync {sid}: {e}", file=sys.stderr)
    try:
        db = _dayplan_bounds(h)
        if db:
            seg = h[db[0]:db[1]]
            seg, n1 = _sync_zchips(seg, prices, zones)
            seg = _sync_alerts(seg, prices, zones)
            total += n1
            h = h[:db[0]] + seg + h[db[1]:]
    except Exception as e:
        print(f"  ! sync dayPlan: {e}", file=sys.stderr)
    try:
        b = _sec_bounds(h, "sec-tinhhoa")
        if b:
            seg, n4 = _sync_tinhhoa(h[b[0]:b[1]], prices)
            total += n4
            h = h[:b[0]] + seg + h[b[1]:]
    except Exception as e:
        print(f"  ! sync tinhhoa: {e}", file=sys.stderr)
    return h, total


# --- LÀM GIÀU DAYTRADE (Tom lệnh 04/11 05:42 PT: mục daytrade ~9 mã
# là "nghèo, xấu hổ") — khối DAY-HOT-AUTO dựng lại MỖI LƯỢT từ giá +
# zones.json hiện tại: ~18–22 khối chia 3 nhóm BAY / ÉP VÙNG / ĐẬP,
# mỗi khối đủ chip vùng (hoặc watch-only rõ ràng) + dòng xe do
# update_companion_lines gắn ngay sau (cùng 1 công thức toàn bảng) +
# tem nhị phân cho mã có earnings hôm nay/ngày mai. Alert tay không
# có chip (vd ⏰ XÚC TÁC) được GIỮ NGUYÊN; ghi chú tay của khối cũ
# được giữ lại nếu không chứa trạng thái vùng/số giá cũ.
DAY_HOT_POOL = ["ANET", "AMZN", "BABA", "MSFT", "CRM", "MELI", "NOW",
                "UAL", "NKE", "GLD", "SLV", "TNA", "SNDK", "SKHY",
                "MU", "NVDA", "AVGO", "COHR", "TSLA", "PLTR", "ALAB",
                "IREN", "FRSH", "HOOD", "QCOM", "AMD", "GOOGL", "SMCI",
                "TSM", "COIN", "MSTR", "APP", "ARM", "SPCX", "ANT", "SNOW", "OKTA", "AEO",
                # 09/12 (focus-daytrade-watch-open): 4 mã nóng sáng nay bị miss vì ngoài pool —
                # AVAV +24% beat lớn 8/12 AMC · CHWY +23% beat Q3 sáng nay · SNPS +5% beat tối qua ·
                # RKLB +3% — + INTC (FOCUS, mã FOCUS duy nhất còn thiếu trong pool).
                "AVAV", "CHWY", "SNPS", "RKLB", "INTC"]
# Mã GHIM CỨNG vào sec-daytrade (Tom lệnh 30/11 — sau vụ dán tay bị lượt
# dựng lại cuốn mất 3 lần trong 1 ngày): khối của các mã này được dựng
# TRƯỚC các nhóm BAY/EP/DAP mỗi lượt rebuild, mã nào đã có trong nhóm
# thì không dựng trùng. Muốn bỏ ghim thì xóa khỏi list này.
DAY_PINNED = ["TSLA", "SPCX", "SKHY", "ANT"]
DAY_CORE_KEEP = {"AMD", "ANET", "AMZN", "GOOGL", "AVGO", "NVDA",
                 "COHR", "QCOM"}
DAY_BINARY = {"MELI": (11, 4), "COHR": (11, 4), "QCOM": (11, 4),
              "IREN": (11, 5), "AXON": (11, 5), "APP": (11, 4),
              "ARM": (11, 4), "CHWY": (12, 9)}  # (tháng, ngày) earnings — tem nhị phân


def _day_notes(seg, zones):
    """Ghi chú tay theo mã từ các alert chip cũ của sec-daytrade: giữ
    dòng KHÔNG chứa chữ 'vùng' và KHÔNG chứa số giá (trừ $X tỷ) — các
    dòng trạng thái/số cũ bị loại để khối mới không tự mâu thuẫn."""
    notes = {}
    for s0, s1 in _alert_spans(seg):
        blk = seg[s0:s1]
        m = re.search(r'data-achip="([A-Z]{2,6})"', blk)
        if not m:
            continue
        t = m.group(1)
        body = re.sub(r'^\s*<div class="alert[^"]*">', "", blk)
        body = re.sub(r"</div>\s*$", "", body)
        body = re.sub(r'<div class="(?:zchip|levcomp)[^"]*">.*?</div>',
                      "", body, flags=re.S)
        keep = []
        for ln in body.split("<br>"):
            txt = re.sub(r"<[^>]+>", " ", ln)
            txt = re.sub(r"\s+", " ", txt).strip()
            if len(txt) < 12 or "vùng" in txt.lower():
                continue
            if re.search(r"\$[\d.,]+(?!\s*tỷ)", txt):
                continue
            keep.append(ln.strip())
            if len(keep) >= 2:
                break
        if keep:
            notes[t] = keep
    return notes


def _day_block(t, prices, zones, notes, binary):
    """Khối sec-daytrade — TỪ 5/11 QUA RENDERER THỐNG NHẤT
    (render_unified_block, mẫu sec-special); hàm này chỉ soạn phần ghi
    chú riêng của mục daytrade."""
    px, pc = prices[t]
    z = zones.get(t)
    note_parts = []
    if z and z.get("entry"):
        if _zone_state_of(z, px) == "BROKEN":
            note_parts.append("· Giá dưới cắt — vùng chỉ còn tham chiếu, "
                              "chờ nến ĐÓNG lấy lại cắt mới tính lại")
    else:
        note_parts.append("· ⚪ Chưa có vùng duyệt — chỉ theo dõi, "
                          "không lên mâm")
    if binary:
        note_parts.append(f"· 💥 NHỊ PHÂN — earnings {binary} (Sổ 3): "
                          "biến động mạnh quanh giờ ra số")
    for ln in notes.get(t, []):
        note_parts.append(ln if ln.startswith("·") else "· " + ln)
    blk = render_unified_block(t, prices, zones,
                               note_html="<br>\n".join(note_parts),
                               pills=True)
    if blk:
        return blk
    # Fallback không giá (caller đã lọc t in prices — gần như không xảy ra)
    cls, txt = ("zchip-n", f"{t} · 👁️ WATCH-ONLY")
    if z and z.get("entry"):
        cls, txt = _zone_chip_text(t, px, _zone_state_of(z, px), z)
    return (f'<div class="alert"><div class="zchip {cls}" '
            f'data-achip="{t}">{txt}</div>'
            + "<br>\n".join(note_parts) + "</div>")


def rebuild_daytrade(h, prices):
    """Dựng lại khối mã nóng của sec-daytrade từ giá + zones.json
    HIỆN TẠI. Trả (h, số khối). Fail-soft: lỗi thì giữ nguyên mục."""
    try:
        from datetime import timedelta
        b = _sec_bounds(h, "sec-daytrade")
        if not b:
            return h, 0
        s, e = b
        seg = h[s:e]
        zones, _excl = _zones_local()
        open_tag = seg[:seg.find(">") + 1]
        inner = seg[seg.find(">") + 1:-len("</div>")]
        hm = re.search(r"<h2>.*?</h2>", inner, re.S)
        head = inner[:hm.end()] if hm else ""
        rest = inner[hm.end():] if hm else inner
        notes = _day_notes(rest, zones)
        preserved = []
        for s0, s1 in _alert_spans(rest):
            blk = rest[s0:s1]
            if 'data-achip="' not in blk:
                # 01/12: khối giữ lại (không chip) của mã Tom đã loại cũng phải rớt,
                # kẻo nó sống mãi qua mọi lượt dựng lại (vụ UAL)
                _mt = re.search(r'<b>([A-Z]{2,6})</b>', blk)
                if _mt and _mt.group(1) in _excl:
                    continue
                # 1/12 (single-writer): khối không chip của mã CÓ vùng
                # không được giữ nguyên văn (khối mồ côi). Mã đã có khối
                # tiêu đề ở nơi khác -> rớt khỏi daytrade (về mục nhà);
                # chưa có ở đâu -> dựng lại tiêu đề chuẩn rồi giữ.
                if _mt and _mt.group(1) in zones \
                        and zones[_mt.group(1)].get("entry"):
                    _tt = _mt.group(1)
                    _elsewhere = (
                        f'data-achip="{_tt}"' in h
                        or f'data-t="{_tt}"' in h
                        or re.search(r'<tr><td><b>' + _tt +
                                     r'</b></td>', h) is not None)
                    if _elsewhere:
                        continue
                    _rb = _unified_rebuild(blk, _tt, prices, zones,
                                           pills=True)
                    preserved.append(_rb if 'data-achip="' in _rb
                                     else blk)
                    continue
                preserved.append(blk)
        miss = [t for t in DAY_HOT_POOL if t not in prices]
        if miss:
            try:
                prices = {**prices, **fetch_pm_prices(miss)}
            except Exception:
                pass
        now = now_pt()
        today_md = (now.month, now.day)
        tmr = now + timedelta(days=1)
        tmr_md = (tmr.month, tmr.day)

        def _binary(t):
            bd = DAY_BINARY.get(t)
            if not bd:
                return None
            if bd == today_md:
                return "hôm nay"
            if bd == tmr_md:
                return "ngày mai"
            return None

        groups = {"EP": [], "BAY": [], "DAP": []}
        for t in DAY_HOT_POOL:
            if t in _excl:
                continue  # 01/12: mã Tom đã loại (_excluded) không được lên daytrade
            if t not in prices:
                continue
            px, pc = prices[t]
            z = zones.get(t)
            st = _zone_state_of(z, px) if z and z.get("entry") else None
            grp = key = None
            if st == "IN":
                # 07/12: xep IN theo do nong (|%|) thay cho 0.0 —
                # tie-break chu cai + tran 9 da day SNDK (-12%, trong
                # vung, vol 1.6x) ra khoi strip trong khi MELI +0.04% con o lai.
                grp, key = "EP", -abs(pc)
            elif st == "BELOW":
                d = (z["entry"][0] / px - 1) * 100
                if d <= 3.5:
                    grp, key = "EP", d
                elif pc <= -1.5:
                    grp, key = "DAP", pc
            elif st == "ABOVE":
                d = (px / z["entry"][1] - 1) * 100
                if d <= 2.0:
                    grp, key = "EP", d
                elif pc >= 2.0:
                    grp, key = "BAY", -pc
            elif st == "BROKEN":
                if z.get("cut") and px >= z["cut"] * 0.97:
                    grp, key = "EP", 0.5
                else:
                    grp, key = "DAP", pc
            if grp is None and pc >= 2.0:
                grp, key = "BAY", -pc
            elif grp is None and pc <= -1.5:
                grp, key = "DAP", pc
            if grp is None and t in DAY_CORE_KEEP and abs(pc) >= 0.8:
                grp, key = ("BAY", -pc) if pc > 0 else ("DAP", pc)
            if grp:
                groups[grp].append((key, t))
        for g in groups.values():
            g.sort()
        groups["EP"] = groups["EP"][:9]
        groups["BAY"] = groups["BAY"][:8]
        groups["DAP"] = groups["DAP"][:6]
        total = sum(len(g) for g in groups.values())
        if total < 16:  # mâm chưa đủ đầy — bổ sung mã động mạnh nhất còn lại
            have = {t for g in groups.values() for _k, t in g}
            extra = sorted(
                (t for t in DAY_HOT_POOL
                 if t in prices and t not in have and t not in _excl),
                key=lambda t: -abs(prices[t][1]))
            for t in extra:
                if total >= 18:
                    break
                px, pc = prices[t]
                g = "BAY" if pc >= 0 else "DAP"
                groups[g].append((0.0, t))
                total += 1
        labels = {"BAY": "🚀 ĐANG BAY", "EP": "🎯 ÉP VÀO VÙNG",
                  "DAP": "🔻 ĐẬP MẠNH / SÁT CẮT"}
        # Mã ghim cứng (DAY_PINNED): dựng trước, không trùng với nhóm.
        _have_all = {t for g in groups.values() for _k, t in g}
        pin_blocks = [_day_block(t, prices, zones, notes, _binary(t))
                      for t in DAY_PINNED
                      if t in prices and t not in _have_all and t not in _excl]
        blocks, cnt = list(pin_blocks), len(pin_blocks)
        for g in ("BAY", "EP", "DAP"):
            if not groups[g]:
                continue
            blocks.append(f'<div style="font-weight:900;margin:10px 0 '
                          f'2px;color:#f5c86e">{labels[g]}</div>')
            for _k, t in groups[g]:
                blocks.append(_day_block(t, prices, zones, notes,
                                         _binary(t)))
                cnt += 1
        if cnt < 8:  # quá ít dữ liệu — không thay mục cũ
            return h, 0
        new_inner = (head + "\n" + "\n".join(preserved)
                     + "\n<!-- DAY-HOT-AUTO -->\n" + "\n".join(blocks)
                     + "\n<!-- /DAY-HOT-AUTO -->")
        return h[:s] + open_tag + new_inner + "</div>" + h[e:], cnt
    except Exception as ex:
        print(f"  ! rebuild daytrade: {ex}", file=sys.stderr)
        return h, 0


BOOK_SEC = {"Sổ 1": "sec-longterm", "Sổ 2": "sec-so2", "Sổ 3": "sec-so3"}

def ensure_zone_rows(h, prices, state_path):
    """LƯỚI THÉP — Tom 19/10: mã có vùng (IN/BROKEN) mà thiếu dòng bảng thì TỰ TẠO dòng.
    Vá lỗ hổng COHR/ENTG/CRML/VLO: tín hiệu vùng bắn nhưng bảng không có dòng để xem.
    VÁ GỐC 09/11 (vụ URA — Tom bắt lỗi "URA không thấy trong Sổ 1"): điều kiện
    "đã có dòng" phải soi TRONG ĐÚNG MỤC SỔ của mã. Bản cũ soi TOÀN CỤC cả
    file nên dòng ở sec-steelnet/sec-etf/sec-watch đè mất dòng Sổ: URA có dòng
    Lưới Thép (IN vùng) mà mục Sổ 1 trống trơn, không lượt nào tự tạo được."""
    try:
        state = json.load(open(state_path)) if os.path.exists(state_path) else {}
    except Exception:
        state = {}
    try:
        _rawz = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "zones.json"),
            encoding="utf-8"))
        excluded = set(_rawz.get("_excluded", []))
    except Exception:
        excluded = set()
    created = []
    for t, z in ZONES.items():
        if t in excluded or t not in prices:
            continue
        if not z.get("entry"):
            continue
        # Trạng thái suy từ GIÁ HIỆN TẠI + zones.json, không tin
        # zone_state.json (có thể cũ — vụ UNH IN mà Sổ 1 thiếu khối).
        _px0 = prices[t][0]
        if z.get("cut") and _px0 < float(z["cut"]):
            st = "BROKEN"
        elif float(z["entry"][0]) <= _px0 <= float(z["entry"][1]):
            st = "IN"
        elif _px0 < float(z["entry"][0]):
            st = "BELOW"
        else:
            st = "ABOVE"
        # 11/11 (vá gốc vụ SNDK/ANET/AVGO mất dòng Sổ vĩnh viễn): trước đây
        # chỉ IN/BROKEN mới được tạo lại dòng. Mã ABOVE/BELOW bị xóa dòng
        # trong các cửa sổ _excluded ô nhiễm (auto_cleanup xóa <tr><td><b>
        # + _compact_excluded_rows xóa zchip) thì KHÔNG pass nào tạo lại:
        # update_zone_chips đòi có sẵn dòng data, companion đòi có nhóm —
        # chỉ còn blkfoot mồ côi, census báo thiếu dòng xe vĩnh viễn.
        # Bảng Sổ vốn liệt kê đủ 4 trạng thái nên tạo lại cho cả 4; mã
        # excluded / không entry / không giá vẫn bị chặn ở các cổng trên.
        if st not in ("IN", "BROKEN", "ABOVE", "BELOW"):
            continue
        sec = BOOK_SEC.get(z.get("book", ""), "sec-radar")
        # --- soi dòng TRONG ĐÚNG MỤC SỔ của mã (không phải toàn cục) ---
        m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
        if not m:
            print(f"  ! lưới thép: không tìm thấy section {sec} cho {t}",
                  file=sys.stderr)
            continue
        s0 = m.start()
        nxt = h.find('<div class="sec"', s0 + 10)
        s1 = nxt if nxt != -1 else len(h)
        seg = h[s0:s1]
        # Nhận diện cả khối hiện đại (data-achip/ai36tk), không chỉ
        # hàng bảng — Sổ 1 đã chuyển sang khối hiện đại từ 09/12.
        if re.search(r'data-(?:achip|ticker)="' + re.escape(t) + r'"'
                     r'|<b>' + re.escape(t) + r'</b>'
                     r'|ai36tk"[^>]*>(?:👑 )?' + re.escape(t) + r'<',
                     seg):
            continue
        px, pc = prices[t]
        lo, hi = z["entry"]
        dir_cls = "up" if pc >= 0 else "down"
        zone_txt = f"Vùng mua ${lo:g}–${hi:g}"
        if z.get("targets"):
            # 06/11: zones 1 chốt (MCD [342], MNST [50], ...) là hợp lệ —
            # không unpack 2 giá trị (ValueError khi MNST mới IN).
            tg = z["targets"]
            if isinstance(tg, (int, float)):
                tg = [tg]
            if len(tg) >= 2:
                zone_txt += (f" • Bán ${tg[0]:g} · Target "
                             f"${tg[0]:g}→${tg[1]:g}")
            elif tg:
                zone_txt += f" • Bán ${tg[0]:g} · Target ${tg[0]:g}"
        if z.get("cut"):
            zone_txt += f' • <span class="cut">Cắt <${z["cut"]:g}</span>'
        if z.get("note"):
            zone_txt += f" — {z['note']}"
        row = (f'<tr><td><b>{t}</b></td><td>{fmt_price(px)} '
               f'<span class="{dir_cls}">{fmt_pct(pc)}</span></td>'
               f'<td><span class="zone">{zone_txt}</span></td>'
               f'<td><span class="badge {badge_class(st)}">{badge_text(st)}</span> '
               f'<span class="badge b-new">MỚI</span></td></tr>\n')
        pat = re.compile(r'(<table>.*?<tr><th>.*?</tr>)', re.S)
        seg2, c = pat.subn(lambda mm: mm.group(1) + "\n    " + row, seg, count=1)
        if c:
            h = h[:s0] + seg2 + h[s1:]
            created.append(t)
        else:
            # Mục nhà không còn bảng (khối hiện đại): chèn khối alert
            # đầy đủ sau </h2>/secsummary thay vì bỏ qua (vụ UNH).
            try:
                _blk = render_unified_block(t, prices, ZONES)
            except Exception:
                _blk = ""
            if not _blk:
                _cls, _txt = _zone_chip_text(
                    t, px, _zone_state_of(z, px), z, bare=False)
                _blk = (f'<div class="alert gemblock">'
                        f'<div class="zchip {_cls}" data-achip="{t}">'
                        f'{_txt}</div></div>')
            _anchor = seg.find('class="secsummary"')
            if _anchor >= 0:
                _e = seg.find("</div>", _anchor)
                _pos = _e + 6 if _e >= 0 else seg.find("</h2>") + 5
            else:
                _pos = seg.find("</h2>") + 5
            if _pos <= 4:
                _pos = len(seg)
            seg2 = seg[:_pos] + _blk + seg[_pos:]
            h = h[:s0] + seg2 + h[s1:]
            created.append(t)
    if created:
        print(f"lưới thép: tự tạo dòng bảng cho {', '.join(created)}", flush=True)
    return h


def badge_class(st):
    return {"IN": "b-in", "BELOW": "b-near", "BROKEN": "b-cut", "ABOVE": "b-out",
            "WATCH": "b-watch"}[st]


def badge_text(st):
    return {"IN": "🟢 TRONG VÙNG", "BELOW": "🟡 DƯỚI VÙNG",
            "BROKEN": "🔴 GÃY VÙNG", "ABOVE": "⚪ TRÊN VÙNG",
            "WATCH": "⏳ CHỜ DỰNG NỀN"}[st]


DRAM_TICKERS = {"MU", "SNDK", "WDC", "STX"}


def add_dram_signals(h, events):
    """Tom lệnh 14/10: DRAM có dòng tín hiệu RIÊNG trong mục DRAM —
    mã nào chạm vùng mua/cắt/chốt là báo ngay tại chỗ, không lẫn tín hiệu chung."""
    dram_events = [e for e in events if e[0] in DRAM_TICKERS]
    if not dram_events:
        return h
    ts = now_pt().strftime("%H:%M")
    today = now_pt().strftime("%d/%m")
    block = ""
    for t, prev, st, px, pc in dram_events:
        z = ZONES[t]
        desc = {"IN": "mới vào vùng mua", "BELOW": "rớt khỏi vùng",
                "BROKEN": "THỦNG CẮT", "ABOVE": "vượt lên trên vùng"}[st]
        block += (f'  <div class="alert"><b>💾 {t} — {desc} {z["book"]}</b> — '
                  f'{fmt_price(px)} ({fmt_pct(pc)}) lúc {ts} PT.<br>'
                  f'<span class="t">Tín hiệu DRAM • {today} • giá intraday</span></div>\n')
    anchor = 'id="sec-dram"'
    i = h.find(anchor)
    if i == -1:
        return h
    j = h.find("</h2>", i) + len("</h2>")
    # xóa tín hiệu DRAM cũ trong mục (mỗi mã 1 dòng mới nhất)
    k = h.find("</table>", j)
    sec = h[j:k]
    seen = set()

    def keep_first(m):
        t = m.group(1)
        if t in seen:
            return ""
        seen.add(t)
        return m.group(0)

    sec = re.sub(r'<div class="alert"><b>💾 ([A-Z]{2,5})\b.*?</div>',
                 keep_first, block + sec, flags=re.S)
    return h[:j] + "\n" + sec + h[k:]


def add_signals(h, events, special=None):
    if not events:
        return h
    ts = now_pt().strftime("%H:%M")
    # 🎣 MỒI NGON — Tom 19/10: mồi dụ cá mập vào lưới thép (earnings/analyst).
    # CHÍNH XÁC 19/10 (~12:30): chỉ hiện mồi còn tươi — d trong [hôm nay−3, hôm nay+7].
    # Mồi hết hạn tự rụng, không dụ bằng mồi ôi.
    _bait_all = _fresh_bait_all()
    def _fresh_bait(t):
        return _bait_all.get(t, [])
    block = ""
    for t, prev, st, px, pc in events:
        z = ZONES[t]
        extra = ""
        if t == "MRVL" and z.get("pos"):
            pnl = (px - 266.5) * 2
            extra = f" Vị thế Tom ({z['pos']}): {pnl:+.0f}$ tổng."
        b = _fresh_bait(t)
        if b:
            extra += f" 🎣 Mồi: {'; '.join(b)}."
        # 💎 VÙNG ƯU ĐÃI ĐẶC BIỆT — Tom 19/10 (~13:30): tín hiệu đặc biệt cho deal đặc biệt
        is_special = st == "IN" and special and t in special
        if is_special:
            extra += " 💎 <b>VÙNG ƯU ĐÃI ĐẶC BIỆT</b> — discount ≥40% vs đỉnh 52w, deal ngon nhất lưới."
        desc = {"IN": "mới vào vùng", "BELOW": "rớt khỏi vùng",
                "BROKEN": "THỦNG CẮT", "ABOVE": "vượt lên trên vùng"}[st]
        cls = "alert special-deal" if is_special else "alert"
        block += (f'  <div class="{cls}"><b>🚨 {t} — {desc} {z["book"]}</b> — '
                  f'{fmt_price(px)} ({fmt_pct(pc)}) lúc {ts} PT.{extra}<br>'
                  f'<span class="t">Tín hiệu vùng tự động • {now_pt().strftime("%d/%m")} • giá intraday</span></div>\n')
    anchor = "🚨 TÍN HIỆU VÙNG — mới nhất lên đầu</h2>"
    i = h.find(anchor)
    if i != -1:
        j = h.find("</h2>", i) + len("</h2>")
        h = h[:j] + "\n" + block + h[j:]
    return h


def bump_badge(h, tag):
    n = now_pt()
    stamp = n.strftime("%d/%m/%Y ~%H:%M PT")
    h2, c = re.subn(r"Cập nhật lần cuối:[^<]*", f"Cập nhật lần cuối: {stamp} ({tag})", h, count=1)
    return h2 if c else h


# NHỊP THỊ TRƯỜNG — mục focus #1 của Tom (14/10): phải xếp hạng lại MỖI lượt,
# không để nằm lì như sáng 14/10 (kẹt ở 13/10 cả buổi)
# Tom lệnh 15/10: bảng 51 mã quá hẹp, miss CRM/AAP/TGTX/WMT/TGT đang rebound.
# Vũ trụ mở rộng: quét thêm các mã Tom hay hỏi + mega-cap thanh khoản lớn.
# Không cần hàng trên bảng — vẫn bắt được mover/bounce/gap/RS.
NHIP_EXTRA = ["SKHY", "ASTS", "SMMT", "AMAT", "WDC",
              "CRM", "AAP", "TGTX", "WMT", "TGT", "BA", "COIN", "AAPL",
              "MSFT", "META", "ORCL", "PLTR", "UBER", "SHOP", "DIS",
              "INTC", "AAOI", "SOXL",
              "AVAV", "KTOS", "IONQ", "OKLO",
              "LMT", "IBM", "DELL",
              "CRWD", "APLD", "BROS", "TOST", "NKE", "DDOG", "TTD",
              "SBUX", "PANW", "CRWV", "ABNB", "MSTR", "OKTA",
              "BABA", "MRNA", "UPST",
              "DLTR", "ABBV", "TMDX", "GLW", "SYM", "CIEN",
              "USAR", "MP", "LAC", "UUUU", "SMCI", "LULU", "CRML",
              "UAL", "F", "NIO", "RIVN", "ACHR"]


def refresh_nhip(h, all_prices, spy_pc=None):
    """Xếp hạng lại ⚡ NHỊP THỊ TRƯỜNG (nóng/lạnh nhất) từ % cùng ngày.
    spy_pc: % của SPY -> dò 💪 KHỎE HƠN MARKET (mã xanh vượt SPY ≥3%: leader lúc thị trường yếu)."""
    ranked = sorted(((t, pc) for t, (px, pc) in all_prices.items() if isinstance(pc, (int, float))),
                    key=lambda x: x[1], reverse=True)
    if len(ranked) < 8:
        return h, "skip (thiếu mã)"
    hot, cold = ranked[:4], ranked[-4:][::-1]
    hot_html = "<br>".join(f"{t} {fmt_pct(pc)}" for t, pc in hot)
    cold_html = "<br>".join(f"{t} {fmt_pct(pc)}" for t, pc in cold)
    n_up = sum(1 for _, pc in ranked if pc > 0)
    n_dn = sum(1 for _, pc in ranked if pc < 0)
    if n_dn >= n_up + 5:
        mood = "Phe bán áp đảo — ưu tiên phòng thủ, chỉ canh cắt cứng."
    elif n_up >= n_dn + 5:
        mood = "Phe mua chiếm ưu thế — canh vùng vào."
    else:
        mood = "Hai phe giằng co."
    note = (f"Tự xếp hạng mỗi 5 phút từ % biến động cùng ngày (Yahoo). "
            f"Hôm nay: {n_up} xanh / {n_dn} đỏ trên {len(ranked)} mã quét. {mood}")
    # 💪 KHỎE HƠN MARKET — kỹ năng kiếm tiền #1 của pro: lúc market đỏ,
    # mã nào xanh và vượt SPY ≥3% là leader — tiền thông minh đang gom.
    if spy_pc is not None:
        rs = sorted(((t, pc - spy_pc) for t, (px, pc) in all_prices.items()
                     if isinstance(pc, (int, float)) and pc > 0 and (pc - spy_pc) >= 3.0),
                    key=lambda x: x[1], reverse=True)[:3]
        if rs:
            note += " 💪 Khỏe hơn market: " + ", ".join(f"{t} (+{d:.1f})" for t, d in rs)
    # 🎓 điểm signal 30 ngày (signal_score.py chấm cuối phiên) — script tự học
    try:
        ms_path = os.path.join(os.path.expanduser("~/workspace/market-board"),
                               "market_state.json")
        if os.path.exists(ms_path):
            ms = json.load(open(ms_path, encoding="utf-8"))
            sc = ms.get("signal_score", {})
            if sc.get("line"):
                note += f'<br><span class="t">{sc["line"]} • cập nhật {sc.get("updated", "")}</span>'
    except Exception:
        pass
    date_s = now_pt().strftime("%d/%m")
    h, c0 = re.subn(r"⚡ NHỊP THỊ TRƯỜNG — ai nóng ai lạnh \(\d{2}/\d{2}\)",
                    f"⚡ NHỊP THỊ TRƯỜNG — ai nóng ai lạnh ({date_s})", h, count=1)
    h, c1 = re.subn(r'(🔥 NÓNG NHẤT</div><div class="val up" style="font-size:14px;line-height:1.9">).*?(</div>)',
                    r"\g<1>" + hot_html + r"\g<2>", h, count=1, flags=re.S)
    h, c2 = re.subn(r'(❄️ LẠNH NHẤT</div><div class="val down" style="font-size:14px;line-height:1.9">).*?(</div>)',
                    r"\g<1>" + cold_html + r"\g<2>", h, count=1, flags=re.S)
    h, c3 = re.subn(r'(❄️ LẠNH NHẤT</div><div class="val down" style="font-size:14px;line-height:1.9">.*?</div></div>\s*</div>\s*<div class="note">).*?(</div>)',
                    r"\g<1>" + note + r"\g<2>", h, count=1, flags=re.S)
    ok = (c0 + c1 + c2 + c3) == 4
    return h, (f"nóng: {', '.join(t for t, _ in hot)} / lạnh: {', '.join(t for t, _ in cold)}"
               if ok else f"thiếu pattern ({c0}{c1}{c2}{c3})")


# 🔄 ĐẢO CHIỀU XÁC NHẬN — Tom lệnh 15/10: "lỡ chuyến đò rồi, từ giờ canh bắt đáy,
# ăn cú rebound mạnh". Đáy xác nhận = đã rớt sâu (đáy ngày ≤-5%) + đang hồi mạnh
# (≥4% từ đáy) + có volume (≥1.5x TB) = tay to vào gom thật, không phải bull trap nhỏ.
# Đây là trigger bắt đáy, đi thẳng vào chat Tom ngay lập tức (không chờ bảng).
def detect_reversal(prices, daylows, repo_dir=None):
    cands = []
    for t, (px, pc) in prices.items():
        low = daylows.get(t)
        if not (low and low > 0):
            continue
        prev = px / (1 + pc / 100) if pc != -100 else px
        low_pc = (low - prev) / prev * 100 if prev else 0
        b = (px - low) / low * 100
        if low_pc <= -5.0 and b >= 4.0:
            cands.append(t)
    cands = cands[:25]
    revs = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for t, r in ex.map(fetch_vol_ratio, cands):
            if r and r >= 1.5:
                px, pc = prices[t]
                low = daylows.get(t, 0)
                b = (px - low) / low * 100 if low else 0
                prev = px / (1 + pc / 100) if pc != -100 else px
                low_pc = (low - prev) / prev * 100 if prev else 0
                revs.append((t, low_pc, b, r, px, pc))
                if repo_dir:
                    journal_signal(repo_dir, "reversal", t, px,
                                   f"đáy {low_pc:+.1f}%, hồi +{b:.1f}%, vol {r}x")
    revs.sort(key=lambda x: x[2], reverse=True)
    return revs


# 😱→🛒 CAPITULATION DETECTOR — Tom lệnh 15/10: "khi mọi người hoảng loạn,
# là lúc mình gom hàng" (Buffett). Hoảng loạn thật = rớt sâu (≥6%) + volume tháo
# chạy (≥2.5x TB) + đã có tay to đỡ (ngóc ≥2% từ đáy). Đây là setup gom hàng,
# KHÔNG phải dự đoán đáy — cắt cứng vẫn bắt buộc.
def detect_capitulation(prices, daylows, repo_dir=None):
    cands = [t for t, (px, pc) in prices.items() if pc <= -6.0][:25]
    caps = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for t, r in ex.map(fetch_vol_ratio, cands):
            if r and r >= 2.5:
                px, pc = prices[t]
                low = daylows.get(t, 0)
                b = (px - low) / low * 100 if low else 0
                if b >= 2.0:
                    caps.append((t, pc, r, b, px))
                    if repo_dir:
                        journal_signal(repo_dir, "capitulation", t, px,
                                       f"{pc:+.1f}%, vol {r}x, ngóc +{b:.1f}%")
    caps.sort(key=lambda x: x[2], reverse=True)
    return caps


# 😨 VIX FEAR GAUGE — Tom lệnh 15/10: đo nỗi sợ market theo Buffett.
# VIX ≥30 hoảng loạn cực độ (lúc gom), 25–30 sợ hãi cao, 20–25 căng thẳng, <20 bình tĩnh.
def fear_gauge(h):
    try:
        _t, v = fetch_one("^VIX")
        vix = v[0] if v else 0
    except Exception:
        vix = 0
    if not vix:
        return h, "VIX: không lấy được", 0
    if vix >= 30:
        label, icon = "HOẢNG LOẠN CỰC ĐỘ — lúc gom hàng", "😱"
        vcls = "vix-red"
    elif vix >= 25:
        label, icon = "sợ hãi cao — canh gom", "😨"
        vcls = "vix-red"
    elif vix >= 20:
        label, icon = "căng thẳng", "😟"
        vcls = "vix-yellow"
    else:
        label, icon = "bình tĩnh", "😐"
        vcls = "vix-green"
    h = re.sub(r'<div class="note[^"]*" id="vix-gauge">.*?</div>', "", h)
    chk = now_pt().strftime("%H:%M")
    gauge = (f'<div class="note {vcls}" id="vix-gauge">{icon} <b>VIX {vix:.2f}</b> — {label} '
             f'<span class="t">kiểm tra {chk} PT • Buffett: tham lam khi người khác sợ hãi</span></div>\n')
    h2, c = re.subn(r'(<span class="updated">.*?</span>)', r"\g<1>\n" + gauge, h, count=1)
    if c:
        h = h2
    return h, f"VIX {vix:.1f} ({label})", vix


# 🧭 FEAR & GREED GAUGE — Tom lệnh 19/10 (Chiến lược sống còn): CNN Fear & Greed
# làm CỔNG SĂN cùng VIX. Chỉ số ngày, cập nhật trong phiên (không tick-by-tick) —
# hiển thị giờ cập nhật thật, không giả vờ real-time.
# Cổng săn MỞ khi: Fear&Greed ≤25 (extreme fear) hoặc VIX ≥25.
FG_API = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
FG_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
         "Accept": "application/json",
         "Referer": "https://www.cnn.com/markets/fear-and-greed"}

def fg_rating(score):
    s = round(score)
    if s <= 25:
        return "EXTREME FEAR", "😱"
    if s <= 44:
        return "FEAR", "😨"
    if s <= 55:
        return "NEUTRAL", "😐"
    if s <= 74:
        return "GREED", "🤑"
    return "EXTREME GREED", "🤑"

def fg_tagline(rating):
    return {
        "EXTREME FEAR": "Đám đông hoảng loạn — lúc cá mập đi săn",
        "FEAR": "Đám đông sợ hãi — canh giăng lưới",
        "NEUTRAL": "Đám đông phân vân — đứng chờ",
        "GREED": "Đám đông tham lam — cẩn thận",
        "EXTREME GREED": "Đám đông say máu — cất lưới, giữ vốn",
    }.get(rating, "")
    s = round(score)
    if s <= 25:
        return "EXTREME FEAR", "😱"
    if s <= 44:
        return "FEAR", "😨"
    if s <= 55:
        return "NEUTRAL", "😐"
    if s <= 74:
        return "GREED", "🤑"
    return "EXTREME GREED", "🤑"

def fear_greed_gauge(h, vix, repo_dir):
    state_path = os.path.join(repo_dir, "fear_greed.json")
    old = {}
    try:
        old = json.load(open(state_path, encoding="utf-8"))
    except Exception:
        pass
    score, rating, ts_pt, prev_close, prev_week = (old.get("score"), old.get("rating"),
        old.get("ts_pt", "?"), old.get("prev_close"), old.get("prev_week"))
    try:
        req = Request(FG_API, headers=FG_UA)
        data = json.load(urlopen(req, timeout=15))
        fg = data["fear_and_greed"]
        score = round(float(fg["score"]), 1)
        rating, _icon = fg_rating(score)
        ts = datetime.fromisoformat(fg["timestamp"].replace("Z", "+00:00")).astimezone(PT)
        ts_pt = ts.strftime("%H:%M PT %d/%m")
        prev_close = round(float(fg.get("previous_close", 0)), 1)
        prev_week = round(float(fg.get("previous_1_week", 0)), 1)
        json.dump({"score": score, "rating": rating, "ts_pt": ts_pt,
                   "prev_close": prev_close, "prev_week": prev_week,
                   "gate_open": bool((score <= 25) or (vix and vix >= 25)),
                   "fetched_at": now_pt().isoformat()},
                  open(state_path, "w", encoding="utf-8"))
    except Exception as e:
        print(f"  ! fear&greed fetch fail ({e}), dùng giá trị cũ", file=sys.stderr)
    if score is None:
        return h, "F&G: chưa có dữ liệu"
    _r, icon = fg_rating(score)
    gate_open = (score <= 25) or (vix and vix >= 25)
    prev_gate = old.get("gate_open")
    # 🚨 Tín hiệu lật cổng — Tom 19/10: cổng MỞ/ĐÓNG phải báo, không chỉ hiển thị.
    if prev_gate is not None and bool(prev_gate) != gate_open:
        print(f"🚨 GATE FLIP: cổng săn {'MỞ' if gate_open else 'ĐÓNG'} "
              f"(F&G {score:.0f}, VIX {vix:.1f}) — báo Tom", flush=True)
    # 📓 Nhật ký cổng săn — Tom 19/10: đo hiệu quả chiến lược sống còn.
    # Mỗi lượt ghi 1 dòng: giờ, F&G, VIX, cổng mở/đóng → cuối tuần chấm điểm.
    try:
        with open(os.path.join(repo_dir, "strategy_gate_log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": now_pt().strftime("%Y-%m-%d %H:%M"), "fg": score,
                                "vix": round(vix, 1) if vix else None,
                                "gate_open": gate_open}) + "\n")
    except Exception as e:
        print(f"  ! gate log: {e}", file=sys.stderr)
    gate = ("🦈 <b>CỔNG SĂN MỞ</b> — cá mập đi bắt đáy" if gate_open
            else "🔒 <b>CỔNG SĂN ĐÓNG</b> — đứng ngoài, bảo quản vốn")
    h = re.sub(r'<div class="note[^"]*" id="fg-gauge">.*?</div>', "", h)
    gcls = "gate-open" if gate_open else ""
    chk = now_pt().strftime("%H:%M")
    gauge = (f'<div class="note {gcls}" id="fg-gauge">{icon} <b>Fear &amp; Greed {score:.1f}</b> — {rating} '
             f'<span class="t">{fg_tagline(rating)} • kiểm tra {chk} PT</span>'
             f'<br>{gate} <span class="t">Buffett: tham lam khi người khác sợ hãi</span></div>\n')
    h2, c = re.subn(r'(<div class="note[^"]*" id="vix-gauge">.*?</div>)', r"\g<1>\n" + gauge, h, count=1)
    if c:
        h = h2
    else:
        h2, c = re.subn(r'(<span class="updated">.*?</span>)', r"\g<1>\n" + gauge, h, count=1)
        if c:
            h = h2
    return h, f"F&G {score:.0f} ({rating}) — cổng săn {'MỞ' if gate_open else 'ĐÓNG'}"

# 🔪 SĂN CÁ MẬP — Tom 16/10: mục riêng cho ngày dump, xẻ thịt cá mập.
# Điền sóng hồi + capitulation + discount sâu vào <!-- SANCAM-AUTO --> mỗi lượt.
def sancam_update(h):
    if "<!-- SANCAM-AUTO -->" not in h:
        return h, "sancm: chưa có section"
    try:
        rs = json.load(open(os.path.join(REPO, "radar_state.json")))
        seen = rs.get("seen", {})
        today = now_pt().strftime("%Y-%m-%d")
        waves = []
        for k, ts in seen.items():
            if ":wave" in k and today in str(ts):
                t = k.split(":")[0]
                waves.append(t)
        waves = sorted(set(waves))[:8]
    except Exception:
        waves = []
    # discount sâu từ market_state
    try:
        ms = json.load(open(os.path.join(REPO, "market_state.json")))
        disc = ms.get("discounts", [])[:5]
    except Exception:
        disc = []
    parts = []
    if waves:
        parts.append('<div class="alert hot"><b>🌊 SÓNG HỒI ĐANG CHẠY</b> — ' +
                     ", ".join(f"<b>{t}</b>" for t in waves) +
                     "<br><span class='t'>Chế độ dump • ăn nhanh chốt nhanh • " +
                     now_pt().strftime("%H:%M") + " PT</span></div>")
    else:
        parts.append('<div class="alert"><b>🌊 Sóng hồi</b> — chưa có mã nào ngóc lên, radar đang quét 3 phút/lần.<br><span class="t">' +
                     now_pt().strftime("%H:%M") + " PT</span></div>")
    if disc:
        parts.append('<div class="alert"><b>🏷️ Hàng giảm giá sâu</b> — ' +
                     ", ".join(f"{d}" for d in disc) +
                     "<br><span class='t'>Discount vs đỉnh 52 tuần</span></div>")
    block = "\n".join(parts) + "\n"
    # Xóa block tự động cũ trong sec-sancm trước khi chèn mới (tránh đống).
    # BUG 20/10: regex cũ đòi alert dính sát header + không khoảng trắng đầu dòng
    # → không bao giờ khớp → alert "Sóng hồi" chồng 78 bản trên bảng.
    # Nay quét đoạn từ đầu section tới marker SANCAM-AUTO, xóa mọi alert tự
    # động cũ (chịu được khoảng trắng đầu dòng), chỉ giữ block mới nhất.
    _ms = h.find('id="sec-sancm"')
    _me = h.find("<!-- SANCAM-AUTO -->")
    if _ms != -1 and _me != -1 and _me > _ms:
        _seg = h[_ms:_me]

        def _drop_auto(_m):
            _t = _m.group(0).lower()
            return "" if ("sóng hồi" in _t or "hàng giảm giá sâu" in _t) else _m.group(0)

        _seg = re.sub(r'\s*<div class="alert[^"]*">.*?</div>', _drop_auto,
                      _seg, flags=re.S)
        h = h[:_ms] + _seg + h[_me:]
    h = h.replace("<!-- SANCAM-AUTO -->", block + "  <!-- SANCAM-AUTO -->", 1)
    # chỉ giữ 3 block mới nhất trong section này
    return h, f"sancm: {len(waves)} sóng hồi"



# 🕸️ LƯỚI THÉP — Tom lệnh 19/10 (~12:40): mã onsale 40–95% vs đỉnh 52w TỰ ĐỘNG vào lưới.
# Chỉ mã đạt chuẩn: có vùng duyệt (ZONES) hoặc mega-cap/ETF thanh khoản lớn.
# Mã chưa có vùng → "chờ vẽ vùng", watch-only, KHÔNG lên mâm (luật chất lượng 16/10).
STEEL_QUALITY = {"AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO",
    "TSM", "AMD", "NFLX", "CRM", "ORCL", "PLTR", "COIN", "SHOP", "UBER", "DIS",
    "BA", "NKE", "SBUX", "WMT", "TGT", "PANW", "CRWD", "ABNB", "MRNA", "MSTR",
    "BABA", "SPY", "QQQ", "VOO", "SMH", "XLE", "SCHD", "IBIT", "SOXL", "DIA",
    "IWM", "INTC", "DELL", "MU", "LRCX", "AMAT", "KLAC"}

def special_deal_set(prices, highs52):
    """💎 VÙNG ƯU ĐÃI ĐẶC BIỆT — Tom nhắc 19/10 (~13:30):
    mã MỚI VÀO vùng đã duyệt + discount ≥40% vs đỉnh 52w = deal đặc biệt, tín hiệu đặc biệt.
    (Mồi tươi hiển thị riêng trong alert khi có.)"""
    out = set()
    for t, (px, pc) in (prices or {}).items():
        h52 = (highs52 or {}).get(t)
        if not h52 or h52 <= 0:
            continue
        if (px - h52) / h52 * 100 <= -40:
            out.add(t)
    return out
    return out

def _fresh_bait_all():
    try:
        raw = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bait.json")))
    except Exception:
        raw = {}
    today = now_pt().date()
    out = {}
    for t, lst in raw.items():
        if t.startswith("_"):
            continue
        for e in (lst or []):
            try:
                d = datetime.strptime(e["d"], "%Y-%m-%d").date()
            except Exception:
                continue
            if -3 <= (d - today).days <= 7:
                out.setdefault(t, []).append(e["t"])
    return out

def steel_net_update(h, prices, highs52, pm=False):
    """Dựng lại section LƯỚI THÉP mỗi lượt — idempotent.
    pm=True: giá là premarket (thanh khoản mỏng) — ghi rõ vào note."""
    # 19/10 ~12:55: tôn trọng _excluded — mã Tom đã xóa khỏi bảng không được chui lại qua lưới thép.
    try:
        _ex = set(json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "zones.json"))).get("_excluded", []))
    except Exception:
        _ex = set()
    deals = []
    for t, (px, pc) in prices.items():
        if t in _ex:
            continue
        h52 = highs52.get(t)
        if not h52 or h52 <= 0:
            continue
        d = (px - h52) / h52 * 100
        if -95 <= d <= -40 and (t in ZONES or t in STEEL_QUALITY):
            deals.append((t, d, px, h52, pc))
    deals.sort(key=lambda x: x[1])
    # 09/11 ~09:30 — GUARD CHỐNG RỚT DÒNG (vụ URA 09/11): steelnet dựng lại
    # từ prices của lượt này — mã nào fetch trượt là mất dòng, dù đang IN
    # vùng. Mã IN/BELOW/BROKEN mà thiếu giá thì GIỮ dòng cũ bằng giá tốt
    # cuối trong zone_state.json (update_zone_badges giữ nguyên entry cũ
    # khi thiếu giá: new_state = dict(old)). Dòng giữ lại mang giờ cũ
    # (⏳ giá cũ HH:MM DD/MM) — tuyệt đối không giả vờ tươi. Mã không có
    # zone state thì vẫn rớt bình thường (không có gì để giữ).
    kept = {}  # t -> "HH:MM DD/MM" (giờ cũ, hiển thị trong dòng)
    try:
        _zs_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "zone_state.json")
        _zs = json.load(open(_zs_path)) if os.path.exists(_zs_path) else {}
        # Đỉnh 52w dự phòng: lấy từ dòng cũ trên bảng khi fetch lượt này thiếu.
        _old_h52 = {}
        _m = re.search(r'id="sec-steelnet">(.*?)<!-- /STEELNET-AUTO -->', h, re.S)
        if _m:
            for _rm in re.finditer(
                    r"<tr><td><b>([A-Z]{2,6})</b></td><td>\$?([\d,]+\.?\d*)</td>"
                    r"<td[^>]*><b>(-?\d+)%</b></td><td>\$?([\d,]+\.?\d*)</td>",
                    _m.group(1)):
                try:
                    _old_h52[_rm.group(1)] = float(_rm.group(4).replace(",", ""))
                except Exception:
                    pass
        for _t, _e in _zs.items():
            if _t in prices or _t in _ex:
                continue
            if not isinstance(_e, dict) or _e.get("state") not in ("IN", "BELOW", "BROKEN"):
                continue
            _px = _e.get("price")
            if not isinstance(_px, (int, float)) or _px <= 0:
                continue
            _h52 = (highs52 or {}).get(_t) or _old_h52.get(_t)
            if not _h52 or _h52 <= 0:
                continue
            _d = (_px - _h52) / _h52 * 100
            if not (-95 <= _d <= -40):
                continue
            if _t not in ZONES and _t not in STEEL_QUALITY:
                continue
            try:
                _dt = datetime.fromisoformat(str(_e.get("time", "")).replace("Z", "+00:00"))
                _ts_old = _dt.strftime("%H:%M %d/%m")
            except Exception:
                _ts_old = str(_e.get("time", ""))[:16] or "không rõ giờ"
            deals.append((_t, _d, _px, _h52, 0.0))
            kept[_t] = _ts_old
        if kept:
            deals.sort(key=lambda x: x[1])
            print(f"  lưới thép: giữ dòng giá cũ cho {', '.join(sorted(kept))}", flush=True)
    except Exception as _ge:
        print(f"  ! steelnet guard skip ({_ge})", file=sys.stderr)
    bait = _fresh_bait_all()
    ts = now_pt().strftime("%H:%M")
    if deals:
        rows = []
        for t, d, px, h52, pc in deals:
            z = ZONES.get(t)
            if z:
                en = z.get("entry", [0, 0])
                tg = z.get("targets") or z.get("tp") or [0, 0]
                if isinstance(tg, (int, float)):
                    tg = [tg]
                ct = z.get("cut")
                # 05/11 (audit 27 mục): in số zones NGUYÊN BẢN bằng
                # _lt_money như chip zchip — bản cũ format :,.0f LÀM
                # TRÒN (OKLO 25,5–28 bị in thành 26–28) làm chip và ô
                # chi tiết mang 2 bộ số lệch nhau trong cùng mục.
                parts = [f'{z["book"]}: Vào {_lt_money(en[0])}–'
                         f'{_lt_money(en[1])}']
                if tg and tg[0]:
                    if len(tg) >= 2 and tg[1]:
                        parts.append(f'Chốt {_lt_money(tg[0])}→'
                                     f'{_lt_money(tg[1])}')
                    else:
                        parts.append(f'Chốt {_lt_money(tg[0])}')
                if ct:
                    parts.append(f'Cắt <{_lt_money(ct)}')
                zinfo = " · ".join(parts)
                # Mã TẠM TREO: ghi nhãn rõ ngay trong ô chi tiết, thống
                # nhất với dòng xe companion ("chưa dịch giá xe") — số ở
                # đây là số THAM CHIẾU của vùng cũ, không còn hiệu lực.
                if _zone_paused(z.get("note") or ""):
                    zinfo = ("⏸️ VÙNG TẠM TREO — số tham chiếu, chưa "
                             "hiệu lực · " + zinfo)
            else:
                zinfo = "chờ vẽ vùng (watch-only)"
            b = bait.get(t)
            brow = f"<br>🎣 Mồi: {'; '.join(b)}" if b else ""
            stale = (f' <span style="color:#f0b429">⏳ giá cũ {kept[t]}</span>'
                     if t in kept else "")
            rows.append(
                f'<tr><td><b>{t}</b></td><td>{fmt_price(px)}</td>'
                f'<td style="color:#e05252"><b>{d:.0f}%</b></td>'
                f'<td>{fmt_price(h52)}</td><td>{zinfo}{stale}{brow}</td></tr>')
        body = ('<table class="tbl"><tr><th>Mã</th><th>Giá</th><th>Onsale</th>'
                '<th>Đỉnh 52w</th><th>Vùng / Mồi</th></tr>' +
                "".join(rows) + "</table>")
    else:
        body = '<div class="alert">Chưa có mã đạt chuẩn onsale 40–95% lúc này.</div>'
    block = (f'<div class="sec" id="sec-steelnet"><h2>🕸️ LƯỚI THÉP — ONSALE 40–95% (tự động)</h2>'
             f'<div class="note">Mã đạt chuẩn tự vào lưới mỗi lượt 5 phút • có vùng duyệt mới lên mâm • '
             f'mọi lệnh đều có cắt cứng • cập nhật {ts} PT{" • giá premarket, thanh khoản mỏng" if pm else ""}'
             f'{" • ⏳ " + str(len(kept)) + " mã giữ giá cũ (giờ cũ trong dòng)" if kept else ""}</div>'
             f"<!-- STEELNET-AUTO -->{body}<!-- /STEELNET-AUTO --></div>\n")
    if 'id="sec-steelnet"' in h:
        h = re.sub(r'<div class="sec" id="sec-steelnet">.*?</div>\n',
                   lambda m: block, h, count=1, flags=re.S)
    else:
        anchor = '<div class="sec" id="sec-chinam">'
        h = h.replace(anchor, block + anchor, 1)
    # nav: thêm 🕸️ Lưới Thép sau 🔪 Săn CM (idempotent — chỉ khi chưa có)
    if 'muc.html?s=sec-steelnet' not in h:
        h = re.sub(r'(href="#sec-sancm">🔪 Săn CM</a>)',
                   r'\1<a href="muc.html?s=sec-steelnet">🕸️ Lưới Thép</a>', h, count=1)
    return h, (f"lưới thép: {len(deals)} mã onsale"
                 + (f" (giữ giá cũ: {', '.join(sorted(kept))})" if kept else ""))
SHARK_FOCUS = [
    ("NVDA", "🦈🦈🦈", "Bullish premium $23.88M 12/10 (lớn nhất nhóm) · đơn TQ >$35B (Reuters 20/10), giá chưa bật"),
    ("TSM", "🦈🦈🦈", "$23.2M calendar spread $450 của desk pro (20/10) — gom dài hạn sau −11.7%/12 phiên"),
    ("GOOGL", "🦈🦈", "$14.2M + $5.3M bullish premium 12/10 — gom lặp lại nhiều phiên"),
    ("AVGO", "🦈🦈", "$7.49M bullish premium tổ chức 12/10 · call vol +34% TB"),
    ("INTC", "🦈", "$6.03M bullish premium 12/10 · OI call tăng vọt · JPM nâng UW→Neutral · CALL $100 exp 20/11 · earnings 29/10"),
]

SHARKFOCUS_WRAP = ('<div class="sharkfocus" style="border:3px solid #d4af37;'
                   'box-shadow:0 0 14px rgba(212,175,55,.55);'
                   'background:rgba(212,175,55,.13);border-radius:12px;'
                   'padding:10px 12px;margin:10px 0;overflow:hidden">')


def shark_focus_update(h, prices, pm=False):
    """👑 FOCUS CÁ MẬP GOM KHỦNG — gộp TRONG mục 🦈 CÁ MẬP GOM HÀNG (sec-urgent),
    ghim ngay dưới tiêu đề mục, TRONG KHUNG VÀNG. Tom lệnh 20/10 ~10:13 (gộp,
    bỏ section riêng chống trùng) + ~10:31 (chữ phải nằm trong khung vàng —
    bản bảng 5 cột tràn khung trên iPhone → đổi sang hàng xếp dọc gói gọn).
    Idempotent, marker-based (SHARKFOCUS-AUTO)."""
    ts = now_pt().strftime("%H:%M")
    zones = ZONES
    if not zones:
        try:
            raw = json.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "zones.json")))
            zones = {t: v for t, v in raw.items() if not t.startswith("_")}
        except Exception:
            zones = {}
    # 30/10: tôn trọng _excluded — mã Tom đã loại khỏi mâm (INTC thesis gãy)
    # không được chui lại qua khối FOCUS (lỗi healthcheck 13:34 PT 30/10).
    try:
        excluded_focus = set(json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "zones.json"))).get("_excluded", []))
    except Exception:
        excluded_focus = set()
    rows = []
    try:
        _focus_vd = _vol_data([t for t, _tier, _ev in SHARK_FOCUS])
    except Exception:
        _focus_vd = {}
    for t, tier, ev in SHARK_FOCUS:
        if t in excluded_focus:
            continue
        z = zones.get(t)
        if not z:
            continue
        en = z.get("entry", [0, 0])
        tg = z.get("targets") or z.get("tp") or [0, 0]
        ct = z.get("cut")
        pv = prices.get(t)
        if pv:
            px = pv[0]
            if ct and px < ct:
                st = "🔴 GÃY CẮT"
            elif en[0] <= px <= en[1]:
                st = "🟢 TRONG VÙNG"
            elif px > en[1] and px <= en[1] * 1.03:
                st = "🟡 SÁT TRÊN VÙNG"
            elif px < en[0] and px >= en[0] * 0.95:
                st = "🟡 SÁT DƯỚI VÙNG"
            elif px > en[1]:
                st = "⚪ TRÊN VÙNG"
            else:
                st = "⚪ DƯỚI VÙNG"
            pxs = fmt_price(px)
        else:
            st = "—"
            pxs = "—"
        zinfo = f'{z["book"]}: Vào ${en[0]:,.0f}–${en[1]:,.0f}'
        if tg and tg[0]:
            # 06/11: cùng lỗi 1 chốt như ensure_zone_rows — SHARK_FOCUS
            # hiện không chứa mã 1 chốt, vá phòng ngừa.
            if len(tg) >= 2 and tg[1]:
                zinfo += f" · Chốt ${tg[0]:,.0f}→${tg[1]:,.0f}"
            else:
                zinfo += f" · Chốt ${tg[0]:,.0f}"
        if ct:
            zinfo += f" · Cắt <${ct:,.0f}"
        # 10/12: thanh volume hiện đại inline cho hàng FOCUS (cùng
        # khuôn vbar toàn bảng, sáng vàng >=1,5 lần ngày thường;
        # thiếu dữ liệu -> không thanh, không bịa số).
        try:
            _fv = _vol_line_html(t, _focus_vd, gold=True)
        except Exception:
            _fv = ""
        rows.append(
            '<div style="border-top:1px solid rgba(212,175,55,.45);'
            'padding:7px 0;word-break:break-word">'
            f"{tier} <b>{t}</b> {pxs} · {st}<br>"
            f'<span style="opacity:.92">{zinfo}</span>'
            f'{_fv}<br>'
            f'<span style="opacity:.78;font-size:.92em">🧾 {ev}</span></div>')
    inner = (f'<div style="font-weight:700;font-size:1.06em">👑 FOCUS — CÁ MẬP ĐANG GOM KHỦNG (âm thầm trong hoảng loạn)</div>'
             f'<div class="note">Xếp theo độ khủng của bằng chứng dòng tiền lớn • giá + trạng thái vùng sống mỗi 5 phút • '
             f'tín hiệu canh riêng 09:37 + 11:37 PT • cổng săn chỉ là mùa, không phải điểm vào lệnh • cập nhật {ts} PT'
             + (' • giá premarket (thanh khoản mỏng)' if pm else '') + '</div>'
             + "".join(rows))
    # 1) Dọn section riêng cũ (sec-sharkfocus) + nav link của nó — đã gộp, chống trùng.
    if 'id="sec-sharkfocus"' in h:
        h = re.sub(r'<div class="sec" id="sec-sharkfocus">.*?</div>\n',
                   "", h, count=1, flags=re.S)
    h = re.sub(r'\s*<a href="#sec-sharkfocus">[^<]*</a>', "", h, count=1)
    # 2) Cập nhật tại chỗ nếu marker đã có (đồng thời nâng cấp khung vàng của
    # wrapper cũ); chưa có → ghim dưới tiêu đề sec-urgent.
    if "<!-- SHARKFOCUS-AUTO -->" in h:
        h = re.sub(r'<div class="sharkfocus" style="[^"]*">',
                   lambda m: SHARKFOCUS_WRAP, h, count=1)
        h = re.sub(r"<!-- SHARKFOCUS-AUTO -->.*?<!-- /SHARKFOCUS-AUTO -->",
                   lambda m: f"<!-- SHARKFOCUS-AUTO -->{inner}<!-- /SHARKFOCUS-AUTO -->",
                   h, count=1, flags=re.S)
    else:
        block = (SHARKFOCUS_WRAP +
                 f"<!-- SHARKFOCUS-AUTO -->{inner}<!-- /SHARKFOCUS-AUTO --></div>\n")
        anchor = ('<h2>🦈 CÁ MẬP GOM HÀNG — tiền lớn đang chạy '
                  '<span class="badge b-urgent">🦈 CÁ MẬP</span></h2>')
        if anchor in h:
            h = h.replace(anchor, anchor + "\n" + block, 1)
    return h, f"shark focus: {len(rows)} mã (gộp trong mục Cá Mập, khung vàng)"


def discount_card(h, prices, highs52):
    deals = []
    for t, (px, pc) in prices.items():
        h52 = highs52.get(t)
        if h52 and h52 > 0:
            d = (px - h52) / h52 * 100
            if d <= -20:
                deals.append((t, d, px))
    deals.sort(key=lambda x: x[1])
    top = deals[:6]
    if top:
        body = "<br>".join(f"🏷️ {t} <b>{d:.0f}%</b> so với đỉnh 52w (${px:,.2f})"
                           for t, d, px in top)
    else:
        body = "Chưa có mã giảm ≥20% so với đỉnh 52 tuần"
    card = (f'<div class="card" style="border-color:#1f6d4a">'
            f'<div class="lbl">🏷️ HÀNG GIẢM GIÁ — discount vs đỉnh 52w</div>'
            f'<div class="val" style="font-size:14px;line-height:1.9">{body}</div></div>')
    h = re.sub(r'<div class="card" style="border-color:#1f6d4a">.*?</div></div>',
               '', h, count=1, flags=re.S)
    h2, c = re.subn(r'(<div class="card" style="border-color:#8a6d1f">.*?</div></div>)',
                    r"\g<1>" + card, h, count=1, flags=re.S)
    if c:
        h = h2
    names = ", ".join(f"{t} {d:.0f}%" for t, d, _ in top) or "chưa có"
    return h, f"giảm giá: {names}"


# 🎓 ĐIỂM TIN CẬY SIGNAL — Tom lệnh 15/10 (~14:00): nâng bảng lên PRO.
# signal_score.py chấm mỗi chiều, ghi vào market_state.json. Alert khẩn gắn
# điểm loại tín hiệu: "🎓 đúng 82% (225/276 • 30 ngày)". Có số mẫu để trung thực.
TRUST = {}

def load_trust(repo_dir):
    global TRUST
    try:
        ms = json.load(open(os.path.join(repo_dir, "market_state.json")))
        TRUST = (ms.get("signal_score") or {}).get("by_type", {}) or {}
    except Exception:
        TRUST = {}

def trust_line(sig):
    d = TRUST.get(sig)
    if not d or not d.get("n"):
        return ""
    n = d["n"]; w = d["winrate"]
    wins = round(n * w / 100)
    return f"🎓 Đúng {w:.0f}% ({wins}/{n} • 30 ngày)"

# 🦈 TẦNG CÁ MẬP — Tom lệnh 15/10 (~14:00): xếp hạng tín hiệu cho dễ nhìn.
# 🦈🦈🦈 mạnh nhất (tiền lớn xác nhận) -> 🦈🦈 -> 🦈 bình thường.
TIER_MAP = {
    "UBS": ("🦈🦈🦈", "bounce"),       # bounce ≥8%
    "UB":  ("🦈🦈", "bounce"),        # bounce 5-8%
    "UR":  ("🦈", "urgent"),          # +4% trong ngày
    "UMF": ("🦈🦈", "money_flow"),    # dòng tiền vào
    "UCP": ("🦈🦈🦈", "capitulation"), # hoảng loạn + tay to đỡ
    "URV": ("🦈🦈🦈", "reversal"),     # đảo chiều xác nhận
    "UI":  ("🦈", None),              # vào vùng
}


# 💰 DÒNG TIỀN VÀO — Tom lệnh 15/10: script PRO phải bắt dòng tiền ngay lập tức.
# Volume hôm nay (annualized theo phần phiên đã trôi qua) so với trung bình 20 phiên.
# Chỉ quét mã đang có đà (bounce ≥3% / ngày ≥+2% / đỏ sâu đang ngóc) để kịp chu kỳ 5 phút.
def fetch_vol_ratio(ticker):
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1mo"
        req = Request(url, headers=UA)
        with urlopen(req, timeout=10) as r:
            res = json.load(r)["chart"]["result"][0]
        vols = [v for v in res["indicators"]["quote"][0]["volume"] if v]
        if len(vols) < 22:
            return ticker, None
        avg = sum(vols[-21:-1]) / 20
        today = vols[-1]
        n = now_pt()
        el = (n.hour * 60 + n.minute - 390) / 390  # 6:30 -> 13:00 PT
        el = max(0.1, min(el, 1.0))
        ratio = (today / el) / avg if avg else 0
        return ticker, round(ratio, 1)
    except Exception:
        return ticker, None


# =====================================================================
# VOLUME HIỆN ĐẠI (Tom lệnh 09/12 ~10:34-10:36 — Đòn Bẩy + Cổ Tức
# "còn thiếu hết"): dòng "💰 Dòng tiền: pace hôm nay X× TB20 (Y cp vs
# TB20 Z cp)" như khuôn Báu Vật/Club cho MỌI khối sec-leverage +
# sec-dividend. Dữ liệu: Yahoo chart 1mo (cùng nguồn fetch_vol_ratio)
# lấy cả volume hôm nay + TB20; cache file vol_cache.json 10 phút để
# pipeline 5 phút không fetch lại ~150 mã mỗi lượt.
_VOL_CACHE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "vol_cache.json")
_VOL_TTL = 600


def _fetch_vol_full(ticker):
    try:
        # range=3mo (sửa gốc 09/12 ~14:05): range=1mo chỉ còn 21 nến
        # quanh cụm nghỉ lễ Tạ Ơn -> cổng len<22 giết MỌI mã, thanh
        # volume biến mất diện rộng (Tom bắt lỗi ở mục radar: 6 mã
        # biotech mất thanh). 3mo ~64 nến, lấy đúng 21 nến cuối.
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
               f"{ticker}?interval=1d&range=3mo")
        req = Request(url, headers=UA)
        with urlopen(req, timeout=10) as r:
            res = json.load(r)["chart"]["result"][0]
        vols = [v for v in res["indicators"]["quote"][0]["volume"] if v]
        if len(vols) < 21:
            return ticker, None
        avg = sum(vols[-21:-1]) / 20
        today = vols[-1]
        n = now_pt()
        el = (n.hour * 60 + n.minute - 390) / 390
        el = max(0.1, min(el, 1.0))
        pace = (today / el) / avg if avg else 0
        return ticker, (round(pace, 2), int(today), int(avg))
    except Exception:
        return ticker, None


def _vol_data(tickers):
    """{ticker: (pace, vol_hôm_nay, TB20)} — cache 10 phút, fetch song
    song phần thiếu/hết hạn. Fail-soft: mã không có dữ liệu thì vắng
    khỏi dict (khối đó không gắn dòng — không bịa số)."""
    import time as _time
    want = [t for t in dict.fromkeys(tickers) if t]
    if not want:
        return {}
    try:
        cache = json.load(open(_VOL_CACHE_PATH))
    except Exception:
        cache = {}
    now_e = _time.time()
    out = {}
    need = []
    for t in want:
        c = cache.get(t)
        if c and now_e - c[3] < _VOL_TTL:
            out[t] = (c[0], c[1], c[2])
        else:
            need.append(t)
    if need:
        with ThreadPoolExecutor(max_workers=12) as ex:
            for t, d in ex.map(_fetch_vol_full, need):
                if d:
                    cache[t] = [d[0], d[1], d[2], now_e]
                    out[t] = d
        try:
            json.dump(cache, open(_VOL_CACHE_PATH, "w"))
        except Exception:
            pass
    return out


def _fmt_vol(v):
    try:
        v = float(v)
    except Exception:
        return "?"
    if v >= 1e6:
        return f"{v / 1e6:.2f}".replace(".", ",") + "tr"
    if v >= 1e3:
        return f"{v / 1e3:.0f}k"
    return f"{v:.0f}"


def _vol_line_html(t, vd, gold=False):
    """Dòng volume hiện đại 1 mã — CÙNG khuôn câu chữ Báu Vật/Club +
    THANH VOLUME TRỰC QUAN (Tom duyệt 09/12 ~10:39): mức đầy =
    pace/2,5× (đầy thanh ở 2,5×), PHÁT SÁNG XANH khi pace ≥1,5×,
    xám khi yên ắng; số pace dạng chữ nhỏ cạnh thanh.
    gold=True (Đòn Bẩy + Cổ Tức — Tom duyệt 09/12 ~11:51-11:54
    "bản hay hơn · theo phong cách hiện đại"): thanh PHÁT SÁNG
    VÀNG #f5c518 khi pace ≥1,5× (đúng chuẩn Club 23/24/Báu Vật),
    chữ cạnh thanh dạng "X,XX lần TB20"."""
    d = vd.get(t) if vd else None
    if not d:
        return ""
    pace, today, avg = d
    ps = f"{pace:.1f}".replace(".", ",")
    w = min(max(pace / 2.5, 0.0), 1.0) * 100
    hot = " hot" if pace >= 1.5 else ""
    gld = " gld" if gold else ""
    if gold:
        btxt = f'{pace:.2f} lần TB20'.replace(".", ",")
    else:
        btxt = f'pace {ps}× TB20'
    return (f'<div class="gemvol">💰 Dòng tiền: pace hôm nay {ps}× '
            f'TB20 ({_fmt_vol(today)} cp vs TB20 {_fmt_vol(avg)} cp)'
            f'</div>'
            f'<div class="gemvolbar"><div class="gemvolbar-track">'
            f'<div class="gemvolbar-fill{hot}{gld}" '
            f'style="width:{w:.0f}%">'
            f'</div></div><span class="gemvolbar-txt">{btxt}'
            f'</span></div>')


def _vbar_inline_html(t, vd, veh=False):
    """THANH VOLUME INLINE hiện đại (Tom duyệt 09/12 ~11:51-11:54):
    thanh ngang NHỎ gắn cạnh tên mã (dải TOP Đòn Bẩy) hoặc cạnh tên
    XE 2x trong dòng xe — dài theo pace (đầy ở 2,5× TB20), xám/tối
    khi yên ắng, PHÁT SÁNG VÀNG #f5c518 khi pace ≥1,5× = tiền lớn
    đang vào (nhìn màu là biết, khỏi đọc số). veh=True = bản nhỏ
    cho xe. Không có dữ liệu volume -> '' (ẩn thanh, không bịa số).
    """
    d = vd.get(t) if vd else None
    if not d:
        return ""
    pace = d[0]
    w = min(max(pace / 2.5, 0.0), 1.0) * 100
    hot = " hot" if pace >= 1.5 else ""
    ps = f"{pace:.2f}".replace(".", ",")
    cls = "vbar veh" if veh else "vbar"
    return (f'<span class="{cls}"><span class="vbar-tr">'
            f'<span class="vbar-fl{hot}" style="width:{w:.0f}%">'
            f'</span></span><span class="vbar-tx">💰 {ps}× '
            f'TB20</span></span>')


# =====================================================================
# CHIP NGÀY CHỐT QUYỀN CỔ TỨC (Tom duyệt 09/12 ~10:39): ngày ex-div
# SẮP TỚI đã XÁC MINH từ lịch cổ tức Nasdaq (api.calendar.dividends —
# nguồn công bố chính thức theo ngày, quét 62 ngày tới, cache theo
# NGÀY). Mã không có ngày chốt quyền sắp tới trong lịch -> KHÔNG chip
# (tuyệt đối không đoán/suy từ chu kỳ cũ).
_EXDIV_CACHE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "exdiv_cache.json")
_EXDIV_DAYS = 62


def _fetch_exdiv_window(tickers):
    """Quét lịch Nasdaq 62 ngày tới, trả {ticker: (iso_date, rate)}
    ngày chốt quyền GẦN NHẤT của mỗi mã trong tickers. Fail-soft."""
    import datetime as _dt
    want = set(tickers)
    out = {}
    today = _dt.datetime.now(PT).date()
    hdr = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 Chrome/120 Safari/537.36"),
           "Accept": "application/json, text/plain, */*",
           "Accept-Language": "en-US,en;q=0.9",
           "Origin": "https://www.nasdaq.com",
           "Referer": "https://www.nasdaq.com/market-activity/dividends"}
    for k in range(_EXDIV_DAYS + 1):
        day = today + _dt.timedelta(days=k)
        if day.weekday() >= 5:
            continue
        try:
            url = ("https://api.nasdaq.com/api/calendar/dividends"
                   f"?date={day.isoformat()}")
            req = Request(url, headers=hdr)
            with urlopen(req, timeout=12) as r:
                d = json.load(r)
            rows = (((d.get("data") or {}).get("calendar") or {})
                    .get("rows") or [])
        except Exception:
            continue
        for row in rows:
            sym = row.get("symbol")
            if sym in want and sym not in out:
                try:
                    rate = row.get("dividend_Rate")
                    out[sym] = (day.isoformat(),
                                float(rate) if rate else None)
                except Exception:
                    pass
        if len(out) >= len(want):
            break
    return out


def _exdiv_data(tickers):
    """{ticker: (iso_date, rate)} — cache theo ngày PT; hết ngày tự
    quét lại. Lỗi quét -> cache cũ trong ngày (nếu có), không bịa."""
    import datetime as _dt
    today_s = _dt.datetime.now(PT).strftime("%Y-%m-%d")
    try:
        cache = json.load(open(_EXDIV_CACHE_PATH))
    except Exception:
        cache = {}
    if cache.get("date") == today_s and isinstance(
            cache.get("map"), dict):
        return {t: tuple(v) for t, v in cache["map"].items()
                if t in tickers}
    m = _fetch_exdiv_window(tickers)
    if m:
        try:
            json.dump({"date": today_s, "map": m},
                      open(_EXDIV_CACHE_PATH, "w"))
        except Exception:
            pass
    return m


# =====================================================================
# 👑 TOP MÃ MẠNH NHẤT HÔM NAY (Tom duyệt 09/12 ~10:44): dải trên cùng
# bảng (sec-top, ngay trước Báu Vật) + huy hiệu 👑 trong các mục nhà.
# ĐIỂM MẠNH minh bạch: (a) RS = % ngày − % SPY/QQQ (lấy chỉ số mạnh
# hơn) ×4 (trần 12%) · (b) volume pace ×9 (trần 3×) · (c) điểm vùng:
# trong vùng +25 · sát vùng ≤2% +15. ĐIỀU KIỆN CỨNG: có vùng duyệt +
# giá trong/sát vùng + RS dương + chưa gãy cắt — mã chỉ nóng không
# vùng thì để mục HOT lo. Tối đa 5 mã. Cập nhật trong
# normalize_unified_blocks (mỗi lượt refresh; tính lại điểm khi file
# top_strength.json quá 4 phút) — KHÔNG job mới. 🔴 = dải THEO DÕI
# độ mạnh, ghi rõ không phải tín hiệu mua.
_TOP_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "top_strength.json")
_TOP_TICKERS = set()


def _top_tickers():
    """Set mã đang ở TOP — đọc file đã lưu (tươi ≤25 phút) cho các
    renderer ngoài process (boom/preboom/lev), fallback biến nhớ."""
    import time as _tm
    try:
        d = json.load(open(_TOP_PATH))
        if _tm.time() - float(d.get("epoch", 0)) <= 1500:
            return set(d.get("tickers", []))
    except Exception:
        pass
    return set(_TOP_TICKERS)


def _compute_top_strength(prices, zones):
    """Tính TOP 5 + ghi top_strength.json. Trả list rows."""
    import time as _tm
    spy = prices.get("SPY") or (None, 0.0)
    qqq = prices.get("QQQ") or (None, 0.0)
    bench = max(float(spy[1] or 0.0), float(qqq[1] or 0.0))
    cands = []
    for t, z in zones.items():
        if t.startswith("_") or not isinstance(z, dict):
            continue
        if not z.get("entry") or not z.get("cut"):
            continue
        pv = prices.get(t)
        if not pv or not pv[0] or pv[1] is None:
            continue
        try:
            px, pct = float(pv[0]), float(pv[1])
            lo, hi = float(z["entry"][0]), float(z["entry"][1])
            cut = float(z["cut"])
        except Exception:
            continue
        if px <= cut:
            continue
        if lo <= px <= hi:
            zpts, zlab = 25, "trong vùng duyệt"
        elif px < lo and (lo - px) / lo <= 0.02:
            zpts, zlab = 15, "sát vùng (dưới ≤2%)"
        elif px > hi and (px - hi) / hi <= 0.02:
            zpts, zlab = 15, "sát vùng (trên ≤2%)"
        else:
            continue
        rs = pct - bench
        if rs <= 0:
            continue
        cands.append({"t": t, "px": px, "pct": pct, "rs": rs,
                      "zpts": zpts, "zlab": zlab, "z": z})
    cands.sort(key=lambda r: -r["rs"])
    try:
        vd = _vol_data([c["t"] for c in cands[:30]])
    except Exception:
        vd = {}
    for c in cands:
        d = vd.get(c["t"])
        c["pace"] = d[0] if d else 0.0
        c["score"] = round(min(c["rs"], 12.0) * 4.0
                           + min(c["pace"], 3.0) * 9.0 + c["zpts"], 1)
    cands.sort(key=lambda r: -r["score"])
    top = cands[:5]
    global _TOP_TICKERS
    _TOP_TICKERS = {c["t"] for c in top}
    try:
        json.dump({"epoch": _tm.time(),
                   "ts": now_pt().strftime("%H:%M PT %d/%m"),
                   "bench": bench,
                   "tickers": [c["t"] for c in top],
                   "rows": [{k: c[k] for k in
                             ("t", "score", "rs", "pace", "zlab")}
                            for c in top]},
                  open(_TOP_PATH, "w"))
    except Exception:
        pass
    return top


def _top_rows_cached(prices, zones):
    """Rows TOP cho lượt này: file quá 4 phút -> tính lại; còn tươi
    -> dùng rows đã lưu (điểm ≤4 phút tuổi, giá lấy tươi khi dựng)."""
    import time as _tm
    try:
        d = json.load(open(_TOP_PATH))
        if _tm.time() - float(d.get("epoch", 0)) <= 240:
            global _TOP_TICKERS
            _TOP_TICKERS = set(d.get("tickers", []))
            return d.get("rows", []), d.get("bench", 0.0)
    except Exception:
        pass
    top = _compute_top_strength(prices, zones)
    spy = prices.get("SPY") or (None, 0.0)
    qqq = prices.get("QQQ") or (None, 0.0)
    bench = max(float(spy[1] or 0.0), float(qqq[1] or 0.0))
    return ([{k: c[k] for k in ("t", "score", "rs", "pace", "zlab")}
             for c in top], bench)


def _build_top_strip(rows, bench, prices, zones):
    """Dựng dải sec-top (marker TOP-AUTO) từ rows + giá tươi."""
    regime = ""
    try:
        regime = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "regime_state.json"))).get("regime", "")
    except Exception:
        regime = ""
    stamp = now_pt().strftime("%H:%M PT %d/%m")
    note = (f"🏆 Điểm mạnh = RS (% ngày − SPY/QQQ {bench:+.1f}%) ×4 "
            f"+ pace volume ×9 + điểm vùng (trong vùng +25 · sát "
            f"≤2% +15) · chỉ mã có vùng duyệt + RS dương · cập nhật "
            f"{stamp}")
    if regime == "RED":
        note += (" · 🔴 PHÒNG THỦ: dải THEO DÕI độ mạnh — KHÔNG "
                 "phải tín hiệu mua")
    parts = ['<!-- TOP-AUTO --><div class="sec" id="sec-top">',
             "<h2>👑 TOP MÃ MẠNH NHẤT HÔM NAY</h2>",
             f'<div class="gemstatus">{note}</div>']
    if not rows:
        parts.append(
            '<div class="alert">Chưa có mã nào đạt chuẩn TOP (vùng '
            'duyệt + trong/sát vùng + mạnh hơn SPY/QQQ) — giữ chuẩn, '
            'không nới điểm để lấp dải.</div>')
    try:
        vd = _vol_data([r["t"] for r in rows])
    except Exception:
        vd = {}
    for i, r in enumerate(rows, 1):
        t = r["t"]
        z = zones.get(t)
        pv = prices.get(t)
        if not z or not pv or not pv[0]:
            continue
        px = float(pv[0])
        st = _zone_state_of(z, px)
        cls, txt = _zone_chip_text(t, px, st, z)
        hdr = (f'<div class="zchip {cls}" data-achip="{t}">'
               f'👑 #{i} {txt}</div>')
        pills = _zone_pills_z(z, px, name_chip=_name_chip_gold(t))
        bar = _pos_bar_html(z, px, prev=_prev_close(
            px, pv[1] if len(pv) > 1 else None))
        vl = _vol_line_html(t, vd, gold=True)
        cert = (f'<div class="gemcert">🏆 Điểm mạnh {r["score"]}/100'
                f' — RS {r["rs"]:+.1f}% vs SPY/QQQ · pace '
                f'{r["pace"]:.1f}× TB20 · {r["zlab"]} '
                f'+{25 if r["zlab"].startswith("trong") else 15}đ'
                f'</div>').replace(".", ",")
        parts.append(f'<div class="alert gemblock">{hdr}{pills}{bar}'
                     f'{vl}{cert}</div>')
    parts.append("</div><!-- /TOP-AUTO -->")
    return "".join(parts)


def _splice_top_strip(h, strip):
    """Thay dải TOP cũ hoặc chèn mới ngay trước sec-bauvat.

    VÁ GỐC 10/12 (Tom báo mục trùng 2-3 lần): bản đầu tiên mất marker
    MỞ <!-- TOP-AUTO --> (chỉ còn marker ĐÓNG nằm TRƯỚC marker mở của
    bản kế tiếp) nên điều kiện e > s luôn sai -> mỗi lượt refresh lại
    CHÈN THÊM 1 dải sec-top mới trước sec-bauvat, tích lũy 16 bản
    (03:20 -> 06:23 PT 10/12). Nay: gỡ MỌI vùng TOP-AUTO + MỌI section
    sec-top mồ côi (cân bằng div) + marker lẻ, rồi chèn đúng 1 bản.
    Idempotent: chạy lại trên bản đã sạch vẫn ra đúng 1 dải."""
    # 1) Gỡ mọi cặp marker TOP-AUTO ... /TOP-AUTO (kể cả nhiều cặp).
    while True:
        s = h.find("<!-- TOP-AUTO -->")
        if s == -1:
            break
        e = h.find("<!-- /TOP-AUTO -->", s)
        if e == -1:
            h = h[:s] + h[s + len("<!-- TOP-AUTO -->"):]
            break
        h = h[:s] + h[e + len("<!-- /TOP-AUTO -->"):]
    # 2) Gỡ mọi section sec-top còn sót (bản mồ côi mất marker mở) —
    #    chỉ gỡ khi span cân bằng div, không bao giờ cắt tràn.
    while True:
        m = re.search(r'<div class="sec" id="sec-top"[^>]*>', h)
        if not m:
            break
        en = _levcomp_balanced_end(h, m.start())
        if en is None:
            break
        h = h[:m.start()] + h[en:]
    # 3) Marker đóng lẻ còn sót.
    h = h.replace("<!-- /TOP-AUTO -->", "")
    anchor = h.find('<div class="sec" id="sec-bauvat">')
    if anchor == -1:
        anchor = h.find('<div class="sec" id="sec-special">')
    if anchor == -1:
        return h
    return h[:anchor] + strip + "\n" + h[anchor:]


def _exdiv_chip_html(t, px, xd):
    """Chip chốt quyền — CHỈ khi có ngày đã xác minh trong 62 ngày
    tới. 'còn X ngày' tính theo ngày PT hôm nay."""
    import datetime as _dt
    d = xd.get(t) if xd else None
    if not d:
        return ""
    try:
        iso, rate = d
        day = _dt.date.fromisoformat(iso)
        left = (day - _dt.datetime.now(PT).date()).days
        if left < 0 or left > _EXDIV_DAYS:
            return ""
        when = ("HÔM NAY" if left == 0 else
                f"còn {left} ngày")
        txt = (f"📅 Chốt quyền {when} — {day.strftime('%d/%m')}")
        if rate:
            _rs = f"{rate:.4f}".replace(".", ",").rstrip("0")
            if _rs.endswith(","):
                _rs += "00"
            txt += f" · cổ tức ${_rs}/cp"
            if px:
                y = rate / float(px) * 100
                txt += (f" · ~{y:.2f}% kỳ này".replace(".", ","))
        # Tom duyệt 09/12 12:02: còn ≤7 ngày -> chip PHÁT SÁNG VÀNG.
        _cls = "gemexdiv hot" if left <= 7 else "gemexdiv"
        return f'<div class="{_cls}">{txt}</div>'
    except Exception:
        return ""


def detect_money_flow(prices, daylows, repo_dir=None):
    """Trả về [(ticker, vol_x, bounce_%, day_%, price)] cho mã vol ≥2x TB đang có đà."""
    cands = []
    for t, (px, pc) in prices.items():
        low = daylows.get(t)
        b = (px - low) / low * 100 if low else 0
        if b >= 3.0 or pc >= 2.0 or (pc <= -4.0 and b >= 1.5):
            cands.append(t)
    cands = cands[:25]
    flows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for t, r in ex.map(fetch_vol_ratio, cands):
            if r and r >= 2.0:
                px, pc = prices[t]
                low = daylows.get(t, 0)
                b = (px - low) / low * 100 if low else 0
                flows.append((t, r, b, pc, px))
                if repo_dir:
                    journal_signal(repo_dir, "money_flow", t, px, f"vol {r}x, bounce +{b:.1f}%")
    flows.sort(key=lambda x: x[1], reverse=True)
    return flows


# 🚨 TÍN HIỆU KHẨN — Tom lệnh 15/10: "phải có tín hiệu chớp nháy khẩn, cho mọi người kiếm tiền".
# Chỉ signal mạnh nhất mới lên đây: bounce ≥5% từ đáy / tăng ≥4% trong ngày /
# vào vùng mới. Tối đa 3, dedup theo ngày — tránh chớp loạn gây nhiễu.
# PRO 15/10: thêm tầng 🔥 BOUNCE MẠNH (≥8% từ đáy) + 💰 DÒNG TIỀN VÀO (vol ≥2.5x).
URGENT_MAX = 3


def refresh_urgent(h, prices, daylows, events, repo_dir, flows=None, caps=None, revs=None, regime=None):
    date_s = now_pt().strftime("%d/%m")
    # 🧭 LUẬT CHẾ ĐỘ (Tom duyệt 23/10): 🔴 PHÒNG THỦ = TẮT toàn bộ alert mua
    # mới (bounce/capitulation/đảo chiều/dòng tiền/vào vùng đều là tín hiệu
    # mua) — chỉ chèn 1 thông báo phòng thủ mỗi ngày. Tín hiệu vẫn được
    # journal ở tầng detect (chấm điểm chạy tiếp, không gián đoạn số liệu).
    # Cảnh báo GÃY CẮT đi qua add_signals, KHÔNG qua hàm này -> không bị tắt.
    if regime == "RED":
        mark = f"<!-- URG-DEF-{date_s} -->"
        if mark in h:
            return h, "khẩn: 🔴 PHÒNG THỦ — tắt signal mua (đã có thông báo)"
        note = (f'{mark}<div class="alert urgent" data-ts="{now_pt().isoformat(timespec="seconds")}">'
                f'<b>🔴 CHẾ ĐỘ PHÒNG THỦ — HỆ THỐNG ĐÃ TẮT TÍN HIỆU MUA MỚI</b> — '
                f'SPY/QQQ đều dưới MA50, trend đang rơi. Chỉ quản trị vị thế theo cắt cứng, '
                f'canh vùng gom sâu Sổ 1, chờ xác nhận đảo chiều. Bounce/capitulation hôm nay chỉ là tham khảo.<br>'
                f'<span class="t">🧭 Luật Chế Độ • {date_s} • tín hiệu mua bật lại khi SPY/QQQ đòi lại MA20</span></div>\n')
        h2, c1 = re.subn(r'(<div id="urgentBox">)<div class="note">Chưa có tín hiệu khẩn.*?</div>',
                         r"\g<1>" + note, h, count=1, flags=re.S)
        if c1:
            return h2, "khẩn: 🔴 PHÒNG THỦ — đã chèn thông báo tắt signal mua"
        h2, c2 = re.subn(r'(<div id="urgentBox">)', r"\g<1>" + note, h, count=1)
        if c2:
            return h2, "khẩn: 🔴 PHÒNG THỦ — đã chèn thông báo tắt signal mua"
        return h, "khẩn: thiếu #urgentBox (phòng thủ)"
    # 19/10: mã trong _excluded (Tom xóa khỏi bảng) không được tạo alert khẩn
    try:
        excluded_u = set(json.load(open(os.path.join(repo_dir, "zones.json"))).get("_excluded", []))
    except Exception:
        excluded_u = set()
    cands = []  # (key, ticker, html)
    # 😱→🛒 CAPITULATION — hoảng loạn + tay to đỡ = lúc gom (Buffett) — ƯU TIÊN RENDER CAO NHẤT (🎯 BOTTOM SIGNAL, lệnh Tom 15/10)
    for t, pc, r, b, px in caps or []:
        if t in excluded_u:
            continue
        cands.append((f"UCP{t}", t,
                      f"😱→🛒 <b>{t} HOẢNG LOẠN {pc:+.1f}%, vol {r}x</b> — đã ngóc +{b:.1f}% từ đáy, tay to đang đỡ, canh gom"))
    # 🔄 ĐẢO CHIỀU XÁC NHẬN — trigger bắt đáy: rớt sâu + hồi mạnh + volume — ƯU TIÊN RENDER CAO NHẤT (🎯 BOTTOM SIGNAL, lệnh Tom 15/10)
    for t, low_pc, b, r, px, pc in revs or []:
        if t in excluded_u:
            continue
        cands.append((f"URV{t}", t,
                      f"🔄 <b>{t} ĐẢO CHIỀU XÁC NHẬN</b> — đáy {low_pc:+.1f}%, hồi +{b:.1f}%, vol {r}x. Bắt đáy có tay to đỡ"))
    for t, (px, pc) in prices.items():
        if t in excluded_u:
            continue
        low = daylows.get(t)
        b = (px - low) / low * 100 if low else 0
        if b >= 8.0:
            cands.append((f"UBS{t}", t,
                          f"🔥 <b>{t} BOUNCE MẠNH +{b:.1f}% từ đáy ngày</b> — tiền vào cực mạnh, canh đà"))
        elif b >= 5.0:
            cands.append((f"UB{t}", t,
                          f"🚨 <b>{t} bounce +{b:.1f}% từ đáy ngày</b> — tiền vào mạnh, canh đà"))
        elif pc >= 4.0:
            cands.append((f"UR{t}", t,
                          f"🚨 <b>{t} +{pc:.1f}% trong ngày</b> — đang chạy, canh vùng chốt"))
    # 💰 DÒNG TIỀN VÀO — vol ≥2.5x + đang bounce → tiền thật, ưu tiên khẩn
    for t, r, b, pc, px in flows or []:
        if t in excluded_u:
            continue
        if r >= 2.5 and b >= 3.0:
            cands.append((f"UMF{t}", t,
                          f"💰 <b>{t} DÒNG TIỀN VÀO</b> — vol {r}x TB, bounce +{b:.1f}% từ đáy"))
    for ev in events or []:
        t, _prev, st, px, _pc = ev[0], ev[1], ev[2], ev[3], ev[4]
        if t in excluded_u:
            continue
        if st == "IN":
            cands.append((f"UI{t}", t,
                          f"🚨 <b>{t} VÀO VÙNG</b> — ${px:,.2f}, vùng giá rẻ/đẹp"))
    # dedup + giới hạn
    fresh = []
    seen = set()
    for key, t, html in cands:
        mark = f"<!-- URG-{key}-{date_s} -->"
        if mark in h or key in seen:
            continue
        seen.add(key)
        fresh.append((mark, key, t, html))
        if len(fresh) >= URGENT_MAX:
            break
    if not fresh:
        return h, "khẩn: không có signal mới (giữ alert cũ)"
    for mark, key, t, html in fresh:
        px = prices.get(t, (0, 0))[0]
        journal_signal(repo_dir, "urgent", t, px, html[:60])
    ts_now = now_pt().isoformat(timespec="seconds")
    def tier_of(key):
        for pre in ("UBS", "UMF", "UCP", "URV", "UB", "UR", "UI"):
            if key.startswith(pre):
                return TIER_MAP[pre]
        return ("🦈", None)
    def build_alert(mark, key, t, html):
        # 🦈 tầng + 🎓 điểm tin cậy + ⏱️ độ tươi (JS tự cập nhật "cách đây X phút")
        # + data-ticker/data-sig-px cho máy đo "còn kịp" và 3 tính năng cá mập x3
        tier, sig = tier_of(key)
        trust = trust_line(sig) if sig else ""
        trust_html = f'<br><span class="trust">{trust}</span>' if trust else ""
        sig_px = prices.get(t, (0, 0))[0]
        return (
            f'{mark}<div class="alert urgent" data-ticker="{t}" data-sig-px="{sig_px:.2f}" data-ts="{ts_now}"><b>{tier} {html}</b><br>'
            f'<span class="t">🦈 Cá mập • {date_s} <span class="fresh"></span> • tiền lớn đang chạy • chỉ tham khảo</span>'
            f'{trust_html}</div>\n')
    new_alerts = "".join(build_alert(mark, key, t, html) for mark, key, t, html in fresh)
    # box đang là note trống -> thay note; đã có alert -> prepend, giữ alert cũ
    h2, c1 = re.subn(r'(<div id="urgentBox">)<div class="note">Chưa có tín hiệu khẩn.*?</div>',
                     r"\g<1>" + new_alerts, h, count=1, flags=re.S)
    if c1:
        h = h2
    else:
        h, c2 = re.subn(r'(<div id="urgentBox">)', r"\g<1>" + new_alerts,
                        h, count=1)
        if not c2:
            return h, "khẩn: thiếu #urgentBox"
    names = ", ".join(t for _, _, t, _ in fresh)
    return h, f"khẩn mới: {names}"


# 🔥 CÒI REBOUND TOÀN MARKET — Tom lệnh 15/10: "khi tất cả các mã và các sector
# có tín hiệu rebounce mạnh, phải báo khẩn nhanh, kiếm tiền".
# Điều kiện: bounce lan rộng (≥8 mã hồi ≥3% từ đáy ngày) + đa số sector xanh (≥8/13).
# Quét toàn vũ trụ 115+ mã (không chỉ 51 mã bảng). Báo KHẨN ngay vào #urgentBox,
# kèm top mã dẫn đầu để hành động. Watermark: chỉ báo lại khi số bounce tăng ≥3
# hoặc sang ngày mới — tránh chớp loạn.
def broad_rebound_klaxon(h, prices, daylows, sec_prices, repo_dir):
    date_s = now_pt().strftime("%d/%m")
    today = now_pt().strftime("%Y-%m-%d")
    bouncing = []
    prepping = []
    for t, (px, pc) in prices.items():
        low = daylows.get(t)
        if not (low and low > 0):
            continue
        b = (px - low) / low * 100
        if b >= 3.0:
            bouncing.append((t, b))
        elif pc <= -4.0 and b >= 1.5:
            prepping.append((t, b))
    bouncing.sort(key=lambda x: x[1], reverse=True)
    n_green = 0
    for _lbl, etf in SECTOR_CARDS:
        pc = sec_prices.get(etf, (0, 0))[1]
        if isinstance(pc, (int, float)) and pc > 0:
            n_green += 1
    n_b = len(bouncing)
    broad = (n_b >= 8 and n_green >= 8) or (n_b + len(prepping) >= 14 and n_green >= 8)
    if not broad:
        return h, f"rebound rộng: chưa đạt ({n_b} bounce, {n_green}/13 sector xanh)"
    sp = os.path.join(repo_dir, "broad_rebound.json")
    prev = {}
    try:
        if os.path.exists(sp):
            prev = json.load(open(sp, encoding="utf-8"))
    except Exception:
        prev = {}
    if prev.get("date") == today and n_b < prev.get("n_bounce", 0) + 3:
        return h, f"rebound rộng: đã báo hôm nay ({n_b} bounce)"
    leaders = ", ".join(f"{t} +{b:.1f}%" for t, b in bouncing[:5])
    html = (f"🔥 <b>REBOUND TOÀN MARKET</b> — {n_b} mã đang bounce ≥3% từ đáy, "
            f"{n_green}/13 sector xanh. Dẫn đầu: {leaders}. "
            f"Tiền đang chạy — canh đà, chỉ tham khảo kỹ thuật")
    mark = f"<!-- URG-BROAD-{today} -->"
    if mark in h:
        return h, "rebound rộng: đã có trên bảng"
    journal_signal(repo_dir, "broad_rebound", "MARKET", 0,
                   f"{n_b} bounce, {n_green}/13 xanh")
    new_alert = (f'{mark}<div class="alert urgent"><b>{html}</b><br>'
                 f'<span class="t">Còi rebound toàn market • {date_s} • '
                 f'chớp nhanh, tiền đang chạy • chỉ tham khảo</span></div>\n')
    h2, c1 = re.subn(r'(<div id="urgentBox">)<div class="note">Chưa có tín hiệu khẩn.*?</div>',
                     r"\g<1>" + new_alert, h, count=1, flags=re.S)
    if c1:
        h = h2
    else:
        h, c2 = re.subn(r'(<div id="urgentBox">)', r"\g<1>" + new_alert,
                        h, count=1)
        if not c2:
            return h, "rebound rộng: thiếu #urgentBox"
    json.dump({"date": today, "n_bounce": n_b, "n_green": n_green,
               "time": now_pt().isoformat()}, open(sp, "w"))
    return h, f"🔥 REBOUND TOÀN MARKET: {n_b} bounce, {n_green}/13 sector xanh"


# 🔄 ĐANG BOUNCE — Tom lệnh 15/10: "market rebound mạnh, phải bắt kịp signal".
# Hai tầng: ĐANG BOUNCE (hồi ≥3% từ đáy ngày, đã xác nhận) và CHUẨN BỊ BOUNCE
# (đỏ sâu ≥4% trong ngày + đã ngóc ≥1.5% từ đáy — tín hiệu sớm, KHÔNG phải dự đoán chắc chắn).
def refresh_bounce(h, prices, daylows, repo_dir=None, journal=True):
    bouncing, watching = [], []
    for t, (px, pc) in prices.items():
        low = daylows.get(t)
        if not (low and low > 0):
            continue
        b = (px - low) / low * 100
        if b >= 3.0:
            bouncing.append((t, b, px))
        elif pc <= -4.0 and b >= 1.5:
            watching.append((t, b, pc, px))
    bouncing.sort(key=lambda x: x[1], reverse=True)
    watching.sort(key=lambda x: x[1], reverse=True)
    top_b, top_w = bouncing[:4], watching[:4]
    parts = []
    if top_b:
        parts.append("<br>".join(f"🔄 {t} +{b:.1f}% từ đáy" for t, b, _ in top_b))
    if top_w:
        parts.append("<br>".join(f"🔶 {t} ngóc +{b:.1f}% từ đáy (hôm nay {pc:+.1f}%)"
                                 for t, b, pc, _ in top_w))
    body = "<br>".join(parts) if parts else "Chưa có mã hồi ≥3% từ đáy ngày"
    names = ", ".join(t for t, _, _ in top_b) or "chưa có"
    watch_names = ", ".join(t for t, _, _, _ in top_w) or "không"
    # 📓 ghi signal MỚI vào journal để học (so với trạng thái lượt trước)
    if journal and repo_dir:
        try:
            sp = os.path.join(repo_dir, "bounce_state.json")
            prev = {}
            if os.path.exists(sp):
                prev = json.load(open(sp, encoding="utf-8"))
            cur = {"b": [t for t, _, _ in bouncing], "w": [t for t, _, _, _ in watching]}
            for t, b, px in bouncing:
                if t not in prev.get("b", []) and t not in prev.get("w", []):
                    journal_signal(repo_dir, "bounce", t, px, f"+{b:.1f}% từ đáy")
            for t, b, pc, px in watching:
                if t not in prev.get("b", []) and t not in prev.get("w", []):
                    journal_signal(repo_dir, "bounce_watch", t, px,
                                   f"ngóc +{b:.1f}%, ngày {pc:+.1f}%")
            json.dump(cur, open(sp, "w", encoding="utf-8"))
        except Exception as e:
            print(f"  ! bounce journal: {e}", file=sys.stderr)
    card = (f'<div class="card" style="border-color:#8a6d1f">'
            f'<div class="lbl">🔄 BOUNCE / CHUẨN BỊ</div>'
            f'<div class="val up" style="font-size:14px;line-height:1.9">{body}</div></div>')
    anchor = "⚡ NHỊP THỊ TRƯỜNG"
    i = h.find(anchor)
    if i == -1:
        return h, "skip (không thấy NHỊP)"
    j = h.find('<div class="note">', i)
    if j == -1:
        return h, "skip (không thấy note)"
    sec = h[i:j]
    # dọn card bounce cũ (nếu có) để không trùng khi chạy lại
    sec = re.sub(r'<div class="card" style="border-color:#8a6d1f">.*?</div></div>',
                 '', sec, count=1, flags=re.S)
    # grid 3 cột (idempotent)
    sec = re.sub(r'grid-template-columns:1fr 1fr( 1fr)?',
                 'grid-template-columns:1fr 1fr 1fr', sec, count=1)
    # chèn card bounce mới sau card LẠNH NHẤT
    sec2, c2 = re.subn(
        r'(❄️ LẠNH NHẤT</div><div class="val down" style="font-size:14px;line-height:1.9">'
        r'.*?</div></div>)',
        r"\g<1>" + card, sec, count=1, flags=re.S)
    if c2 == 1:
        h = h[:i] + sec2 + h[j:]
        return h, f"bounce: {names} | chuẩn bị: {watch_names}"
    return h, "thiếu pattern card LẠNH"


# 📓 NHẬT KÝ SIGNAL — Tom lệnh 15/10: script phải HỌC, biết signal nào ăn tiền.
# Mỗi signal mới được ghi {thời điểm, mã, loại, giá}; cuối phiên signal_score.py
# chấm điểm (giá đóng cửa vs giá lúc báo) -> bảng điểm theo loại signal.
def journal_signal(repo_dir, sig_type, ticker, price, extra=""):
    try:
        p = os.path.join(repo_dir, "signal_journal.jsonl")
        rec = {"ts": now_pt().isoformat(), "date": now_pt().strftime("%Y-%m-%d"),
               "type": sig_type, "ticker": ticker,
               "price": round(float(price), 2), "extra": extra}
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception as e:
        print(f"  ! journal: {e}", file=sys.stderr)


# DÒNG TIỀN SECTOR — Tom lệnh 14/10: "tự động gắn cron cho tất cả sectors và nguồn tiền đi đâu".
# Mỗi lượt 5 phút lấy % của 6 ETF đại diện, xếp hạng lại BẢN ĐỒ SECTOR.
SECTOR_CARDS = [
    ("💾 Chip / Memory", "SOXX"),
    ("🛢️ Năng lượng", "XLE"),
    ("🏦 Ngân hàng", "XLF"),
    ("💻 Big Tech", "XLK"),
    ("🚀 Hàng không / Quốc phòng", "ITA"),
    ("💊 Dược / Healthcare", "XLV"),
    ("🛒 Tiêu dùng thiết yếu", "XLP"),
    ("🎯 Tiêu dùng không thiết yếu", "XLY"),
    ("🏭 Công nghiệp", "XLI"),
    ("⛏️ Vật liệu", "XLB"),
    ("💡 Tiện ích", "XLU"),
    ("🏠 Bất động sản", "XLRE"),
    ("📡 Viễn thông", "XLC"),
]


def refresh_sectors(h, sec_prices):
    """Làm tươi 🗺️ BẢN ĐỒ SECTOR mỗi lượt — tiền đang chạy đi đâu."""
    got = {etf: pc for etf, (px, pc) in sec_prices.items()
           if isinstance(pc, (int, float))}
    if len(got) < 4:
        return h, "skip (thiếu ETF)"
    date_s = now_pt().strftime("%d/%m")
    h, c0 = re.subn(r"🗺️ BẢN ĐỒ SECTOR — tiền đang chạy đi đâu \(\d{2}/\d{2}\)",
                    f"🗺️ BẢN ĐỒ SECTOR — tiền đang chạy đi đâu ({date_s})", h, count=1)
    n = c0
    for label, etf in SECTOR_CARDS:
        pc = got.get(etf)
        if pc is None:
            continue
        cls = "up" if pc > 0.3 else "down" if pc < -0.3 else "flat"
        border = ("#2c7a4b" if pc > 0.3 else "#7a2c2c" if pc < -0.3 else "#444")
        val = f"{etf} {fmt_pct(pc)}"
        # thay nội dung val + class + màu viền của đúng card này
        pat = (r'(<div class="card" style="border-color:#[0-9a-f]{6}"><div class="lbl">'
               + re.escape(label) + r'</div><div class="val )(down|up|flat)(" style="font-size:14px">).*?(</div>)')
        h2, c = re.subn(pat, r"\g<1>" + cls + r"\g<3>" + val + r"\g<4>", h, count=1, flags=re.S)
        if c == 0:  # card không có border-color (flat)
            pat2 = (r'(<div class="card"><div class="lbl">' + re.escape(label)
                    + r'</div><div class="val )(down|up|flat)(" style="font-size:14px">).*?(</div>)')
            h2, c = re.subn(pat2, r"\g<1>" + cls + r"\g<3>" + val + r"\g<4>", h, count=1, flags=re.S)
            if c:
                h2 = h2.replace(f'<div class="card"><div class="lbl">{label}</div>',
                                f'<div class="card" style="border-color:{border}"><div class="lbl">{label}</div>', 1)
        else:
            h2 = re.sub(r'(<div class="card" style="border-color:)[0-9a-f#]{7}("><div class="lbl">'
                        + re.escape(label) + r'</div>)',
                        r"\g<1>" + border + r"\g<2>", h2, count=1)
        h, n2 = h2, c
        n += n2
    # note dòng tiền dưới cùng
    ranked = sorted(got.items(), key=lambda x: x[1], reverse=True)
    best, best_pc = ranked[0]
    worst, worst_pc = ranked[-1]
    lbl_best = next((l for l, e in SECTOR_CARDS if e == best), best)
    lbl_worst = next((l for l, e in SECTOR_CARDS if e == worst), worst)
    note = (f"Tiền đang chạy: mạnh nhất {lbl_best} ({fmt_pct(best_pc)}), "
            f"yếu nhất {lbl_worst} ({fmt_pct(worst_pc)}). "
            f"Tự xếp hạng mỗi 5 phút từ ETF cùng ngày (Yahoo).")
    h, c1 = re.subn(r'(🗺️ BẢN ĐỒ SECTOR — tiền đang chạy đi đâu \(\d{2}/\d{2}\).*?</div>\s*<div class="note">).*?(</div>)',
                    r"\g<1>" + note + r"\g<2>", h, count=1, flags=re.S)
    return h, f"{n} card, mạnh nhất {best} {fmt_pct(best_pc)}"


FUTURES_IDX = ["ES=F", "NQ=F", "YM=F"]


def fetch_futures_pct():
    """% thay đổi futures chỉ số (ES/NQ/YM) so với đóng cửa phiên trước.
    Đóng cửa trước lấy từ nến NGÀY đã hoàn tất gần nhất: nếu nến cuối là phiên
    hôm nay (giờ ET) thì prev = close[-2], không thì close[-1]. TUYỆT ĐỐI
    không dùng meta chartPreviousClose — futures bị stale lùi 1 ngày
    (verify 22/10: meta ghi 7734.5 = đóng 19/10 trong khi đóng thật 21/10
    là 7800.25 → % sai lệch hẳn). Giá hiện tại = meta regularMarketPrice
    (futures chạy gần 24h nên luôn tươi)."""
    out = {}
    et = ZoneInfo("America/New_York")
    today_et = datetime.now(et).date()
    for t in FUTURES_IDX:
        try:
            url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
                   + t.replace("=", "%3D") + "?interval=1d&range=5d")
            req = Request(url, headers=UA)
            with urlopen(req, timeout=10) as r:
                d = json.load(r)["chart"]["result"][0]
            closes = [c for c in d["indicators"]["quote"][0]["close"] if c]
            price = float(d["meta"]["regularMarketPrice"])
            last_day = datetime.fromtimestamp(d["timestamp"][-1], et).date()
            if last_day == today_et and len(closes) >= 2:
                prev = closes[-2]
            else:
                prev = closes[-1]
            out[t] = round((price - prev) / prev * 100, 2)
        except Exception as e:
            print(f"  ! futures {t}: {e}", file=sys.stderr)
    return out


def fetch_pm_prices(tickers):
    """Giá premarket-aware: giá = nến 1m prepost gần nhất (fallback
    regularMarketPrice), % so với đóng cửa phiên trước lấy từ nến NGÀY đã
    hoàn tất (close[-2] nếu nến cuối là hôm nay ET) — không dùng meta
    chartPreviousClose (stale). Trả {ticker: (giá, %)} giống fetch_one.
    Dùng cho các khối 'sống' ngoài giờ phiên (FOCUS cá mập) — sửa lỗi
    22/10: ngoài giờ, fetch_one trả đóng cửa hôm trước nên trạng thái vùng
    trên bảng sai hẳn so với premarket thật."""
    # 26/11/2026 — VÁ GỐC NGÀY LỄ: không có phiên premarket; nến 1m
    # prepost của Yahoo trả giá phiên QUA ĐÊM (SPY $720,43 thay vì đóng
    # $716,70 · QQQ $636,62 thay vì $633,93 · MU $615,26 thay vì $601,25)
    # → mọi khối dùng fetch_pm_prices (chips LITE, FOCUS, steelnet, xe,
    # prices.json qua yahoo_live.py) đều nhiễm giá qua đêm, chip vùng
    # hiện sai cả trạng thái cắt (SPY $720,43 trên cắt $720 trong khi đóng
    # $716,70 đã dưới cắt). Ngày lễ = trả giá đóng nến ngày như
    # fetch_close_map (cùng shape {ticker: (giá, %)}). Danh sách lễ đồng
    # bộ gap_scan.py + bounce_radar.py + quick_refresh.py main() +
    # trigger_watch.py + price_pump.py + ma20_reclaim_watch.py.
    _HOL_PM = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
               "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
               "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d") in _HOL_PM:
        return {t: v for t, v in fetch_close_map(tickers).items() if v}
    et = ZoneInfo("America/New_York")
    today_et = datetime.now(et).date()

    def one(t):
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{t}?interval=1d&range=5d"
            with urlopen(Request(url, headers=UA), timeout=10) as r:
                d = json.load(r)["chart"]["result"][0]
            closes = [c for c in d["indicators"]["quote"][0]["close"] if c]
            last_day = datetime.fromtimestamp(d["timestamp"][-1], et).date()
            # VÁ GỐC 23/12 (kiểm số 13:45): prev phải theo NGÀY nến.
            # closes đã lọc null nên closes[-2] lùi qua nến 22/12 null
            # về 21/12 -> % AH/premarket sai dấu hàng loạt. Prev đúng =
            # đóng cửa ngày giao dịch liền trước hôm nay; nến ngày đó
            # null/thiếu -> khôi phục từ print 1m cuối phiên thường.
            _pairs = [(datetime.fromtimestamp(_tsx, et).date(), float(_c))
                      for _tsx, _c in zip(d.get("timestamp") or [],
                                          d["indicators"]["quote"][0]["close"])
                      if _c]
            _exp_prev = _prev_trading_day(today_et)
            _before = [p for p in _pairs if p[0] < today_et]
            if _before and _before[-1][0] == _exp_prev:
                prev = _before[-1][1]
            elif _before and _before[-1][0] < _exp_prev:
                prev = _recover_close_1m(t, _exp_prev) or _before[-1][1]
            else:
                prev = closes[-1]
            # 27/11/2026 — VÁ GỐC NẾN NGÀY STALE SAU SPLIT (drift-watch 04:30 PT):
            # SNDK split 8:1 ngày 20/11 nhưng nến ngày Yahoo thiếu hẳn
            # 20–25/11, closes[-1] còn là $94,39 tiền-split (11/19) trong
            # khi giá đóng thật 25/11 là $73,61. Dấu hiệu: chỉ còn ≤1 nến
            # ngày có giá trong 5 ngày VÀ nến đó đã quá 4 ngày. Khi đó
            # lấy prev từ nến 1m cuối phiên thường gần nhất (≤16:00 ET
            # ngày giao dịch trước đó) thay vì nến ngày stale.
            _ts_list = d.get("timestamp") or []
            _cl_list = d["indicators"]["quote"][0]["close"] or []
            _last_close_i = None
            for _i in range(len(_cl_list) - 1, -1, -1):
                if _cl_list[_i]:
                    _last_close_i = _i
                    break
            if (_last_close_i is not None and len(closes) <= 1
                    and (today_et - datetime.fromtimestamp(
                        _ts_list[_last_close_i], et).date()).days > 4):
                try:
                    url3 = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                            "?interval=1m&range=5d&includePrePost=true")
                    with urlopen(Request(url3, headers=UA), timeout=10) as r3:
                        m3 = json.load(r3)["chart"]["result"][0]
                    qc3 = m3["indicators"]["quote"][0]["close"]
                    ts3 = m3.get("timestamp") or []
                    _best = None
                    for _s3, _c3 in zip(ts3, qc3):
                        if not _c3:
                            continue
                        _lt3 = datetime.fromtimestamp(_s3, et)
                        if (_lt3.date() < today_et
                                and (_lt3.hour, _lt3.minute) <= (16, 0)
                                and (_best is None or _s3 > _best[0])):
                            _best = (_s3, _c3)
                    if _best is not None:
                        prev = _best[1]
                except Exception:
                    pass
            px = None
            ah_print = False
            # ⚠️ VÁ GỐC 10/11 06:12 PT — fallback meta gây NHIỄM GIÁ ĐÓNG:
            # khi request 1m prepost THẤT BẠI (timeout/429 lúc Yahoo chậm),
            # code cũ rơi xuống `d["meta"]["regularMarketPrice"]` của nến
            # NGÀY = giá ĐÓNG HÔM QUA, rồi trả về như giá sống. Sáng 10/11
            # chính fallback này đã nhiễm cache (SPY $752,69 · SNDK $886,51
            # toàn giá đóng 09/11) rồi nhiễm cả prices.json 06:08:18.
            # Phân biệt 2 trường hợp: (a) request 1m THÀNH CÔNG nhưng chưa
            # có nến nào (mã chưa giao dịch premarket) -> meta = đóng cửa,
            # HIỂN THỊ ĐÚNG, giữ fallback; (b) request 1m THẤT BẠI (không
            # biết giá thật) -> TRẢ None (bỏ mã), TUYỆT ĐỐI không bịa giá
            # đóng làm giá hiện tại.
            m_ok = False
            try:
                # 27/11/2026 — VÁ GỐC CỬA SỔ 1M (drift-watch 04:30 PT):
                # range=1d neo vào phiên HOÀN TẤT gần nhất (25/11) nên
                # sáng sớm premarket KHÔNG thấy nến hôm nay dù Yahoo đã
                # có nến premarket — guard 01:45 tưởng "chưa có giá
                # sống" và trả giá đóng, bảng lệch ~2% so với premarket
                # thật (SPY $716,70 vs $728,21). Dùng cửa sổ period
                # quanh "now" như drift_watch yahoo_at() để lấy đúng
                # nến 1m premarket hôm nay. Cửa sổ 6h: phủ trọn phiên
                # premarket (01:00 PT) mà không chạm tới AH hôm qua
                # (kết thúc 17:00 PT).
                _now_ep = int(time.time())
                url2 = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
                        f"?period1={_now_ep - 21600}&period2={_now_ep + 180}"
                        "&interval=1m&includePrePost=true")
                with urlopen(Request(url2, headers=UA), timeout=10) as r:
                    m = json.load(r)["chart"]["result"][0]
                if isinstance(m, dict) and m.get("indicators"):
                    m_ok = True
                qc = m["indicators"]["quote"][0]["close"]
                ts1 = m.get("timestamp") or []
                last_i = None
                for i in range(len(qc) - 1, -1, -1):
                    if qc[i]:
                        last_i = i
                        break
                if last_i is not None:
                    px = qc[last_i]
                    # AH print thật = nến 1m cuối từ 16:00 ET trở đi
                    if last_i < len(ts1):
                        lt = datetime.fromtimestamp(ts1[last_i], et)
                        if lt.date() == today_et and (lt.hour, lt.minute) >= (16, 0):
                            ah_print = True
                        # 27/11/2026 — VÁ GỐC NẾN 1M CŨ (healthcheck 01:34 PT):
                        # sau ngày nghỉ, Yahoo chưa có nến 1m nào của HÔM NAY
                        # (premarket 01:00 PT mới mở / chưa có giao dịch) nên
                        # nến 1m cuối là print AH của PHIÊN TRƯỚC (SPY $720,43
                        # tối 25/11 thay vì đóng $716,70 · MU $615,26 thay vì
                        # $601,25 · STX $484,12 thay vì $472,33) → chip
                        # prices.json nhiễm giá qua đêm y hệt vụ lễ 26/11,
                        # nhưng 27/11 là ngày giao dịch nên guard lễ không
                        # chặn được. Nến 1m cuối không phải hôm nay = không
                        # có giá sống → trả giá đóng nến ngày gần nhất
                        # (closes[-1]) với % so với closes[-2], như
                        # fetch_close_map. Khi premarket thật có nến hôm nay,
                        # nhánh này tự tắt (lt.date() == today_et).
                        elif lt.date() != today_et:
                            px = closes[-1]
                            # prev giữ nguyên bản theo-ngày ở trên
                            # (closes[-2] lùi qua nến null — vá 23/12)
            except Exception:
                pass
            # 06/11 (vá gốc — kiểm số 13:45 phát hiện 31 xe lệch 0,5–2,7%):
            # sau đóng cửa, mã KHÔNG có AH trade thì nến 1m cuối là giao
            # dịch cuối phiên thường (xe mỏng có thể từ nhiều phút trước
            # 16:00) — lấy close ngày chính thức thay vì giá 1m cũ.
            # Có AH print thật thì giữ giá AH (đó mới là giá sống).
            now_et = datetime.now(et)
            session_done = (last_day == today_et
                            and (now_et.hour, now_et.minute) >= (16, 0))
            if session_done and not ah_print:
                px = closes[-1]
            if px is None:
                if not m_ok:
                    # Không biết giá thật -> bỏ mã, không bịa giá đóng.
                    return t, None
                px = float(d["meta"]["regularMarketPrice"])
            return t, (round(float(px), 2), round((px - prev) / prev * 100, 2))
        except Exception as e:
            print(f"  ! pm {t}: {e}", file=sys.stderr)
            return t, None

    out = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for t, v in ex.map(one, tickers):
            if v:
                out[t] = v
    return out


def bull_bear_update(h, repo_dir):
    """⚔️ BULL vs BEAR — Tom hỏi 21/10: "BULL & BEAR, phe nào thắng".
    Điểm phe = (2*S&P% + Nasdaq% + Dow%)/4.
    >= +0.25: BULL thắng; <= -0.25: BEAR thắng; còn lại: ngang nhau.
    TRONG PHIÊN (06:30–13:00 PT): SPY/QQQ/DIA intraday.
    NGOÀI PHIÊN: futures ES/NQ/YM (chạy gần 24h) — sửa lỗi 22/10 Tom bắt:
    dải cũ dùng giá đóng cửa phiên trước nên premarket vẫn hiện verdict cũ
    trong khi futures đã rơi mạnh. Nhãn ghi rõ nguồn số.
    Dải verdict nằm ngay dưới badge cập nhật, tự làm mới mỗi lượt refresh."""
    n = now_pt()
    in_session = (n.weekday() < 5 and (n.hour, n.minute) >= (6, 30)
                  and n.hour < 13)
    if in_session:
        try:
            with ThreadPoolExecutor(max_workers=3) as ex:
                mkt = dict(ex.map(fetch_one, MARKET_ETFS))
        except Exception:
            return h
        mkt = {k: v for k, v in mkt.items() if v}
        if "SPY" not in mkt:
            return h
        a = mkt["SPY"][1]
        b = mkt.get("QQQ", (0, 0))[1]
        c = mkt.get("DIA", (0, 0))[1]
        labels = ("S&P 500", "Nasdaq", "Dow")
        src = "giá intraday"
    else:
        f = fetch_futures_pct()
        if "ES=F" not in f:
            return h
        a = f["ES=F"]
        b = f.get("NQ=F", 0)
        c = f.get("YM=F", 0)
        labels = ("S&P fut", "Nasdaq fut", "Dow fut")
        src = "theo futures (ngoài giờ chính)"
    score = (2 * a + b + c) / 4
    if score >= 0.25:
        verdict, emo, bg = "BULL THẮNG", "🐂", "rgba(22,163,74,.14)"
    elif score <= -0.25:
        verdict, emo, bg = "BEAR THẮNG", "🐻", "rgba(220,38,38,.14)"
    else:
        verdict, emo, bg = "NGANG NHAU", "⚖️", "rgba(148,163,184,.14)"
    strip = (f'<div class="bullbear" id="bullBear" style="border:2px solid #94a3b8;border-radius:12px;'
             f'padding:8px 12px;margin:8px 0;background:{bg};font-size:14px">'
             f'<b>⚔️ BULL vs BEAR — {emo} {verdict}</b> '
             f'<span style="color:#9fb3d9">{labels[0]} {fmt_pct(a)} • {labels[1]} {fmt_pct(b)} • {labels[2]} {fmt_pct(c)} • '
             f'điểm phe {score:+.2f} • {now_pt().strftime("%H:%M")} PT • {src}</span></div>\n')
    h = re.sub(r'<div class="bullbear" id="bullBear".*?</div>\n', "", h, flags=re.S)
    h = re.sub(r'(<span class="updated">.*?</span>)', r"\1\n" + strip, h, count=1, flags=re.S)
    return h


def fetch_daily_closes(ticker):
    """Nến ngày ĐÃ HOÀN TẤT (date < hôm nay PT) từ Yahoo chart API.
    Luật 23/10 (vụ gap sai dấu): sau ~06:30 PT Yahoo thêm nến hôm nay đang
    giao dịch vào series — dcloses[-1] lúc đó là giá live, KHÔNG phải đóng
    cửa. Mọi MA/chế độ phải tính trên nến hoàn tất."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?interval=1d&range=1y")
    req = Request(url, headers=UA)
    with urlopen(req, timeout=15) as r:
        res = json.load(r)["chart"]["result"][0]
    ts = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]
    ny = ZoneInfo("America/New_York")
    n = now_pt()
    today = n.date()
    # sau 13:05 PT ngày thường, nến hôm nay đã là giá đóng cửa cuối cùng -> tính luôn
    closed_today = n.weekday() < 5 and (n.hour, n.minute) >= (13, 5)
    out = []
    for t, c in zip(ts, closes):
        if c is None:
            continue
        d = datetime.fromtimestamp(t, ny).date()
        if d < today or (closed_today and d == today):
            out.append((d, float(c)))
    return out


def compute_regime(repo_dir):
    """🧭 LUẬT CHẾ ĐỘ — Tom duyệt 23/10 (sau khi soi 1.815 signal: mọi loại
    tín hiệu đều kỳ vọng âm trong tuần trend rơi; con số reversal 30 ngày
    59,7% là ảo, do đúng 1 ngày đảo chiều toàn thị trường 15/10 kéo lên).
    Đèn từ SPY/QQQ vs MA20/50/200 trên nến ngày đã hoàn tất:
      🔴 PHÒNG THỦ: CẢ HAI chỉ số đóng dưới MA50 (trend ngắn/trung đã gãy)
      🟢 TẤN CÔNG: cả hai trên MA50 và MA20
      🟡 TRUNG LẬP: còn lại
    F&G/VIX từ đây chỉ là vai phụ (mùa + độ rẻ), mất quyền cho phép vào lệnh.
    Lỗi mạng/dữ liệu -> giữ state cũ (không bịa đèn)."""
    state_path = os.path.join(repo_dir, "regime_state.json")
    try:
        prev = json.load(open(state_path)) if os.path.exists(state_path) else {}
    except Exception:
        prev = {}
    info = {}
    for tk in ("SPY", "QQQ"):
        try:
            dc = fetch_daily_closes(tk)
        except Exception as e:
            print(f"  ! regime {tk}: {e}", file=sys.stderr)
            return prev
        closes = [c for _, c in dc]
        if len(closes) < 200:
            print(f"  ! regime {tk}: chỉ {len(closes)} nến", file=sys.stderr)
            return prev
        last = closes[-1]
        info[tk] = {
            "close": round(last, 2),
            "ma20": round(sum(closes[-20:]) / 20, 2),
            "ma50": round(sum(closes[-50:]) / 50, 2),
            "ma200": round(sum(closes[-200:]) / 200, 2),
            "day_pc": round((last / closes[-2] - 1) * 100, 2),
            "date": dc[-1][0].isoformat(),
        }
    below50 = all(info[t]["close"] < info[t]["ma50"] for t in info)
    above50 = all(info[t]["close"] > info[t]["ma50"] for t in info)
    above20 = all(info[t]["close"] > info[t]["ma20"] for t in info)
    if below50:
        regime, label = "RED", "🔴 PHÒNG THỦ"
    elif above50 and above20:
        regime, label = "GREEN", "🟢 TẤN CÔNG"
    else:
        regime, label = "YELLOW", "🟡 TRUNG LẬP"
    st = {"regime": regime, "label": label, "indices": info,
          "long_broken": all(info[t]["close"] < info[t]["ma200"] for t in info),
          "updated": now_pt().isoformat(timespec="seconds"),
          "basis": "nến ngày đã hoàn tất gần nhất"}
    try:
        json.dump(st, open(state_path, "w"))
    except Exception as e:
        print(f"  ! regime_state: {e}", file=sys.stderr)
    return st


def render_regime_strip(h, repo_dir):
    """Dải đèn chế độ nằm ngay dưới dải Bull & Bear, đọc regime_state.json."""
    try:
        st = json.load(open(os.path.join(repo_dir, "regime_state.json")))
    except Exception:
        return h
    if not st.get("regime"):
        return h
    i = st.get("indices", {})

    def line(tk):
        d = i.get(tk, {})
        if not d:
            return ""
        return (f'{tk} ${d["close"]:,.2f} · MA20 ${d["ma20"]:,.0f} · '
                f'MA50 ${d["ma50"]:,.0f} · MA200 ${d["ma200"]:,.0f}')
    bg = {"RED": "rgba(220,38,38,.16)", "GREEN": "rgba(22,163,74,.16)",
          "YELLOW": "rgba(234,179,8,.14)"}[st["regime"]]
    if st["regime"] == "RED":
        # VÁ GỐC 01/12 13:27 PT — đèn đỏ theo MA50 (compute_regime), MA20
        # chỉ là mốc đòi lại trong phiên: khi cả hai ĐÃ đòi lại MA20 mà đèn
        # vẫn đỏ (dưới MA50), ghi chú phải nói MA50, không nói MA20 nữa.
        _a20 = bool(i) and all(
            i.get(t, {}).get("close", 0) > i.get(t, {}).get("ma20", 0)
            for t in ("SPY", "QQQ"))
        _wait = "SPY/QQQ đòi lại MA50" if _a20 else "SPY/QQQ đòi lại MA20"
        note = (f"Hệ thống TẮT tín hiệu mua mới — chỉ quản trị vị thế theo cắt "
                f"cứng, canh vùng gom sâu Sổ 1 và chờ xác nhận đảo chiều "
                f"({_wait}). Bounce/capitulation chỉ là tham khảo.")
    elif st["regime"] == "GREEN":
        note = "Trend khỏe — tín hiệu mua hoạt động bình thường theo vùng + cắt cứng."
    else:
        note = ("Chế độ trung lập — tín hiệu mua vẫn chạy nhưng ưu tiên mã "
                "chất lượng, vùng sâu; mã rủi ro đứng ngoài.")
    if st.get("long_broken"):
        note += " ⚠️ Cả hai chỉ số còn dưới MA200 — trend dài hạn cũng đã gãy."
    strip = (f'<div class="regime" id="regimeStrip" style="border:2px solid #f59e0b;'
             f'border-radius:12px;padding:8px 12px;margin:8px 0;background:{bg};font-size:14px">'
             f'<b>🧭 CHẾ ĐỘ THỊ TRƯỜNG — {st["label"]}</b> '
             f'<span style="color:#9fb3d9">{line("SPY")} · {line("QQQ")} · '
             f'theo {st.get("basis", "")} ({i.get("SPY", {}).get("date", "")}) · '
             f'cập nhật {st.get("updated", "")[:16].replace("T", " ")} PT</span><br>'
             f'<span>{note}</span></div>\n')
    h = re.sub(r'<div class="regime" id="regimeStrip".*?</div>\n', "", h, flags=re.S)
    h2, c = re.subn(r'(<div class="bullbear" id="bullBear".*?</div>\n)',
                    r"\g<1>" + strip, h, count=1, flags=re.S)
    if c:
        return h2
    return re.sub(r'(<span class="updated">.*?</span>)', r"\g<1>\n" + strip,
                  h, count=1, flags=re.S)


def market_klaxon(h, repo_dir):
    """Tự phát hiện market pump/dump qua SPY/QQQ/DIA — dựng banner đầu bảng.
    Không chờ cron phân tích, không chờ Tom nhắc."""
    try:
        with ThreadPoolExecutor(max_workers=3) as ex:
            mkt = dict(ex.map(fetch_one, MARKET_ETFS))
    except Exception as e:
        print(f"  ! market fetch: {e}", file=sys.stderr)
        return h, None
    mkt = {k: v for k, v in mkt.items() if v}
    if "SPY" not in mkt:
        return h, None
    spy_px, spy_pc = mkt["SPY"][:2]
    qqq_pc = mkt.get("QQQ", (0, 0))[1]
    dia_pc = mkt.get("DIA", (0, 0))[1]

    state_path = os.path.join(repo_dir, "market_state.json")
    try:
        prev = json.load(open(state_path)) if os.path.exists(state_path) else {}
    except Exception:
        prev = {}
    prev_regime = prev.get("regime")

    if spy_pc <= MKT_DUMP_AT:
        regime = "DUMP"
    elif spy_pc >= MKT_PUMP_AT:
        regime = "PUMP"
    else:
        regime = None

    # xóa banner cũ (nếu có)
    h = re.sub(r'  <div class="alert mkt" id="mkt-klaxon">.*?</div>\n', "", h, flags=re.S)

    banner = None
    if regime:
        last_pc = prev.get("pc")
        # chỉ dựng/cập nhật khi mới xuất hiện hoặc biến động thêm ±0.5%
        if prev_regime != regime or (isinstance(last_pc, (int, float)) and abs(spy_pc - last_pc) >= 0.5):
            icon = "🔴" if regime == "DUMP" else "🟢"
            word = "DUMP" if regime == "DUMP" else "PUMP"
            cls = "hot" if regime == "DUMP" else "good"
            banner = (f'  <div class="alert mkt {cls}" id="mkt-klaxon"><b>{icon} MARKET {word} '
                      f"— S&P 500 ({fmt_pct(spy_pc)}), Nasdaq ({fmt_pct(qqq_pc)}), Dow ({fmt_pct(dia_pc)})</b> — "
                      f"tự phát hiện lúc {now_pt().strftime('%H:%M')} PT. Vùng mua có thể thành dao rơi — "
                      f"chỉ canh cắt cứng.<br>"
                      f'<span class="t">Còi báo động tự động • giá intraday</span></div>\n')
            # chèn ngay sau dòng badge cập nhật
            h = re.sub(r'(<span class="updated">.*?</span>)', r"\1\n" + banner, h, count=1)
    json.dump({"regime": regime, "pc": round(spy_pc, 2),
               "time": now_pt().isoformat()}, open(state_path, "w"))
    return h, regime


# ================= GỌN TOÀN BẢNG (Tom chốt 31/10/2026) =================
# Tom chê: bảng dài thòng, trùng lặp nhiều, bảng cột vỡ trên phone.
# Bước này chạy CUỐI pipeline (trước stamp): (1) khử trùng alert trong
# từng mục, (2) chip vùng xuyên mục tối đa 2 bản — 1 mã 1 nhà, (3) gỡ
# chip/hàng bảng của mã _excluded, (4) trần khối cho mục tin, (5) thẻ
# LONG TERM gọn: 🟢 chỉ 1 dòng, 🔵/🔴 thẻ hành động tỉa chi tiết + trị
# lặp dòng, (6) dòng tóm ⚡ đầu các mục vùng. Mọi xóa quét CÂN BẰNG.

COMPACT_CAPS = {"sec-swing": 16, "sec-news": 16, "sec-urgent": 20,
                "sec-asia": 12, "sec-hot": 10, "sec-daytrade": 26,
                "sec-live": 12}
# sec-daytrade trần 26 (nâng 04/11 theo lệnh Tom 05:42 — mục daytrade
# phải GIÀU 18–22 khối DAY-HOT + khối tay; trần 12 cũ từ 31/10 cắt mất
# cả nhóm ĐẬP MẠNH ở đuôi mỗi lượt render).
_CHIP_SEC_PRIORITY = ("sec-special", "sec-topfocus", "sec-urgent",
                      "sec-longterm", "sec-so2", "sec-so3", "sec-etf",
                      "sec-etf16", "sec-steelnet", "sec-dram", "sec-radar",
                      "sec-bauvat",
                      "sec-daytrade", "sec-swing", "sec-hot", "sec-live",
                      "sec-news", "sec-asia", "sec-ahshark",
                      "sec-leverage", "sec-chinam", "sec-cudem",
                      "sec-plan", "sec-lt9", "sec-ltalloc")
_SUMMARY_SECS = ("sec-longterm", "sec-so2", "sec-so3", "sec-etf",
                 "sec-etf16", "sec-steelnet", "sec-radar", "sec-bauvat",
                 "sec-dram")

COMPACT_CSS = """<style id="compact-css">
.secsummary{font-weight:700;font-size:14px;background:#131c2e;border:1px solid #27334d;border-radius:8px;padding:6px 10px;margin:6px 0 10px;color:#dbe6f7}
@media (max-width:760px){
.sec table{width:100%}
.sec table tr{display:block;margin:0 0 8px;border:1px solid #232c3d;border-radius:10px;padding:6px 2px;background:#101725}
.sec table th{display:none}
.sec table td{display:block;border:none;padding:2px 8px}
.sec table tr.zchip-row{display:block;border:none;background:none;padding:0;margin:0 0 2px}
.sec table tr.zchip-row td{padding:0}
}
</style>"""


LANG_MARKER = '<!-- LANG-TOGGLE -->'
LANG_BTNS = ('<button class="sharebtn notranslate" type="button" id="langViBtn" onclick="setBoardLang(\'vi\')" title="Tieng Viet"><svg width="20" height="14" viewBox="0 0 30 20" style="vertical-align:-2px;border:1px solid #8a8a8a;border-radius:2px"><rect width="30" height="20" fill="#FFD800"/><rect y="3.5" width="30" height="3" fill="#DA251D"/><rect y="8.5" width="30" height="3" fill="#DA251D"/><rect y="13.5" width="30" height="3" fill="#DA251D"/></svg> VIỆT</button>'
             '<button class="sharebtn notranslate" type="button" id="langEnBtn" onclick="setBoardLang(\'en\')" title="English"><svg width="20" height="14" viewBox="0 0 30 20" style="vertical-align:-2px;border:1px solid #8a8a8a;border-radius:2px"><rect width="30" height="20" fill="#fff"/><rect y="0.00" width="30" height="1.84" fill="#B22234"/><rect y="3.08" width="30" height="1.84" fill="#B22234"/><rect y="6.15" width="30" height="1.84" fill="#B22234"/><rect y="9.23" width="30" height="1.84" fill="#B22234"/><rect y="12.31" width="30" height="1.84" fill="#B22234"/><rect y="15.38" width="30" height="1.84" fill="#B22234"/><rect y="18.46" width="30" height="1.84" fill="#B22234"/><rect width="12" height="10.77" fill="#3C3B6E"/><circle cx="1.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="3.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="5.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="7.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="9.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="11.0" cy="0.6" r="0.55" fill="#fff"/><circle cx="2.0" cy="1.8" r="0.55" fill="#fff"/><circle cx="4.0" cy="1.8" r="0.55" fill="#fff"/><circle cx="6.0" cy="1.8" r="0.55" fill="#fff"/><circle cx="8.0" cy="1.8" r="0.55" fill="#fff"/><circle cx="10.0" cy="1.8" r="0.55" fill="#fff"/><circle cx="1.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="3.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="5.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="7.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="9.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="11.0" cy="3.0" r="0.55" fill="#fff"/><circle cx="2.0" cy="4.2" r="0.55" fill="#fff"/><circle cx="4.0" cy="4.2" r="0.55" fill="#fff"/><circle cx="6.0" cy="4.2" r="0.55" fill="#fff"/><circle cx="8.0" cy="4.2" r="0.55" fill="#fff"/><circle cx="10.0" cy="4.2" r="0.55" fill="#fff"/><circle cx="1.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="3.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="5.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="7.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="9.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="11.0" cy="5.4" r="0.55" fill="#fff"/><circle cx="2.0" cy="6.6" r="0.55" fill="#fff"/><circle cx="4.0" cy="6.6" r="0.55" fill="#fff"/><circle cx="6.0" cy="6.6" r="0.55" fill="#fff"/><circle cx="8.0" cy="6.6" r="0.55" fill="#fff"/><circle cx="10.0" cy="6.6" r="0.55" fill="#fff"/><circle cx="1.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="3.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="5.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="7.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="9.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="11.0" cy="7.8" r="0.55" fill="#fff"/><circle cx="2.0" cy="9.0" r="0.55" fill="#fff"/><circle cx="4.0" cy="9.0" r="0.55" fill="#fff"/><circle cx="6.0" cy="9.0" r="0.55" fill="#fff"/><circle cx="8.0" cy="9.0" r="0.55" fill="#fff"/><circle cx="10.0" cy="9.0" r="0.55" fill="#fff"/><circle cx="1.0" cy="10.2" r="0.55" fill="#fff"/><circle cx="3.0" cy="10.2" r="0.55" fill="#fff"/><circle cx="5.0" cy="10.2" r="0.55" fill="#fff"/><circle cx="7.0" cy="10.2" r="0.55" fill="#fff"/><circle cx="9.0" cy="10.2" r="0.55" fill="#fff"/><circle cx="11.0" cy="10.2" r="0.55" fill="#fff"/></svg> ENGLISH</button>')
LANG_SNIPPET = """<!-- LANG-TOGGLE -->
<div id="google_translate_element" style="display:none"></div>
<script>
function googleTranslateElementInit(){try{new google.translate.TranslateElement({pageLanguage:'vi',includedLanguages:'en,vi',autoDisplay:false},'google_translate_element');}catch(e){}setTimeout(applyCookieLang,900);killGoogleBar();}
function killGoogleBar(){try{document.querySelectorAll('.goog-te-banner-frame').forEach(function(f){f.style.setProperty('display','none','important');if(f.parentNode)f.parentNode.removeChild(f);});if(document.body)document.body.style.setProperty('top','0px','important');}catch(e){}}
setInterval(killGoogleBar,700);
function applyCookieLang(){try{if(document.cookie.indexOf('googtrans=/vi/en')>-1){var c=document.querySelector('.goog-te-combo');if(c&&c.value!=='en'){c.value='en';c.dispatchEvent(new Event('change'));}}}catch(e){}}
function setBoardLang(l){var past='expires=Thu, 01 Jan 1970 00:00:00 GMT';if(l==='en'){var d=new Date(Date.now()+365*864e5).toUTCString();document.cookie='googtrans=/vi/en; path=/; expires='+d;document.cookie='googtrans=/vi/en; path=/bang-market-live/; expires='+d;}else{document.cookie='googtrans=; path=/; '+past;document.cookie='googtrans=; path=/bang-market-live/; '+past;}location.reload();}/*LANG-RELOAD-FIX*/
function markLangBtn(l){try{var a=document.getElementById('langViBtn'),b=document.getElementById('langEnBtn');if(a){a.style.background='';a.style.color='';}if(b){b.style.background='';b.style.color='';}var on=document.getElementById(l==='en'?'langEnBtn':'langViBtn');if(on){on.style.background='#b45309';on.style.color='#fff';}}catch(e){}}
document.addEventListener('DOMContentLoaded',function(){markLangBtn(document.cookie.indexOf('googtrans=/vi/en')>-1?'en':'vi');killGoogleBar();});
</script>
<script src="https://translate.google.com/translate_a/element.js?cb=googleTranslateElementInit"></script>
<style>.goog-te-banner-frame,iframe.goog-te-banner-frame{display:none!important;visibility:hidden!important;height:0!important;max-height:0!important}body{top:0!important}.goog-te-gadget{display:none!important}#goog-gt-tt,.goog-te-balloon-frame{display:none!important}.goog-text-highlight{background:transparent!important;box-shadow:none!important}</style>
"""

def ensure_lang_toggle(html):
    """Ban song ngu dung Google Translate widget (Tom 1/11 chot lai: ban Anh tu
    dich chua sach nen tam dung Google; en.html van duy tri nen de sau nay thay).
    Tu gan lai snippet neu mot generator lam mat."""
    if 'googleTranslateElementInit' not in html and '</body>' in html:
        html = html.replace('</body>', LANG_SNIPPET + '\n</body>', 1)
    return html

def ensure_share_gate(html):
    """Khoa mat khau rieng cho muc chia se (Tom 1/11): con mat + nut Chia se
    chi mo khi nhap dung mat khau chu bang; tu gan lai neu generator lam mat."""
    if 'SHARE-GATE' in html:
        return html
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'patch_share_gate.py')
        spec = importlib.util.spec_from_file_location('patch_share_gate', p)
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        if mod.OLD_BLOCK in html:
            html = html.replace(mod.OLD_BLOCK, mod.NEW_BLOCK, 1)
            if mod.OLD_TITLE in html:
                html = html.replace(mod.OLD_TITLE, mod.NEW_TITLE, 1)
    except Exception:
        pass
    return html

YAHOO_LIVE_SNIPPET = """
<!-- YAHOO-LIVE-V11 -->
<script>
(function(){
function fmtP(x){var s=x.toLocaleString('vi-VN',{minimumFractionDigits:2,maximumFractionDigits:2});if(s.slice(-3)===',00')s=s.slice(0,-3);else if(s.indexOf(',')>=0&&s.slice(-1)==='0')s=s.slice(0,-1);return '$'+s;}
function fmtPc(x){var s=Math.abs(x).toFixed(2).replace('.',',');return (x<0?'−':x>0?'+':'')+s+'%';}
function fmtUS(x){return x.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});}
function fmtPct1(x){return (x<0?'−':x>0?'+':'')+Math.abs(x).toFixed(1)+'%';}
function fmtCg(p){if(p>=1000)return '$'+p.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});if(p>=1)return '$'+p.toFixed(3);if(p>=0.01)return '$'+p.toFixed(4);return '$'+p.toFixed(6);}
function tick(){
fetch('prices.json?cb='+Date.now()).then(function(r){return r.json();}).then(function(j){
var q=j.q||{};
function wsf(t){return window.__wsFresh&&window.__wsFresh[t]&&(Date.now()-window.__wsFresh[t]<90000);}
document.querySelectorAll('[data-lchip]').forEach(function(e){var t=e.getAttribute('data-lchip'),d=q[t];if(!d||wsf(t))return;e.textContent=e.textContent.replace(/^\\S+ \\$[\\d.,]+ \\([^)]*\\)/,function(){return t+' '+fmtP(d[0])+' ('+fmtPc(d[1])+')';});});
document.querySelectorAll('[data-achip],[data-fchip]').forEach(function(e){var t=e.getAttribute('data-achip')||e.getAttribute('data-fchip'),d=q[t];if(!d||wsf(t))return;e.innerHTML=e.innerHTML.replace(/(Giá )\\$[\\d.,]+/,function(m,g){return g+fmtP(d[0]);});});
document.querySelectorAll('tr.zchip-row').forEach(function(tr){var _t=tr.getAttribute('data-t'),d=q[_t];if(!d||wsf(_t))return;var c=tr.querySelector('.zchip');if(!c)return;c.innerHTML=c.innerHTML.replace(/(Giá )\\$[\\d.,]+/,function(m,g){return g+fmtP(d[0]);});});
document.querySelectorAll('.livechip').forEach(function(c){var lt=c.querySelector('.lt'),lp=c.querySelector('.lp'),lc=c.querySelector('.lc');if(!lt||!lp)return;var mt=lt.textContent.trim().match(/^[A-Z]+/);if(!mt)return;var d=q[mt[0]];if(!d||wsf(mt[0]))return;lp.textContent=fmtUS(d[0]);if(lc){var up=d[1]>=0;lc.textContent=(up?'▲ ':'▼ ')+Math.abs(d[1]).toFixed(2)+'%';lc.className='lc '+(up?'up':'down');}});
document.querySelectorAll('tr').forEach(function(tr){var b=tr.querySelector('td b');if(!b)return;var t=b.textContent.trim();if(!/^[A-Z]{1,6}$/.test(t))return;var d=q[t];if(!d||wsf(t))return;var td=tr.children[1];if(!td)return;var m=td.innerHTML.match(/^((?:~?\\$)?)[\\d,]+(?:\\.\\d+)?(\\s*<span class=")(down|up)(">)[^<]*(<\\/span>)/);if(m){td.innerHTML=m[1]+fmtUS(d[0])+m[2]+(d[1]<0?'down':'up')+m[4]+fmtPct1(d[1])+m[5];}else if(/^\\s*~?\\$[\\d,]+(?:\\.\\d+)?\\s*$/.test(td.textContent)){td.textContent=td.textContent.replace(/[\\d,]+(?:\\.\\d+)?/,fmtUS(d[0]));}});
document.querySelectorAll('b').forEach(function(b){if(!b.closest('#sec-etf,#sec-ltalloc,#sec-lt9'))return;var t=b.textContent.trim();if(!/^[A-Z]{1,6}$/.test(t))return;var d=q[t];if(!d||wsf(t))return;var ns=b.nextSibling;if(!ns||ns.nodeType!==3)return;if(/^\\s*—\\s*\\$[\\d.,]+ \\([^)]*\\)/.test(ns.textContent)){ns.textContent=ns.textContent.replace(/^(\\s*—\\s*)\\$[\\d.,]+ \\([^)]*\\)/,function(m,g){return g+fmtP(d[0])+' ('+fmtPc(d[1])+')';});}});
document.querySelectorAll('[id^="lta-chip-"]').forEach(function(e){var _t=e.id.replace('lta-chip-',''),d=q[_t];if(!d||wsf(_t))return;e.textContent=e.textContent.replace(/(Giá )\\$[\\d.,]+/,function(m,g){return g+fmtP(d[0]);});});
document.querySelectorAll('[data-px]').forEach(function(e){var t=e.getAttribute('data-px'),d=q[t];if(!d||wsf(t))return;e.textContent=t+' '+fmtP(d[0]);});
document.querySelectorAll('[data-pct]').forEach(function(e){var t=e.getAttribute('data-pct'),d=q[t];if(!d||wsf(t))return;e.textContent='('+fmtPc(d[1])+')';});
if(j.cg){window.__yhOk=true;document.querySelectorAll('[data-cgprice]').forEach(function(e){var d=j.cg[e.getAttribute('data-cgprice')];if(d)e.textContent=fmtCg(d[0]);});document.querySelectorAll('[data-cgchg]').forEach(function(e){var d=j.cg[e.getAttribute('data-cgchg')];if(d)e.textContent=(d[1]>=0?'+':'')+d[1].toFixed(1)+'%';});var cw=document.getElementById('cgLiveWhen');if(cw){var age2=j.ts_epoch?Math.max(0,Math.round(Date.now()/1000-j.ts_epoch)):null;cw.textContent=age2===null?' · 🟢 LIVE':(age2<=180?' · 🟢 LIVE · giá '+age2+' giây trước':' · 🟡 GIÁ CŨ '+Math.round(age2/60)+' phút');}}
var lamp=document.getElementById('yhLiveWhen');if(lamp&&!(window.__wsLast&&(Date.now()-window.__wsLast<30000))){var age=j.ts_epoch?Math.max(0,Math.round(Date.now()/1000-j.ts_epoch)):null;if(age===null){lamp.textContent='· 🟢 YAHOO LIVE';}else if(age<=180){lamp.textContent='· 🟢 YAHOO LIVE · giá '+age+' giây trước';}else{lamp.textContent='· 🟡 GIÁ CŨ '+Math.round(age/60)+' phút — chờ cập nhật';}}
}).catch(function(){});
}
tick();setInterval(tick,30000);
})();
</script>
"""


def ensure_yahoo_live(html):
    """YAHOO LIVE (Tom 1/11): may poller trong trang tu cap nhat gia Yahoo
    tren cac chip moi 30 giay tu prices.json cung nguon (Yahoo chan CORS
    nhung truc tiep nen phai qua cau noi nay — xem yahoo_live.py).
    Tu gan lai snippet + den LIVE neu generator lam mat."""
    if 'YAHOO-LIVE-V11' not in html:
        i = html.find('<!-- YAHOO-LIVE')
        if i != -1:
            j = html.find('</script>', i)
            if j != -1:
                html = html[:i] + html[j + 9:]
        if '</body>' in html:
            html = html.replace('</body>', YAHOO_LIVE_SNIPPET + '\n</body>', 1)
    if 'id="yhLiveWhen"' not in html:
        i = html.find('id="sec-live"')
        if i != -1:
            j = html.find('</h2>', i)
            if j != -1 and j - i < 800:
                html = (html[:j]
                        + ' <span id="yhLiveWhen" style="font-size:12px;'
                          'color:#4ade80;font-weight:400">· '
                          '\\U0001F7E2 YAHOO LIVE</span>'
                        + html[j:])
    return html


WS_LIVE_SNIPPET = r"""
<!-- YAHOO-WS-V5 -->
<script>
(function(){
if(window.__wsStarted)return;window.__wsStarted=true;
window.__wsFresh=window.__wsFresh||{};window.__wsLast=0;
function fmtP(x){var s=x.toLocaleString('vi-VN',{minimumFractionDigits:2,maximumFractionDigits:2});if(s.slice(-3)===',00')s=s.slice(0,-3);else if(s.indexOf(',')>=0&&s.slice(-1)==='0')s=s.slice(0,-1);return '$'+s;}
function fmtPc(x){var s=Math.abs(x).toFixed(2).replace('.',',');return (x<0?'−':x>0?'+':'')+s+'%';}
function fmtUS(x){return x.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});}
function fmtPct1(x){return (x<0?'−':x>0?'+':'')+Math.abs(x).toFixed(1)+'%';}
function mf(v){var s=String(Math.round(v*100)/100),p=s.split('.');p[0]=p[0].replace(/\B(?=(\d{3})+(?!\d))/g,'.');if(p.length>1)p[1]=(p[1]+'0').slice(0,2);return '$'+p.join(',');}
function b64b(b64){var bin=atob(b64),a=new Uint8Array(bin.length);for(var i=0;i<bin.length;i++)a[i]=bin.charCodeAt(i);return a;}
function dec(buf){var o={},pos=0,dv=new DataView(buf.buffer,buf.byteOffset,buf.byteLength);function vi(){var sh=0,r=0;while(true){var b=buf[pos++];r+=(b&0x7f)*Math.pow(2,sh);if(!(b&0x80))break;sh+=7;}return r;}while(pos<buf.length){var key=vi(),f=Math.floor(key/8),wt=key%8;if(wt===0){var v=vi();if(f===3)o.time=v;}else if(wt===5){var fl=dv.getFloat32(pos,true);pos+=4;if(f===2)o.price=fl;if(f===8)o.cp=fl;if(f===12)o.ch=fl;}else if(wt===1){pos+=8;}else if(wt===2){var ln=vi();if(f===1)o.id=new TextDecoder().decode(buf.slice(pos,pos+ln));pos+=ln;}else break;}return o;}
var seen={},syms=[];
document.querySelectorAll('[data-lchip],[data-achip],[data-fchip],[data-px],[data-pct]').forEach(function(e){var t=e.getAttribute('data-lchip')||e.getAttribute('data-achip')||e.getAttribute('data-fchip')||e.getAttribute('data-px')||e.getAttribute('data-pct');if(t&&/^[A-Z]{1,6}$/.test(t)&&!seen[t]){seen[t]=1;syms.push(t);}});
document.querySelectorAll('tr.zchip-row').forEach(function(e){var t=e.getAttribute('data-t');if(t&&/^[A-Z]{1,6}$/.test(t)&&!seen[t]){seen[t]=1;syms.push(t);}});
document.querySelectorAll('tr').forEach(function(e){var b=e.querySelector('td b');if(!b)return;var t=b.textContent.trim();if(/^[A-Z]{1,6}$/.test(t)&&!seen[t]){seen[t]=1;syms.push(t);}});
document.querySelectorAll('[id^="lta-chip-"]').forEach(function(e){var t=e.id.replace('lta-chip-','');if(/^[A-Z]{1,6}$/.test(t)&&!seen[t]){seen[t]=1;syms.push(t);}});
document.querySelectorAll('.livechip').forEach(function(e){var lt=e.querySelector('.lt');if(!lt)return;var m=lt.textContent.trim().match(/^[A-Z]{1,6}/);if(m&&!seen[m[0]]){seen[m[0]]=1;syms.push(m[0]);}});
document.querySelectorAll('.levcomp').forEach(function(e){var m=e.textContent.match(/: ([A-Z]{2,6}) /);if(m&&!seen[m[1]]){seen[m[1]]=1;syms.push(m[1]);}});
['SPY','QQQ'].forEach(function(t){if(!seen[t]){seen[t]=1;syms.push(t);}});
var pending={},flushT=null,lampT=0;
function apply(id,d){
document.querySelectorAll('[data-lchip="'+id+'"]').forEach(function(e){e.textContent=e.textContent.replace(/^\S+ \$[\d.,]+ \([^)]*\)/,function(){return id+' '+fmtP(d.price)+' ('+fmtPc(d.cp||0)+')';});});
document.querySelectorAll('[data-achip="'+id+'"],[data-fchip="'+id+'"]').forEach(function(e){e.innerHTML=e.innerHTML.replace(/(Giá )\$[\d.,]+/,function(m,g){return g+fmtP(d.price);});});
var lc=document.getElementById('lta-chip-'+id);if(lc){lc.textContent=lc.textContent.replace(/(Giá )\$[\d.,]+/,function(m,g){return g+fmtP(d.price);});}
document.querySelectorAll('[data-px="'+id+'"]').forEach(function(e){e.textContent=id+' '+mf(d.price);});
document.querySelectorAll('[data-pct="'+id+'"]').forEach(function(e){var c=d.cp||0;e.textContent='('+(c>0?'+':'')+c.toFixed(2).replace('.',',')+'%)';});
document.querySelectorAll('tr.zchip-row[data-t="'+id+'"]').forEach(function(tr){var c=tr.querySelector('.zchip');if(c)c.innerHTML=c.innerHTML.replace(/(Giá )\$[\d.,]+/,function(m,g){return g+fmtP(d.price);});});
document.querySelectorAll('tr').forEach(function(tr){var b=tr.querySelector('td b');if(!b||b.textContent.trim()!==id)return;var td=tr.children[1];if(!td)return;var m=td.innerHTML.match(/^((?:~?\$)?)[\d,]+(?:\.\d+)?(\s*<span class=")(down|up)(">)[^<]*(<\/span>)/);if(m){td.innerHTML=m[1]+fmtUS(d.price)+m[2]+((d.cp||0)<0?'down':'up')+m[4]+fmtPct1(d.cp||0)+m[5];}else if(/^\s*~?\$[\d,]+(?:\.\d+)?\s*$/.test(td.textContent)){td.textContent=td.textContent.replace(/[\d,]+(?:\.\d+)?/,fmtUS(d.price));}});
document.querySelectorAll('.livechip').forEach(function(c){var lt=c.querySelector('.lt'),lp=c.querySelector('.lp'),lc=c.querySelector('.lc');if(!lt||!lp)return;var mt=lt.textContent.trim().match(/^[A-Z]{1,6}/);if(!mt||mt[0]!==id)return;lp.textContent=d.price.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});if(lc){var cp=d.cp||0;lc.textContent=(cp>=0?'▲ ':'▼ ')+Math.abs(cp).toFixed(2)+'%';lc.className='lc '+(cp>=0?'up':'down');}});

}
function flush(){var k;for(k in pending)apply(k,pending[k]);pending={};var now=Date.now();if(now-lampT>4000){lampT=now;var lamp=document.getElementById('yhLiveWhen');if(lamp)lamp.textContent='· ⚡ REALTIME '+new Date().toLocaleTimeString('en-GB');}}
function onTick(d){if(!d.id||d.price===undefined)return;window.__wsFresh[d.id]=Date.now();window.__wsLast=Date.now();if(d.id==='BTC-USD')return;pending[d.id]=d;if(!flushT)flushT=setTimeout(function(){flushT=null;flush();},250);}
var ws=null,backoff=3000,ka=null;
function subscribe(){if(!ws||ws.readyState!==1)return;var all=syms.concat(['BTC-USD']);for(var i=0;i<all.length;i+=60){try{ws.send(JSON.stringify({subscribe:all.slice(i,i+60)}));}catch(e){}}}
function connect(){try{ws=new WebSocket('wss://streamer.finance.yahoo.com/?version=2');}catch(e){retry();return;}
ws.onopen=function(){backoff=3000;subscribe();if(ka)clearInterval(ka);ka=setInterval(subscribe,25000);};
ws.onmessage=function(ev){try{var b64=null;try{var j=JSON.parse(ev.data);if(j&&j.message)b64=j.message;}catch(e){}if(!b64)b64=ev.data;onTick(dec(b64b(b64)));}catch(e){}};
ws.onclose=function(){retry();};ws.onerror=function(){try{ws.close();}catch(e){}};}
function retry(){if(ka){clearInterval(ka);ka=null;}window.__wsFresh={};setTimeout(connect,backoff);backoff=Math.min(backoff*2,30000);}
connect();
})();
</script>
"""


def ensure_ws_live(html):
    """YAHOO STREAMER (Tom 2/11 — đột phá realtime): máy khách WebSocket
    ngay trong trang nối thẳng wss://streamer.finance.yahoo.com (đường ống
    của chính Yahoo Finance live; test trình duyệt thật trên đúng origin
    github.io 2/11 21:22 PT: 20 tick/48s BTC+ETH, giá khớp). Tick về là
    cập nhật chip giá ngay; poller prices.json (5 phút) thành dự phòng —
    khóa wsf() trong poller cũ chặn ghi đè mã đang có tick tươi <90s.
    BTC-USD chỉ làm nhịp tim giữ đèn ⚡ (giá crypto vẫn do CoinGecko lo,
    % 24h thật). Tự gắn lại snippet nếu generator làm mất."""
    if 'YAHOO-WS-V5' not in html and '</body>' in html:
        i = html.find('<!-- YAHOO-WS')
        if i != -1:
            j = html.find('</script>', i)
            if j != -1:
                html = html[:i] + html[j + 9:]
        html = html.replace('</body>', WS_LIVE_SNIPPET + '\n</body>', 1)
    return html


def write_prices_cache(repo_dir, prices):
    """Ghi prices_cache.json cho yahoo_live.py dung lai (tranh fetch lai).
    Fail-soft: loi thi bo qua, yahoo_live tu fetch bo sung."""
    try:
        out = {}
        for t, v in (prices or {}).items():
            if isinstance(v, (list, tuple)) and len(v) >= 2 \
                    and isinstance(v[0], (int, float)):
                out[t] = [round(float(v[0]), 4), round(float(v[1]), 2)]
        if out:
            with open(os.path.join(repo_dir, "prices_cache.json"), "w",
                      encoding="utf-8") as f:
                json.dump(out, f, separators=(",", ":"))
    except Exception:
        pass


def publish_yahoo_live():
    """Bom prices.json (Yahoo) TRUOC buoc day bang (fix goc 06/11: truoc
    day bom chay SAU git_push nen cu ket day la gia dung yen ca luot).
    Fail-soft, khong chan bang — nhung KHONG nuot bang chung nua: loi thi
    in returncode + duoi stdout/stderr ra log cua luot refresh."""
    try:
        import subprocess as _sp
        r = _sp.run([sys.executable,
                     os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "yahoo_live.py")],
                    capture_output=True, text=True, timeout=300)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        if r.returncode == 0:
            print("pump: OK | " + (tail[-1] if tail else ""), flush=True)
        else:
            print(f"pump: FAIL rc={r.returncode} | "
                  + " | ".join(tail[-3:]), flush=True)
    except Exception as _e:
        print(f"pump: EXCEPTION {type(_e).__name__}: {_e}", flush=True)

def ensure_compact_css(h):
    if 'id="compact-css"' in h:
        return h
    return h.replace("</head>", COMPACT_CSS + "</head>", 1)


def _sec_span_by_id(h, sec_id):
    i = h.find(f'id="{sec_id}"')
    if i == -1:
        return None
    return _sec_span_containing(h, i)


def _chip_alert_key(full):
    """Alert 'chip vùng' (bản sao trạng thái vùng của 1 mã, do
    update_alert_chips nhân ra nhiều mục) -> (mã, chữ ký). Alert tin
    tức kể chuyện KHÔNG phải chip -> None, tuyệt đối không đụng."""
    cm = re.search(r'<div class="zchip[^"]*" data-achip="([A-Z]{2,6})">'
                   r'(.*?)</div>', full, re.S)
    if cm:
        # Chữ ký tính trên RIÊNG khung chip (không tính phần tin đi kèm):
        # cùng 1 trạng thái vùng nhân ra 5 mục vẫn là 1 sự kiện.
        return (cm.group(1), _alert_sig(cm.group(0), cm.group(1)))
    if "data-achip=" in full:
        t = _alert_ticker(full)
        return (t, _alert_sig(full, t)) if t else None
    txt = re.sub(r"<[^>]+>", " ", full)
    txt = re.sub(r"\s+", " ", txt).strip()
    if re.match(r"^[A-Z]{2,6} · ", txt) and "Vùng" in txt and "Cắt" in txt:
        t = _alert_ticker(full)
        return (t, _alert_sig(full, t)) if t else None
    return None


def _compact_chip_dedup(h, excluded):
    """Chip vùng của cùng 1 mã + cùng trạng thái: giữ tối đa 2 bản trên
    toàn bảng (ưu tiên mục đặc biệt/topfocus/khẩn rồi tới sổ nhà); chip
    của mã _excluded: gỡ sạch (mã đã loại khỏi mâm — vd INTC 30/10)."""
    counts = {}
    for sec_id in _CHIP_SEC_PRIORITY:
        span = _sec_span_by_id(h, sec_id)
        if not span:
            continue
        s0, s1 = span
        seen_here = set()

        def fn(full, inner):
            key = _chip_alert_key(full)
            if key is None:
                return full
            if key[0] in excluded:
                # Gỡ HẲN khối giao dịch của mã đã loại. Giữ phần thân
                # sau khi gỡ chip là vòng tái sinh: normalize_unified
                # dựng lại chip/vùng từ thân còn sót (vụ APP/NET 11/12).
                # Nhắc tên trong tin/earnings không đi qua đường này.
                if sec_id in ("sec-news", "sec-tinhhoa"):
                    return full
                return ""
            # FIX 02/11: cùng 1 chip xuất hiện 2 lần trong CÙNG 1 mục = trùng
            # hiển thị (cap toàn bảng 2 bản là cho 2 mục khác nhau).
            if key in seen_here:
                return ""
            seen_here.add(key)
            c = counts.get(key, 0)
            if c >= 2:
                return ""
            counts[key] = c + 1
            return full

        seg2 = sub_balanced_alerts(h[s0:s1], fn)
        h = h[:s0] + seg2 + h[s1:]
    return h


def _compact_excluded_rows(h, excluded):
    """Gỡ cặp hàng (chip + chi tiết) của mã _excluded khỏi các bảng vùng."""
    for t in excluded:
        pat = re.compile(
            r'<tr class="zchip-row" data-t="' + t + r'"><td colspan="\d+">'
            r'.*?</td></tr>\s*<tr><td><b>' + t + r'</b></td>.*?</tr>', re.S)
        h = pat.sub('', h)
        pat2 = re.compile(
            r'<tr class="zchip-row" data-t="' + t + r'"><td colspan="\d+">'
            r'.*?</td></tr>', re.S)
        h = pat2.sub('', h)
    return h


def _compact_caps(h):
    """Trần khối cho các mục tin/tín hiệu: giữ các khối đầu (mới nhất /
    hành động xếp trước sẵn), gỡ phần đuôi dài. Khối cấu trúc miễn trừ."""
    for sec_id, cap in COMPACT_CAPS.items():
        span = _sec_span_by_id(h, sec_id)
        if not span:
            continue
        s0, s1 = span
        state = {"n": 0}

        def fn(full, inner):
            head = full.split(">", 1)[0]
            if (any(k in inner for k in _STRUCT_KEEP)
                    or 'lta-row' in head or 'secsummary' in full):
                return full
            state["n"] += 1
            return full if state["n"] <= cap else ""

        seg2 = sub_balanced_alerts(h[s0:s1], fn)
        h = h[:s0] + seg2 + h[s1:]
    return h


def _lta_clean_tail(tail):
    """Bỏ các cặp dòng vòng 'Mua ~.../Còn...' mồ côi + </span> lạc nằm
    SAU span zone (di tích bug lặp dòng ltalloc trước 31/10)."""
    tail = re.sub(r'(<br>\s*)?Mua ~[^<]*<br>\s*(Còn|Rớt) [^<]*', '', tail)
    tail = tail.replace('</span>', '')
    return tail


def _compact_ltalloc(h):
    """Thẻ LONG TERM gọn (ý Tom duyệt 31/10): quỹ 🔵/🔴 = thẻ hành động
    (chip + tên + dải rút gọn 1 cặp dòng + lý do chọn); quỹ 🟢/két =
    đúng 1 dòng (chip + khoảng cách tới mốc đổi màu). Xếp thẻ hành
    động lên trước. Giữ nguyên id lta-chip/lta-zone/lta-ret để pipeline cập
    nhật giá realtime + lãi ngày/tháng/năm không gãy (bài học 3/11: bản gọn
    cũ nuốt mất span lta-ret → job ltalloc-returns-daily fail liên tiếp)."""
    span = _sec_span_by_id(h, "sec-ltalloc")
    if not span:
        return h
    s0, s1 = span
    seg = h[s0:s1]

    def fn(full, inner):
        m = re.search(r'id="lta-row-([A-Z]{2,6})"', full)
        if not m:
            return full
        t = m.group(1)
        # GIỮ DÒNG XE companion (fix gốc 6/11 — vụ dòng xe on/off): hàng
        # được DỰNG LẠI từ chip+vùng+lãi nên dòng .levcomp mà
        # update_companion_lines vừa gắn ở đầu lượt bị bỏ rơi tại đây;
        # MỌI lượt refresh đều tự xóa dòng xe của IBIT/QQQM/VOO ngay
        # trong cùng lượt (chỉ lev_special_sync không chạy compact mới
        # giữ được -> bảng nhấp nháy theo 2 lịch cron). Mang theo
        # nguyên dòng levcomp gốc, gắn lại ở cuối hàng trước </div>.
        lev = ''
        _lm = re.search(r'<div class="levcomp[^>]*>', full)
        if _lm:
            _le = _levcomp_balanced_end(full, _lm.start())
            if _le is not None:
                lev = full[_lm.start():_le]
        # Giữ span lãi (lta-ret) để job returns-daily còn chỗ ghi — bản gọn
        # cũ nuốt mất span này nên updater fail 3 lượt liên tiếp (3/11).
        ret = ''
        rm = re.search(r'<span id="lta-ret-' + t + r'">[^<]*</span>', full)
        if rm:
            ret = rm.group(0)
        open_tag = full[:full.find('>') + 1]
        chip_m = re.search(r'<div class="lta-chip[^"]*" id="lta-chip-'
                           + t + r'">.*?</div>', full, re.S)
        chip = chip_m.group(0) if chip_m else ''
        zm = re.search(r'<span id="lta-zone-' + t + r'"[^>]*>', full)
        zone_open, zone_inner, tail = '', '', full
        if zm:
            zend = _balanced_span_end(full, zm.start())
            zone_open = zm.group(0)
            zone_inner = full[zm.end():zend - 7] if zend >= zm.end() + 7 else ''
            tail = full[zend:]
        tail = _lta_clean_tail(tail)
        is_action = ('lta-row-r' in open_tag) or ('lta-row-b' in open_tag)
        if not is_action:
            if t == 'SGOV' or not chip:
                body = (f'<b>{t}</b> — 💰 KÉT TIỀN — tiền 🔴 bán bớt về '
                        'đây nằm chờ; quỹ nào rớt 🔵 thì lấy ra mua nhiều thêm.')
                if zone_open:
                    body += ' ' + zone_open + 'Két không mua bán theo giá.</span>'
                return open_tag + body + ('<br>' + ret if ret else '') + lev + '</div>'
            dist = ''
            txt = re.sub(r'<[^>]+>', ' ', zone_inner)
            dm = re.search(r'(Còn [^<]{5,90}?sang (?:🔵|🔴)[^<]{0,40})', txt)
            if dm:
                dist = re.sub(r'\s+', ' ', dm.group(1)).strip()
            line = chip
            if zone_open:
                line += (' ' + zone_open
                         + (dist or '🟢 Mua định kỳ theo kỳ nạp.') + '</span>')
            return open_tag + line + ('<br>' + ret if ret else '') + lev + '</div>'
        # Thẻ hành động: tỉa thanh %, dòng vốn/nạp, dòng lãi giá.
        name = ''
        nm = re.search(r'(<b>' + t + r'</b>.*?)(?=<div style="background|💰'
                       r'|<span id="lta-zone)', full, re.S)
        if nm:
            name = nm.group(1)
        znew = ''
        if zone_open:
            cut = zone_inner.find('Còn ')
            if cut != -1:
                endline = zone_inner.find('<', cut)
                zcontent = zone_inner[:endline if endline != -1
                                      else len(zone_inner)]
            else:
                zcontent = zone_inner
            znew = zone_open + zcontent + '</span>'
        why = ''
        wm = re.search(r'🎯 Vì sao chọn:[^<]*', tail)
        if wm:
            why = '<br>' + wm.group(0).strip()
        return open_tag + chip + name + znew + why + ('<br>' + ret if ret else '') + lev + '</div>'

    seg = sub_balanced_alerts(seg, fn)
    # Xếp lại: thẻ hành động lên trước các dòng định kỳ (khối lta-row
    # liên tiếp nhau, chỉ cách nhau khoảng trắng).
    rows = []
    pat = re.compile(r'<div class="alert lta-row[^>]*>')
    pos = []
    i = 0
    while True:
        mm = pat.search(seg, i)
        if not mm:
            break
        depth, j = 0, mm.start()
        while True:
            o = seg.find('<div', j)
            c = seg.find('</div>', j)
            if c == -1:
                j = len(seg)
                break
            if o != -1 and o < c:
                depth += 1
                j = o + 4
            else:
                depth -= 1
                j = c + 6
                if depth == 0:
                    break
        pos.append((mm.start(), j))
        i = j
    if len(pos) >= 2:
        contiguous = all(seg[pos[k][1]:pos[k + 1][0]].strip() == ''
                         for k in range(len(pos) - 1))
        if contiguous:
            blocks = [seg[a:b] for a, b in pos]
            blocks.sort(key=lambda b: 0 if ('lta-row-r' in b[:80]
                                            or 'lta-row-b' in b[:80]) else 1)
            seg = seg[:pos[0][0]] + ''.join(blocks) + seg[pos[-1][1]:]
    return h[:s0] + seg + h[s1:]


def _compact_summary(h, sec_id):
    """Dòng tóm ⚡ đầu mục vùng: đếm trạng thái từ chip trong mục —
    mở mục 3 giây là nắm tình hình (Tom lệnh 31/10)."""
    span = _sec_span_by_id(h, sec_id)
    if not span:
        return h
    s0, s1 = span
    seg = h[s0:s1]
    # FIX 02/11: đếm theo token đầy đủ 'zchip zchip-X' — bản cũ đếm 'zchip-r'
    # dính cả class 'zchip-row' của mọi hàng bảng → số 🔴 phình gấp nhiều lần.
    g = seg.count('zchip zchip-g')
    y = seg.count('zchip zchip-y')
    r = seg.count('zchip zchip-r')
    n = seg.count('zchip zchip-n')
    if g + y + r + n == 0:
        return h
    parts = []
    if g:
        parts.append(f"🟢 {g} trong vùng")
    if y:
        parts.append(f"🟡 {y} dưới vùng")
    if r:
        parts.append(f"🔴 {r} gãy cắt")
    if n:
        parts.append(f"⚪ {n} trên vùng")
    line = ('<div class="secsummary">⚡ TRONG MỤC: '
            + ' · '.join(parts) + '</div>')
    if 'secsummary' in seg:
        seg = re.sub(r'<div class="secsummary">.*?</div>', line, seg, count=1)
    elif '</h2>' in seg:
        seg = seg.replace('</h2>', '</h2>' + line, 1)
    else:
        return h
    return h[:s0] + seg + h[s1:]


def _sort_ltalloc_actions(h):
    """Quỹ LONG TERM có tín hiệu HÀNH ĐỘNG (hàng mang class lta-row-r =
    🔴 BÁN BỚT / lta-row-b = 🔵 MUA NHIỀU) tự nổi lên ĐẦU nhóm hàng quỹ
    trong sec-ltalloc (luật Tom 31/10: có tín hiệu mua/bán là phải show
    lên trên). 🟢/két giữ nguyên thứ tự phân bổ. Chỉ hoán đổi vị trí các
    khối hàng quỹ với nhau (stack-scan cân bằng), không đụng nội dung."""
    i = h.find('id="sec-ltalloc"')
    if i == -1:
        return h
    j = h.find('id="sec-lt9"', i)
    if j == -1:
        j = min(len(h), i + 60000)
    seg = h[i:j]
    starts = [m for m in re.finditer(
        r'<div class="alert lta-row[^"]*" id="lta-row-[A-Z]+"', seg)]
    if len(starts) < 2:
        return h
    blocks = []
    for m in starts:
        end = _levcomp_balanced_end(seg, m.start())
        if end is None:
            return h
        blocks.append((m.start(), end, seg[m.start():end]))

    def rank(b):
        if 'lta-row-r' in b[2][:120]:
            return 0
        if 'lta-row-b' in b[2][:120]:
            return 1
        return 2

    order = sorted(range(len(blocks)), key=lambda k: rank(blocks[k]))
    if order == list(range(len(blocks))):
        return h
    out, prev = [], 0
    for slot, src_i in zip(blocks, order):
        out.append(seg[prev:slot[0]])
        out.append(blocks[src_i][2])
        prev = slot[1]
    out.append(seg[prev:])
    return h[:i] + ''.join(out) + h[j:]


def board_compact(h):
    """GỌN TOÀN BẢNG — chạy cuối pipeline, trước stamp (Tom 31/10)."""
    # VÁ 03/12 (miễn trừ WHALE-AUTO + REBOUND-AUTO — cùng gốc với vá
    # prune_old_alerts): _compact_chip_dedup giữ tối đa 2 bản/chip
    # (mã, chữ ký trạng thái) trên toàn bảng — sau khi update_alert_chips
    # thay tiêu đề khối whale bằng khung zchip, khối whale trông như 1
    # bản chip thường (bằng chứng ACC/vol/cớ KHÔNG nằm trong key) nên
    # bị xóa khi mã đã có 2 chip cùng trạng thái ở mục khác (chuỗi test
    # 03/12: board_compact ăn mất khối OKTA, live ăn mất SMMT). Tách 2
    # span marker ra trước mọi pass compact rồi gắn lại nguyên vẹn.
    # VÁ 04/12 (Tom bắt lỗi mục ĐÒN BẨY mất SPCX/TSLA): cùng gốc —
    # _compact_chip_dedup ăn sạch khối cặp LEV-PAIRS của TSLA/NVDA/AMD/
    # SKHY/ANT/SNDK/ARM (mã có mặt ở nhiều mục nên chip trong khối cặp
    # luôn là "bản thứ 3+" cùng chữ ký trạng thái). Chuỗi test 04/12:
    # update_leverage_pairs dựng đủ 93 khối -> board_compact còn 78,
    # 7 mã về 0. Miễn trừ cả vùng LEV-PAIRS như WHALE/REBOUND.
    # VÁ 07/12 (SNDK -12% trong vùng $86-91, vol 1.6x, mất khỏi
    # sec-daytrade dù rebuild_daytrade đã dựng: dedup giữ tối đa 2 bản
    # chip (mã, trạng thái) — SNDK đã đủ 2 bản 🟢 TRONG VÙNG ở
    # sec-urgent + sec-radar (ưu tiên cao hơn) nên khối daytrade bị
    # xóa. Cùng gốc LEV-PAIRS 04/12 — miễn trừ cả DAY-HOT-AUTO.)
    _kept = []
    for _tag in ("WHALE-AUTO", "REBOUND-AUTO", "LEV-PAIRS",
                 "SHARKRANK-AUTO", "CLUB-AUTO", "DAY-HOT-AUTO"):
        _mark = f"<!-- {_tag} -->"
        _s = h.find(_mark)
        if _s != -1:
            _e = h.find(f"<!-- /{_tag} -->", _s)
            if _e != -1:
                _e += len(f"<!-- /{_tag} -->")
                _ph = f"@@{_tag}-KEEP@@"
                _kept.append((_ph, h[_s:_e]))
                h = h[:_s] + _ph + h[_e:]
    excluded = set()
    try:
        # load_zones() đã lọc khóa _ khỏi ZONES -> đọc thẳng zones.json
        # (cùng mẫu các hàm shark_focus/steel_net trong file này).
        _zp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "zones.json")
        excluded = set(json.load(open(_zp, encoding="utf-8"))
                       .get("_excluded", []))
    except Exception:
        excluded = set()
    for sec_id in re.findall(r'<div class="sec" id="([^"]+)"', h):
        h, _rm = dedup_alert_section(h, sec_id)
    h = _compact_chip_dedup(h, excluded)
    if excluded:
        h = _compact_excluded_rows(h, excluded)
    h = _compact_caps(h)
    h = _compact_ltalloc(h)
    h = _sort_ltalloc_actions(h)
    for sec_id in _SUMMARY_SECS:
        h = _compact_summary(h, sec_id)
    for _ph, _seg in _kept:
        h = h.replace(_ph, _seg, 1)
    return h


# =====================================================================
# THỐNG NHẤT KIỂU KHỐI TOÀN BẢNG (Tom duyệt mẫu 🔥 HOT 5/11): mọi khối
# mã theo khuôn 4 phần — (1) khung đầu khối màu theo trạng thái ghi đủ
# MÃ · trạng thái · Giá · Vùng · Chốt · Cắt (zchip/lta-chip, các pass
# trên lo), (2) dòng xe (companion/levveh lo), (3) ghi chú ngắn sẵn có,
# (4) CHÂN KHỐI 'Giá trực tiếp • cập nhật HH:MM PT DD/MM'. Pass này lo
# phần (4) + dọn dòng 🎯 bộ-số rời trong alert đã có khung (1 khối chỉ
# 1 bộ số). Chạy CUỐI pipeline (sau board_compact, trước stamp) ở MỌI
# mode; fail-soft từng section — lỗi 1 mục không chết cả lượt.
# =====================================================================
_FOOT_PAT = re.compile(
    r"Giá trực tiếp • cập nhật \d{1,2}:\d{2} PT \d{2}/\d{2}")
_FOOT_TABLE_SECS = {"sec-so2": 4, "sec-so3": 4,
                    "sec-etf": 4, "sec-etf16": 4, "sec-steelnet": 5,
                    "sec-radar": 4, "sec-dram": 4}
# sec-longterm ĐÃ RA khỏi bảng (09/12 12:50): convert_longterm_blocks
# chuyển sang khối gemblock (chân khối do modern_block_html +
# _FOOT_PAT làm tươi toàn cục lo), không còn hàng blkfoot-row.
_FOOT_ALERT_SECS = ("sec-special", "sec-tickets", "sec-topfocus",
                    "sec-news", "sec-ahshark", "sec-asia", "sec-urgent",
                    "sec-tinhhoa", "sec-hot", "sec-crypto", "sec-plan",
                    "sec-daytrade", "sec-cudem", "sec-radar",
                    "sec-bauvat",
                    "sec-swing", "sec-lt9", "sec-ltalloc", "sec-leverage")
_DUP_TGT_PAT = re.compile(
    r'<div style="margin-top:4px;font-weight:800">🎯[^<]*</div>')


def _foot_stamp():
    return now_pt().strftime("%H:%M PT %d/%m")


def _alert_qualifies(full, sec):
    if ('data-achip=' in full or "class='tk'" in full
            or 'lta-chip' in full or 'data-fchip=' in full
            or '<div class="zchip' in full):
        return True
    # khối CANH THÊM của sec-special: nhiều mã trong 1 alert prose,
    # mỗi mã đã có dòng companion — vẫn là khối mã, gắn 1 chân chung.
    return sec == "sec-special" and "CANH THÊM" in full


def _foot_alerts_in_seg(seg, sec, foot_txt):
    """Gắn/cập nhật chân khối cho từng alert CÂN BẰNG trong 1 section."""
    script_spans = [(m.start(), m.end()) for m in
                    re.finditer(r'<script[^>]*>.*?</script>', seg, re.S)]

    def _in_script(pos):
        return any(s <= pos < e for s, e in script_spans)

    pat = re.compile(r'<div class=["\']alert[^>]*>')
    out, i = [], 0
    while True:
        m = pat.search(seg, i)
        if not m:
            out.append(seg[i:])
            break
        if _in_script(m.start()):
            e = next(e for s, e in script_spans if s <= m.start() < e)
            out.append(seg[i:e])
            i = e
            continue
        end = _levcomp_balanced_end(seg, m.start())
        if end is None:
            out.append(seg[i:])
            break
        full = seg[m.start():end]
        out.append(seg[i:m.start()])
        if _alert_qualifies(full, sec):
            if 'data-achip=' in full:
                # số đã nằm ở khung đầu khối -> bỏ dòng 🎯 bộ-số rời
                # (mẫu lt9/ahshark cũ) cho 1 khối chỉ còn 1 bộ số.
                def _dup(mm):
                    return "" if ("Vùng mua" in mm.group(0)
                                  and "Cắt" in mm.group(0)) else mm.group(0)
                full = _DUP_TGT_PAT.sub(_dup, full)
            if "Giá trực tiếp • cập nhật" not in full:
                pos = full.rfind("</div>")
                if pos > 0:
                    full = (full[:pos]
                            + f'<br><span class="t blkfoot">{foot_txt}'
                              '</span>' + full[pos:])
        out.append(full)
        i = end
    return ''.join(out)


def ensure_block_footers(h):
    try:
        foot_txt = f"Giá trực tiếp • cập nhật {_foot_stamp()}"
        # 1) làm tươi giờ MỌI chân khối sẵn có trên toàn bảng
        h = _FOOT_PAT.sub(foot_txt, h)
        # VÁ GỐC 23/12 (kiểm số 13:45): chân khối dạng "cập nhật đóng
        # cửa DD/MM" (317 chỗ) và "Giá đóng cửa DD/MM • kiểm số ..."
        # (18 chỗ) không khớp _FOOT_PAT nên hóa thạch ở 22/12 trong
        # khi giá đã là đóng 23/12. Chuẩn hoá về chân giờ chuẩn —
        # không tự nhận "kiểm số" khi chưa kiểm.
        h = re.sub(r"Giá trực tiếp • cập nhật đóng cửa \d{2}/\d{2}",
                   foot_txt, h)
        h = re.sub(r"Giá đóng cửa \d{2}/\d{2} • kiểm số 13:45 PT "
                   r"\d{2}/\d{2}", foot_txt, h)
        # Header bảng "Mã Giá đóng cửa DD/MM" (sec-etf/sec-dram) +
        # nhãn "Giá NAV DD/MM" mục cổ tức (226 chỗ kẹt 27/11) cũng
        # hóa thạch cùng bệnh — chuẩn hoá theo phiên đóng gần nhất.
        _now = now_pt()
        _hol = {"2026-11-26", "2026-12-25", "2027-01-01",
                "2027-01-18", "2027-02-15", "2027-03-26",
                "2027-05-31", "2027-06-18", "2027-07-05",
                "2027-09-06", "2027-11-25", "2027-12-24"}
        _cd = _now.date()
        if ((_now.hour, _now.minute) < (13, 5) or _cd.weekday() >= 5
                or _cd.isoformat() in _hol):
            _cd = _prev_trading_day(_cd)
            while _cd.isoformat() in _hol:
                _cd = _prev_trading_day(_cd)
        h = re.sub(r"(Mã )Giá đóng cửa \d{2}/\d{2}",
                   rf"\g<1>Giá đóng cửa {_cd.strftime('%d/%m')}", h)
        h = re.sub(r"Giá NAV \d{2}/\d{2}",
                   f"Giá trực tiếp {_now.strftime('%d/%m')}", h)
        # 2) alert blocks theo từng section
        for sec in _FOOT_ALERT_SECS:
            try:
                m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>',
                              h)
                if not m:
                    continue
                s0 = m.start()
                nxt = h.find('<div class="sec"', s0 + 10)
                seg = h[s0:nxt if nxt != -1 else len(h)]
                seg2 = _foot_alerts_in_seg(seg, sec, foot_txt)
                if seg2 != seg:
                    h = h[:s0] + seg2 + h[s0 + len(seg):]
            except Exception as e:
                print(f"  ! footers {sec}: {e}", file=sys.stderr)
        # 3) khối 👑 FOCUS (div border-top vàng, không phải div.alert)
        try:
            for fm in reversed(list(re.finditer(r'data-fchip="([A-Z]+)"',
                                                h))):
                bs = h.rfind('<div style="border-top:1px solid '
                             'rgba(212,175,55,.45)', 0, fm.start())
                if bs == -1 or fm.start() - bs > 400:
                    continue
                be = _levcomp_balanced_end(h, bs)
                if be is None:
                    continue
                blk = h[bs:be]
                if "Giá trực tiếp • cập nhật" in blk:
                    continue
                pos = blk.rfind("</div>")
                if pos > 0:
                    blk = (blk[:pos]
                           + f'<br><span class="t blkfoot">{foot_txt}'
                             '</span>' + blk[pos:])
                    h = h[:bs] + blk + h[be:]
        except Exception as e:
            print(f"  ! footers FOCUS: {e}", file=sys.stderr)
        # 4) bảng: hàng chân blkfoot-row ngay cuối mỗi khối mã
        for sec, colspan in _FOOT_TABLE_SECS.items():
            try:
                m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>',
                              h)
                if not m:
                    continue
                s0 = m.start()
                nxt = h.find('<div class="sec"', s0 + 10)
                if nxt != -1:
                    seg = h[s0:nxt]
                    send = nxt
                else:
                    b = _sec_bounds(h, sec)
                    if not b:
                        continue
                    seg = h[b[0]:b[1]]
                    send = b[1]
                rows = [(mm.start(), mm.end(), mm.group(0))
                        for mm in re.finditer(r"<tr[^>]*>.*?</tr>",
                                              seg, re.S)]
                blocks = []  # (ticker, last_row_end, has_foot)
                cur = None
                for rs, rend, rtxt in rows:
                    zm = re.search(r'class="zchip-row" data-t="([A-Z]+)"',
                                   rtxt)
                    mm2 = re.match(r'<tr><td><b>([A-Z]{2,6})</b></td>',
                                   rtxt)
                    fm2 = re.search(r'class="blkfoot-row" data-t="([A-Z]+)"',
                                    rtxt)
                    t = (zm.group(1) if zm else
                         mm2.group(1) if mm2 else
                         fm2.group(1) if fm2 else None)
                    if zm or mm2:
                        if cur and cur[0] != t:
                            blocks.append(cur)
                            cur = None
                        if cur is None:
                            cur = [t, rend, False, bool(zm)]
                        else:
                            cur[1] = rend
                            cur[3] = cur[3] or bool(zm)
                    elif fm2:
                        if cur and cur[0] == t:
                            cur[1] = rend
                            cur[2] = True
                    elif 'class="levcomp-row"' in rtxt:
                        if cur:
                            cur[1] = rend
                if cur:
                    blocks.append(cur)
                for t, last_end, has_foot, has_chip in reversed(blocks):
                    if has_foot or not has_chip:
                        continue
                    frow = (f'<tr class="blkfoot-row" data-t="{t}">'
                            f'<td colspan="{colspan}">'
                            f'<span class="t">{foot_txt}</span>'
                            '</td></tr>')
                    seg = seg[:last_end] + frow + seg[last_end:]
                h = h[:s0] + seg + h[send:]
            except Exception as e:
                print(f"  ! footers-table {sec}: {e}", file=sys.stderr)
    except Exception as e:
        print(f"  ! block footers: {e}", file=sys.stderr)
    return h


def dash_top_merge(h):
    """🧭 BẢNG ĐIỀU KHIỂN ĐẦU BẢNG — Tom lệnh 3/11 (~12:47 PT, kèm ảnh chụp):
    4 dải rời ở đầu bảng (Bull vs Bear + Chế độ thị trường + VIX + Fear&Greed/
    Cổng săn) lặp số nhau, đọc rối — GOM THÀNH 1 KHỐI GỌN duy nhất, nhìn là
    focus. Hàm chạy CUỐI pipeline, ngay trước stamp_version ở MỌI mode: các
    writer cũ vẫn ghi 4 div riêng như thường (giữ nguyên logic/số liệu), hàm
    này trích số thật từ chính 4 div đó, XÓA cả 4, chèn 1 card #dashTop bọc
    marker DASHTOP-START/END ngay sau badge 'Cập nhật lần cuối'. Thiếu <2 div
    hoặc thiếu anchor -> giữ nguyên h (an toàn). Lần chạy sau: writer ghi lại
    4 div mới, merge xóa card cũ theo marker rồi dựng card mới — không chồng.
    """
    import html as _html

    def grab(pat):
        m = re.search(pat, h, re.S)
        return m.group(0) if m else ""

    def text_of(div):
        t = re.sub(r"<br\s*/?>", " | ", div)
        t = re.sub(r"<[^>]+>", " ", t)
        return " ".join(_html.unescape(t).split())

    bb = grab(r'<div class="bullbear" id="bullBear".*?</div>')
    rg = grab(r'<div class="regime" id="regimeStrip".*?</div>')
    vx = grab(r'<div class="note[^"]*" id="vix-gauge">.*?</div>')
    fg = grab(r'<div class="note[^"]*" id="fg-gauge">.*?</div>')
    if sum(bool(x) for x in (bb, rg, vx, fg)) < 2:
        return h
    if not re.search(r'<span class="updated">.*?</span>', h, re.S):
        return h

    # --- Bull vs Bear: verdict + phần số chỉ số ---
    bb_t = text_of(bb)
    bb_t = re.sub(r"^.*?BULL vs BEAR — ", "", bb_t)
    bb_t = re.sub(r" • \d{1,2}:\d{2} PT • .*$", "", bb_t)
    m = re.match(r"(\S+ [A-ZÀ-Ỹ ]+?) ((?:S&P|Nasdaq|Dow).*)", bb_t)
    bb_head, bb_rest = (m.group(1), m.group(2)) if m else (bb_t, "")

    # --- Chế độ: nhãn + dòng MA + ghi chú hành động ---
    rg_t = text_of(rg)
    m = re.search(r"CHẾ ĐỘ THỊ TRƯỜNG — (.+?) (SPY \$.*?) · theo ", rg_t)
    rg_label, rg_idx = (m.group(1), m.group(2)) if m else ("", "")
    rg_note = rg_t.split(" | ", 1)[1] if " | " in rg_t else ""
    accent = ("#dc2626" if "PHÒNG THỦ" in rg_label else
              "#16a34a" if "TẤN CÔNG" in rg_label else "#eab308")

    # --- VIX: số + nhãn ---
    vx_t = text_of(vx)
    m = re.search(r"VIX ([\d.]+) — (.+?) kiểm tra", vx_t)
    vx_s = f"VIX {m.group(1)} ({m.group(2)})" if m else ""

    # --- Fear & Greed: điểm + rating + cổng săn ---
    fg_t = text_of(fg)
    m = re.search(r"Fear & Greed ([\d.]+) — ([A-Z ]+)", fg_t)
    fg_s = f"F&G {m.group(1)} {m.group(2).strip()}" if m else ""
    gate = ("🦈 CỔNG SĂN MỞ" if "CỔNG SĂN MỞ" in fg_t else
            "🔒 CỔNG SĂN ĐÓNG" if "CỔNG SĂN ĐÓNG" in fg_t else "")

    E = _html.escape

    def _num(s):
        try:
            return float(str(s).replace(",", ""))
        except Exception:
            return None

    def _vn_pct(x):
        return f"{x:+.1f}".replace(".", ",") + "%"

    # ===== DASHTOP V3 — Tom lệnh thu gọn 3/11 ~14:15 PT: bản v2 chiếm nửa
    # màn hình phone, phải thu nhỏ lại một nửa. V3 gộp dòng: (1) dòng đầu =
    # CHẾ ĐỘ + VIX + F&G; (2) thanh F&G gradient mỏng; (3-4) SPY/QQQ đòi lại
    # MA20, thanh mỏng; (5) PHE % 1 dòng + thanh kéo co mỏng; (6) ghi chú
    # rút gọn 1 dòng + cổng săn. Bỏ: dòng futures, điểm phe thô, hero F&G
    # 2 dòng, đuôi dài "còn ... nữa mới tới MA20". Chữ giữ cỡ rõ nét.
    # Thiếu dữ liệu cốt lõi -> rơi về layout v1 ở ngay dưới.
    body = None
    _reclaimed20 = False  # VÁ GỐC 01/12 13:27 PT — cả hai đã đòi lại MA20?
    try:
        _ms = re.search(r"SPY \$([\d,]+(?:\.\d+)?) · MA20 \$([\d,]+(?:\.\d+)?)", rg_t)
        _mq = re.search(r"QQQ \$([\d,]+(?:\.\d+)?) · MA20 \$([\d,]+(?:\.\d+)?)", rg_t)
        _mp = re.search(r"điểm phe ([+-]?[\d.]+)", bb_t)
        _mf = re.search(r"Fear & Greed ([\d.]+) — ([A-Z ]+)", fg_t)
        if _ms and _mq and _mp and _mf and rg_label:
            _spy = (_num(_ms.group(1)), _num(_ms.group(2)))
            _qqq = (_num(_mq.group(1)), _num(_mq.group(2)))
            _reclaimed20 = _spy[0] > _spy[1] and _qqq[0] > _qqq[1]
            _score = float(_mp.group(1))
            _fgv = float(_mf.group(1))
            _rating_vn = {"EXTREME FEAR": "CỰC KỲ SỢ HÃI", "FEAR": "SỢ HÃI",
                          "NEUTRAL": "TRUNG LẬP", "GREED": "THAM LAM",
                          "EXTREME GREED": "CỰC KỲ THAM LAM"}.get(
                              _mf.group(2).strip(), _mf.group(2).strip())
            _vx_html = ""
            if vx_s:
                _mvx = re.search(r"VIX ([\d.]+)", vx_s)
                _vxn = float(_mvx.group(1)) if _mvx else 0.0
                _vxc = ("#f87171" if _vxn >= 25 else "#fb923c" if _vxn >= 20
                        else "#eab308" if _vxn >= 15 else "#4ade80")
                _vx_html = f' · 🌡️ <b style="color:{_vxc}">{E(vx_s)}</b>'
            _prev = ""
            try:
                _fgp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "fear_greed.json")
                _stf = json.load(open(_fgp, encoding="utf-8"))
                if _stf.get("prev_close"):
                    _prev = f' · hôm qua {_stf["prev_close"]:.0f}'
            except Exception:
                pass
            _fgc = ("#f97316" if _fgv <= 25 else "#eab308" if _fgv <= 45 else
                    "#a3a380" if _fgv <= 55 else "#84cc16" if _fgv <= 75
                    else "#16a34a")

            def _ma20_row(tk, cm):
                close, ma20 = cm
                d = (close / ma20 - 1) * 100 if ma20 else 0.0
                if d >= 0:
                    fill, col, tail = 100, "#16a34a", "ĐÃ ĐÒI LẠI MA20 ✓"
                else:
                    fill = max(4, min(96, 100 + d * 8))
                    col = "#eab308" if d >= -3 else "#dc2626"
                    tail = f"{_vn_pct(d)} tới MA20"
                bar = ('<span class="dt-bar" style="display:inline-block;width:84px;height:8px;'
                       'background:rgba(148,163,184,.25);border-radius:4px;'
                       'overflow:hidden;vertical-align:middle;margin:0 6px">'
                       f'<span style="display:block;height:100%;width:{fill:.0f}%;'
                       f'background:{col}"></span></span>')
                return (f'<div class="dt-ma">{tk} <b>${close:,.0f}</b> → MA20 ${ma20:,.0f} '
                        f'{bar}<b class="dt-pct" style="color:{col}">{tail}</b></div>')

            _bull = max(3, min(97, round(50 + _score * 12)))
            _bear = 100 - _bull
            # Tom 3/11 ~14:28: bỏ dòng 📌 dài — trạng thái cổng mua MỞ/ĐÓNG
            # chuyển xuống dòng cuối của khối dạng badge highlight (xem footer).
            _rows3 = [
                (f'<div style="font-size:15px">🧭 <b>CHẾ ĐỘ — {E(rg_label)}</b>'
                 f'{_vx_html}<span class="dt-sep"> · </span><span class="dt-fg">😨 FEAR & GREED <b style="color:{_fgc};font-size:19px">'
                 f'{_fgv:.0f}</b> <b>{E(_rating_vn)}</b>'
                 f'<span style="color:#c9d6f2;font-size:12px;margin-left:6px">'
                 f'hôm nay {_fgv:.1f}{_prev}</span></span></div>'),
                ('<div style="position:relative;height:6px;border-radius:3px;'
                 'margin:4px 0 5px;background:linear-gradient(90deg,#dc2626,'
                 '#f97316,#eab308,#84cc16,#16a34a)">'
                 f'<div style="position:absolute;top:-2px;left:calc({_fgv:.0f}% - 2px);'
                 'width:4px;height:11px;background:#fff;border-radius:2px;'
                 'box-shadow:0 0 4px rgba(0,0,0,.7)"></div></div>'),
                _ma20_row("SPY", _spy),
                _ma20_row("QQQ", _qqq),
                (f'<div style="margin-top:4px">🐂 <b style="color:#4ade80">'
                 f'BULL {_bull}%</b> · 🐻 <b style="color:#f87171">BEAR '
                 f'{_bear}%</b></div>'),
                ('<div style="height:7px;border-radius:4px;overflow:hidden;'
                 'background:#dc2626;margin:3px 0 1px">'
                 f'<div style="height:100%;width:{_bull}%;background:#16a34a">'
                 '</div></div>'),
            ]
            body = "".join(_rows3)
    except Exception:
        body = None
    if body is None:
        rows = []
        if rg_label:
            idx = f' <span style="color:#9fb3d9">{E(rg_idx)}</span>' if rg_idx else ""
            rows.append(f"<div>🧭 <b>CHẾ ĐỘ — {E(rg_label)}</b>{idx}</div>")
        if bb_head:
            rest = f' <span style="color:#9fb3d9">{E(bb_rest)}</span>' if bb_rest else ""
            rows.append(f"<div>⚔️ <b>PHE — {E(bb_head)}</b>{rest}</div>")
        fear_bits = vx_s or ""
        if fg_s or fear_bits:
            fb = f' <span style="color:#9fb3d9">{E(fear_bits)}</span>' if fear_bits else ""
            rows.append(f"<div>😨 <b>SỢ HÃI — {E(fg_s)}</b>{fb}</div>")
        if not rows:
            return h
        body = "".join(rows)
    # Tom 3/11 ~14:28: highlight CỔNG MUA MỞ/ĐÓNG ở dòng cuối khối (thay dòng 📌)
    # VÁ GỐC 01/12 13:27 PT — đèn đỏ theo MA50, MA20 chỉ là mốc trong phiên:
    # đã đòi lại MA20 mà vẫn đỏ thì footer phải nói MA50, không nói MA20 nữa.
    if "TẮT" in (rg_note or "") or "PHÒNG THỦ" in (rg_label or ""):
        _wait = (" chờ SPY/QQQ đòi lại MA50" if _reclaimed20
                 else " chờ SPY/QQQ đòi lại MA20")
        _gate_badge = ('<span style="background:#7f1d1d;color:#fff;padding:1px 8px;'
                       'border-radius:6px;font-weight:800">⛔ KHÔNG MUA MÃ MỚI</span>'
                       f'<span class="dt-note">{_wait}</span>')
    elif "TRUNG LẬP" in (rg_label or ""):
        _gate_badge = ('<span style="background:#92400e;color:#fff;padding:1px 8px;'
                       'border-radius:6px;font-weight:800">⚠️ MUA MỚI: HẠN CHẾ</span>'
                       '<span class="dt-note"> chờ xác nhận đảo chiều</span>')
    elif rg_label:
        _gate_badge = ('<span style="background:#14532d;color:#fff;padding:1px 8px;'
                       'border-radius:6px;font-weight:800">✅ MUA MỚI: MỞ</span>'
                       '<span class="dt-note"> mua theo vùng duyệt</span>')
    else:
        _gate_badge = "Bảng điều khiển đầu bảng"
    # Tom 3/11 18:59 PT: monitor OK nhung phone bi rot dong/che khu ->
    # media-query chi cho man hep (<=640px), desktop giu nguyen 100%.
    # Style nam TRONG card (rebuild moi render) nen khong ton tai ban sao lac.
    _dt_css = ('<style>@media (max-width:640px){'
               '#dashTop .dt-sep{display:none}'
               '#dashTop .dt-fg{display:block;margin-top:1px}'
               '#dashTop .dt-bar{width:50px!important}'
               '#dashTop .dt-pct{white-space:nowrap}'
               '#dashTop .dt-note{white-space:nowrap}'
               '#dashTop .dt-upd{white-space:nowrap}'
               '#dashTop .dt-foot{padding-right:44px}'
               '}</style>')
    card = ("<!-- DASHTOP-START -->\n"
            f'<div class="dashtop" id="dashTop" style="border:2px solid #d4af37;'
            f"border-left:7px solid {accent};border-radius:12px;padding:8px 11px;"
            f'margin:6px 0 2px;background:rgba(212,175,55,.06);font-size:13.5px;'
            f'line-height:1.45">' + _dt_css + body +
            f'<div class="dt-legend" style="font-size:12px;margin-top:3px">'
            f'🟨 MÃ GỐC · 🟦 XE 2x · 🌙 XE CHẠY ĐÊM 24H</div>' +
            f'<div class="dt-foot" style="font-size:12px;margin-top:4px">{_gate_badge}'
            f'<span class="dt-upd" style="opacity:.65"> · cập nhật {now_pt().strftime("%H:%M")} PT</span>'
            f"</div></div>\n<!-- DASHTOP-END -->\n")

    for pat in (r'<div class="bullbear" id="bullBear".*?</div>\n?',
                r'<div class="regime" id="regimeStrip".*?</div>\n?',
                r'<div class="note[^"]*" id="vix-gauge">.*?</div>\n?',
                r'<div class="note[^"]*" id="fg-gauge">.*?</div>\n?',
                r"<!-- DASHTOP-START -->.*?<!-- DASHTOP-END -->\n?"):
        h = re.sub(pat, "", h, flags=re.S)
    h2, c = re.subn(r'(<span class="updated">.*?</span>)', r"\g<1>\n" + card,
                    h, count=1, flags=re.S)
    return h2 if c else h


def boom_reapply(h):
    """💥 MÃ SẮP BUNG — vẽ lại khối sự kiện nhị phân từ boom_watch.json
    (state duy nhất, do boom_block.py sở hữu) ngay trước khi ghi file.

    GỐC RỄ vụ block trống 5/11: quick_refresh đọc index.html vào bộ nhớ
    đầu lượt, boom_block.py render sau đó, lượt quick_refresh ghi lại bản
    cũ trong bộ nhớ -> 5 mã biến mất; deploy sau đó đẩy bản trống lên live
    (live v=20261105140524 trống dù v=20261105140136 đã verify đủ 5 mã).
    Miễn trừ prune (boom-item) chỉ giữ mã ĐÃ CÓ lúc đọc — không cứu được
    lượt đọc trước lúc render. Vẽ lại từ state lúc ghi thì mọi writer —
    đọc trước hay sau render — đều ghi đúng khối hiện tại. Chạy cùng vị
    trí với dash_top_merge (cuối pipeline, mọi mode). Lỗi đọc state ->
    giữ nguyên h, không chặn pipeline.
    """
    try:
        import boom_block
        st = boom_block.load_state()
        block = boom_block.render_block(st)
        out, _how = boom_block.apply_to(h, block)
        return out if out is not None else h
    except Exception as e:
        print(f"  ! boom_reapply: {e}", file=sys.stderr)
        return h


def restyle_pills(h):
    """CHUẨN HOÁ HIGHLIGHT TOÀN BẢNG (Tom lệnh 01/12 14:01 — "highlight
    tên mã cho TẤT CẢ các mã trên web, cùng phong cách hiện đại"; vụ
    TSM/TSMX trong mục ĐẶC BIỆT còn dải cũ): các khối được GIỮ NGUYÊN
    qua lượt refresh (đặc biệt/swing/khối guard giữ) mang dải
    zonepills KIỂU CŨ (nền .28 pastel, không chip tên, không ô giá)
    trong khi khối mới render đã sang khuôn 15px + chip tên. Hàm này
    chạy ở cuối pipeline như boom_reapply: quét MỌI dải zonepills
    kiểu cũ trong tài liệu và THAY bằng dải render mới từ
    zones.json + prices của chính mã đó (gốc: chip tên vàng + ô giá;
    xe: dịch tỉ lệ + chip tên xanh + ô trăng). Dải đã đúng khuôn
    (có font-size:15px) -> bỏ qua, idempotent. Lỗi -> giữ nguyên h.
    """
    try:
        zones = _zones_local()
        if isinstance(zones, tuple):
            zones = zones[0]
        try:
            _pj = json.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "prices.json")))["q"]
            prices = {k: tuple(v) for k, v in _pj.items()}
        except Exception:
            prices = {}
        if not zones or not prices:
            return h
        pat = re.compile(r'<div class="zonepills".*?</div>', re.S)
        out = []
        last = 0
        n_fix = 0
        _SKIP_SEC = ('sec-dividend', 'sec-ltalloc', 'sec-etf',
                     'sec-lt9', 'sec-crypto', 'sec-tinhhoa')

        def _sec_of(pos):
            j = h.rfind('<div class="sec"', 0, pos)
            if j < 0:
                return ""
            m2 = re.search(r'id="([^"]+)"', h[j:j + 200])
            return m2.group(1) if m2 else ""

        for m in pat.finditer(h):
            s, e = m.span()
            old = m.group(0)
            if "font-size:15px" in old:
                continue
            if _sec_of(s) in _SKIP_SEC:
                continue
            back = h[max(0, s - 6000):s]
            am = list(re.finditer(r'data-achip="([A-Z0-9.]+)"', back))
            if not am:
                continue
            # dải của dòng levhot (dải đầu mục Đòn Bẩy) không có
            # achip riêng — renderer leverage tự lo, đừng suy mã sai
            if back.rfind("levhot-row") > am[-1].start():
                continue
            u = am[-1].group(1)
            new = None
            if back[-40:].rstrip().endswith("<br>"):
                vm = list(re.finditer(r'data-px="([A-Z0-9.]+)"',
                                      back[-1200:]))
                z = zones.get(u) or {}
                if vm and z.get("entry") and u in prices \
                        and vm[-1].group(1) in prices:
                    v = vm[-1].group(1)
                    vpx = prices[v][0]
                    upx = prices[u][0]
                    if upx:
                        r = vpx / upx
                        vz = {"entry": [z["entry"][0] * r,
                                        z["entry"][1] * r],
                              "targets": [x * r for x in
                                          (z.get("targets") or [])],
                              "cut": (z.get("cut") or 0) * r or None}
                        new = _zone_pills_z(
                            vz, vpx, moon=(v in LEV_24H),
                            name_chip=_name_chip_sky(v))
            else:
                if u in prices:
                    new = _zone_pills(u, zones, prices[u][0])
            if new and new != old:
                out.append(h[last:s])
                out.append(new)
                last = e
                n_fix += 1
        if n_fix:
            out.append(h[last:])
            h = "".join(out)
            print(f"  restyle_pills: nâng {n_fix} dải cũ lên khuôn mới",
                  file=sys.stderr)
        # Dòng xe (levcomp) ngoài mục Đòn Bẩy: gắn thêm dải highlight
        # của XE (chip tên xanh + ô giá + vùng dịch) ngay sau dòng xe
        # nếu khối chưa có — TSMX trong ĐẶC BIỆT là ca điển hình.
        cpat = re.compile(r'<div class="levcomp[^"]*">.*?</div>', re.S)
        out = []
        last = 0
        n_veh = 0
        for m in cpat.finditer(h):
            s, e = m.span()
            seg = m.group(0)
            vm = re.search(r'data-px="([A-Z0-9.]+)"', seg)
            if not vm:
                continue
            v = vm.group(1)
            # dòng xe đã chứa sẵn dải xe mới (boom _veh_line) -> bỏ qua
            if "zonepills" in seg \
                    and f'font-size:15.5px">{v}</span>' in seg:
                continue
            if _sec_of(s) in _SKIP_SEC:
                continue
            back = h[max(0, s - 6000):s]
            am = list(re.finditer(r'data-achip="([A-Z0-9.]+)"', back))
            if not am:
                continue
            u = am[-1].group(1)
            # đã có dải xe mới ngay sau dòng xe -> bỏ qua
            nxt = h[e:e + 1600]
            if (f'font-size:15.5px">{v}</span>' in nxt
                    and "zonepills" in nxt):
                continue
            z = zones.get(u) or {}
            if not z.get("entry") or u not in prices \
                    or v not in prices:
                continue
            vpx = prices[v][0]
            upx = prices[u][0]
            if not upx:
                continue
            r = vpx / upx
            vz = {"entry": [z["entry"][0] * r, z["entry"][1] * r],
                  "targets": [x * r for x in (z.get("targets") or [])],
                  "cut": (z.get("cut") or 0) * r or None}
            strip = _zone_pills_z(vz, vpx, moon=(v in LEV_24H),
                                  name_chip=_name_chip_sky(v))
            if strip:
                out.append(h[last:e])
                out.append(strip)
                last = e
                n_veh += 1
        if n_veh:
            out.append(h[last:])
            h = "".join(out)
            print(f"  restyle_pills: gắn {n_veh} dải xe mới sau dòng xe",
                  file=sys.stderr)
        return h
    except Exception as e:
        print(f"  ! restyle_pills: {e}", file=sys.stderr)
        return h


def ensure_sec_deflines(h):
    """DÒNG ĐỊNH NGHĨA ĐẦU 3 MỤC DỄ NHẦM (Tom lệnh 01/12 14:12 —
    "khác nhau ở phần nào, em làm rõ cho dễ hiểu"): ĐẶC BIỆT /
    BÙNG NỔ / ĐÒN BẨY mỗi mục 1 dòng ngay dưới tiêu đề nói rõ mục
    coi cái gì + khác 2 mục kia ở đâu. ĐÒN BẨY mang dòng này trong
    dải ĐÒN BẨY MẠNH (renderer tự gắn); BÙNG NỔ do boom_build gắn;
    hàm này là lưới an toàn: mục nào thiếu thì chèn, có rồi thì
    thôi (idempotent theo dấu 'secdef' / 'MỤC NÀY COI')."""
    try:
        defs = {
            "sec-special": (
                "⭐ MỤC NÀY COI <b>CHẤT LƯỢNG CỦA NGÀY</b>: tối đa "
                "10 mã ĐẸP NHẤT hôm nay — chất lượng tốt + có vùng "
                "duyệt + giá trong/sát vùng. Khác 💥 BÙNG NỔ (coi "
                "thời điểm mã sắp chạy) và 🔥 ĐÒN BẨY (kệ xe 2x "
                "để tra cứu)."),
            "sec-boom": (
                "💥 MỤC NÀY COI <b>MÃ X2–X10 SẮP BÙNG NỔ</b>: radar "
                "quét <b>SECTOR</b> trước → mở xuống mã đang "
                "<b>NÉN</b> nền → chấm 100 điểm → canh <b>ĐIỂM "
                "KÍCH HOẠT</b>, nạp theo nấc 1/3–1/3–1/3. 🚀 Nhóm "
                "RADAR X2–X10 là nhóm chính; nhóm phụ pick sự kiện "
                "+ dòng tiền gom nằm ở cuối mục."),
            # 1/12 (single-writer — chuẩn phong cách sec-boom, Tom duyệt
            # 15:11): mọi mục chính đều có dòng giải thích ngay dưới h2.
            "sec-topfocus": (
                "🚨 MỤC NÀY COI <b>ĐIỀU QUAN TRỌNG NHẤT HÔM NAY</b>: "
                "tin + diễn biến phải đọc trước khi mở phiên — Fed, "
                "earnings lớn, tin vĩ mô."),
            "sec-daytrade": (
                "🔥 MỤC NÀY COI <b>MÃ NÓNG TRONG NGÀY</b>: mã đang "
                "chạy mạnh hôm nay, chia nhóm vào lệnh / bay / đạp — "
                "chỉ đánh trong phiên, không giữ qua đêm."),
            "sec-swing": (
                "🚨 MỤC NÀY COI <b>TÍN HIỆU VÙNG SWING</b>: mã chạm "
                "vùng mua / gãy cắt / chạm chốt — soi lại mỗi lượt, "
                "mã gãy cắt thì ra khỏi khung."),
            "sec-leverage": (
                "⚡ MỤC NÀY COI <b>XE ĐÒN BẨY x2–x3</b>: kệ tra cứu "
                "xe của mã gốc — chỉ daytrade/swing ngắn, cấm giữ "
                "dài, cắt cứng theo phiên."),
            "sec-hot": (
                "🔥 MỤC NÀY COI <b>MÃ + TIN NÓNG NHẤT</b>: mã đang "
                "được dòng tiền đẩy mạnh kèm tin nóng trong ngày."),
            "sec-urgent": (
                "🦈 MỤC NÀY COI <b>CÁ MẬP GOM HÀNG</b>: tín hiệu khẩn "
                "— cá mập gom mạnh, capitulation, đảo chiều xác nhận "
                "— báo ngay khi xuất hiện."),
            "sec-steelnet": (
                "🕸️ MỤC NÀY COI <b>HÀNG GIẢM GIÁ SÂU</b>: mã chất "
                "lượng đang rẻ 40–95% so với đỉnh 52 tuần — lưới tự "
                "động, chỉ mã đạt chuẩn mới vào."),
            "sec-so2": (
                "📗 MỤC NÀY COI <b>SỔ 2 — SWING (20% vốn)</b>: bảng "
                "vùng mua / chốt / cắt của các mã swing — nến đóng "
                "là phán quyết."),
            "sec-so3": (
                "📒 MỤC NÀY COI <b>SỔ 3 — ĐẦU CƠ (10% vốn)</b>: mã "
                "rủi ro cao, đòn bẩy, cược sự kiện — cắt cứng, "
                "không trung bình giá xuống."),
            # 02/12 (mục 💎 KHO BÁU VẬT thay sec-watch — Tom chốt 14:16):
            # sec-bauvat là kho gom mã đủ chuẩn 💎 toàn bảng; sec-radar
            # giữ khối rebound radar + rổ semi/memory ở vị trí cũ.
            "sec-bauvat": (
                "💎 MỤC NÀY COI <b>KHO BÁU VẬT</b>: nơi gom mã tốt nhất "
                "toàn bảng — mã đạt đủ cả 3 chuẩn 💎 (vùng duyệt + giá "
                "trong vùng · dòng tiền lớn hôm nay · lý do xác minh cùng "
                "ngày) hoặc đủ 4 điều kiện earnings mới được lên đây. Mã "
                "thiếu đúng 1 điều kiện nằm ở dải ⏳ SẮP ĐẠT bên dưới."),
            "sec-radar": (
                "🎯 MỤC NÀY COI <b>RADAR DÒNG TIỀN</b>: điểm rebound cao "
                "từ nến ngày (whale radar) + khối rổ semi/memory đóng cửa "
                "mỗi ngày. Chỉ quan sát — chế độ 🔴 chỉ canh, không phải "
                "tín hiệu vào lệnh."),
            "sec-longterm": (
                "📘 MỤC NÀY COI <b>SỔ 1 — DÀI HẠN (70% vốn)</b>: mã "
                "nắm 6 tháng–5 năm — vùng mua theo MA200, bán bớt "
                "về SGOV khi chạm vùng bán."),
            "sec-dividend": (
                "💰 MỤC NÀY COI <b>CỔ TỨC HÀNG THÁNG</b>: mã trả cổ "
                "tức đều — mỗi mã chỉ ở đúng 1 nhóm theo kỳ trả "
                "(tháng / quý / năm / long term)."),
        }
        for sid, text in defs.items():
            b = _sec_bounds(h, sid)
            if not b:
                continue
            s, e = b
            seg = h[s:e]
            if "secdef" in seg or "MỤC NÀY COI" in seg:
                continue
            j = seg.find("</h2>")
            if j < 0:
                continue
            ins = ('<div class="alert secdef" style="border-left:'
                   '5px solid #f59e0b;background:rgba(245,158,11,.09);'
                   'font-size:14px;line-height:1.5">' + text + "</div>")
            seg = seg[:j + 5] + ins + seg[j + 5:]
            h = h[:s] + seg + h[e:]
        return h
    except Exception as e:
        print(f"  ! ensure_sec_deflines: {e}", file=sys.stderr)
        return h


def sync_dividend_live(h):
    """GIÁ SỐNG CHO MỤC CỔ TỨC (Tom lệnh 01/12 14:20 — "các mã giá
    đóng toàn bộ 25/11, không phù hợp nữa, phải theo giá hiện tại"):
    mục sec-dividend là HTML tĩnh viết tay 24-26/11, không renderer
    nào chạm vào -> giá + trạng thái vùng + lợi tức đóng băng ở
    25/11 (có khối 23/11). Lượt này chạy cuối pipeline như
    restyle_pills: quét từng khối trong sec-dividend, viết lại GIÁ
    theo prices.json lượt này; tính lại các số PHÁI SINH từ chính
    con số cổ tức đã ghi trong khối (lợi tức % = cổ tức năm / giá
    mới · số cp per $10K = 10000 / giá mới · thu nhập tháng = số cp
    × cổ tức tháng); trạng thái vùng (khối kế hoạch góp) tính lại
    theo zones.json khi mã có vùng; dòng chân "Giá đóng cửa
    23/11..." -> dấu giá trực tiếp. Mã không có trong prices.json
    (quỹ/OTC) -> giữ nguyên khối. Không thêm/bớt khối (healthcheck
    đếm 5 nhóm 18/11/6/10/21)."""
    try:
        b = _sec_bounds(h, "sec-dividend")
        if not b:
            return h
        try:
            _pj = json.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "prices.json")))["q"]
            prices = {k: tuple(v) for k, v in _pj.items()}
        except Exception:
            return h
        if not prices:
            return h
        zones = _zones_local()
        if isinstance(zones, tuple):
            zones = zones[0]
        s, e = b
        seg = h[s:e]
        # DPS suy ra cho khối chỉ ghi lợi tức % (khối kế hoạch góp):
        # lưu 1 lần vào dividend_dps.json để các lượt sau không
        # trôi số vì làm tròn.
        dps_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "dividend_dps.json")
        try:
            dps_map = json.load(open(dps_path))
        except Exception:
            dps_map = {}
        dps_dirty = False

        def _num(x):
            return float(str(x).replace(".", "").replace(",", ".")) \
                if isinstance(x, str) else float(x)

        def _fmt(x, dec=2):
            # số thuần kiểu VN, KHÔNG kèm $ (nơi cần $ tự cộng)
            if dec == 2:
                s = fmt_price_vn(x)
                return s[1:] if s.startswith("$") else s
            return (f"{x:,.{dec}f}".replace(",", "X")
                    .replace(".", ",").replace("X", "."))

        # VOLUME HIỆN ĐẠI (Tom lệnh 09/12 ~10:36 — Cổ Tức "còn thiếu
        # hết"): nạp volume cho MỌI mã của mục (đủ 5 nhóm + khối kế
        # hoạch góp) trước vòng lặp khối.
        _div_ticks = [m.group(1) for m in re.finditer(
            r'ai36tk">([A-Z0-9.]+)<', seg)
            if m.group(1) in prices]
        try:
            _volmap = _vol_data(_div_ticks)
        except Exception:
            _volmap = {}
        # CHIP CHỐT QUYỀN: lịch Nasdaq đã xác minh, cache theo ngày.
        try:
            _xdmap = _exdiv_data(_div_ticks)
        except Exception:
            _xdmap = {}
        n_upd = 0
        parts = re.split(r'(?=<div class="alert)', seg)
        for idx, blk in enumerate(parts):
            m = re.search(r'ai36tk">([A-Z0-9.]+)<', blk)
            if not m or m.group(1) not in prices:
                continue
            t = m.group(1)
            px, pct = prices[t]
            if not px:
                continue
            orig = blk
            # Gỡ nhãn góp tháng + pill lợi suất của lượt trước (sẽ
            # dựng lại tươi ở cuối vòng lặp khối này).
            blk = re.sub(r'<div class="ltaplan">.*?</div>', '', blk)
            blk = re.sub(r'<div class="yldpill">.*?</div>', '', blk)
            # --- GIÁ: số $ đầu tiên sau chip tên mã, CHỈ trong đoạn
            # tiêu đề (trước <br>/divhl) và chấp nhận 1 chữ thập phân
            # ($162,3 — vụ XOM 11/12: regex cũ đòi 2 số thập phân nên
            # trượt xuống dải vùng và ghi đè target thành giá).
            _head = re.split(r'<br|class="divhl"', blk[m.end():],
                             maxsplit=1)[0]
            pm = re.search(r'(\$)([\d.]+,\d{1,2}|[\d.]+)'
                           r'(?=\s*(?:·|\(|</b>|—))', _head)
            old_px = None
            if pm:
                try:
                    old_px = _num(pm.group(2))
                except Exception:
                    old_px = None
                pos = m.end() + pm.start()
                blk = (blk[:pos] + "$" + _fmt(px)
                       + blk[m.end() + pm.end():])
            # DPS của khối kế hoạch góp: suy từ lợi tức % × GIÁ TĨNH
            # trong khối (giá mới sẽ làm sai DPS ngay lượt đầu)
            gm0 = re.search(r'💰 Cổ tức ([\d.,]+)%', orig)
            if gm0 and t not in dps_map and old_px:
                dps_map[t] = _num(gm0.group(1)) / 100.0 * old_px
                dps_dirty = True
            # --- biến thể thu nhập: $D/tháng · Y% · ~$M/tháng (≈S cp)
            im = re.search(
                r'\$([\d.,]+)/tháng[^·]*· ([\d.,]+)% · ~\$([\d.,]+)/tháng '
                r'\(≈([\d.,]+) cp\)', blk)
            if im:
                d = _num(im.group(1))
                sh = 10000.0 / px
                y = d * 12.0 / px * 100.0
                mo = sh * d
                dstr = _fmt(d, 4)
                if "," in dstr and dstr.endswith("0"):
                    dstr = dstr.rstrip("0").rstrip(",")
                blk = (blk[:im.start()]
                       + f"${dstr}/tháng · {_fmt(y, 1)}% · "
                       + f"~${_fmt(mo, 0)}/tháng (≈{_fmt(sh, 1)} cp)"
                       + blk[im.end():])
            else:
                # biến thể LTCO: Cổ tức $A/năm · lợi tức Y%
                lm = re.search(r'(Cổ tức \$[\d.,]+/năm · lợi tức )'
                               r'([\d.,]+)%', blk)
                if lm:
                    am = re.search(r'Cổ tức \$([\d.,]+)/năm', blk)
                    if am:
                        y = _num(am.group(1)) / px * 100.0
                        blk = (blk[:lm.start()] + lm.group(1)
                               + _fmt(y) + "%" + blk[lm.end():])
                # biến thể kế hoạch góp: 💰 Cổ tức Y%
                gm = re.search(r'(💰 Cổ tức )([\d.,]+)%', blk)
                if gm and t in dps_map:
                    y = dps_map[t] / px * 100.0
                    blk = (blk[:gm.start()] + gm.group(1) + _fmt(y)
                           + "%" + blk[gm.end():])
            # --- trạng thái vùng (khối kế hoạch góp có <b> trạng thái)
            z = zones.get(t) if zones else None
            if z and z.get("entry"):
                st = _zone_state_of(z, px)
                lbl = {"IN": "🟢 TRONG VÙNG MUA",
                       "BELOW": "🟡 DƯỚI VÙNG — SẮP VÀO",
                       "ABOVE": "⚪ TRÊN VÙNG MUA",
                       "BROKEN": "🔴 GÃY CẮT"}.get(st)
                if lbl:
                    _col = {"🟢": "#4ade80", "🟡": "#facc15",
                            "⚪": "#e5e7eb", "🔴": "#f87171"}[
                                lbl.split(" ", 1)[0]]

                    def _st_rep(mm, _lbl=lbl, _col=_col):
                        g1 = re.sub(r'color:#[0-9a-fA-F]{6}',
                                    f'color:{_col}', mm.group(1),
                                    count=1)
                        return (g1 + _lbl.split(" ", 1)[0] + " "
                                + _lbl.split(" ", 1)[1])
                    blk = re.sub(
                        r'(<b[^>]*>)(🟢|🟡|⚪|🔴) [^<·]+',
                        _st_rep, blk, count=1)
                # LTCO (2/12 — BÀI HỌC F): khối đang "⏳ Chờ dựng nền ·
                # Chưa có vùng duyệt" mà nay đã có vùng trong
                # zones.json -> viết lại divhl thành dải vùng, KHÔNG
                # giữ dòng "Chưa có vùng duyệt". Regex nhãn emoji ở
                # trên không bao giờ khớp khối ⏳ (đó là gốc vụ F).
                if 'Chưa có vùng duyệt' in blk:
                    def _s00(x):
                        s = _fmt(x)
                        return s[:-3] if s.endswith(',00') else s
                    _en = z['entry']
                    _tg = z.get('targets') or []
                    _ct = z.get('cut')
                    _bk = z.get('book', '')
                    _strip = (f"Vùng mua ${_s00(_en[0])}–"
                              f"${_s00(_en[1])}")
                    if len(_tg) >= 2:
                        _strip += (f" · Bán ${_s00(_tg[0])}→"
                                   f"${_s00(_tg[1])}")
                    if _ct is not None:
                        _strip += f" · Cắt đóng <${_s00(_ct)}"
                    if _bk:
                        _strip += f" ({_bk})"
                    blk = re.sub(
                        r'(<span class="divhl"><b>)[^<]*'
                        r'(</b></span>)',
                        lambda mm: mm.group(1) + _strip + mm.group(2),
                        blk, count=1)
            # --- THANH VỊ TRÍ GIÁ (chuẩn Tom 09/12 ~09:52 — mục Cổ
            # Tức trước đây CHƯA có thanh chấm nào): sinh từ
            # zones.json + giá tươi của chính khối, chấm màu trạng
            # thái + chấm mờ đóng hôm qua; gỡ thanh cũ trước khi gắn
            # (idempotent). Mã không có vùng duyệt dạng số ->
            # _pos_bar_html trả '' (không bịa thang; khối giữ nguyên
            # dải pill + dòng chữ vùng như thiết kế 5 nhóm).
            if z and z.get("entry"):
                for _cls in ("gembar", "gemdist"):
                    while True:
                        _gm = re.search(
                            r'<div class="' + _cls + r'"[^>]*>', blk)
                        if not _gm:
                            break
                        _ge = _levcomp_balanced_end(blk, _gm.start())
                        if _ge is None:
                            break
                        blk = blk[:_gm.start()] + blk[_ge:]
                _dbar = _pos_bar_html(z, px,
                                      prev=_prev_close(px, pct))
                if _dbar:
                    # chèn ngay trước thẻ đóng của CHÍNH alert (điểm
                    # cân bằng div từ đầu khối) — không dùng rfind vì
                    # cuối part có thể là header nhóm kế tiếp.
                    _ae = _levcomp_balanced_end(blk, 0)
                    if _ae is not None and _ae >= 6:
                        _li = _ae - len("</div>")
                        blk = blk[:_li] + _dbar + blk[_li:]
            # --- THANH VỊ TRÍ DỰ PHÒNG (Tom duyệt 09/12 12:00 —
            # khuôn hiện đại TOÀN DIỆN): khối KHÔNG có vùng zones.json
            # dạng số (khối kế hoạch góp neo MA200 · khối thu nhập có
            # dải divhl riêng) vẫn phải có thanh vị trí — dựng từ
            # CHÍNH SỐ VÙNG/BÁN đang in trong khối (không bịa số mới,
            # không bịa cắt: dùng thanh LT không-cắt _lt_modern_bar).
            # Khối ghi rõ "không đặt vùng"/"chưa có vùng duyệt" ->
            # không parse được số -> không thanh (đúng thiết kế).
            if 'class="gembar"' not in blk:
                _txt = re.sub(r'\s+', ' ',
                              re.sub(r'<[^>]+>', ' ', blk))
                _em = re.search(
                    r'Vùng mua \$([\d.,]+)\s*–\s*\$?([\d.,]+)', _txt)
                _bm = re.search(
                    r'Bán(?: bớt)?[^$]{0,16}?\$([\d.,]+)'
                    r'(?:\s*(?:→|–)\s*\$?([\d.,]+))?', _txt)
                if _em and _bm:
                    _elo, _ehi = _num(_em.group(1)), _num(_em.group(2))
                    _tlo = _num(_bm.group(1))
                    _thi = (_num(_bm.group(2)) if _bm.group(2)
                            else _tlo)
                    _fbar = _lt_modern_bar_html(
                        px, _elo, _ehi, _tlo, _thi,
                        prev=_prev_close(px, pct))
                    if _fbar:
                        _ae = _levcomp_balanced_end(blk, 0)
                        if _ae is not None and _ae >= 6:
                            _li = _ae - len("</div>")
                            blk = blk[:_li] + _fbar + blk[_li:]
            # --- DÒNG VOLUME HIỆN ĐẠI (mọi khối có giá — kể cả mã
            # chưa có vùng duyệt): gỡ bản cũ, gắn bản tươi trước thẻ
            # đóng của alert (sau thanh vị trí giá nếu có).
            # 09/12 ~11:54: gold=True — PHÁT SÁNG VÀNG ≥1,5× như
            # Đòn Bẩy/Club/Báu Vật (bản "hay hơn" Tom duyệt).
            _vline = _vol_line_html(t, _volmap, gold=True)
            if _vline:
                for _vcls in ("gemvol", "gemvolbar"):
                    while True:
                        _vm = re.search(
                            r'<div class="' + _vcls + r'"[^>]*>', blk)
                        if not _vm:
                            break
                        _ve = _levcomp_balanced_end(blk, _vm.start())
                        if _ve is None:
                            break
                        blk = blk[:_vm.start()] + blk[_ve:]
                _ae = _levcomp_balanced_end(blk, 0)
                if _ae is not None and _ae >= 6:
                    _li = _ae - len("</div>")
                    blk = blk[:_li] + _vline + blk[_li:]
            # --- CHIP NGÀY CHỐT QUYỀN (chỉ khi lịch Nasdaq có ngày
            # sắp tới đã xác minh cho mã này): gỡ chip cũ, gắn mới
            # ngay trước thẻ đóng của alert.
            _xchip = _exdiv_chip_html(t, px, _xdmap)
            while True:
                _xm = re.search(r'<div class="gemexdiv"[^>]*>', blk)
                if not _xm:
                    break
                _xe = _levcomp_balanced_end(blk, _xm.start())
                if _xe is None:
                    break
                blk = blk[:_xm.start()] + blk[_xe:]
            if _xchip:
                _ae = _levcomp_balanced_end(blk, 0)
                if _ae is not None and _ae >= 6:
                    _li = _ae - len("</div>")
                    blk = blk[:_li] + _xchip + blk[_li:]
            # --- PILL LỢI SUẤT THEO GIÁ HIỆN TẠI (Tom duyệt 09/12
            # 12:02): yield = cổ tức năm GẦN NHẤT ĐÃ XÁC MINH / giá
            # hiện tại của khối. Nguồn DPS: số in sẵn trong khối
            # ("Cổ tức $A/năm" · "$D/tháng ·" · "$D/quý") hoặc
            # dps_map đã lưu cho khối kế hoạch góp. Không có số đã
            # xác minh -> KHÔNG hiện pill (không bịa).
            _dps = None
            _ptxt = re.sub(r'\s+', ' ',
                           re.sub(r'<[^>]+>', ' ', blk))
            _am2 = re.search(r'Cổ tức \$([\d.,]+)/năm', _ptxt)
            # Dòng thu nhập/cp có dạng "$D/tháng · Y% · ~$M/tháng" —
            # bắt BUỘC có lợi suất % ngay sau để không nhầm với dòng
            # "💵 Góp $X/tháng" của khối kế hoạch góp (số tiền góp,
            # KHÔNG phải cổ tức/cp — vụ BND 842% ngày 09/12).
            _mm2 = re.search(r'\$([\d.,]+)/tháng · [\d.,]+% ·', _ptxt)
            _qm2 = re.search(r'\$([\d.,]+)/quý · [\d.,]+%', _ptxt)
            if _am2:
                _dps = _num(_am2.group(1))
            elif _mm2:
                _dps = _num(_mm2.group(1)) * 12.0
            elif _qm2:
                _dps = _num(_qm2.group(1)) * 4.0
            elif t in dps_map:
                try:
                    _dps = float(dps_map[t])
                except Exception:
                    _dps = None
            if _dps and px:
                _ypill = (f'<div class="yldpill">🏦 Lợi suất theo '
                          f'giá hiện tại: {_fmt(_dps / px * 100.0)}%'
                          f'</div>')
                _ae = _levcomp_balanced_end(blk, 0)
                if _ae is not None and _ae >= 6:
                    _li = _ae - len("</div>")
                    blk = blk[:_li] + _ypill + blk[_li:]
            # --- NHÃN GÓP THÁNG (Tom duyệt 09/12 12:02): khối kế
            # hoạch góp của 7 ETF $1.000/tháng gắn nhãn số tiền góp
            # ngay đầu khối (sau dòng tên mã). Số lấy đúng
            # LT_PLAN_AMOUNTS đã lưu, không tự chế.
            if t in LT_PLAN_AMOUNTS and '💵 Góp' in blk:
                _lab = (f'<div class="ltaplan">💰 Góp tháng: '
                        f'${LT_PLAN_AMOUNTS[t]}</div>')
                _hm = re.search(r'(ai36tk">' + re.escape(t)
                                + r'</span>.*?<br>)', blk, re.S)
                if _hm:
                    blk = (blk[:_hm.end()] + _lab + blk[_hm.end():])
            # --- dấu ngày cũ -> giá trực tiếp
            blk = re.sub(r'\(đóng 25/11\)',
                         f'({fmt_pct_vn(pct)} hôm nay · giá trực tiếp)',
                         blk)
            blk = re.sub(r'Giá đóng cửa 23/11/2026[^<]*',
                         'Giá trực tiếp theo bảng giá · cổ tức theo '
                         'công bố gần nhất', blk)
            if blk != orig:
                parts[idx] = blk
                n_upd += 1
        seg2 = "".join(parts)
        seg2 = seg2.replace(
            "Giá + lợi tức: ảnh tĩnh đóng 25/11/2026 (StockAnalysis).",
            "Giá trực tiếp theo bảng giá · lợi tức tính lại theo "
            "giá hiện tại · cổ tức theo công bố gần nhất.")
        seg2 = seg2.replace(
            "Giá = ảnh tĩnh đóng cửa T6 20/11/2026 — không phải "
            "giá trực tiếp.",
            "Giá = giá trực tiếp theo bảng giá của bảng (tự cập "
            "nhật mỗi lượt làm mới).")
        if dps_dirty:
            try:
                json.dump(dps_map, open(dps_path, "w"), indent=1)
            except Exception:
                pass
        # 1/12 (single-writer): câu giới thiệu + footer ngày cũ phải
        # đổi NGAY CẢ KHI 0 khối cập nhật giá — trước đây seg2 bị bỏ
        # khi n_upd == 0 nên câu "ảnh tĩnh 20/11" sống mãi.
        seg2 = re.sub(r"Giá đóng cửa \d{1,2}/\d{1,2}(/\d{4})?",
                      "Giá trực tiếp", seg2)
        if n_upd or seg2 != seg:
            if n_upd:
                print(f"  dividend live sync: {n_upd} khối cập nhật giá",
                      file=sys.stderr)
            h = h[:s] + seg2 + h[e:]
        return ensure_volmod_css(h)
    except Exception as e:
        print(f"  ! sync_dividend_live: {e}", file=sys.stderr)
        return h


_MODERN_EXTRA_SECTIONS = ("sec-daytrade", "sec-swing", "sec-special",
                          "sec-hot", "sec-boom", "sec-urgent",
                          "sec-crypto", "sec-bauvat", "sec-longterm")
# 10/12 (Tom báo mục Cá Mập không có volume hiện đại): sec-urgent
# trước đây KHÔNG nằm trong danh sách này nên khối alert cá mập
# không bao giờ được gắn thanh gemvolbar như các mục khác. Nay gắn
# ở builder (_sync_modern_extras chạy cuối pipeline mỗi lượt) —
# refresh 5 phút tự giữ thanh, không xóa. Alert nhiều mã (gap
# summary) bị bỏ qua nhờ luật đúng-1-mã; thiếu dữ liệu volume thì
# _vol_line_html trả '' (không bịa số).


def _sync_modern_extras(h):
    """KHUÔN CHUNG TOÀN WEB (Tom chốt 09/12 12:09) — lớp phủ thành
    phần hiện đại cho các mục có builder riêng (Daytrade · Swing ·
    Đặc Biệt · HOT · Sắp Bùng Nổ · Bùng Nổ · Crypto · Báu Vật): các
    builder đó chỉ dựng nội dung; 2 thành phần khuôn chung còn thiếu
    được gắn ở ĐÂY, cùng 1 chỗ, mỗi lượt refresh:
      · THANH VỊ TRÍ GIÁ (_pos_bar_html) cho khối có mã + vùng
        zones.json mà builder chưa gắn;
      · THANH VOLUME PHÁT SÁNG VÀNG (_vol_line_html gold) cho MỌI
        khối có mã (gỡ bản cũ trước khi gắn — idempotent, pace luôn
        tươi). Khối chứa ≠1 mã rõ ràng -> bỏ qua (không đoán).
    Chạy cuối pipeline như sync_dividend_live; fail-soft từng mục."""
    try:
        try:
            _pj = json.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "prices.json")))["q"]
            prices = {k: tuple(v) for k, v in _pj.items()}
        except Exception:
            return h
        if not prices:
            return h
        zones = _zones_local()
        if isinstance(zones, tuple):
            zones = zones[0]
        for sid in _MODERN_EXTRA_SECTIONS:
            try:
                b = _sec_bounds(h, sid)
                if not b:
                    continue
                s, e = b
                seg = h[s:e]
                _tick_re = (r'ai36tk">([A-Z0-9.]+)<'
                            r'|data-achip="([A-Z0-9.]+)"'
                            r'|data-ticker="([A-Z0-9.]+)"'
                            r'|class="cn-tk">(?:👑 )?([A-Z0-9.\-]+)<'
                            r'|180deg,#ffe066,#f5c518\)[^>]*>'
                            r'([A-Z0-9.]+)</span>')
                _ticks = [next(g for g in m.groups() if g)
                          for m in re.finditer(_tick_re, seg)]
                try:
                    if sid == "sec-crypto":
                        # Crypto không có trong prices.json (feed
                        # riêng) — volume lấy từ Yahoo mã -USD rồi
                        # map ngược về mã gốc của khối.
                        _raw = _vol_data(sorted(set(
                            t + "-USD" for t in _ticks)))
                        _vd = {k[:-4]: v for k, v in _raw.items()
                               if k.endswith("-USD")}
                    else:
                        _vd = _vol_data(sorted(set(
                            t for t in _ticks if t in prices)))
                except Exception:
                    _vd = {}
                parts = re.split(r'(?=<div class="alert)', seg)
                changed = False
                for idx, blk in enumerate(parts):
                    _ts = set()
                    for _pat in (r'ai36tk">([A-Z0-9.]+)<',
                                 r'data-achip="([A-Z0-9.]+)"',
                                 r'data-ticker="([A-Z0-9.]+)"',
                                 r'class="cn-tk">(?:👑 )?'
                                 r'([A-Z0-9.\-]+)<',
                                 r'180deg,#ffe066,#f5c518\)[^>]*>'
                                 r'([A-Z0-9.]+)</span>'):
                        _ts |= set(re.findall(_pat, blk))
                    if len(_ts) != 1:
                        continue
                    t = next(iter(_ts))
                    if t in prices and prices[t][0]:
                        px, pct = prices[t]
                    elif sid == "sec-crypto":
                        px = pct = None  # chỉ gắn volume (đã có thanh)
                    else:
                        continue
                    orig = blk
                    _vl = _vol_line_html(t, _vd, gold=True)
                    # gỡ dòng volume cũ CHỈ KHI có dòng mới thay thế
                    # (sửa gốc 09/12 ~14:05: trước đây fetch volume hụt
                    # 1 lượt là thanh bị gỡ hẳn khỏi khối — giữ thanh
                    # gần nhất còn hơn để trống).
                    if _vl:
                        for _vcls in ("gemvol", "gemvolbar"):
                            while True:
                                _vm = re.search(
                                    r'<div class="' + _vcls + r'"[^>]*>',
                                    blk)
                                if not _vm:
                                    break
                                _ve = _levcomp_balanced_end(
                                    blk, _vm.start())
                                if _ve is None:
                                    break
                                blk = blk[:_vm.start()] + blk[_ve:]
                    # thanh vị trí: chỉ khi builder chưa gắn + có
                    # vùng duyệt dạng số trong zones.json + có giá
                    if px and 'class="gembar"' not in blk:
                        z = zones.get(t) if zones else None
                        if z and z.get("entry"):
                            _bar = _pos_bar_html(
                                z, px, prev=_prev_close(px, pct))
                            if _bar:
                                _ae = _levcomp_balanced_end(blk, 0)
                                if _ae is not None and _ae >= 6:
                                    _li = _ae - len("</div>")
                                    blk = blk[:_li] + _bar + blk[_li:]
                    if _vl:
                        _ae = _levcomp_balanced_end(blk, 0)
                        if _ae is not None and _ae >= 6:
                            _li = _ae - len("</div>")
                            blk = blk[:_li] + _vl + blk[_li:]
                    if blk != orig:
                        parts[idx] = blk
                        changed = True
                if changed:
                    h = h[:s] + "".join(parts) + h[e:]
            except Exception as _e:
                print(f"  ! modern_extras {sid}: {_e}",
                      file=sys.stderr)
                continue
        return ensure_volmod_css(h)
    except Exception as e:
        print(f"  ! _sync_modern_extras: {e}", file=sys.stderr)
        return h


def convert_longterm_blocks(h):
    """CHUYỂN BẢNG SỔ 1 (sec-longterm) -> KHỐI HIỆN ĐẠI (Tom duyệt
    09/12 12:50 — "chuyển bảng Sổ 1 sang dạng khối hiện đại luôn"):
    mục cuối cùng còn dạng BẢNG (hàng = mã, cột = vùng gom/chốt/cắt).
    Mỗi nhóm hàng của 1 mã (zchip-row + levcomp-row? + hàng data +
    blkfoot-row) -> 1 khối modern_block_html (KHUÔN CHUNG 12:09):
    chip mã + giá/% + pill Vùng/Bán/Target/Cắt từ zones.json + thanh
    vị trí + thanh volume vàng + dòng xe 2x (extra) + ghi chú NGUYÊN
    VĂN ô vùng của hàng data + badge phụ (MỚI...). Thứ tự mã giữ
    nguyên như bảng; nội dung ngoài bảng (secdef/secsummary + các
    tiểu mục LÕI phía dưới) KHÔNG đụng. Idempotent: không còn
    <table> -> trả nguyên. Thiếu giá 1 mã -> GIỮ NGUYÊN BẢNG (không
    bịa số, không mất mã). Các pass cũ lo tiếp sau chuyển đổi:
    _sync_zchips (data-achip) làm tươi chip, _compact_summary đếm
    theo class zchip, ensure_block_footers làm tươi chân khối."""
    try:
        b = _sec_bounds(h, "sec-longterm")
        if not b:
            return h
        s, e = b
        seg = h[s:e]
        ti = seg.find("<table")
        if ti == -1:
            return h
        te = seg.find("</table>", ti)
        if te == -1:
            return h
        tab = seg[ti:te + len("</table>")]
        try:
            _pj = json.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "prices.json")))["q"]
            prices = {k: tuple(v) for k, v in _pj.items()}
        except Exception:
            prices = {}
        zones = _zones_local()
        if isinstance(zones, tuple):
            zones = zones[0]
        groups = []
        cur = None
        for m in re.finditer(r"<tr[^>]*>.*?</tr>", tab, re.S):
            rtxt = m.group(0)
            zm = re.search(r'class="zchip-row" data-t="([A-Z0-9.]+)"',
                           rtxt)
            if zm:
                cur = {"t": zm.group(1), "lev": [], "note": None,
                       "badges": "", "px": None, "pct": None}
                groups.append(cur)
                # xe 2x lồng NGAY trong chip (vụ 7 mã levcomp lồng
                # div): vớt ra làm extra kẻo mất dòng xe khi bỏ chip cũ
                _ds = rtxt.find('<div class="levcomp')
                if _ds != -1:
                    _de = _levcomp_balanced_end(rtxt, _ds)
                    if _de:
                        cur["lev"].append(rtxt[_ds:_de])
                continue
            if cur is None:
                continue
            if 'class="levcomp-row"' in rtxt:
                _ds = rtxt.find('<div class="levcomp')
                if _ds != -1:
                    _de = _levcomp_balanced_end(rtxt, _ds)
                    if _de:
                        cur["lev"].append(rtxt[_ds:_de])
                continue
            dm = re.match(r'<tr><td><b>([A-Z0-9.]+)</b></td>', rtxt)
            if dm and dm.group(1) == cur["t"]:
                pm = re.search(
                    r'</b></td><td>(?:NAV )?\$([\d,]+\.?\d*)\s*'
                    r'(?:<span class="(?:up|down)">'
                    r'([+\-−]?[\d.]+)%</span>)?', rtxt)
                if pm:
                    try:
                        cur["px"] = float(
                            pm.group(1).replace(",", ""))
                        if pm.group(2):
                            cur["pct"] = float(pm.group(2)
                                               .replace("−", "-"))
                    except Exception:
                        pass
                cells = re.findall(r'<td[^>]*>(.*?)</td>', rtxt, re.S)
                # Ghi chú = NỘI DUNG Ô VÙNG (ô thứ 3) — tách theo Ô,
                # không regex trên cả hàng: vài hàng cũ (QQQ/VOO)
                # quên đóng </span> của span.zone, regex </span></td>
                # trên cả hàng sẽ nuốt sang ô badge.
                for _c in cells:
                    if 'class="zone"' in _c:
                        cur["note"] = re.sub(
                            r'^\s*<span class="zone">', '', _c)
                        cur["note"] = re.sub(
                            r'</span>\s*$', '', cur["note"])
                        break
                # Hàng có badge NHÚNG NGAY trong ghi chú thì ô cuối
                # chính là ô vùng — badge đã nằm trong note, không
                # vớt lại kẻo trùng.
                if cells and 'class="zone"' not in cells[-1]:
                    _bd = []
                    for bm in re.finditer(
                            r'<span class="badge ([a-z-]+)">(.*?)'
                            r'</span>', cells[-1], re.S):
                        if bm.group(1) in ("b-in", "b-out", "b-near",
                                           "b-cut"):
                            continue  # trạng thái: chip khối đã ghi
                        _bd.append(bm.group(0))
                    cur["badges"] = " ".join(_bd)
        if not groups:
            return h
        try:
            vd = _vol_data(sorted({g["t"] for g in groups}))
        except Exception:
            vd = {}
        blocks = []
        for g in groups:
            t = g["t"]
            if t in prices and prices[t][0]:
                px, pct = prices[t]
            elif g["px"]:
                px, pct = g["px"], g["pct"]
            else:
                print(f"  ! longterm convert: {t} thiếu giá — giữ "
                      f"nguyên bảng", file=sys.stderr)
                return h
            blocks.append(modern_block_html(
                t, px, pct,
                zone=zones.get(t) if zones else None,
                vd=vd, note=g["note"] or "",
                extra_html="".join(g["lev"]),
                badges_html=g["badges"]))
        seg = seg[:ti] + "\n".join(blocks) + seg[te + len("</table>"):]
        print(f"  longterm: bảng Sổ 1 -> {len(blocks)} khối hiện đại",
              flush=True)
        return h[:s] + seg + h[e:]
    except Exception as e:
        print(f"  ! convert_longterm_blocks: {e}", file=sys.stderr)
        return h


def stamp_version(h, repo_dir):
    """Tom lệnh 15/10 (~12:30): bạn bè không nhận được update — cache kẹt.
    Mỗi lượt ghi version.json + đóng dấu meta board-v vào HTML.
    JS trên bảng fetch version.json mỗi 60s + khi tab hiện lại: thấy version
    mới là tự tải lại sạch. Không còn chuyện kẹt bản cũ."""
    import datetime
    v = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    try:
        json.dump({"v": v}, open(os.path.join(repo_dir, "version.json"), "w"))
    except Exception as e:
        print(f"  ! version.json: {e}", file=sys.stderr)
    # 24/11 ~12:30 — ĐỒNG BỘ version.json CẢ BẢN FILES NGAY TRONG stamp_version:
    # đây là hàm dùng chung của MỌI điểm stamp (quick_refresh ×2, deploy
    # highlight_guard, yahoo_news --insert, breaking_bar render); các vá lẻ
    # trước đây (2 điểm quick_refresh 12:10 + highlight_guard 12:19) vẫn để
    # lọt breaking_bar/yahoo_news — chúng stamp meta cả 2 bản HTML nhưng chỉ
    # ghi version.json vào repo, bản Files kẹt version.json cũ → lệch cặp
    # meta≠version.json (reload-loop). Chỉ đồng bộ khi repo_dir là repo sản
    # xuất, tránh test stamp trong /tmp ghi đè version.json thật.
    try:
        _prod = os.path.abspath(os.path.expanduser("~/workspace/market-board"))
        if os.path.abspath(repo_dir) == _prod:
            _canon_dir = os.path.expanduser(
                "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files")
            json.dump({"v": v}, open(os.path.join(_canon_dir, "version.json"), "w"))
    except Exception as e:
        print(f"  ! canon version.json: {e}", file=sys.stderr)
    if '<meta name="board-v"' in h:
        h = re.sub(r'<meta name="board-v" content="[^"]*">',
                   f'<meta name="board-v" content="{v}">', h, count=1)
    else:
        h = h.replace("</head>", f'<meta name="board-v" content="{v}">\n</head>', 1)
    return h, v


def strip_pin_gate(h):
    """Gỡ HẲN cổng mật khẩu khỏi bảng — Tom lệnh 19/11/2026 ("Ko cần
    pw login"), nhắc lại 1/12/2026 khi mở bảng lại dính màn hình nhập
    mã. Xóa: CSS #pinGate, khối div gate (thay bằng marker
    PIN-GATE-OFF), đoạn script BOARD_PIN/checkPin. Idempotent; main
    gọi ngay trước validate() mỗi lượt nên writer nào lỡ ghi lại bản
    cũ còn gate cũng bị gỡ ngay trong lượt — và validate() chặn chiều
    ngược lại. KHÔNG gắn lại gate dưới mọi hình thức."""
    if "BOARD_PIN" not in h and 'id="pinGate"' not in h \
            and "#pinGate" not in h:
        if "PIN-GATE-OFF" not in h:
            h = h.replace("</head>", "<!-- PIN-GATE-OFF -->\n</head>", 1)
        return h
    h = re.sub(r'#pinGate[^{]*\{[^}]*\}', '', h)
    h = re.sub(r'<!-- PIN-GATE-START.*?<!-- PIN-GATE-END -->',
               '<!-- PIN-GATE-OFF — Tom lệnh gỡ hẳn cổng mật khẩu '
               '(19/11, nhắc lại 1/12): bảng mở thẳng, không mã, '
               'KHÔNG gắn lại gate -->', h, flags=re.S)
    if 'id="pinGate"' in h:
        _i = h.find('<div id="pinGate"')
        if _i >= 0:
            _e = _levcomp_balanced_end(h, _i)
            if _e is not None:
                h = h[:_i] + h[_e:]
    _i = h.find('// PIN GATE')
    if _i >= 0:
        _j = h.find('})();', _i)
        if _j > _i:
            h = h[:_i] + h[_j + len('})();'):]
    if "PIN-GATE-OFF" not in h:
        h = h.replace("</head>", "<!-- PIN-GATE-OFF -->\n</head>", 1)
    return h


def validate(h):
    for t in ["div", "table", "tr", "script"]:
        if len(re.findall(f"<{t}[ >]", h)) != h.count(f"</{t}>"):
            return False, f"thẻ {t} lệch"
    if "BOARD_PIN" in h or 'id="pinGate"' in h:
        return False, "PIN gate còn sót — Tom đã lệnh gỡ hẳn (19/11 + 1/12)"
    return True, "ok"


def git_push(repo_dir, msg):
    """CỔNG DUY NHẤT (phá trận 4/11 — lệnh Tom): hàm này KHÔNG tự git
    pull/commit/push nữa. Mọi lượt đẩy giao deploy.py: nó gom MỌI file đổi
    (web + state, theo danh sách FILES của deploy.py) thành đúng 1 commit
    qua Git Data API rồi verify cặp live. Giữ nguyên hợp đồng trả về cho
    caller: "pushed" / "nothing-to-commit" / "push-failed" — và KHÔNG bao
    giờ trả "pushed" giả khi chưa thấy bằng chứng trong output của cổng
    (bài học 16/10: push chưa lên mà in "pushed"). deploy.py đang bận
    (flock — "lượt khác đang chạy") thì chờ 25 giây thử lại, tối đa 6 lần;
    hết lượt hoặc cổng lỗi thì thành thật "push-failed" để lượt sau xử lý.
    Tham số msg giữ cho tương thích chữ ký, cổng tự ghi log commit."""
    for attempt in range(6):
        try:
            r = subprocess.run([sys.executable,
                                os.path.join(repo_dir, "deploy.py")],
                               cwd=repo_dir, capture_output=True, text=True,
                               timeout=600)
        except Exception:
            return "push-failed"
        out = (r.stdout or "") + (r.stderr or "")
        if "lượt khác đang chạy" in out:
            if attempt < 5:
                time.sleep(25)
                continue
            return "push-failed"
        if "0 commit" in out:
            return "nothing-to-commit"
        if "VERIFIED" in out or "1 commit" in out:
            return "pushed"
        return "push-failed"
    return "push-failed"


def close_headers(h):
    """Chốt phiên 13:05 — đổi header intraday thành đóng cửa cho đúng ngày."""
    today = now_pt().strftime("%d/%m")
    h = h.replace("GIỮA PHIÊN", "ĐÓNG CỬA")
    h = h.replace("giữa phiên", "chốt phiên")
    h = re.sub(r"\(14/10 — giữa phiên sáng\)", f"({today} — chốt phiên)", h)
    h = re.sub(r"\(\d{2}/\d{2} — giữa phiên sáng\)", f"({today} — chốt phiên)", h)
    return h


LEV_MAP = {"SOXL": "SOXL", "SNXX": "SNDK", "MUU": "MU", "CONL": "COIN",
           "CIEG": "CIEN", "DRAM": "DRAM", "RAM": "DRAM", "NVDL": "NVDA",
           "GGLL": "GOOGL", "AVGX": "AVGO", "TQQQ": "QQQ", "AMZU": "AMZN",
           "QLD": "QQQ", "SSO": "SPY",
           # 11/11 (Tom lệnh 06:21 PT): QLD = ProShares Ultra QQQ x2,
           # SSO = ProShares Ultra S&P 500 x2 — đưa vào mục ĐÒN BẨY
           # (khối cặp QQQ/SPY). TSMX đã có sẵn trong map này (TSMX->TSM).
           "TSLL": "TSLA", "TNA": "IWM", "SPCH": "SPCX", "VSTL": "VST",
           "METU": "META", "SKUU": "SKHY", "AMDL": "AMD", "ORCU": "ORCL",
           "MSFU": "MSFT", "TSMX": "TSM", "RKLX": "RKLB", "CRWC": "CRWD",
           "CRMG": "CRM",
           "ASTX": "ASTS", "DLLL": "DELL", "AAPU": "AAPL", "PLTU": "PLTR",
           "PLTZ": "PLTR",
           "INTW": "INTC", "STXU": "STX", "STXX": "STX", "STXL": "STX", "CEGX": "CEG", "IONX": "IONQ",
           "AVXX": "AVAV", "KTUP": "KTOS", "OKLL": "OKLO", "OKTG": "OKTA",
           "RDDC": "RDDT", "NOWL": "NOW", "CRDU": "CRDO", "ROBN": "HOOD", "LRCU": "LRCX",
           "COHX": "COHR",
           "MULL": "MU",
           "NBIL": "NBIS",
           "TSLG": "TSLA",
           "TSLR": "TSLA",
           "SMCX": "SMCI",
           "NVDX": "NVDA",
           "NVDG": "NVDA",
           "MVLL": "MRVL",
           "CONY": "COIN",
           "SNDU": "SNDK",
           "SNDG": "SNDK",
           "AAOX": "AAOI",
           "KLAG": "KLAC",
           "LITX": "LITE",
           "CSCL": "CSCO",
           "VRTL": "VRT",
           "ANEL": "ANET",
           "LABX": "ALAB",
           "RTXG": "RTX",
           "LMTL": "LMT",
           "GLWG": "GLW",
           "WDCX": "WDC",
           # bổ sung 5/11 (4 xe thật mới, rà soát xe 2x — Tom lệnh 11:11 PT)
           # 06/11: KMLI ĐÃ GỠ — KraneShares 2x Long MELI thanh lý cuối
           # 10/2026 (nến ngày cuối 29/10 $8,93, không còn giao dịch);
           # MELI hiện KHÔNG có xe 2x thật — khối MELI ghi "Không có xe 2x".
           "HIMZ": "HIMS", "MRNX": "MRNA", "UBRL": "UBER",
           # bổ sung 11/11 (Tom lệnh 09:22 PT — săn xe x2 cho AI 36 +
           # mã đang soi; mọi mã đã kiểm chứng trên Yahoo: tên quỹ khớp
           # "2X Long <gốc>" + nến ngày 11/11 còn giao dịch):
           # (a) nâng từ COMP_MAP (đã có dòng companion, nay thêm khối cặp):
           "ARMG": "ARM", "GEVX": "GEV", "APLX": "APLD", "NETG": "NET",
           "MSTX": "MSTR", "IRE": "IREN", "AMAU": "AMAT", "APPX": "APP",
           "BABX": "BABA", "BMNU": "BMNR", "CRCG": "CRCL", "CRMX": "CRML",
           "ENTL": "ENTG", "GFSG": "GFS", "MNSX": "MNST", "NFXL": "NFLX",
           "NVOX": "NVO", "QCMU": "QCOM", "USAX": "USAR", "WULX": "WULF",
           "BOEU": "BA",
           # bổ sung 30/11 (Tom lệnh rà mục ĐÒN BẨY): LLYX = Defiance
           # Daily Target 2X Long LLY — kiểm chứng Yahoo search 30/11
           # (tên quỹ khớp + có options giao dịch). LLY chưa có vùng.
           "LLYX": "LLY",
           # bổ sung 30/11 (Tom hỏi UNH): UNHG = Leverage Shares 2X
           # Long UNH Daily ETF — kiểm chứng Yahoo search 30/11.
           # UNH chưa có vùng.
           "UNHG": "UNH",
           # bổ sung 01/12 (Tom lệnh đưa ANT vào ĐÒN BẨY): ANTO =
           # Direxion Daily Anthropic Bull 2X — thanh khoản cao nhất rổ
           # xe ANT (vol 01/12 ~4,5tr cp, kiểm chứng Yahoo chart 01/12);
           # ANTC = Defiance 2X ANT Long (phí 0,71%). Cả hai niêm yết
           # 23/11, 4 phiên sau IPO ANT 19/11.
           "ANTO": "ANT", "ANTC": "ANT",
           # (b) xe MỚI tìm được 11/11 (chưa từng có trong hệ):
           "BEX": "BE", "BEG": "BE", "CATG": "CAT", "SNOU": "SNOW",
           "PANG": "PANW", "CRWG": "CRWV", "CWVX": "CRWV", "CRWU": "CRWV",
           "FIXX": "FIX", "OCNL": "DOCN", "SOFA": "SOFI",
           # (c) đợt 2 11/11 ~09:33 — mở rộng sector (crypto miners,
           # quantum, hạt nhân, fintech; kiểm chứng chart meta 11/11):
           "MRAL": "MARA", "CLSX": "CLSK", "CIFG": "CIFR", "RGTU": "RGTI",
           "QBTX": "QBTS", "QUBX": "QUBT", "BAIG": "BBAI", "SMU": "SMR",
           "TEMT": "TEM", "AFRU": "AFRM", "UPSX": "UPST", "PLUL": "PLUG",
           "SPOG": "SPOT", "SHPU": "SHOP", "RBLU": "RBLX"}


# --- XE X2 COMPANION (Tom 30/10 12:48): mẫu mục ĐÒN BẨY áp cho các mục khác.
# Mỗi mã gốc có 1 xe x2 tốt nhất (thanh khoản cao nhất); alert/row của mã đó
# được gắn thêm 1 dòng companion ngay dưới headline: giá xe realtime +
# trạng thái vùng mã gốc (cùng logic/màu/chớp như lchip ở sec-leverage) +
# vùng dịch theo tỷ lệ giá realtime (công thức levmap đang chạy ở sec-leverage).
# TQQQ/TNA là xe chỉ số, KHÔNG gắn companion.
# CỐ Ý KHÔNG gắn: sec-ltalloc + sec-etf/sec-lt9/sec-etf16 (tiền dài hạn
# 10–20 năm, xe x2 ngược triết lý) · sec-leverage (đã đủ 3 lớp) · sec-news
# và các mục tin tức/chỉ nam.
# MỞ RỘNG 4/11 (Tom chốt 20:26 — LUẬT GẮN CẶP TOÀN BẢNG): MỌI mã trên bảng
# đều gắn xe — KỂ CẢ MÃ WATCH-ONLY — nơi có xe thật đã kiểm chứng Yahoo.
# Mẫu thống nhất: nhãn mã gốc VÀNG (gradient #ffe066→#f5c518 như .tk của
# sec-tinhhoa) · nhãn xe XANH DA TRỜI #7dd3fc (như sec-leverage) · 🌙 24H
# chỉ khi xe nằm trong LEV_24H (snapshot Robinhood đã kiểm chứng).
COMP_MAP = {
    # 11/11: xe MỚI (Tom lệnh săn x2) — BE/CAT/SNOW/PANW/CRWV/FIX/DOCN/SOFI
    "BE": "BEX", "CAT": "CATG", "SNOW": "SNOU", "PANW": "PANG",
    "CRWV": "CRWG", "FIX": "FIXX", "DOCN": "OCNL", "SOFI": "SOFA",
    # 11/11 đợt 2 (mở rộng sector — kiểm chứng Yahoo chart meta 11/11,
    # tên quỹ khớp "2X Long <gốc>", nến 11/11 giao dịch thật):
    "MARA": "MRAL", "CLSK": "CLSX", "CIFR": "CIFG", "RGTI": "RGTU",
    "QBTS": "QBTX", "QUBT": "QUBX", "BBAI": "BAIG", "SMR": "SMU",
    "TEM": "TEMT", "AFRM": "AFRU", "UPST": "UPSX", "PLUG": "PLUL",
    "SPOT": "SPOG", "SHOP": "SHPU", "RBLX": "RBLU",
    "NVDA": "NVDL", "GOOGL": "GGLL", "AVGO": "AVGX", "TSM": "TSMX",
    "MSFT": "MSFU", "ORCL": "ORCU", "AMD": "AMDL", "META": "METU",
    "AMZN": "AMZU", "TSLA": "TSLL", "SNDK": "SNXX", "MU": "MUU",
    "COIN": "CONL", "CIEN": "CIEG", "RKLB": "RKLX", "ASTS": "ASTX",
    "IONQ": "IONX", "AVAV": "AVXX", "KTOS": "KTUP", "CEG": "CEGX",
    "VST": "VSTL", "SPCX": "SPCH", "DELL": "DLLL", "AAPL": "AAPU",
    "PLTR": "PLTU", "INTC": "INTW", "STX": "STXU", "SKHY": "SKUU",
    "OKLO": "OKLL", "OKTA": "OKTG", "RDDT": "RDDC", "NOW": "NOWL",
    "CRWD": "CRWC", "IREN": "IRE", "DRAM": "RAM", "CRDO": "CRDU", "HOOD": "ROBN", "LRCX": "LRCU",
    "KLAC": "KLAG", "LITE": "LITX", "CSCO": "CSCL", "VRT": "VRTL",
    "ANET": "ANEL", "ALAB": "LABX", "CRM": "CRMG",
    "ANT": "ANTO",
    "RTX": "RTXG", "LMT": "LMTL", "GLW": "GLWG", "WDC": "WDCX",
    # bổ sung 4/11 (mở rộng toàn bảng — mọi xe đã kiểm chứng Yahoo quote
    # 4/11: tên quỹ 2x Long đúng mã gốc + giá thật; vol TB 5 phiên 4/11
    # ghi ở COMP_WARN nếu mỏng)
    "COHR": "COHX", "NBIS": "NBIL", "SMCI": "SMCX", "MRVL": "MVLL",
    "AAOI": "AAOX", "MSTR": "MSTX", "BABA": "BABX", "NFLX": "NFXL",
    "GLD": "UGL", "SLV": "AGQ", "BA": "BOEU", "BMNR": "BMNU",
    "QCOM": "QCMU", "ARM": "ARMG", "APP": "APPX", "LLY": "LLYX", "UNH": "UNHG",
    # bổ sung đêm 4/11 (THỐNG NHẤT TOÀN WEB — Tom lệnh 22:50): mọi xe đã
    # kiểm chứng qua Yahoo search (tên quỹ ghi đúng "2x Long <mã gốc>") +
    # v8 chart (giá + vol TB 5 phiên); vol ghi ở COMP_WARN nếu mỏng.
    "AMAT": "AMAU", "APLD": "APLX", "CRCL": "CRCG", "CRML": "CRMX",
    "ENTG": "ENTL", "GEV": "GEVX", "GFS": "GFSG", "IWM": "UWM",
    "MNST": "MNSX", "NET": "NETG", "NVO": "NVOX", "QQQ": "QLD",
    "USAR": "USAX", "WULF": "WULX",
    # quỹ chỉ số hiển thị ở nhóm LONG/ETF: xe là của CHỈ SỐ (đã kiểm chứng
    # tên quỹ ProShares Ultra) — SPY/VOO/STXF cùng bám S&P 500 → SSO;
    # QQQM cùng chỉ số Nasdaq-100 với QQQ → QLD; IBIT → BITX (2x BTC
    # futures của Volatility Shares, KHÔNG bám spot IBIT — xem COMP_WARN)
    "SPY": "SSO", "VOO": "SSO", "STXF": "SSO", "QQQM": "QLD",
    "IBIT": "BITX",
    # bổ sung 5/11 (rà soát xe 2x — Tom lệnh 11:11 PT): 4 xe thật mới,
    # đã kiểm chứng Yahoo search/chart 5/11 (tên quỹ "2x Long <gốc>"):
    # HIMZ Defiance 2X Long HIMS $15,74 · MRNX Defiance 2X Long MRNA
    # $185,43 · UBRL GraniteShares 2x Long UBER $12,63 · KMLI
    # KraneShares 2x Long MELI $8,93 (quỹ mới ~3 phiên, chưa vol TB,
    # Robinhood NOT_FOUND -> KHÔNG 🌙, xem COMP_WARN)
    # 06/11: KMLI đã thanh lý cuối 10/2026 — GỠ khỏi COMP_MAP (MELI
    # hiện không có xe 2x thật; xem LEV_MAP).
    "HIMS": "HIMZ", "MRNA": "MRNX", "UBER": "UBRL",
}
COMP_WARN = {  # tem cảnh báo tĩnh, số vol đã verify 30/10
    "SOFA": "⚠️ vol mỏng ~14k cp/ngày (11/11) — chia lệnh nhỏ, tránh giờ mỏng",
    "CIFG": "🚨 giá xe chỉ ~$0,57 (11/11) — xe dưới $1, spread/phí nuốt biên lớn, cân nhắc",
    "SPOG": "⚠️ vol rất mỏng ~4k cp/ngày (11/11) — gần như không giao dịch được",
    "BAIG": "⚠️ vol mỏng ~13k cp/ngày (11/11) — chia lệnh nhỏ, tránh giờ mỏng",
    "CRWC": "⚠️ vol cực mỏng ~5,8k cp/ngày — gần như không giao dịch được",
    "VSTL": "⚠️ vol mỏng ~91k",
    "AVXX": "⚠️ vol mỏng ~39k",
    "RDDC": "⚠️ vol mỏng ~34k",
    "LRCU": "⚠️ vol vừa ~140–200k cp/ngày, AUM ~$39tr — chia lệnh nhỏ, tránh giờ mỏng",
    "KLAG": "⚠️ vol mỏng ~22k cp/ngày (3/11), AUM ~$11tr — chia lệnh nhỏ, tránh giờ mỏng",
    "CSCL": "⚠️ vol cực mỏng ~6–11k cp/ngày, AUM ~$10tr — gần như không giao dịch được, chia lệnh nhỏ",
    "ANEL": "⚠️ vol vừa ~61k cp/ngày (3/11) — chia lệnh nhỏ",
    "RTXG": "⚠️ vol cực mỏng ~7,5k cp/ngày (3/11) — gần như không giao dịch được, chia lệnh nhỏ",
    "LMTL": "⚠️ vol mỏng ~10–31k cp/ngày, AUM ~$8tr — chia lệnh nhỏ, tránh giờ mỏng",
    "STXX": "⚠️ vol vừa ~100–160k cp/ngày, phí 1,49%/năm — chia lệnh nhỏ, tránh giờ mỏng",
    "CONY": "💸 KHÔNG phải xe x2 — quỹ YieldMax thu nhập quyền chọn: phí ~0,99%/năm · cổ tức TUẦN (kỳ 29/10: $0,181/cp), phần lớn là hoàn vốn — NAV mòn dần theo thời gian",
    "QCMU": "⚠️ vol vừa ~127k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ, tránh giờ mỏng",
    "BOEU": "⚠️ vol mỏng ~99k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ, tránh giờ mỏng",
    "ENTL": "⚠️ vol CỰC MỎNG ~7k cp/ngày (TB 5 phiên, 4/11) — gần như không giao dịch được",
    "MNSX": "⚠️ vol CỰC MỎNG ~0,5k cp/ngày (TB 5 phiên, 4/11) — gần như không giao dịch được",
    "CRMX": "⚠️ vol mỏng ~68k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ",
    "AMAU": "⚠️ vol mỏng ~153k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ",
    "NETG": "⚠️ vol mỏng ~85k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ",
    "GFSG": "⚠️ vol mỏng ~151k cp/ngày (TB 5 phiên, 4/11) — chia lệnh nhỏ",
    "BITX": "⚠️ 2x BTC qua FUTURES (Volatility Shares) — bám Bitcoin, KHÔNG bám giá IBIT spot; chỉ daytrade",
    # 06/11: KMLI đã thanh lý — gỡ khỏi COMP_WARN cùng COMP_MAP/LEV_MAP.
}
COMP_SECTIONS = ("sec-daytrade", "sec-swing", "sec-so2", "sec-so3",
                 "sec-special", "sec-urgent",
                 # mở rộng 4/11 theo LUẬT GẮN CẶP TOÀN BẢNG
                 "sec-topfocus", "sec-tickets", "sec-radar", "sec-bauvat",
                 "sec-steelnet",
                 "sec-tinhhoa", "sec-hot", "sec-live",
                 # mở rộng đêm 4/11 (Tom 22:59 + 23:01): PHỦ MỌI MỤC —
                 # nhóm LONG/dài hạn + plan/ahshark/dram gắn như thường;
                 # chỉ sec-asia/sec-chinam/sec-crypto/sec-cudem là mục
                 # tin/không phải hàng giao dịch (ghi rõ trong báo cáo
                 # kiểm từng mục)
                 "sec-longterm", "sec-etf16", "sec-etf", "sec-lt9",
                 "sec-ltalloc", "sec-plan", "sec-ahshark", "sec-dram",
                 # 6/11: sec-news VÀO diện phủ — nhưng nhánh riêng CHỈ
                 # gắn cho alert có chip định danh (data-achip/
                 # data-ticker/data-fchip) trỏ mã COMP_MAP (khối mã có
                 # cấu trúc như alert VST của yahoo_news); alert tin
                 # prose nhắc mã trong câu chữ KHÔNG gắn (xem nhánh
                 # sec-news trong update_companion_lines). Trước 6/11
                 # mục này không pass nào sở hữu -> khối mã trong tin
                 # không bao giờ có dòng xe (block_census bắt VST).
                 "sec-news",
                 # 12/11: sec-boom VÀO diện phủ — boom_build render dòng
                 # xe nhưng companion pass strip toàn bảng rồi chỉ gắn lại
                 # trong COMP_SECTIONS; thiếu sec-boom = dòng xe boom chết
                 # ngay chu kỳ refresh đầu tiên (Tom báo 09:52 12/11).
                 # CSCO→CSCL đã có sẵn trong COMP_MAP + cảnh báo vol mỏng
                 # (COMP_WARN) nên gắn như các mục khác; boom_picks.json
                 # đã sửa CSCO vehicle=null → CSCL cho khớp, khỏi mâu
                 # thuẫn "Không có xe 2x" + dòng CSCL cùng lúc.
                 "sec-boom")
_COMP_STATE_LAB = {"IN": "🟢 TRONG VÙNG", "BELOW": "🟡 DƯỚI VÙNG",
                   "ABOVE": "⚪ TRÊN VÙNG", "BROKEN": "🔴 GÃY VÙNG",
                   "WATCH": "⏳ CHỜ DỰNG NỀN"}


def _levcomp_balanced_end(h, start):
    """Index ngay sau thẻ </div> cân bằng với <div mở tại start; None nếu lệch."""
    depth, j = 0, start
    while True:
        o = h.find('<div', j)
        c = h.find('</div>', j)
        if c == -1:
            return None
        if o != -1 and o < c:
            depth += 1
            j = o + 4
        else:
            depth -= 1
            j = c + 6
            if depth == 0:
                return j


def _levcomp_strip(h):
    """Xóa trọn mọi dòng .levcomp cũ + hàng <tr class="levcomp-row"> cũ.
    Quét cân bằng tới thẻ đóng của element — KHÔNG regex non-greedy dừng
    giữa chừng (bài học bug nhân đôi levtag 30/10)."""
    while True:
        m = re.search(r'<tr class="levcomp-row">', h)
        if not m:
            break
        e = h.find('</tr>', m.start())
        if e == -1:
            break
        h = h[:m.start()] + h[e + 5:]
    out, i = [], 0
    pat = re.compile(r'<div class="levcomp[^>]*>')
    while True:
        m = pat.search(h, i)
        if not m:
            out.append(h[i:])
            break
        start = m.start()
        end = _levcomp_balanced_end(h, start)
        if end is None:
            out.append(h[i:])
            return ''.join(out)
        out.append(h[i:start])
        i = end
    return ''.join(out)


_BASEFLASH_CSS = ".baseflash{box-shadow:0 0 7px 2px rgba(245,197,24,.55)}"
_LEVFLASH_CSS_STATIC = (".levflash{border:2px solid #f59e0b !important;"
                        "box-shadow:0 0 10px rgba(245,158,11,.5)}")


def _ensure_baseflash_css(h):
    """CSS nhãn MÃ GỐC + khung xe trong cặp gốc/xe — GIỮ TĨNH LUÔN SÁNG
    (Tom 5/11 06:22 PT: "Tắt chớp — giữ highlight vàng/xanh tĩnh", THẮNG
    lệnh 4/11 22:34 bắt mã gốc chớp nháy: chớp làm highlight trông ẩn/hiện,
    khó đọc). Nền gradient vàng của nhãn nằm ở inline style từng span nên
    giữ nguyên 100%; class chỉ còn glow tĩnh, TUYỆT ĐỐI không animation.
    Idempotent + TỰ NÂNG CẤP: file còn CSS chớp cũ (basePulse/levPulse)
    thì thay sang tĩnh + xóa hẳn @keyframes chớp của cặp gốc/xe. Chỉ áp
    cho cặp gốc/xe — animation trạng thái hành động ở mục khác không đụng."""
    h = re.sub(r"@keyframes basePulse\{0%,100%\{[^}]*\}50%\{[^}]*\}\}",
               "", h)
    h = re.sub(r"@keyframes levPulse\{0%,100%\{[^}]*\}50%\{[^}]*\}\}",
               "", h)
    if ".levflash{" in h:
        h = re.sub(r"\.levflash\{[^}]*\}", _LEVFLASH_CSS_STATIC, h,
                   count=1)
    if ".baseflash{" in h:
        h = re.sub(r"\.baseflash\{[^}]*\}", _BASEFLASH_CSS, h, count=1)
    else:
        i = h.find("</style>")
        if i > 0:
            h = h[:i] + _BASEFLASH_CSS + h[i:]
    return h


def _comp_line(u, v, px, zones, suffix=""):
    """(dòng companion, chớp?) cho mã gốc u / xe v; (None, False) nếu thiếu giá.
    BROKEN → chỉ ghi 'MÃ GỐC ĐÃ GÃY CẮT — số dịch chỉ tham chiếu', TUYỆT ĐỐI
    không ghi chữ MUA. Vùng TẠM TREO → không dịch số, như levmap.
    Mẫu 4/11: nhãn mã gốc VÀNG + nhãn xe XANH DA TRỜI (chip data-px/data-pct
    để streamer/poller cập nhật realtime như sec-leverage) + 🌙 24H khi xe
    có trong LEV_24H. suffix: câu đuôi riêng theo mục (vd cảnh báo earnings
    ở sec-tinhhoa)."""
    if v not in px or u not in px:
        return None, False
    vpx, vpct = px[v]
    upx = px[u][0]
    if not upx:
        return None, False
    gold = ('<span class="baseflash" '
            'style="background:linear-gradient(180deg,#ffe066,#f5c518);'
            'color:#111;font-weight:900;padding:1px 7px;border-radius:5px">'
            f"{u}</span>")
    sky = ('<span style="background:#7dd3fc;color:#131313;font-weight:900;'
           'padding:1px 7px;border-radius:5px">'
           f'<span data-px="{v}" style="font-size:1.22em">'
           f'{v} {_lt_money(vpx)}</span></span>')
    moon = MOON24_BADGE if v in LEV_24H else ""
    head = (f"{gold} ↳ XE X2 · SỔ 3 CHỈ DAYTRADE: {sky} "
            f'<span data-pct="{v}">({fmt_pct_vn(vpct)})</span>{moon}')
    warn = COMP_WARN.get(v)
    if warn:
        head += f" · {warn}"
    z = zones.get(u)
    if not z or not z.get("entry"):
        return head + " · ⚪ Chưa có vùng duyệt — xe chạy theo đà" + suffix, False
    note = (z.get("note") or "").upper()
    if _zone_paused(note):
        return head + (" · ⚪ Chưa có vùng duyệt (vùng cũ tạm treo)"
                       " — chưa dịch giá xe") + suffix, False
    try:
        lo, hi = z["entry"]
        st = _zone_state_of(z, upx)
    except Exception:
        return None, False
    r = vpx / upx
    tps = z.get("targets") or z.get("tp") or []
    if isinstance(tps, (int, float)):
        tps = [tps]
    # MÃ CHỜ DỰNG NỀN (Tom 22:57 4/11: vẫn phải CÓ SỐ — vùng chờ tham
    # chiếu + chốt + cắt, ghi rõ chưa hiệu lực; không giấu số như nhánh
    # TẠM VÔ HIỆU ở trên)
    if "CHỜ DỰNG NỀN" in _note_cur(note) or "CHO DUNG NEN" in _note_cur(note):
        if tps and z.get("cut"):
            wbody = ("⏸️ CHỜ DỰNG NỀN — vùng chờ tham chiếu (chưa hiệu "
                     "lực) · Vùng chờ dịch "
                     f"{_lt_money(lo * r)}–{_lt_money(hi * r)} · Chốt "
                     + "→".join(_lt_money(t * r) for t in tps[:2])
                     + f" · Cắt xe ≈ <{_lt_money(z['cut'] * r)}")
            return head + " · " + wbody + suffix, False
        return head + " · ⏸️ CHỜ DỰNG NỀN — chưa có số vùng chờ" + suffix, False
    body = (f"MÃ GỐC ĐÃ GÃY CẮT — số dịch chỉ tham chiếu · "
            f"Vùng dịch {_lt_money(lo * r)}–{_lt_money(hi * r)}"
            if st == "BROKEN" else
            f"{_COMP_STATE_LAB[st]} · "
            f"Vùng dịch {_lt_money(lo * r)}–{_lt_money(hi * r)}")
    if tps:
        body += " · Chốt " + "→".join(_lt_money(t * r) for t in tps[:2])
    if z.get("cut"):
        body += f" · Cắt xe ≈ <{_lt_money(z['cut'] * r)}"
    if st != "BROKEN":
        if "WATCH-ONLY" in note or "WATCH ONLY" in note:
            body = ("👁️ WATCH-ONLY (mốc tham chiếu, không phải vùng "
                    "duyệt) · " + body)
        elif "CÓ ĐIỀU KIỆN" in note or "CO DIEU KIEN" in note:
            body = "🔶 CÓ ĐIỀU KIỆN · " + body
        elif "KẾ HOẠCH" in note or "KE HOACH" in note:
            body = "🔶 KẾ HOẠCH · " + body
    return head + " · " + body + suffix, (st == "IN")


def _comp_alert_ticker(full):
    """Mã chính của 1 alert: chip/ticker attr định danh trước (không ăn theo
    mã nhắc trong bold — tránh gắn nhầm companion cho alert của mã khác)."""
    for attr in ("data-achip", "data-ticker", "data-fchip"):
        m = re.search(attr + r'="([A-Z]{2,6})"', full)
        if m:
            return m.group(1) if m.group(1) in COMP_MAP else None
    m = re.search(r"<b>(.*?)</b>", full, re.S)
    if m:
        txt = re.sub(r"<[^>]+>", " ", m.group(1))
        for tok in re.findall(r"\b([A-Z]{2,6})\b", txt):
            if tok in COMP_MAP:
                return tok
    return None


def _comp_insert_alert(full, u, line, flash):
    """Chèn dòng companion NGAY DƯỚI headline của 1 alert; full nguyên trạng
    nếu không xác định được headline (không đếm)."""
    cls = "levcomp levflash" if flash else "levcomp"
    div = f'<div class="{cls}">{line}</div>'
    for bm in re.finditer(r"<b>(.*?)</b>", full, re.S):
        txt = re.sub(r"<[^>]+>", " ", bm.group(1))
        if re.search(r"\b" + u + r"\b", txt):
            return full[:bm.end()] + div + full[bm.end():]
    om = re.match(r'<div class="alert[^>]*>(<div class="zchip[^>]*>)', full)
    if om:
        end = _levcomp_balanced_end(full, om.start(1))
        if end is not None:
            return full[:end] + div + full[end:]
    cm = re.search(r"</b>", full[:800])
    if cm:
        return full[:cm.end()] + div + full[cm.end():]
    return full


# DỰ BỊ ĐỨNG của sec-special (Tom 5/11 06:25 PT + cấu trúc khung
# 3 TÂM ĐIỂM + tối đa 7 DỰ BỊ chốt 06:30 PT): các mã boom-watch nhị
# phân phải có mặt trong lớp DỰ BỊ của KHUNG ĐẶC BIỆT dưới dạng KHỐI
# ĐẦY ĐỦ — gắn ở TẦNG GENERATOR (mọi lượt companion pass tự dựng khối
# nếu khung bị writer nào viết lại thiếu), KHÔNG sửa tay HTML. Tự hết
# hạn sau ngày sự kiện. (mã, hạn YYYY-MM-DD PT, nhãn sự kiện). Số
# vùng/chốt/cắt/sổ lấy từ zones.json tại thời điểm gắn; mã không có
# xe 2x thật (SMMT) chỉ mang nhãn VÀNG mã gốc + bộ 3 số, không bịa xe.
_SPECIAL_CANH_STANDING = (
    ("AAOI", "2026-11-05", "earnings TỐI NAY 05/11 AMC"),
    ("AMAT", "2026-11-12", "earnings 12/11 AMC"),
    ("SMMT", "2026-11-14", "PDUFA 14/11"),
)


def _special_watch_extra(seg, mk_line, seen, px=None, zones=None):
    """Riêng sec-special (⭐ KHUNG ĐẶC BIỆT) — 2 việc generic không làm được:

    (1) DÒNG MÃ GỐC (Tom 5/11 03:18: "Mã gốc ko có"): dòng số vùng của mã
    tâm điểm phải mở đầu bằng nhãn MÃ GỐC highlight VÀNG (baseflash, cùng
    mẫu nhãn trong _comp_line) + chữ "Vùng mua" rõ ràng, ngay tại dòng số
    của mã gốc — KHÔNG thêm bộ số thứ hai, chỉ nâng cấp chính dòng số sẵn
    có (số giữ nguyên văn, khớp khung vàng/zones.json). Alert đã có nhãn
    baseflash (lượt trước gắn) thì bỏ qua — idempotent.

    (2) CANH THÊM: khối prose chứa NHIỀU mã trong 1 alert (mỗi mã 1 dòng
    "· MÃ $giá — ..."), generic chỉ gắn tối đa 1 companion/alert theo mã
    ở <b>/data-achip nên bỏ qua cả khối. Tách từng dòng "· MÃ ..." và gắn
    companion ngay dưới dòng của mã đó (chỉ mã có xe thật trong COMP_MAP).

    PHẢI chạy TRƯỚC lượt generic của sec-special: lúc đó alert chưa có
    levcomp (đã strip ở đầu update_companion_lines) nên baseflash trong
    alert chỉ có thể là nhãn mã gốc ở dòng số. Trả về (seg, số companion
    CANH THÊM đã gắn)."""
    def _base_fn(full, inner):
        if 'class="baseflash"' in full:
            return full
        am = re.search(r'data-achip="([A-Z]{2,6})"', full)
        if not am:
            return full
        u = am.group(1)
        zm = re.search(
            r"((?:🟢|🟡|⚪|🔴)\s+(?:TRONG VÙNG|DƯỚI VÙNG|TRÊN VÙNG|"
            r"GÃY VÙNG)\s+)(Sổ\s*\d)\s+(\$[\d.,]+\s*[–—-]\s*\$[\d.,]+)",
            full)
        if not zm:
            return full
        gold = ('<span class="baseflash" '
                'style="background:linear-gradient(180deg,#ffe066,#f5c518);'
                'color:#111;font-weight:900;padding:1px 7px;'
                'border-radius:5px">' + u + "</span> ")
        rep = (gold + zm.group(1) + "· " + zm.group(2)
               + " · Vùng mua " + zm.group(3))
        return full[:zm.start()] + rep + full[zm.end():]

    seg = sub_balanced_alerts(seg, _base_fn)
    added = 0

    def _ct_fn(full, inner):
        nonlocal added
        if "CANH THÊM" not in full:
            return full
        parts = re.split(r"(<br\s*/?>)", full)
        out = []
        for part in parts:
            out.append(part)
            tm = re.match(r"\s*·\s*([A-Z]{2,6})\b", part)
            if not tm:
                continue
            u = tm.group(1)
            if u not in COMP_MAP or u in seen:
                continue
            line, flash = mk_line(u)
            if not line:
                continue
            cls = "levcomp levflash" if flash else "levcomp"
            out.append(f'<div class="{cls}">{line}</div>')
            seen.add(u)
            added += 1
        return "".join(out)

    seg = sub_balanced_alerts(seg, _ct_fn)

    # --- DỰ BỊ ĐỨNG (boom-watch nhị phân — Tom 5/11 06:25 + cấu trúc
    # khung 3 TÂM ĐIỂM + tối đa 7 DỰ BỊ chốt 06:30): mã đứng chưa có
    # khối nào trong mục (chưa là tâm điểm, chưa có khối dự bị) thì tự
    # dựng KHỐI DỰ BỊ đầy đủ mẫu thống nhất (header zchip đủ bộ 3 +
    # nhãn VÀNG mã gốc + ghi chú nhị phân + chân khối) ở cuối mục —
    # writer nào viết lại khung mà sót mã đứng thì lượt refresh kế tự
    # bổ sung ngay. Dòng companion do lượt generic gắn tiếp ngay sau
    # (mã có xe thật); mã không xe (SMMT) chỉ mang nhãn VÀNG + bộ 3.
    # Tôn trọng trần 10 mã/mục và hạn sự kiện của từng mã.
    if px and zones:
        try:
            _today = now_pt().strftime("%Y-%m-%d")
            _names = set(re.findall(r'data-achip="([A-Z]{2,6})"', seg))
            for u, until, ev in _SPECIAL_CANH_STANDING:
                if _today > until or u in _names or len(_names) >= 10:
                    continue
                z = zones.get(u)
                pv = px.get(u)
                if not z or not z.get("entry") or not pv or not pv[0]:
                    continue
                upx = pv[0]
                lo, hi = z["entry"]
                tps = z.get("targets") or z.get("tp") or []
                if isinstance(tps, (int, float)):
                    tps = [tps]
                st = _zone_state_of(z, upx)
                zc = {"IN": "zchip-g", "BELOW": "zchip-y",
                      "ABOVE": "zchip-n", "BROKEN": "zchip-r"}[st]
                slab = ("🔴 GÃY VÙNG — THỦNG CẮT" if st == "BROKEN"
                        else _COMP_STATE_LAB[st])
                dist = ""
                if st == "BELOW":
                    dist = (f" · Còn +{(lo / upx - 1) * 100:.1f}% tới "
                            "vùng").replace(".", ",")
                elif st == "ABOVE":
                    dist = (f" · Trên vùng +{(upx / hi - 1) * 100:.1f}%"
                            ).replace(".", ",")
                chip = (f"{u} · {slab} · Giá {_lt_money(upx)} · Vùng "
                        f"{_lt_money(lo)}–{_lt_money(hi)}")
                if tps:
                    chip += (" · Chốt " + "→".join(
                        _lt_money(t) for t in tps[:2]))
                if z.get("cut"):
                    chip += f" · Cắt <{_lt_money(z['cut'])}"
                chip += dist
                gold = ('<span class="baseflash" style="background:'
                        'linear-gradient(180deg,#ffe066,#f5c518);'
                        'color:#111;font-weight:900;padding:1px 7px;'
                        'border-radius:5px">' + u + "</span>")
                note = (f"🎲 CƯỢC NHỊ PHÂN {z.get('book', 'Sổ 3')} — "
                        f"{ev}"
                        + (" · Đang dưới cắt — chỉ tham chiếu, phán "
                           "quyết ở nến ĐÓNG." if st == "BROKEN" else
                           " · Chỉ canh/tham chiếu trong chế độ 🔴, "
                           "không phải tín hiệu mua/bán."))
                blk = (f'<div class="alert"><div class="zchip {zc}" '
                       f'data-achip="{u}">{chip}</div>'
                       f"<b>🔹 DỰ BỊ — {u} · {ev.upper()}</b><br>"
                       f"{gold} {slab} · {z.get('book', 'Sổ 3')}<br>"
                       f"{note}<br>"
                       f'<span class="t blkfoot">Giá trực tiếp • cập '
                       f'nhật {now_pt().strftime("%H:%M")} PT '
                       f'{now_pt().strftime("%d/%m")}</span></div>')
                j = seg.rfind("</div>")
                if j != -1:
                    seg = seg[:j] + blk + "\n" + seg[j:]
                    _names.add(u)
        except Exception as _e:
            print(f"  ! standing blocks: {_e}", file=sys.stderr)
    return seg, added


# ============================================================================
# RENDERER THỐNG NHẤT KHỐI MÃ — Tom lệnh 5/11 ~16:44: "code MỘT renderer
# duy nhất cho cả 27 mục, giống hệt mẫu mục ĐẶC BIỆT". Mọi khối mã ở mọi
# mục đều sinh qua render_unified_block() hoặc bị normalize_unified_blocks()
# ép về mẫu ở cuối pipeline -> lệch mẫu không tái diễn.
# Mẫu 4 phần (sec-special / 🔥 HOT, Tom duyệt 5/11 05:06):
#  (1) header .zchip MÀU THEO TRẠNG THÁI (g=xanh TRONG VÙNG · r=đỏ GÃY
#      VÙNG/thủng cắt · y=cam DƯỚI VÙNG · n=xám TRÊN VÙNG/TẠM TREO) —
#      cùng nguồn _zone_chip_text với sec-special + sec-leverage:
#      MÃ · trạng thái · Giá · Vùng · Chốt · Cắt, data-achip cho
#      poller/streamer. (Codebase không có class zchip-o; DƯỚI VÙNG
#      dùng zchip-y như chính sec-special đang chạy.)
#  (2) dòng xe .levcomp từ _comp_line(): chip VÀNG tĩnh mã gốc +
#      "↳ XE X2 · SỔ 3 CHỈ DAYTRADE" + chip XANH DA TRỜI tĩnh mã xe
#      (data-px/data-pct) + bộ 3 dịch theo tỷ lệ realtime; xe lấy từ
#      COMP_MAP — TUYỆT ĐỐI không hardcode. Mã gốc gãy cắt: _comp_line
#      tự ghi "số dịch chỉ tham chiếu". Mã có vùng mà KHÔNG có xe 2x
#      thật -> dòng .noveh ghi rõ "không có xe 2x thật đã kiểm chứng".
#  (3) ghi chú ngắn (khi chuẩn hoá: giữ nguyên nội dung cũ của khối).
#  (4) chân <span class="t blkfoot">Giá trực tiếp • cập nhật HH:MM PT
#      DD/MM</span>.
# Mục KHÔNG phải khối mã (tin tức/lịch/chỉ số Á/crypto...) KHÔNG qua
# renderer này — phạm vi xem UNIFIED_BLOCK_SECTIONS.
# ============================================================================
UNIFIED_BLOCK_SECTIONS = ("sec-daytrade", "sec-swing", "sec-radar",
                          "sec-bauvat",
                          "sec-hot", "sec-urgent", "sec-special",
                          "sec-ahshark", "sec-tickets", "sec-topfocus")


def _unified_footer():
    _n = now_pt()
    return (f'<span class="t blkfoot">Giá trực tiếp • cập nhật '
            f'{_n.strftime("%H:%M")} PT {_n.strftime("%d/%m")}</span>')


def _unified_header(t, prices, zones):
    """Phần (1) của mẫu: zchip chuẩn cho mã t; None nếu không có giá."""
    px = prices.get(t)
    if not px or not px[0]:
        return None
    z = zones.get(t)
    if z and z.get("entry"):
        cls, txt = _zone_chip_text(t, px[0], _zone_state_of(z, px[0]), z)
        return f'<div class="zchip {cls}" data-achip="{t}">{txt}</div>'
    return (f'<div class="zchip zchip-n" data-achip="{t}">'
            f'<span class="ai36tk">{t}</span> · '
            f'👁️ WATCH-ONLY · Giá {_lt_money(px[0])} · '
            f'⚪ Chưa có vùng duyệt — chỉ theo dõi, không lên mâm</div>')


def _unified_veh(t, prices, zones):
    """Phần (2) của mẫu: dòng xe từ _comp_line/COMP_MAP; dòng .noveh khi
    mã có vùng mà không có xe 2x thật; '' khi không áp dụng."""
    v = COMP_MAP.get(t)
    if v:
        line, flash = _comp_line(t, v, prices, zones)
        if line:
            cls = "levcomp levflash" if flash else "levcomp"
            return f'<div class="{cls}">{line}</div>'
        return ""
    try:
        vehs = set(COMP_MAP.values())
        for _vs in LEV_MAP.values():
            vehs.update(_vs if isinstance(_vs, (list, tuple, set))
                        else [_vs])
    except Exception:
        vehs = set(COMP_MAP.values())
    if t in vehs or t in zones:
        # Luật Tom 06/11 07:31: mã không có xe 2x thật -> ĐÚNG 1 ghi chú
        # ngắn "Không có xe 2x", không gắn dòng xe, không tính thiếu.
        return '<div class="noveh">↳ Không có xe 2x</div>'
    return ""


def _name_chip_gold(t):
    """Chip TÊN MÃ GỐC vàng đậm cỡ lớn — mở đầu dải highlight để mắt
    biết ngay dải thuộc mã nào (Tom lệnh 01/12 13:44: 'không highlight
    tên mã và ETF thì coi sao được')."""
    return (f'<span style="background:linear-gradient(180deg,#ffe066,'
            f'#f5c518);color:#111;padding:2px 9px;border-radius:5px;'
            f'font-weight:900;font-size:15.5px">{t}</span>')


def _name_chip_sky(t):
    """Chip TÊN XE xanh da trời đậm cỡ lớn — cặp với chip vàng mã gốc."""
    return (f'<span style="background:#7dd3fc;color:#131313;'
            f'padding:2px 9px;border-radius:5px;font-weight:900;'
            f'font-size:15.5px">{t}</span>')


def _zone_pills_z(z, px=None, moon=False, name_chip=None):
    """Như _zone_pills nhưng nhận thẳng dict vùng (dùng cho các
    renderer đã có sẵn z trong tay — khối cặp Đòn Bẩy, dải ĐÒN BẨY
    MẠNH; Tom lệnh 01/12: mục Đòn Bẩy thiếu highlight kiểu Cổ tức
    thì khó coi — mọi khối/dòng có vùng duyệt đều phải có dải 4 ô).
    px (Tom lệnh 01/12 13:39 — "anh đâu thấy giá hiện tại, rất quan
    trọng"): giá hiện tại thành Ô ĐẦU TIÊN của dải, màu xanh da trời
    riêng, để mắt thấy giá trước cả vùng/chốt/cắt.
    moon (Tom lệnh 01/12 13:41): xe chạy được phiên đêm thì thêm ô
    🌙 CHẠY 24H nền chàm ở CUỐI dải — dấu mặt trăng phải nổi bật.
    name_chip + ĐỘ TƯƠNG PHẢN (Tom lệnh 01/12 13:44 — "highlight
    vùng mua bán cắt rất khó xem, không highlight tên mã và ETF"):
    dải mở đầu bằng chip TÊN (vàng mã gốc / xanh xe), mọi ô chữ
    15px đậm 800, nền đậm .55–.62 + chữ gần trắng — bản cũ nền
    .28 + chữ pastel nên nhòe khó đọc trên điện thoại."""
    if not z or not z.get("entry"):
        return ""
    lo, hi = z["entry"]
    _P = "padding:2px 8px;border-radius:5px;font-weight:800;font-size:15px"
    parts = []
    if name_chip:
        parts.append(name_chip)
    if px:
        parts.append(f'<span style="background:rgba(2,132,199,.55);'
                     f'color:#f0f9ff;{_P}">💲 Giá '
                     f'{_lt_money(px)}</span>')
    parts.append(f'<span style="background:rgba(22,163,74,.55);'
                 f'color:#f0fdf4;{_P}">🎯 Vùng mua '
                 f'{_lt_money(lo)}–{_lt_money(hi)}</span>')
    tg = z.get("targets") or []
    if tg:
        parts.append(f'<span style="background:rgba(220,38,38,.55);'
                     f'color:#fef2f2;{_P}">🔴 Bán '
                     f'{_lt_money(tg[0])}</span>')
    if len(tg) >= 2:
        parts.append(f'<span style="background:rgba(202,138,4,.58);'
                     f'color:#fefce8;{_P}">🏁 Target '
                     f'{_lt_money(tg[0])}→{_lt_money(tg[1])}</span>')
    elif len(tg) == 1:
        parts.append(f'<span style="background:rgba(202,138,4,.58);'
                     f'color:#fefce8;{_P}">🏁 Target '
                     f'{_lt_money(tg[0])}</span>')
    if z.get("cut"):
        parts.append(f'<span style="background:rgba(234,88,12,.55);'
                     f'color:#fff7ed;{_P}">⛔ Cắt '
                     f'<{_lt_money(z["cut"])}</span>')
    if moon:
        parts.append(f'<span style="background:rgba(79,70,229,.62);'
                     f'color:#eef2ff;{_P}">🌙 CHẠY 24H</span>')
    return ('<div class="zonepills" style="margin:3px 0 1px;'
            'line-height:2">' + " · ".join(parts) + "</div>")


def _zone_pills(t, zones, px=None):
    """Dải highlight 4 ô màu kiểu mục Cổ tức (Tom lệnh 30/11/2026 —
    đầu ngày cho sec-daytrade, nhắc lại cùng ngày mở rộng MỌI mục
    khối mã vì daytrade + swing cứ thiếu hoài): 🎯 Vùng mua (xanh
    lá) · 🔴 Bán (đỏ) · 🏁 Target (vàng) · ⛔ Cắt (cam) — mỗi ô 1
    span nền màu riêng để mắt quét nhanh từng thành phần, số lấy
    đúng zones.json như zchip. Mã không có entry (watch-only)
    -> '' (zchip đã khai rõ). px: giá hiện tại thành ô đầu dải
    (lệnh Tom 01/12 13:39). Dải luôn mở đầu bằng chip tên mã vàng
    (lệnh Tom 01/12 13:44)."""
    return _zone_pills_z(zones.get(t), px, name_chip=_name_chip_gold(t))


def render_unified_block(t, prices, zones, note_html="", extra_top="",
                         alert_attrs='class="alert"', pills=False):
    """RENDERER CHUNG DUY NHẤT cho khối mã (mẫu sec-special 4 phần).
    Generator nào sinh khối mã cũng phải qua hàm này; khối do writer
    ngoài ghi tay sẽ bị normalize_unified_blocks ép về cùng mẫu.
    pills=True (lệnh Tom 30/11): chèn dải highlight 4 ô màu
    _zone_pills ngay dưới header, giống mục Cổ tức."""
    hdr = _unified_header(t, prices, zones)
    if not hdr:
        return ""
    out = [f"<div {alert_attrs}>"]
    if extra_top:
        out.append(extra_top)
    out.append(hdr)
    if pills:
        _pr = _zone_pills(t, zones,
                          (prices.get(t) or [None])[0]
                          if isinstance(prices, dict) else None)
        if _pr:
            out.append(_pr)
    veh = _unified_veh(t, prices, zones)
    if veh:
        out.append(veh)
    if note_html:
        out.append(note_html)
    out.append("<br>" + _unified_footer())
    out.append("</div>")
    return "".join(out)


_UNI_SKIP_WORDS = ("CANH THÊM",)


# =====================================================================
# KHUÔN HIỆN ĐẠI THỐNG NHẤT (Tom chốt 09/12/2026 ~09:15 PT — "Gắn
# thẳng lên bảng, khỏi preview"): 8 mục Daytrade · Swing · Cá Mập
# (sec-urgent) · HOT · Đòn Bẩy · Bùng Nổ · Cổ Tức · Crypto dùng ĐÚNG
# khuôn Sắp Bùng Nổ · Club 23/24 · 💎 Báu Vật: khung vàng #f5c518
# (class .gemblock của gem-css) · dải pill _zone_pills · THANH VỊ TRÍ
# GIÁ 3 đoạn + chấm cyan phát sáng · dòng khoảng cách · dòng xe 2x.
# Thống nhất ở TẦNG MÁY DỰNG: _unified_rebuild(modern=True) gắn thanh
# + khung vào mọi khối mã của 4 mục alert (daytrade/swing/hot/urgent)
# mỗi lượt normalize; các renderer chuyên mục (boom_build,
# crypto_update, _lev_pair_block) gọi thẳng _pos_bar_html.
MODERN_SECTIONS = ("sec-daytrade", "sec-swing", "sec-hot", "sec-urgent")

MODERN_CSS = """<style id="modern-css">
/* MODERN-CSS 09/12 - thống nhất khuôn Sắp Bùng Nổ · Club 23/24 · Báu Vật cho 8 mục: Daytrade · Swing · Cá Mập · HOT · Đòn Bẩy · Bùng Nổ · Cổ Tức · Crypto */
#sec-daytrade,#sec-swing,#sec-urgent,#sec-hot,#sec-leverage,#sec-boom,#sec-dividend,#sec-crypto{background:linear-gradient(160deg,#0d1526 0%,#1a1408 55%,#241a06 100%);border:2px solid #f5c518;border-radius:14px;padding:12px 12px 14px;box-shadow:0 0 22px rgba(245,197,24,.28)}
#sec-daytrade .gembar-dot,#sec-swing .gembar-dot,#sec-urgent .gembar-dot,#sec-hot .gembar-dot,#sec-leverage .gembar-dot,#sec-boom .gembar-dot,#sec-dividend .gembar-dot,#sec-crypto .gembar-dot{width:17px;height:17px;background:#67e8f9;border:2.5px solid #0e7490;box-shadow:0 0 10px 3px rgba(103,232,249,.85);z-index:3}
.gemvol{font-size:13.5px;color:#a5f3fc;margin-top:3px}
.gemvolbar{display:flex;align-items:center;gap:8px;margin-top:2px}
.gemvolbar-track{position:relative;flex:0 0 46%;max-width:230px;height:9px;border-radius:5px;background:#1a2233;overflow:hidden}
.gemvolbar-fill{position:absolute;left:0;top:0;height:9px;border-radius:5px;background:#64748b}
.gemvolbar-fill.hot{background:#4ade80;box-shadow:0 0 9px 2px rgba(74,222,128,.75)}
.gemvolbar-txt{font-size:12.5px;color:#c6cdf0}
.gemexdiv{display:inline-block;margin-top:4px;font-size:13px;font-weight:700;color:#fde68a;background:rgba(245,158,11,.16);border:1.5px solid #f59e0b;border-radius:7px;padding:2px 8px}
</style>"""


def ensure_modern_css(h):
    """Chèn <style id="modern-css"> 1 lần (idempotent): khung mục vàng
    + chấm vị trí giá CYAN phát sáng kiểu Club 23/24 cho 8 mục thống
    nhất. Chấm vàng gốc của .gembar-dot chìm vào đoạn vùng VÀNG đúng
    lúc giá trong vùng — override cyan như sec-preboom đã làm.
    NÂNG CẤP 09/12 12:57 (gốc rễ vụ thanh volume VÔ HÌNH trên live):
    bản cũ thấy id="modern-css" tồn tại là BỎ QUA -> block CSS đóng
    dấu từ lượt thống nhất buổi sáng (bản cũ, KHÔNG có rule
    .gemvolbar/.gemvol/.gemexdiv) không bao giờ được nâng cấp, 937
    phần tử .gemvolbar trên trang không có CSS nền -> thanh volume
    không hiện dù markup đủ. NAY: block đã có mà nội dung KHÁC
    MODERN_CSS hiện tại -> THAY bằng bản mới (đúng 1 block, giữ vị
    trí); giống hệt -> giữ nguyên (idempotent thật)."""
    m = re.search(r'<style id="modern-css">.*?</style>', h, re.S)
    if m:
        if m.group(0) == MODERN_CSS:
            return h
        return h[:m.start()] + MODERN_CSS + h[m.end():]
    m = re.search(r'<style id="gem-css">.*?</style>', h, re.S)
    if m:
        return h[:m.end()] + "\n" + MODERN_CSS + h[m.end():]
    i = h.find("</head>")
    if i != -1:
        return h[:i] + MODERN_CSS + h[i:]
    return MODERN_CSS + h


VOLMOD_CSS = """<style id="volmod-css">
/* VOLMOD 09/12 ~11:54 - thanh volume hiện đại Đòn Bẩy + Cổ Tức (Tom duyệt bản hay hơn): glow VÀNG #f5c518 khi pace >=1,5x TB20 như Club 23/24/Báu Vật; .vbar = thanh inline nhỏ cho dải TOP + dòng xe 2x */
.gemvolbar-fill.gld.hot{background:#f5c518;box-shadow:0 0 10px 2px rgba(245,197,24,.85)}
.vbar{display:inline-flex;align-items:center;gap:6px;vertical-align:middle;margin-left:7px}
.vbar-tr{position:relative;display:inline-block;width:92px;height:8px;border-radius:4px;background:#1a2233;overflow:hidden;flex:0 0 auto}
.vbar-fl{position:absolute;left:0;top:0;height:100%;border-radius:4px;background:#64748b}
.vbar-fl.hot{background:#f5c518;box-shadow:0 0 9px 2px rgba(245,197,24,.85)}
.vbar-tx{font-size:12px;color:#c6cdf0;white-space:nowrap}
.vbar.veh .vbar-tr{width:58px;height:7px}
.vbar.veh .vbar-tx{font-size:11.5px}
/* Tom duyệt 09/12 12:02: chip ex-div PHÁT SÁNG khi còn ≤7 ngày; pill lợi suất theo giá hiện tại (chỉ khi có DPS đã xác minh); nhãn tiền góp tháng cho 7 ETF kế hoạch $1.000 */
.gemexdiv.hot{background:rgba(245,197,24,.28);border:1px solid #f5c518;color:#fef3c7;font-weight:700;box-shadow:0 0 10px 3px rgba(245,197,24,.85)}
.yldpill{display:inline-block;margin-top:4px;padding:1px 8px;border-radius:9px;border:1px solid rgba(245,197,24,.75);background:rgba(245,197,24,.14);color:#fde68a;font-size:.86em;font-weight:700}
.ltaplan{display:inline-block;margin:3px 0;padding:1px 8px;border-radius:9px;border:1px solid #f5c518;background:rgba(245,197,24,.18);color:#fde68a;font-size:.88em;font-weight:800}
.ltavol{margin-top:2px}
</style>"""


def ensure_volmod_css(h):
    """Chèn <style id="volmod-css"> 1 lần (idempotent) — CSS cho
    thanh volume VÀNG của Đòn Bẩy + Cổ Tức. Style riêng (không sửa
    MODERN_CSS vì khối style đó đã đóng dấu trong canon, ensure cũ
    không ghi đè)."""
    if 'id="volmod-css"' in h:
        return h
    i = h.find("</head>")
    if i != -1:
        return h[:i] + VOLMOD_CSS + h[i:]
    return VOLMOD_CSS + h


def _strip_div_class(h, cls):
    """Xoá MỌI <div class="cls">...</div> theo stack-scan CÂN BẰNG
    (an toàn với div lồng nhau). Dùng cho các lớp bọc renderer tự chèn
    (ltavol...) — gỡ sạch bản cũ trước khi chèn bản mới mỗi lượt."""
    pat = re.compile(r'<div class="' + re.escape(cls) + r'"[^>]*>')
    out, i = [], 0
    while True:
        m = pat.search(h, i)
        if not m:
            out.append(h[i:])
            break
        out.append(h[i:m.start()])
        depth, j = 0, m.start()
        while True:
            o = h.find('<div', j)
            c = h.find('</div>', j)
            if c == -1:
                j = len(h)
                break
            if o != -1 and o < c:
                depth += 1
                j = o + 4
            else:
                depth -= 1
                j = c + 6
                if depth == 0:
                    break
        i = j
    return ''.join(out)


def _vn_num(s):
    """'1.234,56' / '55,50' / '279' -> float (định dạng số VN trên bảng).
    None nếu không parse được."""
    if s is None:
        return None
    s = str(s).replace('$', '').replace(' ', '').strip()
    if not s:
        return None
    try:
        if ',' in s:
            return float(s.replace('.', '').replace(',', '.'))
        return float(s)
    except Exception:
        return None


def _lt_modern_bar_html(px, elo, ehi, tlo, thi, prev=None):
    """THANH VỊ TRÍ HIỆN ĐẠI cho khối KHÔNG cắt cứng (quỹ LT · cổ tức
    dài hạn · khối kế hoạch góp) — cùng ngôn ngữ thị giác với
    _pos_bar_html (gembar) nhưng thang neo theo chính dải của khối:
    sàn = mép dưới vùng ×0,90 · đỉnh = mép trên dải bán ×1,02 (đúng
    luật thước lta-ruler cũ). 4 đoạn: dưới vùng (xanh dương) · trong
    vùng (vàng) · giữa (xanh lá) · vùng bán (đỏ). Chấm chính tô màu
    theo trạng thái + phát sáng; chấm mờ = đóng hôm qua (khi có).
    KHÔNG bịa số cắt — nhãn chỉ ghi Vùng/Bán của chính khối."""
    try:
        px, elo, ehi, tlo, thi = (float(px), float(elo), float(ehi),
                                  float(tlo), float(thi))
    except Exception:
        return ""
    if not (0 < elo <= ehi and px > 0):
        return ""
    if tlo < ehi:
        tlo = ehi
    if thi < tlo:
        thi = tlo
    lo = elo * 0.90
    hi = thi * 1.02
    if hi <= lo:
        return ""
    rng = hi - lo

    def _p(v):
        return min(max((v - lo) / rng * 100.0, 0.0), 100.0)
    segs = ((lo, elo, '#2563eb'), (elo, ehi, '#eab308'),
            (ehi, tlo, '#16a34a'), (tlo, hi, '#dc2626'))
    seg_html = ''.join(
        f'<div class="gembar-seg" style="left:{_p(a):.1f}%;'
        f'width:{max(_p(b) - _p(a), 0.0):.1f}%;background:{c}"></div>'
        for a, b, c in segs)
    if px < elo:
        dot_c, dot_b, dot_s = '#60a5fa', '#2563eb', 'rgba(96,165,250,.9)'
    elif px <= ehi:
        dot_c, dot_b, dot_s = '#fde047', '#eab308', 'rgba(253,224,71,.95)'
    elif px < tlo:
        dot_c, dot_b, dot_s = '#4ade80', '#16a34a', 'rgba(74,222,128,.9)'
    else:
        dot_c, dot_b, dot_s = '#f87171', '#dc2626', 'rgba(248,113,113,.9)'
    ghost = ''
    pv = None
    if prev:
        try:
            pv = float(prev)
            if lo < pv < hi:
                ghost = (f'<div class="gembar-ghost" '
                         f'style="left:{_p(pv):.1f}%"></div>')
            else:
                pv = None
        except Exception:
            pv = None
    dot = (f'<div class="gembar-dot" style="left:{_p(px):.1f}%;'
           f'background:{dot_c};border-color:{dot_b};'
           f'box-shadow:0 0 10px 3px {dot_s}"></div>')
    lbl = (f'<div class="gembar-lbl"><span>Vùng {_lt_money(elo)}–'
           f'{_lt_money(ehi)}</span><span>Bán {_lt_money(tlo)}→'
           f'{_lt_money(thi)}</span></div>')
    if px < elo:
        dist = (f'dưới vùng {_lt_pct1((elo - px) / px * 100)} · '
                f'tới bán 1 +{_lt_pct1((tlo - px) / px * 100)}')
    elif px <= ehi:
        dist = f'trong vùng · tới bán 1 +{_lt_pct1((tlo - px) / px * 100)}'
    elif px < tlo:
        dist = (f'trên vùng +{_lt_pct1((px - ehi) / px * 100)} · '
                f'tới bán 1 +{_lt_pct1((tlo - px) / px * 100)}')
    else:
        dist = 'đã tới vùng bán'
    if pv:
        dist += f' · ○ đóng qua {fmt_price_vn(pv)}'
    return (f'<div class="gembar"><div class="gembar-track">{seg_html}'
            f'{ghost}{dot}</div>{lbl}</div>'
            f'<div class="gemdist">{dist}</div>')


# Kế hoạch góp ETF $1.000/tháng (Tom chốt 26/11 · nhắc lại 09/12 12:02):
# số tiền ĐÃ LƯU trong khối kế hoạch viền vàng đầu sec-ltalloc/sec-dividend
# — renderer chỉ đọc lại đúng số này, không tự chế.
LT_PLAN_AMOUNTS = {"VOO": 400, "VXUS": 150, "SCHD": 150, "QQQM": 100,
                   "AVUV": 100, "BND": 50, "SGOV": 50}


def modern_block_html(t, px, pct, zone=None, vd=None, note='',
                      extra_html='', badges_html='', prev=None,
                      lt_bands=None, cls='alert gemblock'):
    """KHUÔN KHỐI CHUNG TOÀN WEB (Tom chốt 09/12 12:09 — shared block
    renderer): khung vàng .gemblock + dòng giá + THANH VỊ TRÍ GIÁ
    (chấm màu theo trạng thái + chấm mờ đóng hôm qua + chữ khoảng
    cách) + pill Vùng/Bán/Target/Cắt + THANH VOLUME PHÁT SÁNG VÀNG
    ≥1,5× TB20 + 1 dòng ghi chú ngắn. Mọi mục dựng khối MỚI đều gọi
    hàm này; điểm riêng từng mục cắm qua extra_html (phụ kiện: dòng
    xe 2x · chip ex-div · pill lợi suất · nhãn góp tháng...) — KHÔNG
    tự vẽ HTML riêng nữa. zone = dict zones.json (có cắt cứng) ->
    _pos_bar_html; lt_bands = (elo, ehi, tlo, thi) cho khối KHÔNG
    cắt cứng (quỹ LT/cổ tức) -> _lt_modern_bar_html. Không có dữ
    liệu volume -> ẩn thanh (không bịa số)."""
    if prev is None:
        prev = _prev_close(px, pct)
    out = [f'<div class="{cls}">']
    _st = _zone_state_of(zone, px) if zone and zone.get('entry') else None
    _zcls, _ztxt = _zone_chip_text(t, px, _st, zone) if _st else (
        'zchip-n', f'<span class="ai36tk">{t}</span> · ⚪ CHƯA CÓ VÙNG')
    if badges_html:
        _ztxt = _ztxt.replace(
            '</span>', f'</span><span class="levsrc">{badges_html}</span>', 1)
    out.append(f'<div class="zchip {_zcls}" data-achip="{t}">{_ztxt}</div>')
    if zone and zone.get('entry'):
        _pl = _zone_pills_z(zone, px, name_chip=_name_chip_gold(t))
        if _pl:
            out.append(_pl)
        _bar = _pos_bar_html(zone, px, prev=prev)
        if _bar:
            out.append(_bar)
    elif lt_bands:
        _bar = _lt_modern_bar_html(px, lt_bands[0], lt_bands[1],
                                   lt_bands[2], lt_bands[3], prev=prev)
        if _bar:
            out.append(_bar)
    _vl = _vol_line_html(t, vd, gold=True)
    if _vl:
        out.append(_vl)
    if extra_html:
        out.append(extra_html)
    if note:
        out.append(f'<div class="gemnote">{note}</div>')
    out.append(f'<br><span class="t">Giá trực tiếp • cập nhật '
               f'{now_pt().strftime("%H:%M PT %d/%m")}</span></div>')
    return ''.join(out)


def _prev_close(px, pct):
    """Giá đóng hôm qua suy từ % ngày của prices.json (CÙNG nguồn với
    giá hiển thị — luật Tom 09/12: chấm tính từ đúng giá tươi của
    khối). pct None/không hợp lệ -> None (không vẽ chấm mờ)."""
    try:
        if px is None or pct is None:
            return None
        px = float(px)
        pct = float(pct)
        if px <= 0 or pct <= -99.9:
            return None
        return px / (1.0 + pct / 100.0)
    except Exception:
        return None


def _dot_state_style(px_f, cut_f, lo, hi):
    """Màu chấm theo TRẠNG THÁI (Tom duyệt 09/12 ~09:52): đỏ = dưới
    cắt · cam = dưới vùng (trên cắt) · vàng = trong vùng mua · xanh =
    trên vùng. Trả (màu nền, màu viền, màu phát sáng)."""
    if px_f < cut_f:
        return "#f87171", "#dc2626", "rgba(248,113,113,.9)"
    if px_f < lo:
        return "#fb923c", "#ea580c", "rgba(251,146,60,.9)"
    if px_f <= hi:
        return "#fde047", "#eab308", "rgba(253,224,71,.95)"
    return "#4ade80", "#16a34a", "rgba(74,222,128,.9)"


def _pos_bar_html(z, px, prev=None):
    """THANH VỊ TRÍ GIÁ + DÒNG KHOẢNG CÁCH — KHUÔN CHUNG HIỆN ĐẠI
    (cùng thang/cùng class với gem_section.build_price_bar để mọi mục
    trông y hệt Báu Vật): 3 đoạn Cắt→Vùng (đỏ #dc2626) · Vùng (vàng
    #eab308) · Vùng→Chốt 2 (xanh #16a34a) trên thang cắt→chốt 2; chấm
    tại (giá − cắt)/(chốt 2 − cắt) clamp 0–100%.
    CHUẨN MỚI (Tom duyệt 09/12 ~09:52): chấm ĐỔI MÀU theo trạng thái
    (đỏ dưới cắt · cam dưới vùng · vàng trong vùng · xanh trên vùng —
    style inline thắng override cyan của MODERN_CSS); chấm MỜ ○ =
    giá đóng hôm qua (prev, class .gembar-ghost có sẵn trong gem-css)
    khi lệch >1,5% thang; giá NGOÀI thang vẫn ghim chấm ở mép NHƯNG
    dòng gemdist LUÔN render và ghi rõ % dưới cắt / qua chốt 2 —
    không kẹp cứng im lặng. Thiếu cắt/chốt/giá -> '' (không bịa)."""
    try:
        if not z or not z.get("entry") or not z.get("cut"):
            return ""
        lo, hi = float(z["entry"][0]), float(z["entry"][1])
        tg = [float(x) for x in (z.get("targets") or []) if x]
        if not tg:
            return ""
        t1 = tg[0]
        t2 = tg[1] if len(tg) >= 2 else t1
        cut_f = float(z["cut"])
        px_f = float(px)
    except Exception:
        return ""
    if t2 <= cut_f or px_f <= 0:
        return ""
    span = t2 - cut_f

    def pos(v):
        return min(max((float(v) - cut_f) / span, 0.0), 1.0) * 100

    p_lo, p_hi, p_t2 = pos(lo), pos(hi), pos(t2)
    segs = []
    if p_lo > 0:
        segs.append((0.0, p_lo, "#dc2626"))
    if p_hi > p_lo:
        segs.append((p_lo, p_hi - p_lo, "#eab308"))
    if p_t2 > p_hi:
        segs.append((p_hi, p_t2 - p_hi, "#16a34a"))
    seg_html = "".join(
        f'<div class="gembar-seg" style="left:{a:.1f}%;width:{w:.1f}%;'
        f'background:{c}"></div>' for a, w, c in segs)
    px_pos = pos(px_f)
    ghost_html = ""
    ghost_note = ""
    try:
        if prev is not None and float(prev) > 0:
            g_pos = pos(float(prev))
            if abs(g_pos - px_pos) > 1.5:
                ghost_html = (f'<div class="gembar-ghost" '
                              f'style="left:{g_pos:.1f}%"></div>')
                ghost_note = f' · ○ đóng qua {_lt_money(float(prev))}'
    except Exception:
        ghost_html = ""
        ghost_note = ""
    _bg, _bd, _gl = _dot_state_style(px_f, cut_f, lo, hi)
    dot = (f'<div class="gembar-dot" style="left:{px_pos:.1f}%;'
           f'background:{_bg};border-color:{_bd};'
           f'box-shadow:0 0 10px 3px {_gl}"></div>')
    tgt_txt = (f"{_lt_money(t1)}→{_lt_money(t2)}" if t2 != t1
               else _lt_money(t1))
    bar = (f'<div class="gembar"><div class="gembar-track">{seg_html}'
           f'{ghost_html}{dot}</div>'
           f'<div class="gembar-lbl"><span>Cắt {_lt_money(cut_f)}</span>'
           f'<span>Vùng {_lt_money(lo)}–{_lt_money(hi)}</span>'
           f'<span>Chốt {tgt_txt}</span></div></div>')
    dist = ""
    try:
        def _s(x):
            return (f"{x:+.1f}".replace(".", ",").replace("-", "−")
                    + "%")
        d_cut = (px_f - cut_f) / cut_f * 100
        d_t1 = (t1 - px_f) / px_f * 100
        if px_f < cut_f:
            head = f'dưới cắt {_s(-d_cut)}'
        else:
            head = f'cách cắt {_s(d_cut)}'
        if d_t1 >= 0:
            mid = f'tới chốt 1 {_s(d_t1)}'
        else:
            mid = f'đã qua chốt 1 {_s(-d_t1)}'
        tail = ""
        if px_f > t2:
            tail = f' · qua chốt 2 {_s((px_f - t2) / t2 * 100)}'
        dist = (f'<div class="gemdist">{head} · {mid}{tail}'
                f'{ghost_note}</div>')
    except Exception:
        dist = ""
    if not dist:
        # Luật 09/12: dòng khoảng cách KHÔNG được trống khi đã có
        # thanh — giá ngoài thang phải có % đi kèm chấm ghim mép.
        try:
            d_cut = (px_f - cut_f) / cut_f * 100
            dist = (f'<div class="gemdist">cách cắt '
                    f'{d_cut:+.1f}%{ghost_note}</div>'.replace(".", ","))
        except Exception:
            dist = f'<div class="gemdist">giá {_lt_money(px_f)}</div>'
    return bar + dist


def _unified_subject(full):
    """Mã chính DUY NHẤT của 1 alert; None -> không chuẩn hoá (khối tin/
    khối nhiều mã/khối cấu trúc). Ưu tiên data-achip -> baseflash ->
    đúng 1 mã trong <b> đầu khối."""
    m = re.search(r'data-achip="([A-Z0-9.\-]{1,7})"', full)
    if m:
        return m.group(1)
    m = re.search(r'class="baseflash"[^>]*>([A-Z0-9.\-]{1,7})</span>',
                  full)
    if m:
        return m.group(1)
    cands = []
    bm = re.search(r"<b>(.*?)</b>", full, re.S)
    if bm:
        txt = re.sub(r"<[^>]+>", " ", bm.group(1))
        for tok in re.findall(r"\b([A-Z]{2,6})\b", txt):
            if (tok in COMP_MAP or tok in ZONES) and tok not in cands:
                cands.append(tok)
        if len(cands) == 1:
            return cands[0]
        if not cands:
            # Headline giá cổ điển "MÃ — $giá (±%)" cho mã chưa có vùng
            # duyệt lẫn xe (vd TMDX chờ duyệt vùng): vẫn là khối mã.
            pm = re.match(r"\s*(?:\S+\s+)?([A-Z]{2,6})\s*[—–\-]\s*\$",
                          txt)
            if pm:
                return pm.group(1)
    return None


def _unified_rebuild(full, t, prices, zones, pills=False, modern=False):
    """Ép 1 alert về mẫu thống nhất: giữ class alert + div phụ đầu khối
    (specpick...) + dòng xe sẵn có + toàn bộ ghi chú; thay header bằng
    zchip chuẩn (giá tươi), thêm dòng xe nếu companion pass bỏ sót,
    gắn chân blkfoot."""
    om = re.match(r'<div class="alert[^>]*>', full)
    if not om:
        return full
    open_tag = om.group(0)
    inner = full[om.end():]
    if inner.endswith("</div>"):
        inner = inner[:-len("</div>")]
    # (a) giữ div phụ đầu khối (specpick của sec-special...)
    extras = ""
    while True:
        s0 = inner.lstrip()
        lead = len(inner) - len(s0)
        dm = re.match(r'<div class="(specpick|sharkday|sd-)[^"]*"[^>]*>',
                      s0)
        if not dm:
            break
        de = _levcomp_balanced_end(s0, 0)
        if de is None:
            break
        extras += s0[:de]
        inner = inner[lead + de:]
    # (b) tách dòng xe sẵn có (companion pass vừa làm tươi — giữ nguyên)
    veh = ""
    vm = re.search(r'<div class="levcomp[^>]*>', inner)
    if vm:
        ve = _levcomp_balanced_end(inner, vm.start())
        if ve is not None:
            veh = inner[vm.start():ve]
            inner = inner[:vm.start()] + inner[ve:]
    # (b2) gỡ MỌI dòng .noveh sẵn có (fix gốc 6/11): bản cũ chỉ tách
    # .levcomp — .noveh cũ ở lại trong inner, cuối hàm lại cộng thêm 1
    # dòng .noveh mới -> mỗi lượt normalize nhân thêm 1 bản (đo trên
    # live 6/11: SMMT x5, AXON x16). veh luôn được sinh lại ở cuối hàm
    # (levcomp giữ nguyên / .noveh mới) nên gỡ sạch bản cũ là an toàn
    # và làm rebuild IDEMPOTENT.
    while True:
        nm = re.search(r'<div class="noveh[^>]*>', inner)
        if not nm:
            break
        ne = _levcomp_balanced_end(inner, nm.start())
        if ne is None:
            break
        inner = inner[:nm.start()] + inner[ne:]
    # (b3) gỡ MỌI dải .zonepills sẵn có (lệnh Tom 30/11): dải được
    # sinh lại ở cuối hàm khi pills=True nên gỡ sạch bản cũ là an
    # toàn và giữ rebuild IDEMPOTENT như (b2).
    while True:
        pm2 = re.search(r'<div class="zonepills[^>]*>', inner)
        if not pm2:
            break
        pe = _levcomp_balanced_end(inner, pm2.start())
        if pe is None:
            break
        inner = inner[:pm2.start()] + inner[pe:]
    # (b4) KHUÔN HIỆN ĐẠI (09/12): gỡ thanh vị trí giá + dòng khoảng
    # cách cũ để sinh lại theo giá tươi ở cuối hàm — IDEMPOTENT như
    # (b2)/(b3). FIX TRÙNG THANH (Tom bắt lỗi 09/12 ~09:54 — ANT/SKHY
    # có 2 thanh cạnh nhau): bản đầu chỉ gỡ khi khối CHƯA có class
    # gemblock; sau lượt đầu khối đã mang gemblock (do chính rebuild
    # gắn) nên lượt sau KHÔNG gỡ nữa mà cộng thêm thanh thứ 2. Nay gỡ
    # VÔ ĐIỀU KIỆN khi modern (mục Báu Vật không qua modern nên thanh
    # gem_section của nó không bị đụng) + gỡ cả thanh lọt trong dòng
    # xe (veh): xe chỉ giữ dạng CHỮ, không thanh riêng.
    if modern:
        for _cls in ("gembar", "gemdist"):
            while True:
                gm = re.search(r'<div class="' + _cls + r'"[^>]*>',
                               inner)
                if not gm:
                    break
                ge = _levcomp_balanced_end(inner, gm.start())
                if ge is None:
                    break
                inner = inner[:gm.start()] + inner[ge:]
        # dòng xe (đã tách ở (b)) cũng không được chứa thanh riêng
        if veh:
            for _cls in ("gembar", "gemdist"):
                while True:
                    gm = re.search(r'<div class="' + _cls + r'"[^>]*>',
                                   veh)
                    if not gm:
                        break
                    ge = _levcomp_balanced_end(veh, gm.start())
                    if ge is None:
                        break
                    veh = veh[:gm.start()] + veh[ge:]
    # (c) bỏ header zchip cũ (thay bằng chip chuẩn giá tươi) — đồng
    # thời LƯU giá in trong chip làm mốc dự phòng cho bước (d).
    zm = re.search(r'<div class="zchip[^>]*>', inner)
    chip_px = None
    if zm:
        ze = _levcomp_balanced_end(inner, zm.start())
        if ze is not None:
            _pm = re.search(r'Giá \$([\d.,]+)', inner[zm.start():ze])
            if _pm:
                chip_px = _pm.group(1)
            inner = inner[:zm.start()] + inner[ze:]
    # (d) bỏ chân blkfoot cũ (gắn lại ở cuối) + headline giá kiểu cũ
    inner = re.sub(r'<br\s*/?>\s*<span class="t blkfoot">.*?</span>', "",
                   inner, flags=re.S)
    inner = re.sub(r'<span class="t blkfoot">.*?</span>', "", inner,
                   flags=re.S)
    old_px = None
    hm = re.match(r'\s*<b>(.*?)</b>', inner, re.S)
    if hm:
        htxt = re.sub(r"<[^>]+>", " ", hm.group(1))
        if re.search(r"\$[\d.,]+", htxt) and t in htxt:
            pm0 = re.search(r"\$([\d][\d.,]*)", htxt)
            if pm0:
                old_px = pm0.group(1)
            inner = inner[hm.end():]
    if not old_px and chip_px:
        # Giá in ngay trong zchip của khối (dạng VN: 907,76 / 1.048,50).
        # Khối không có giá tươi lẫn headline giá vẫn ép được mẫu thay
        # vì bỏ cuộc tay trắng — vd khối URG-DEF được update_alert_chips
        # gắn chip SAU lượt normalize nên lượt trước normalize không
        # thấy data-achip (vụ PH ở sec-urgent, strict NO-VEH-LINE 6/11).
        _cp = chip_px
        if re.fullmatch(r'\d{1,3}(\.\d{3})*(,\d+)?', _cp) or ',' in _cp:
            _cp = _cp.replace('.', '').replace(',', '.')
        old_px = _cp
    inner = inner.strip()
    inner = re.sub(r"^(<br\s*/?>\s*)+", "", inner)
    hdr = _unified_header(t, prices, zones)
    if not hdr:
        # Không có giá tươi cho mã này (vd TMDX chưa vào universe bơm
        # giá): vẫn ép được mẫu bằng giá ngay trong headline cũ của
        # khối, ghi rõ là giá trong khối — không bịa số. Mã có vùng duyệt
        # thì header vẫn phải đủ bộ 3: dựng chip chuẩn bằng chính giá
        # trong khối qua _zone_chip_text (luật 5/11 — vụ TMDX).
        if not old_px:
            return full
        hdr = None
        _z = zones.get(t)
        if _z and _z.get("entry"):
            try:
                _opxf = float(old_px.replace(",", ""))
                _cls, _txt = _zone_chip_text(
                    t, _opxf, _zone_state_of(_z, _opxf), _z)
                hdr = (f'<div class="zchip {_cls}" data-achip="{t}">'
                       f'{_txt}</div>')
            except Exception:
                hdr = None
        if not hdr:
            # Mã KHÔNG có vùng duyệt: header phải tự khai rõ "Chưa có
            # vùng duyệt" ngay trong zchip (luật mẫu khối 5/11 +
            # strict_audit chỉ công nhận lời khai nằm TRONG header —
            # ghi ở thân khối không tính). Trước 6/11 fallback này chỉ
            # ghi giá trong khối -> khối mã chưa có giá tươi + chưa có
            # vùng (vd TNA ở sec-daytrade) bị strict bắt
            # HDR-NO-VUNG/CHOT/CAT dù thân khối đã ghi rõ. Mã CÓ vùng
            # mà _zone_chip_text lỗi ở trên thì KHÔNG khai sai — giữ
            # header không lời khai để lỗi vùng lộ ra ở phép đo vùng.
            _decl = ('' if (_z and _z.get("entry"))
                     else ' · ⚪ Chưa có vùng duyệt')
            hdr = (f'<div class="zchip zchip-n" data-achip="{t}">{t} · '
                   f'Giá ${old_px} · (giá trong khối — chưa có giá tươi)'
                   f'{_decl}</div>')
    if not veh:
        veh = _unified_veh(t, prices, zones)
    if not veh and old_px:
        # Giá tươi thiếu: thử lại dòng xe bằng giá trong khối để
        # _comp_line có mốc tính tỷ lệ dịch.
        try:
            veh = _unified_veh(
                t, {t: [float(old_px.replace(",", "")), None]}, zones)
        except Exception:
            veh = ""
    if not veh:
        # Chuẩn Tom 5/11: MỌI khối mã phải có dòng 2 — có xe thật thì
        # dòng xe, không thì dòng .noveh nói rõ. Thiếu hẳn dòng 2 là lỗi
        # mẫu (vụ TNA sec-daytrade, TMDX sec-ahshark).
        _v = COMP_MAP.get(t)
        if _v:
            veh = (f'<div class="noveh">↳ XE X2 của {t}: {_v} — số dịch '
                   f'chờ giá tươi, chưa gắn trong khối này</div>')
        else:
            veh = '<div class="noveh">↳ Không có xe 2x</div>'
    # KHUÔN HIỆN ĐẠI (09/12): khung VÀNG .gemblock + thanh vị trí giá
    # + dòng khoảng cách sinh từ zones.json + giá tươi (fallback giá
    # trong khối như header). Thiếu cắt/chốt -> _pos_bar_html trả ''
    # (không bịa thang) — mã chưa có vùng duyệt đã khai ở header.
    if modern and "gemblock" not in open_tag:
        open_tag = re.sub(r'class="alert', 'class="alert gemblock',
                          open_tag, count=1)
    bar = ""
    if modern:
        _zv = zones.get(t)
        _pxv = None
        _pv = prices.get(t) if isinstance(prices, dict) else None
        if _pv and _pv[0]:
            _pxv = _pv[0]
        elif old_px:
            try:
                _pxv = float(old_px.replace(",", ""))
            except Exception:
                _pxv = None
        if _zv and _pxv:
            _pctv = None
            try:
                if _pv and len(_pv) > 1:
                    _pctv = _pv[1]
            except Exception:
                _pctv = None
            bar = _pos_bar_html(_zv, _pxv,
                                prev=_prev_close(_pxv, _pctv))
    # HUY HIỆU 👑 (Tom duyệt 09/12 ~10:44): mã đang ở TOP MÃ MẠNH
    # NHẤT gắn 👑 cạnh chip mã; rớt TOP thì header dựng lại không
    # còn 👑 ở lượt kế (badge chỉ cộng tại đây, không lưu trong khối).
    if t in _TOP_TICKERS and "👑" not in hdr:
        _tk_span = f'<span class="ai36tk">{t}</span>'
        if _tk_span in hdr:
            hdr = hdr.replace(
                _tk_span, f'<span class="ai36tk">👑 {t}</span>', 1)
        elif f'>{t} ·' in hdr:
            hdr = hdr.replace(f'>{t} ·', f'>👑 {t} ·', 1)
    out = open_tag + extras + hdr
    if pills:
        out += _zone_pills(t, zones)
    out += veh
    if bar:
        out += bar
    if inner:
        out += inner
    out += "<br>" + _unified_footer() + "</div>"
    if modern:
        # CHỐT CHẶN CUỐI (luật 09/12 ~09:54): 1 khối = ĐÚNG 1 thanh
        # chấm của mã gốc — còn thanh thứ 2 lọt từ bất kỳ nguồn nào
        # (khối con lồng, writer lạ) thì gỡ, giữ thanh đầu.
        _guard = 0
        while out.count('<div class="gembar">') > 1 and _guard < 6:
            _guard += 1
            _f1 = out.find('<div class="gembar">')
            _f2 = out.find('<div class="gembar">', _f1 + 10)
            if _f2 < 0:
                break
            _e2 = _levcomp_balanced_end(out, _f2)
            if _e2 is None:
                break
            out = out[:_f2] + out[_e2:]
            # gỡ luôn gemdist mồ côi ngay sau thanh vừa gỡ
            _dm = re.search(r'\s*<div class="gemdist">', out[_f2:])
            if _dm and _dm.start() <= 2:
                _ds = _f2 + _dm.group(0).index("<div")
                _de = _levcomp_balanced_end(out, _ds)
                if _de is not None:
                    out = out[:_ds] + out[_de:]
    return out


def normalize_unified_blocks(h, prices):
    """Ép mọi khối mã trong UNIFIED_BLOCK_SECTIONS về mẫu thống nhất.
    Chạy CUỐI pipeline (sau update_companion_lines): khối nào writer
    ngoài ghi lệch mẫu đều bị dựng lại tại chỗ — header zchip chuẩn +
    dòng xe + chân khối. Fail-soft từng mục. Trả (h, {mục: số khối})."""
    counts = {}
    # KHUÔN HIỆN ĐẠI (09/12): CSS thống nhất đi cùng normalize — mọi
    # mode có normalize đều có CSS (idempotent, chèn 1 lần).
    h = ensure_modern_css(h)
    # Khử trùng sec-urgent TRƯỚC khi dựng lại (bản thô còn gần y hệt
    # nhau; sau rebuild 2 bản có thể lệch nhau vì giờ/nội dung phụ).
    h = _dedupe_urgent_blocks(h)
    try:
        zones, _excl = _zones_local()
    except Exception:
        return h, counts
    # 👑 TOP MÃ MẠNH NHẤT: tính rows + set huy hiệu TRƯỚC vòng dựng
    # lại để _unified_rebuild gắn 👑 ngay trong cùng lượt.
    _top_rows, _top_bench = [], 0.0
    try:
        _top_rows, _top_bench = _top_rows_cached(prices, zones)
    except Exception as ex:
        print(f"  ! top compute: {ex}", file=sys.stderr)
    for sec in UNIFIED_BLOCK_SECTIONS:
        try:
            # KHÔNG dùng _sec_bounds: id của vài mục (sec-ahshark) xuất
            # hiện lần đầu ở thẻ neo trong menu nên _sec_bounds bắt nhầm
            # đoạn 86 ký tự. Tìm thẳng thẻ <div class="sec" id=...> rồi
            # stack-walk như update_companion_lines vẫn làm.
            sm = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
            if not sm:
                continue
            _s0 = sm.start()
            # Span = tới section kế tiếp (như update_companion_lines):
            # sec-ahshark có div section RỖNG (chỉ chứa <h2>), toàn bộ
            # khối alert nằm NGOÀI div, sau marker AHSHARK-AUTO-START —
            # stack-walk cân bằng sẽ cắt mất hết khối của mục này.
            _nxt = h.find('<div class="sec"', _s0 + 10)
            b = (_s0, _nxt if _nxt != -1 else len(h))
            s, e = b
            seg = h[s:e]
            n = [0]

            def _fn(full, inner):
                if any(w in full for w in _UNI_SKIP_WORDS):
                    return full
                # 09/12 (khối RỚT sec-special): khối thông báo "RỚT KHỎI
                # TÂM ĐIỂM — MÃ" là văn bản trạng thái, KHÔNG phải khối mã
                # — _unified_subject đọc được MÃ trong tiêu đề rồi dựng
                # lại thành khối mã thứ 2 (mất khối rot, trùng mã), đó là
                # gốc vụ SKHY 09/12 (khối lai 2105 ký tự, mất thanh/note).
                if 'RỚT KHỎI TÂM ĐIỂM' in full:
                    return full
                t = _unified_subject(full)
                if t and t in _excl:
                    # Khối giao dịch mã excluded: gỡ hẳn, tuyệt đối
                    # không dựng lại thành khối thống nhất (APP/NET).
                    n[0] += 1
                    return ""
                if not t:
                    # 1/12 (single-writer): khối không header nhưng toàn
                    # khối chỉ nhắc ĐÚNG 1 mã có vùng duyệt (vd headline
                    # nhiều mã ở <b> đầu làm _unified_subject bó tay) ->
                    # dựng lại tiêu đề chuẩn thay vì giữ khối mồ côi.
                    _cands = []
                    for _bm in re.finditer(
                            r"<b>([A-Z]{2,6})</b>", full):
                        _tk = _bm.group(1)
                        if _tk in zones and _tk not in _excl \
                                and _tk not in _cands:
                            _cands.append(_tk)
                    if len(_cands) == 1:
                        _rb = _unified_rebuild(
                            full, _cands[0], prices, zones, pills=True,
                            modern=(sec in MODERN_SECTIONS))
                        if _rb != full:
                            n[0] += 1
                        return _rb
                    # Khối không header (không data-achip/zchip — vd khối
                    # UAL sót từ writer cũ, _unified_rebuild không dựng
                    # lại được): nếu khối mang ghi chú xe thì ép về ĐÚNG
                    # 1 ghi chú ngắn theo luật Tom 06/11 — gỡ mọi .noveh
                    # cũ (bản dài/xếp chồng), chèn 1 bản ngắn ở vị trí
                    # ghi chú đầu tiên.
                    if 'noveh' in full and 'levcomp' not in full:
                        parts = re.split(
                            r'(<div class="noveh">.*?</div>)', full,
                            flags=re.S)
                        if len(parts) > 1:
                            out, placed = [], False
                            for p in parts:
                                if p.startswith('<div class="noveh">'):
                                    if not placed:
                                        out.append(
                                            '<div class="noveh">'
                                            '↳ Không có xe 2x</div>')
                                        placed = True
                                else:
                                    out.append(p)
                            new = ''.join(out)
                            if new != full:
                                n[0] += 1
                            return new
                    return full
                new = _unified_rebuild(full, t, prices, zones,
                                        pills=True,
                                        modern=(sec in MODERN_SECTIONS))
                if new != full:
                    n[0] += 1
                return new

            seg2 = sub_balanced_alerts(seg, _fn)
            if seg2 != seg:
                h = h[:s] + seg2 + h[e:]
            counts[sec] = n[0]
        except Exception as ex:
            print(f"  ! normalize {sec}: {ex}", file=sys.stderr)
    # KHỬ TRÙNG sec-urgent ở tầng dựng (Tom 09/12 ~09:52).
    h = _dedupe_urgent_blocks(h)
    # 👑 DẢI TOP MÃ MẠNH NHẤT (Tom duyệt 09/12 ~10:44): dựng lại từ
    # rows đã tính ở đầu hàm + giá tươi, thay theo marker TOP-AUTO.
    try:
        h = _splice_top_strip(h, _build_top_strip(
            _top_rows, _top_bench, prices, zones))
    except Exception as ex:
        print(f"  ! top strip: {ex}", file=sys.stderr)
    return h, counts


def _dedupe_urgent_blocks(h):
    """KHỬ TRÙNG KHỐI TRONG sec-urgent (Tom bắt lỗi 09/12 ~09:52 —
    AVAV ×2, MSTR ×2 trên live, chấm lặp theo): 2 nguồn gắn cùng 1
    khối chip vùng cho 1 mã vào mục Cá Mập. Giữ khối ĐẦU của mỗi mã,
    gỡ bản sau CHỈ KHI gần như y hệt bản đầu (text giống ≥90% và cả
    hai đều có thanh gembar) — alert khác nội dung của cùng mã vẫn
    giữ. Miễn trừ khối SHARKRANK / khối giới thiệu mục."""
    try:
        import difflib
        sm = re.search(r'<div class="sec" id="sec-urgent"[^>]*>', h)
        if not sm:
            return h
        s0 = sm.start()
        nxt = h.find('<div class="sec"', s0 + 10)
        e0 = nxt if nxt != -1 else len(h)
        seg = h[s0:e0]
        spans = []
        i = 0
        while True:
            m = re.search(r'<div class="alert[^>]*>', seg[i:])
            if not m:
                break
            st = i + m.start()
            en = _levcomp_balanced_end(seg, st)
            if en is None:
                break
            spans.append((st, en))
            i = en

        def _txt(b):
            return " ".join(re.sub(r"<[^>]+>", " ", b).split())
        seen = {}
        seen_event = {}
        drop = []
        for st, en in spans:
            blk = seg[st:en]
            if "SHARKRANK" in blk or "MỤC NÀY COI CÁ MẬP" in blk:
                continue
            # 10/12: cùng mã + cùng headline sự kiện 🦈 (bỏ số) xuất
            # hiện 2 lần — bản alert thường (mới, trên) + bản gemblock
            # (cũ, dưới) của cùng gap premarket (SYM/XPEV ×2). Luật cũ
            # đòi cả hai có gembar nên lọt. Giữ bản ĐẦU (mới nhất),
            # gỡ bản sau. Alert khác sự kiện của cùng mã: headline
            # khác -> giữ cả (không dedup theo mã đơn thuần).
            _tk = _alert_ticker(blk)
            _hb = None
            for _bm in re.finditer(r"<b>(.*?)</b>", blk, re.S):
                if "🦈" in _bm.group(1):
                    _hb = _bm.group(1)
                    break
            if _tk and _hb:
                _sig = re.sub(r"<[^>]+>", " ", _hb).replace(_tk, " ")
                _sig = re.sub(r"\$?\d[\d.,]*%?", " ", _sig)
                _sig = " ".join(_sig.split()).lower()
                _key = (_tk, _sig)
                if _key in seen_event:
                    drop.append((st, en))
                    continue
                seen_event[_key] = (st, en)
            if "gembar" not in blk:
                continue
            t = _unified_subject(blk)
            if not t:
                continue
            if t in seen:
                prev_txt, prev_blk = seen[t]
                # Khối chip vùng (data-achip + Vùng mua) của cùng 1 mã
                # xuất hiện 2 lần trong mục = trùng sinh học, không
                # bao giờ hợp lệ (2 lượt gắn chồng) — gỡ vô điều kiện.
                chip_dup = (f'data-achip="{t}"' in prev_blk
                            and f'data-achip="{t}"' in blk
                            and "Vùng mua" in prev_blk
                            and "Vùng mua" in blk)
                ratio = difflib.SequenceMatcher(
                    None, prev_txt, _txt(blk)).ratio()
                if chip_dup or ratio >= 0.9:
                    drop.append((st, en))
                    continue
            else:
                seen[t] = (_txt(blk), blk)
        if not drop:
            return h
        for st, en in reversed(drop):
            seg = seg[:st] + seg[en:]
        print(f"  dedupe sec-urgent: gỡ {len(drop)} khối trùng",
              file=sys.stderr)
        return h[:s0] + seg + h[e0:]
    except Exception as ex:
        print(f"  ! dedupe urgent: {ex}", file=sys.stderr)
        return h


def _veh_census_missing(h):
    """Đếm dòng xe THẬT SỰ thiếu trên toàn bảng — CÙNG ngữ nghĩa với
    block_census.py (theo mục: mã trình bày ∩ COMP_MAP chưa có dòng
    xe) + table_census.py (theo nhóm hàng trong bảng) + strict_audit
    NO-VEH-LINE (khối alert ở mục unified có data-achip mà không có
    .levcomp lẫn .noveh). Đây là PHÉP ĐO của vehicle_gate: trước 6/11
    không pass nào tự đo output của chính mình trước khi đẩy, nên
    bảng thiếu dòng xe cứ thế lên live cho tới khi Tom nhìn thấy.
    Trả list [(mục, mã, loại: block|table|noveh)]."""
    miss = []
    secs = [(m.start(), m.group(1)) for m in
            re.finditer(r'<div class="sec" id="(sec-[a-z0-9]+)"', h)]
    bounds = [(s, secs[i + 1][0] if i + 1 < len(secs) else len(h), n)
              for i, (s, n) in enumerate(secs)]
    for (s, e, name) in bounds:
        seg = h[s:e]
        presented = set()
        presented.update(re.findall(r'data-achip="([A-Z0-9.]{1,6})"', seg))
        presented.update(re.findall(r'data-t="([A-Z0-9.]{1,6})"', seg))
        presented.update(re.findall(r'<tr><td><b>([A-Z]{2,6})</b></td>',
                                    seg))
        presented.update(re.findall(r'id="lta-row-([A-Z]+)"', seg))
        presented.update(re.findall(r'<div class="lt">([A-Z]{2,6})', seg))
        presented.update(re.findall(r"class='tk'>([A-Z0-9.]{1,8})<", seg))
        covered = set()
        for mm in re.finditer(r'<div class="lev(?:comp|veh)[\s"]', seg):
            bm = re.search(r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>',
                           seg[mm.start():mm.start() + 600])
            if bm:
                covered.add(bm.group(1))
        for mm in re.finditer(r'(.{0,400}?)↳\s*XE', seg, re.S):
            bm = re.findall(r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>',
                            mm.group(1))
            if bm:
                covered.add(bm[-1])
        for mm in re.finditer(r"""<div class=['"]alert""", seg):
            be = _levcomp_balanced_end(h, s + mm.start())
            if be is None:
                continue
            blk = h[s + mm.start():be]
            if not re.search(r'↳\s*XE', blk, re.I):
                continue
            if re.search(r'(?:levcomp|levveh|baseflash).{0,80}↳|'
                         r'↳.{0,200}baseflash', blk, re.S):
                continue
            bm = re.search(r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>',
                           blk)
            am = re.search(r'data-achip="([A-Z0-9.]{1,6})"', blk)
            if bm:
                covered.add(bm.group(1))
            elif am:
                covered.add(am.group(1))
        for t in sorted(presented):
            if t in COMP_MAP and t not in covered:
                miss.append((name, t, 'block'))
        for tm in re.finditer(r'<table[^>]*>(.*?)</table>', seg, re.S):
            tbl = tm.group(1)
            groups, lines, last_z = {}, {}, None
            for rm in re.finditer(r'<tr[^>]*>(.*?)</tr>', tbl, re.S):
                row, inner = rm.group(0), rm.group(1)
                if 'levcomp-row' in row or 'levcomp' in inner:
                    bm = re.search(
                        r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>',
                        inner)
                    if bm:
                        lines[bm.group(1)] = lines.get(bm.group(1), 0) + 1
                    continue
                zm = re.search(r'data-t="([A-Z0-9.]{1,6})"', row)
                if 'zchip-row' in row and zm:
                    groups[zm.group(1)] = groups.get(zm.group(1), 0) + 1
                    last_z = zm.group(1)
                    continue
                bm = re.search(r'<td><b>([A-Z]{2,6})</b></td>', inner)
                if bm:
                    t = bm.group(1)
                    if last_z == t:
                        last_z = None
                    else:
                        groups[t] = groups.get(t, 0) + 1
            for t, g in groups.items():
                if t in COMP_MAP and lines.get(t, 0) < g:
                    miss.append((name, t, 'table'))
    for sec in UNIFIED_BLOCK_SECTIONS:
        sm = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
        if not sm:
            continue
        nxt = h.find('<div class="sec"', sm.start() + 10)
        seg = h[sm.start():nxt if nxt != -1 else len(h)]
        covered_until = -1
        for mm in re.finditer(r'<div class="alert', seg):
            if mm.start() <= covered_until:
                continue
            be = _levcomp_balanced_end(seg, mm.start())
            if be is None:
                continue
            covered_until = be
            blk = seg[mm.start():be]
            am = re.search(r'data-achip="([A-Z0-9.]{1,6})"', blk)
            if am and 'levcomp' not in blk and 'noveh' not in blk:
                miss.append((sec, am.group(1), 'noveh'))
            elif am and blk.count('class="noveh"') > 1:
                # Luật Tom 06/11: mã không xe chỉ ĐÚNG 1 ghi chú/khối.
                miss.append((sec, am.group(1), 'noveh-dup'))
            elif not am and 'levcomp' not in blk and (
                    blk.count('class="noveh"') > 1
                    or 'không có xe 2x thật' in blk):
                # Khối không header mang ghi chú dài/xếp chồng (sót từ
                # writer cũ) — cổng vẫn phải bắt được để normalize ép
                # về đúng 1 ghi chú ngắn.
                miss.append((sec, 'HEADLESS', 'noveh-dup'))
    return miss


def vehicle_gate(h, prices, tag=""):
    """CỔNG DÒNG XE — pass CUỐI của pipeline, chạy ngay trước validate/
    ghi file (fix gốc 6/11, vụ dòng xe on/off nhiều ngày): tự ĐO output
    bằng _veh_census_missing (cùng phép đo Tom dùng kiểm bảng) rồi TỰ
    CHỮA trong cùng lượt bằng 2 renderer sẵn có — companion pass (dòng
    .levcomp) + normalize (dòng .noveh/header/chân cho khối unified).

    Vì sao cần cổng ở điểm ra chung: thứ tự pass trong 1 lượt để hở
    nhiều khe — board_compact dựng lại hàng ltalloc SAU companion,
    update_alert_chips gắn chip định danh SAU normalize (khối bỗng
    mang mã mà chưa có dòng 2), writer ngoài viết lại mục không qua
    companion... Vá từng khe thì khe khác lại hở; cổng ở điểm ra là
    bất biến theo xây dựng: không bản nào rời pipeline mà census dòng
    xe còn > 0 trong khả năng chữa. Chữa không xong (thiếu giá xe
    thật) thì IN TO cảnh báo — không im lặng như trước."""
    try:
        miss = _veh_census_missing(h)
    except Exception as e:
        print(f"  ! vehicle gate ({tag}): census lỗi {e}",
              file=sys.stderr)
        return h
    if not miss:
        print(f"  vehicle gate ({tag}): đủ dòng xe ✓", flush=True)
        return h
    print(f"  vehicle gate ({tag}): THIẾU {len(miss)} dòng xe "
          f"{miss[:8]} — gắn lại cuối pipeline", flush=True)
    for _r in range(2):
        try:
            h, _nc, _cc = update_companion_lines(h, prices)
            h, _nn = normalize_unified_blocks(h, prices)
        except Exception as e:
            print(f"  ! vehicle gate ({tag}): gắn lại lỗi {e}",
                  file=sys.stderr)
            break
        miss = _veh_census_missing(h)
        if not miss:
            break
    if miss:
        print(f"  !! vehicle gate ({tag}): VẪN THIẾU {len(miss)} sau "
              f"gắn lại: {miss[:8]} — healthcheck sẽ bắt tiếp",
              file=sys.stderr)
    else:
        print(f"  vehicle gate ({tag}): đã gắn đủ ✓", flush=True)
    return h


def _attach_table_companions(seg, colspan, mk_line, seen):
    """Gắn dòng levcomp-row theo NHÓM HÀNG trong từng <table> của seg —
    cùng ngữ nghĩa đếm với table_census.py: mỗi nhóm hàng (1 zchip-row,
    hoặc 1 hàng data KHÔNG bị zchip-row cùng mã ngay trước đó hấp thụ)
    phải có 1 dòng xe của chính mã đó trong cùng bảng.

    Vì sao đếm theo nhóm (fix gốc 6/11 — 1 nửa của vụ dòng xe on/off):
    bản cũ gắn theo `seen` (1 mã = 1 dòng / 1 mục). Khi 1 mã có hàng
    data nằm LỆCH khỏi nhóm zchip của nó (vd VST ở sec-so3:
    ensure_zone_rows ghi hàng data theo thứ tự vùng, update_zone_chips
    ghi nhóm zchip theo thứ tự trạng thái -> hàng data thành "nhóm mồ
    côi" thứ 2), census đếm 2 nhóm / 1 dòng = thiếu vĩnh viễn; vị trí
    hàng đổi theo writer thì mức thiếu cũng nhấp nháy theo. Đi hàng
    theo đúng thuật toán census -> số dòng gắn == số nhóm, theo xây
    dựng. Trả (seg_mới, số_dòng). Hàng ngoài <table> không xử lý ở
    đây — lượt regex cũ (theo seen) chạy sau lo phần đó."""
    n = [0]

    def _tbl(tm):
        tbl = tm.group(0)
        out, last, last_z = [], 0, None
        for rm in re.finditer(r'<tr[^>]*>.*?</tr>', tbl, re.S):
            row = rm.group(0)
            out.append(tbl[last:rm.start()])
            u = None
            if 'levcomp-row' not in row and 'levcomp' not in row:
                zm = re.search(r'data-t="([A-Z0-9.]{1,6})"', row)
                if 'zchip-row' in row and zm:
                    last_z = zm.group(1)
                    u = last_z
                else:
                    bm = re.search(r'<td><b>([A-Z]{2,6})</b></td>', row)
                    if bm:
                        t = bm.group(1)
                        if last_z == t:
                            last_z = None
                        else:
                            u = t
            if u and u in COMP_MAP:
                line, flash = mk_line(u)
                if line:
                    seen.add(u)
                    n[0] += 1
                    cls = "levcomp levflash" if flash else "levcomp"
                    row = (row + f'<tr class="levcomp-row">'
                           f'<td colspan="{colspan}">'
                           f'<div class="{cls}">{line}</div></td></tr>')
            out.append(row)
            last = rm.end()
        out.append(tbl[last:])
        return ''.join(out)

    return re.sub(r'<table[^>]*>.*?</table>', _tbl, seg,
                  flags=re.S), n[0]


def update_companion_lines(h, prices):
    """Gắn dòng companion xe x2 vào các mục đích (COMP_SECTIONS + khối 👑
    FOCUS). Strip trước rồi gắn lại nên idempotent; fail-soft giữ nguyên bảng.
    Trả về (h, tổng_số_dòng, {mục: số_dòng})."""
    h_orig = h
    try:
        h = _levcomp_strip(h)
        if ".levcomp{" not in h:
            css = (".levcomp{margin-top:6px;border:1px dashed #f59e0b;"
                   "border-radius:8px;padding:6px 9px;font-size:14px;"
                   "background:rgba(245,158,11,.08)}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        h = _ensure_baseflash_css(h)
        zones, _excl = _zones_local()
        spans = {}
        for sec in COMP_SECTIONS:
            m = re.search(r'<div class="sec" id="' + sec + r'"[^>]*>', h)
            if not m:
                continue
            start = m.start()
            nxt = h.find('<div class="sec"', start + 10)
            spans[sec] = (start, nxt if nxt != -1 else len(h))
        fi = h.find("FOCUS — CÁ MẬP")
        if fi != -1:
            fs = h.rfind('<div class="sharkfocus"', 0, fi)
            fe_m = h.find("<!-- /SHARKFOCUS-AUTO -->", fi)
            if fs != -1 and fe_m != -1:
                fe = h.find("</div>", fe_m)
                if fe != -1:
                    spans["FOCUS"] = (fs, fe + 6)
        if not spans:
            return h, 0, {}
        # --- giá cần fetch: xe + mã gốc của mọi mã ứng viên trong các mục đích
        cand = set()
        for s0, s1 in spans.values():
            seg = h[s0:s1]
            for attr in ("data-achip", "data-ticker", "data-fchip"):
                cand.update(re.findall(attr + r'="([A-Z]{2,6})"', seg))
            cand.update(re.findall(r"<tr><td><b>([A-Z]{2,6})</b></td>", seg))
            # mẫu riêng từng mục (4/11): lưới thép dùng data-t trên
            # zchip-row · earnings dùng <span class='tk'> · live strip
            # dùng <div class="lt">
            cand.update(re.findall(r'data-t="([A-Z]{2,6})"', seg))
            cand.update(re.findall(r"class=['\"]tk['\"]>([A-Z0-9.]{1,8})<", seg))
            cand.update(re.findall(r'<div class="lt">([A-Z]{2,6})', seg))
            for bm in re.finditer(r"<b>(.*?)</b>", seg, re.S):
                txt = re.sub(r"<[^>]+>", " ", bm.group(1))
                cand.update(t for t in re.findall(r"\b([A-Z]{2,6})\b", txt)
                            if t in COMP_MAP)
            # dòng prose "· MÃ $giá — ..." (khối CANH THÊM của sec-special):
            # mã không nằm trong <b>/chip nên quét riêng, không thì thiếu
            # giá để gắn companion cho các mã đó.
            cand.update(t for t in re.findall(r"·\s*([A-Z]{2,6})\s+\$", seg)
                        if t in COMP_MAP)
        cand = {t for t in cand if t in COMP_MAP}
        px = dict(prices)
        need = set()
        for u in cand:
            need.add(u)
            need.add(COMP_MAP[u])
        # mã CANH THÊM ĐỨNG của sec-special: chưa có dòng trong khung
        # thì chưa nằm trong cand — vẫn phải có giá để _special_watch_
        # extra viết dòng + gắn companion ngay lượt này.
        for _su, _suntil, _sev in _SPECIAL_CANH_STANDING:
            if now_pt().strftime("%Y-%m-%d") <= _suntil:
                need.add(_su)
                if _su in COMP_MAP:
                    need.add(COMP_MAP[_su])
        missing = [t for t in sorted(need) if t not in px]
        if missing:
            got, _l, _h52 = fetch_prices(missing)
            px.update(got)
        # Fallback chống mất dòng xe (Tom bắt lỗi 5/11 ~14:14 — MELI/MRVL/
        # VST/HOOD/HIMS/DRAM/SPCX cứ thiếu highlight vì fetch batch lớn rớt
        # lẻ các xe mới/mỏng: _comp_line thiếu giá là bỏ dòng, mà strip ở
        # đầu lượt đã xóa dòng cũ → khối trơ trụi tới lượt fetch trúng).
        # Còn thiếu thì lấy từ prices.json trên đĩa (bơm giá có đủ các xe
        # này), vẫn thiếu nữa thì fetch lại theo batch nhỏ ≤6 mã.
        _still = [t for t in sorted(need) if t not in px]
        if _still:
            try:
                _pj = json.load(open(os.path.join(
                    os.path.dirname(os.path.abspath(__file__)),
                    "prices.json")))
                for _t in _still:
                    if _t in _pj.get("q", {}):
                        px[_t] = _pj["q"][_t]
            except Exception as _e:
                print(f"  ! companion prices.json fallback: {_e}",
                      file=sys.stderr)
            _still = [t for t in _still if t not in px]
            for _i in range(0, len(_still), 6):
                try:
                    _g, _l3, _h3 = fetch_prices(_still[_i:_i + 6])
                    px.update(_g)
                except Exception as _e:
                    print(f"  ! companion refetch nho: {_e}", file=sys.stderr)
        # Mã CANH THÊM ĐỨNG + xe của chúng: fetch batch lớn hay rớt lẻ
        # (đã xác minh 5/11: batch 166 mã chỉ trả ~47 mã, rớt AAOX/AMAU/
        # SMMT) → fetch lại RIÊNG theo batch nhỏ ≤6 mã cho chắc, không
        # thì dòng đứng bị xóa mà không viết lại được ở _special_watch_
        # extra (lại thành lúc có lúc không).
        _st_missing = []
        for _su, _suntil, _sev in _SPECIAL_CANH_STANDING:
            if now_pt().strftime("%Y-%m-%d") <= _suntil:
                for _t in (_su, COMP_MAP.get(_su)):
                    if _t and _t not in px:
                        _st_missing.append(_t)
        if _st_missing:
            try:
                _sg, _sl2, _sh2 = fetch_prices(sorted(set(_st_missing)))
                px.update(_sg)
            except Exception as _e:
                print(f"  ! standing refetch: {_e}", file=sys.stderr)
        counts = {}
        # --- xử lý từng mục từ CUỐI file về đầu để span trước không lệch
        for name in sorted(spans, key=lambda k: -spans[k][0]):
            s0, s1 = spans[name]
            seg = h[s0:s1]
            seen = set()
            n0 = 0

            def _mk_line(u):
                line, flash = _comp_line(u, COMP_MAP[u], px, zones)
                return line, flash

            if name in ("sec-so2", "sec-so3"):
                def _row_rep(m):
                    nonlocal n0
                    u = m.group(1)
                    if u not in COMP_MAP or u in seen:
                        return m.group(0)
                    line, flash = _mk_line(u)
                    if not line:
                        return m.group(0)
                    seen.add(u)
                    n0 += 1
                    cls = "levcomp levflash" if flash else "levcomp"
                    return (m.group(0) +
                            f'<tr class="levcomp-row"><td colspan="4">'
                            f'<div class="{cls}">{line}</div></td></tr>')
                # Nhóm CHỈ có zchip-row, không có hàng data (mã gãy vùng/
                # treo — writer chỉ dựng chip): phải gắn ở zchip-row, nếu
                # không các mã này không bao giờ có dòng xe (bài học 5/11:
                # MRVL ở Sổ 2 + VST/HOOD/HIMS/DRAM ở Sổ 3 trơ trụi; kèm
                # bẫy guard — dòng NOW gắn bằng cơ chế khác làm count của
                # branch luôn thấp hơn segment hiện hữu 1 dòng → guard
                # khôi phục segment cũ mỗi lượt → MELI có hàng data cũng
                # không bao giờ được gắn). seen dùng chung nên mã có cả
                # 2 dạng chỉ gắn 1 dòng ở zchip-row (như lưới thép).
                # FIX 6/11: đi bảng theo NHÓM HÀNG trước (mỗi nhóm 1
                # dòng — kể cả nhóm data mồ côi như VST), rồi mới chạy
                # 2 lượt regex cũ cho hàng ngoài bảng (seen chặn trùng).
                seg, _nw = _attach_table_companions(seg, 4, _mk_line,
                                                    seen)
                n0 += _nw
                seg = re.sub(r'<tr class="zchip-row" data-t="([A-Z]{2,6})">'
                             r".*?</tr>", _row_rep, seg, flags=re.S)
                seg = re.sub(r"<tr><td><b>([A-Z]{2,6})</b></td>.*?</tr>",
                             _row_rep, seg, flags=re.S)
            elif name in ("sec-longterm", "sec-etf16", "sec-etf",
                          "sec-radar", "sec-dram"):
                # bảng <tr><td><b> như Sổ 2/3 (Sổ 1 + 16 ETF + bảng trạng
                # thái vùng trong sec-radar) — gắn hàng levcomp ngay dưới
                # hàng mã gốc; CẢ NHÓM chạy thêm lượt alert generic ở
                # cuối nhánh vì các mục này đều có thể trộn cả 2 dạng
                # (bảng + khối alert) — sec-longterm là bằng chứng: khối
                # ỨNG VIÊN LONG TERM của GEV/DDOG là alert data-achip,
                # không phải hàng bảng (fix gốc 6/11, xem chú thích ở
                # lượt alert bên dưới).
                def _lt_rep(m):
                    nonlocal n0
                    u = m.group(1)
                    if u not in COMP_MAP or u in seen:
                        return m.group(0)
                    line, flash = _mk_line(u)
                    if not line:
                        return m.group(0)
                    seen.add(u)
                    n0 += 1
                    cls = "levcomp levflash" if flash else "levcomp"
                    return (m.group(0) +
                            f'<tr class="levcomp-row"><td colspan="4">'
                            f'<div class="{cls}">{line}</div></td></tr>')
                seg, _nw = _attach_table_companions(seg, 4, _mk_line,
                                                    seen)
                n0 += _nw
                seg = re.sub(r'<tr class="zchip-row" data-t="([A-Z]{2,6})">'
                             r".*?</tr>", _lt_rep, seg, flags=re.S)
                seg = re.sub(r"<tr><td><b>([A-Z]{2,6})</b></td>.*?</tr>",
                             _lt_rep, seg, flags=re.S)
                # Lượt alert generic cho MỌI mục trong nhánh (trước
                # 6/11 chỉ sec-etf/sec-watch): khối alert có chip định
                # danh (data-achip) của mã COMP_MAP nằm ngoài <table>
                # không bao giờ nhận được dòng xe từ 2 lượt bảng ở trên.
                # Vụ GEV ở sec-longterm (6/11): GEV chỉ tồn tại dạng
                # alert "ỨNG VIÊN LONG TERM" -> census + pair_audit đếm
                # thiếu đúng 1 dòng vĩnh viễn; vehicle_gate gắn lại 2
                # vòng vẫn thiếu vì cả companion (nhánh bảng) lẫn
                # normalize (chỉ phủ UNIFIED_BLOCK_SECTIONS, không có
                # sec-longterm) đều không chạm được khối này, còn
                # _levcomp_strip ở đầu pass xóa mọi dòng gắn từ bên
                # ngoài -> bản pipeline lúc thiếu lúc đủ theo writer
                # cuối. seen dùng chung với lượt bảng nên mã đã có dòng
                # ở hàng bảng không bị gắn trùng; mã không xe thật (vd
                # DDOG) được _comp_alert_ticker trả None -> giữ nguyên.
                def _mix_alert(full, inner):
                    nonlocal n0
                    u = _comp_alert_ticker(full)
                    if not u or u in seen:
                        return full
                    line, flash = _mk_line(u)
                    if not line:
                        return full
                    new = _comp_insert_alert(full, u, line, flash)
                    if new != full:
                        seen.add(u)
                        n0 += 1
                    return new
                seg = sub_balanced_alerts(seg, _mix_alert)
            elif name == "sec-ltalloc":
                # hàng quỹ .lta-row (chip id=lta-chip-<TK>) — chèn dòng
                # companion ngay trước thẻ đóng của hàng.
                out, i = [], 0
                pat = re.compile(
                    r'<div class="alert lta-row[^>]*" id="lta-row-([A-Z]+)"')
                while True:
                    m = pat.search(seg, i)
                    if not m:
                        out.append(seg[i:])
                        break
                    e_end = _levcomp_balanced_end(seg, m.start())
                    if e_end is None:
                        out.append(seg[i:])
                        break
                    entry = seg[m.start():e_end]
                    out.append(seg[i:m.start()])
                    u = m.group(1)
                    if u in COMP_MAP and u not in seen:
                        line, flash = _mk_line(u)
                        if line and entry.endswith("</div>"):
                            cls = ("levcomp levflash" if flash
                                   else "levcomp")
                            entry = (entry[:-6]
                                     + f'<div class="{cls}">{line}</div>'
                                     + "</div>")
                            seen.add(u)
                            n0 += 1
                    out.append(entry)
                    i = e_end
                seg = ''.join(out)
            elif name == "sec-steelnet":
                # lưới thép có 2 dạng hàng: <tr class="zchip-row" data-t>
                # (chip tóm tắt) + <tr><td><b> (bảng chi tiết) — gắn 1 dòng
                # companion cho mỗi mã (seen chặn trùng), colspan=5.
                def _sn_rep(m):
                    nonlocal n0
                    u = m.group(1)
                    if u not in COMP_MAP or u in seen:
                        return m.group(0)
                    line, flash = _mk_line(u)
                    if not line:
                        return m.group(0)
                    seen.add(u)
                    n0 += 1
                    cls = "levcomp levflash" if flash else "levcomp"
                    return (m.group(0) +
                            f'<tr class="levcomp-row"><td colspan="5">'
                            f'<div class="{cls}">{line}</div></td></tr>')
                seg, _nw = _attach_table_companions(seg, 5, _mk_line,
                                                    seen)
                n0 += _nw
                seg = re.sub(r'<tr class="zchip-row" data-t="([A-Z]{2,6})">'
                             r".*?</tr>", _sn_rep, seg, flags=re.S)
                seg = re.sub(r"<tr><td><b>([A-Z]{2,6})</b></td>.*?</tr>",
                             _sn_rep, seg, flags=re.S)
            elif name == "sec-tinhhoa":
                # entry earnings: <div class='alert' ...> (NHÁY ĐƠN — khác
                # mọi mục khác) + mã ở <span class='tk'>; dòng xe chèn ngay
                # sau <br> đầu tiên của entry + LUẬT TOM: kèm cảnh báo cấm
                # ôm xe qua đêm ra số.
                _earn_suffix = " · ⚠️ XE X2: CẤM ÔM QUA ĐÊM RA SỐ"
                out, i = [], 0
                pat = re.compile(r"<div class='alert[^>]*>")
                while True:
                    m = pat.search(seg, i)
                    if not m:
                        out.append(seg[i:])
                        break
                    e_end = _levcomp_balanced_end(seg, m.start())
                    if e_end is None:
                        out.append(seg[i:])
                        break
                    entry = seg[m.start():e_end]
                    out.append(seg[i:m.start()])
                    tm = re.search(r"class='tk'>([A-Z0-9.]{1,8})<", entry)
                    u = tm.group(1) if tm else None
                    if u and u in COMP_MAP and u not in seen:
                        line, flash = _comp_line(u, COMP_MAP[u], px, zones,
                                                 suffix=_earn_suffix)
                        if line:
                            bm = re.search(r"<br\s*/?>", entry)
                            pos = bm.end() if bm else tm.end()
                            cls = ("levcomp levflash" if flash
                                   else "levcomp")
                            entry = (entry[:pos] +
                                     f'<div class="{cls}">{line}</div>' +
                                     entry[pos:])
                            seen.add(u)
                            n0 += 1
                    out.append(entry)
                    i = e_end
                seg = ''.join(out)
            elif name == "sec-live":
                # live strip: mỗi mã 1 .livechip trong #liveStrip (JS tự
                # cập nhật giá trong strip) — gắn các dòng companion NGAY
                # SAU strip, vẫn trong sec-live, không đụng vào strip.
                sm = re.search(r'<div id="liveStrip"[^>]*>', seg)
                if sm:
                    send = _levcomp_balanced_end(seg, sm.start())
                    if send is not None:
                        strip = seg[sm.start():send]
                        lines = []
                        for u in re.findall(r'<div class="lt">([A-Z]{2,6})',
                                            strip):
                            if u in COMP_MAP and u not in seen:
                                line, flash = _mk_line(u)
                                if line:
                                    seen.add(u)
                                    n0 += 1
                                    cls = ("levcomp levflash" if flash
                                           else "levcomp")
                                    lines.append(
                                        f'<div class="{cls}">{line}</div>')
                        if lines:
                            seg = (seg[:send] + ''.join(lines) +
                                   seg[send:])
            elif name == "FOCUS":
                fpat = re.compile(
                    r'<div style="border-top:1px solid rgba\(212,175,55,.45\)'
                    r'[^>]*>')
                out, i = [], 0
                while True:
                    fm = fpat.search(seg, i)
                    if not fm:
                        out.append(seg[i:])
                        break
                    fend = _levcomp_balanced_end(seg, fm.start())
                    if fend is None:
                        out.append(seg[i:])
                        break
                    entry = seg[fm.start():fend]
                    out.append(seg[i:fm.start()])
                    u = _comp_alert_ticker(entry)
                    if u and u not in seen:
                        line, flash = _mk_line(u)
                        if line:
                            hm = re.search(
                                r"<b>" + u + r"</b>.*?<br>", entry, re.S)
                            if hm:
                                cls = ("levcomp levflash" if flash
                                       else "levcomp")
                                entry = (entry[:hm.end()] +
                                         f'<div class="{cls}">{line}</div>' +
                                         entry[hm.end():])
                                seen.add(u)
                                n0 += 1
                    out.append(entry)
                    i = fend
                seg = ''.join(out)
            elif name == "sec-news":
                # Mục TIN LỚN: chỉ gắn dòng xe cho alert MÃ CÓ CẤU TRÚC
                # (chip định danh data-achip/data-ticker/data-fchip trỏ
                # mã COMP_MAP — vd alert earnings VST do yahoo_news
                # chèn kèm zchip). Alert tin prose (nhắc mã trong câu
                # chữ, không chip) KHÔNG gắn: tránh dòng xe lạc vào tin
                # thời sự. Khác nhánh generic ở chỗ KHÔNG fallback quét
                # <b> tìm mã.
                def _news_fn(full, inner):
                    nonlocal n0
                    u = None
                    for attr in ("data-achip", "data-ticker",
                                 "data-fchip"):
                        _m = re.search(attr + r'="([A-Z]{2,6})"', full)
                        if _m:
                            u = (_m.group(1)
                                 if _m.group(1) in COMP_MAP else None)
                            break
                    if not u or u in seen:
                        return full
                    line, flash = _mk_line(u)
                    if not line:
                        return full
                    new = _comp_insert_alert(full, u, line, flash)
                    if new != full:
                        seen.add(u)
                        n0 += 1
                    return new
                seg = sub_balanced_alerts(seg, _news_fn)
            else:
                def _alert_fn(full, inner):
                    nonlocal n0
                    u = _comp_alert_ticker(full)
                    if not u or u in seen:
                        return full
                    line, flash = _mk_line(u)
                    if not line:
                        return full
                    new = _comp_insert_alert(full, u, line, flash)
                    if new != full:
                        seen.add(u)
                        n0 += 1
                    return new
                if name == "sec-special":
                    # nhãn VÀNG cho dòng số MÃ GỐC + companion từng mã
                    # CANH THÊM — chạy TRƯỚC lượt generic (lúc này alert
                    # chưa có levcomp; xem _special_watch_extra).
                    seg, _nx = _special_watch_extra(seg, _mk_line, seen,
                                                    px, zones)
                    n0 += _nx
                seg = sub_balanced_alerts(seg, _alert_fn)
            h = h[:s0] + seg + h[s1:]
            if n0:
                counts[name] = n0
        # GUARD ĐƠN ĐIỆU (fix gốc 5/11 — vụ highlight sec-special lúc có
        # lúc không): pass KHÔNG BAO GIỜ được trả về ÍT companion hơn bản
        # đầu vào ở bất kỳ mục nào. Nhánh của 1 mục lỗi/tịt giữa chừng
        # (vd _special_watch_extra trên markup khung mới) thì khôi phục
        # nguyên segment GỐC của mục đó — số giá cũ 1 nhịp còn hơn mất
        # sạch highlight chờ lượt sau gắn lại.
        for _sec_id in COMP_SECTIONS:
            try:
                _ob = _sec_bounds(h_orig, _sec_id)
                _nb = _sec_bounds(h, _sec_id)
                if _ob and _nb:
                    # 11/11 (vá gốc vụ census xe kẹt vĩnh viễn): guard phải
                    # so ĐỘ PHỦ MÃ (distinct baseflash) chứ không so số
                    # div thô. Segment cũ tích lũy dòng TRÙNG (23 mã x2
                    # dòng ở sec-so3 do nhiều writer gắn chồng) -> baseline
                    # phồng 61 trong khi pass chuẩn chỉ tạo 45 dòng/45 mã
                    # -> guard khôi phục segment cũ MỖI LƯỢT, 10 mã thiếu
                    # dòng xe không bao giờ được chữa (AMAT/COIN/SNDK...).
                    # So distinct: cũ 38 mã < mới 45 mã -> pass thắng,
                    # trùng tự sạch qua strip, thiếu được gắn thật.
                    def _bases(_seg):
                        _out = set()
                        for _mm in re.finditer(r'<div class="levcomp', _seg):
                            _bm = re.search(
                                r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})'
                                r'</span>', _seg[_mm.start():_mm.start()+600])
                            if _bm:
                                _out.add(_bm.group(1))
                        return _out
                    _oseg = h_orig[_ob[0]:_ob[1]]
                    _nseg = h[_nb[0]:_nb[1]]
                    # Độ phủ chỉ tính cho mã CÒN ĐƯỢC TRÌNH BÀY trong
                    # mục (cùng ngữ nghĩa census): dòng xe mồ côi của mã
                    # đã bị rút khỏi mục (vd MU/SNDK sót lại ở topfocus
                    # sau khi alert bị xoay đi) không phải độ phủ — giữ
                    # chúng làm baseline khiến guard veto cả pass gắn
                    # được CRWV (11/11).
                    def _presented(_seg):
                        _p = set()
                        _p.update(re.findall(
                            r'data-achip="([A-Z0-9.]{1,6})"', _seg))
                        _p.update(re.findall(
                            r'data-t="([A-Z0-9.]{1,6})"', _seg))
                        _p.update(re.findall(
                            r'<tr><td><b>([A-Z]{2,6})</b></td>', _seg))
                        _p.update(re.findall(
                            r'id="lta-row-([A-Z]+)"', _seg))
                        _p.update(re.findall(
                            r'<div class="lt">([A-Z]{2,6})', _seg))
                        _p.update(re.findall(
                            r"class='tk'>([A-Z0-9.]{1,8})<", _seg))
                        return _p
                    _obases = _bases(_oseg) & _presented(_oseg)
                    _nbases = _bases(_nseg) & _presented(_nseg)
                    _ocnt = len(_obases)
                    _ncnt = len(_nbases)
                    # 06/11: tụt do xe BỊ GỠ KHỎI COMP_MAP có chủ đích
                    # (vd KMLI thanh lý) thì KHÔNG khôi phục — đếm số
                    # MÃ GỐC mà xe trong dòng cũ của nó không còn nằm
                    # trong COMP_MAP.values() và trừ khỏi kỳ vọng.
                    _allowed = 0
                    for _mm in re.finditer(r'<div class="levcomp', _oseg):
                        _chunk = _oseg[_mm.start():_mm.start()+1200]
                        _bm = re.search(
                            r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})'
                            r'</span>', _chunk)
                        _vm = re.search(r'data-px="([A-Z]{2,6})"', _chunk)
                        if _bm and _vm and _vm.group(1) \
                                not in COMP_MAP.values():
                            _allowed += 1
                    if _ncnt < _ocnt - _allowed:
                        h = (h[:_nb[0]] + h_orig[_ob[0]:_ob[1]]
                             + h[_nb[1]:])
                        print(f"  ! companion guard: {_sec_id} tụt "
                              f"{_ocnt}->{_ncnt} (cho phép {_allowed}) "
                              f"— khôi phục segment gốc",
                              file=sys.stderr)
            except Exception:
                pass
        return h, sum(counts.values()), counts
    except Exception as e:
        # FAIL-SOFT ĐÚNG NGHĨA (fix gốc 5/11): lỗi giữa pass (sau khi đã
        # strip toàn bảng / xử lý dở vài mục) phải trả về bản GỐC nguyên
        # vẹn — bản cũ từng trả biến h đã bị strip dở, khiến 1 lỗi nhỏ
        # thành mất highlight cả mục cho tới lượt refresh sau.
        print(f"  ! companion lines: {e} — giữ nguyên bảng gốc",
              file=sys.stderr)
        return h_orig, 0, {}


def update_leverage_signals(h, prices):
    """Mục ĐÒN BẨY (Tom duyệt 30/10 12:27): thanh TÍN HIỆU NEO (data-lchip)
    + giá xe + khung chớp levflash TỰ CHẠY mỗi lượt refresh theo GIÁ ETF
    REALTIME và trạng thái vùng của mã gốc. Fail-soft: lỗi thì giữ nguyên."""
    try:
        if ".levmap{" not in h:
            css = (".levmap{margin-top:6px;border:1px dashed #38bdf8;"
                   "border-radius:8px;padding:6px 9px;font-size:14px;"
                   "background:rgba(56,189,248,.08)}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        m = re.search(r'<div class="sec" id="sec-leverage"[^>]*>', h)
        if not m:
            return h, 0
        start = m.start()
        nxt = h.find('<div class="sec"', start + 10)
        end = nxt if nxt != -1 else len(h)
        seg = h[start:end]
        vehs = re.findall(r'data-lchip="([A-Z]+)"', seg)
        if not vehs:
            return h, 0
        zones, _excl = _zones_local()
        need = set()
        for v in vehs:
            need.add(v)
            u = LEV_MAP.get(v)
            if u:
                need.add(u)
        px = dict(prices)
        missing = [t for t in need if t not in px]
        if missing:
            got, _l, _h52 = fetch_prices(sorted(missing))
            px.update(got)
        n = 0
        for v in vehs:
            u = LEV_MAP.get(v)
            if not u or v not in px:
                continue
            vpx, vpct = px[v]
            # --- thanh tín hiệu neo: giá ETF realtime đứng đầu ---
            chip_pat = re.compile(r'<div class="zchip [^"]*" data-lchip="'
                                  + v + r'">.*?</div>', re.S)
            cm = chip_pat.search(seg)
            if cm:
                head = (f"{v} {_lt_money(vpx)} ({fmt_pct_vn(vpct)})"
                        f" · NEO ")
                if u in zones and zones[u].get("entry") and u in px:
                    upx = px[u][0]
                    st = _zone_state_of(zones[u], upx)
                    cls, txt = _zone_chip_text(u, upx, st, zones[u])
                elif u in px:
                    cls = "zchip-n"
                    txt = (f"{u} · ⚪ CHƯA CÓ VÙNG · "
                           f"Giá gốc {_lt_money(px[u][0])}")
                else:
                    cls, txt = "zchip-n", f"{u} · ⚪ CHƯA CÓ GIÁ GỐC"
                new_chip = (f'<div class="zchip {cls}" data-lchip="{v}">'
                            + head + txt + "</div>")
                seg = seg[:cm.start()] + new_chip + seg[cm.end():]
                n += 1
            # --- khung chớp + giá xe trong thân alert ---
            in_zone = (u in zones and zones[u].get("entry") and u in px
                       and _zone_state_of(zones[u], px[u][0]) == "IN")
            apat = re.compile(
                r'<div class="alert(?: levflash)?"><b>'
                r'((?:⚡|⭐|🚨) ' + v + r' —.*?)</b>', re.S)
            am = apat.search(seg)
            if am:
                cls_alert = "alert levflash" if in_zone else "alert"
                tag = ('<span class="levtag">🔥 ĐANG LỌT VÙNG</span>'
                       if in_zone else "")
                clean = re.sub(r'<span class="levtag">.*?</span>', "",
                               am.group(1))
                new_head = (f'<div class="{cls_alert}"><b>'
                            + clean + tag + "</b>")
                seg = seg[:am.start()] + new_head + seg[am.end():]
                # giá xe realtime trong thân alert (sau headline)
                tail = seg[am.start() + len(new_head):
                           am.start() + len(new_head) + 700]
                pm = re.search(r'~\$[\d.,]+ \([−+\-]?[\d.,]+%\)', tail)
                if pm:
                    newp = (f"~{_lt_money(vpx)} ({fmt_pct_vn(vpct)})")
                    seg = (seg[:am.start() + len(new_head) + pm.start()]
                           + newp
                           + seg[am.start() + len(new_head) + pm.end():])
                # --- DỊCH VÙNG GỐC SANG GIÁ ETF (Tom 12:33 — 1 công 2 việc:
                # trên mã gốc, dưới mã ETF, vùng mua bán GIỐNG NHAU theo
                # tỷ lệ giá realtime, cùng 1 tín hiệu chớp) ---
                map_txt = None
                if u in zones and zones[u].get("entry") and u in px:
                    z = zones[u]
                    note = (z.get("note") or "").upper()
                    if _zone_paused(note):
                        map_txt = (f"📐 {v} THEO VÙNG {u}: vùng gốc đang "
                                   f"TẠM TREO — chưa dịch giá ETF")
                    else:
                        r = vpx / px[u][0]
                        lo, hi = z["entry"]
                        tps = z.get("targets") or z.get("tp") or []
                        if isinstance(tps, (int, float)):
                            tps = [tps]
                        st_u = _zone_state_of(z, px[u][0])
                        lab = (f"📐 {v} THEO VÙNG {u} — ĐÃ GÃY CẮT, "
                               f"số dịch chỉ tham chiếu: "
                               if st_u == "BROKEN" else
                               f"📐 {v} MUA theo vùng {u}: ")
                        parts = [lab
                                 + f"{_lt_money(lo * r)}–{_lt_money(hi * r)}"]
                        if tps:
                            parts.append("Chốt " + "→".join(
                                _lt_money(t * r) for t in tps[:2]))
                        if z.get("cut"):
                            parts.append(
                                f"Cắt ETF ≈ <{_lt_money(z['cut'] * r)} "
                                f"(khi {u} thủng {_lt_money(z['cut'])})")
                        map_txt = " · ".join(parts)
                elif u in px:
                    map_txt = (f"📐 {v}: {u} chưa có vùng — chưa dịch được "
                               f"giá ETF, chỉ canh theo đà")
                if map_txt:
                    lev = f'<div class="levmap">{map_txt}</div>'
                    lpat = re.compile(r'<div class="levmap">.*?</div>',
                                      re.S)
                    astart = am.start()
                    aend = seg.find("</div>", astart)
                    if aend != -1:
                        lm = lpat.search(seg, astart, aend + 6)
                        if lm:
                            seg = seg[:lm.start()] + lev + seg[lm.end():]
                        else:
                            seg = seg[:aend] + lev + seg[aend:]
        return h[:start] + seg + h[end:], n
    except Exception as e:
        print(f"  ! leverage signals: {e}", file=sys.stderr)
        return h, 0


# --- CẶP MÃ GỐC + XE x2 (Tom 02/11: mục ĐÒN BẨY khó xem — đổi sang khối cặp:
# mã gốc TRÊN, xe x2 DƯỚI, mỗi hàng đủ VÙNG MUA · CẮT · TARGET; số xe dịch theo
# tỷ lệ giá realtime, tự tính lại mỗi lượt refresh; giá trong khối tự cập nhật
# 30 giây qua prices.json nhờ data-px/data-pct). Thay vai trò của chip strip.
LEV_X3 = {"SOXL", "TQQQ", "TNA"}
# Xe NGƯỢC (short) — Tom lệnh 03/11 gắn PLTZ: nhãn phải ghi rõ NGƯỢC (SHORT)
# để không ai đọc nhầm là xe long như PLTU. Mã gốc chưa có vùng thì không
# dịch số (renderer đã xử lý), có vùng cũng KHÔNG dịch tuyến tính cho xe ngược.
LEV_SHORT = {"PLTZ"}
# 🌙 Xe giao dịch được PHIÊN ĐÊM Robinhood 24 Hour Market (Blue Ocean ATS,
# 20:00 CN → 20:00 T6 ET). Nguồn: Robinhood instrument API field
# all_day_tradability == "tradable", đọc trực tiếp 3/11/2026 (29 mã
# confirmed). KHÔNG có trong set này = confirmed untradable tại Robinhood
# (SNXX, SNDG, MUU, MULL, CONL, CIEG, TSLG, NVDG, INTW) hoặc chưa kiểm —
# cả hai đều KHÔNG gắn nhãn. Danh sách Robinhood thay đổi theo thời gian:
# verify lại trước khi coi là vĩnh viễn.
LEV_24H = {"SOXL", "SOXS", "SQQQ", "SNDU", "CONY", "CONI", "FIAT", "DRAM",
           "RAM", "PLTZ", "PLTU", "AAPU", "AMDL", "AVGX", "COHX", "TSLL",
           "TSLR", "TSLQ", "NVDL", "NVDX", "NVDS", "MVLL", "ROBN", "METU",
           "LRCU", "AAOX", "SKUU", "NBIL", "SMCX",
           # bổ sung 3/11: check nốt toàn bộ xe còn lại trong LEV_MAP qua
           # cùng API — tradable: 16 mã dưới; untradable: CRDU, CRWC,
           # DLLL, KTUP, NOWL, OKTG, RDDC (không gắn nhãn)
           "AMZU", "ASTX", "AVXX", "CEGX", "GGLL", "IONX", "MSFU", "OKLL",
           "ORCU", "RKLX", "SPCH", "STXU", "TNA", "TQQQ", "TSMX", "VSTL",
           # bổ sung 3/11 (lượt gắn KLAG + LITX): check trực tiếp Robinhood
           # API cùng ngày — cả 2 tradable (KLAG phá lệ nhóm Leverage Shares
           # 0/4 trước đó: eligible tính theo từng quỹ, phải check từng mã)
           # bổ sung 3/11 (lượt gắn VRTL): VRTL cũng tradable qua API cùng
           # ngày; CSCL gắn cùng đợt thì untradable — không gắn nhãn
           # bổ sung 3/11 (lượt gắn GLWG): GLWG tradable qua Robinhood API
           # cùng ngày; ANEL/LABX/RTXG/LMTL gắn cùng buổi đều untradable
           # bổ sung 3/11 (lượt gắn STXX ~22:36): STXX check trực tiếp
           # Robinhood API cùng ngày — tradable; STXL gắn ngay sau đó
           # theo lệnh Tom, check cùng lượt — tradable
           "KLAG", "LITX", "VRTL", "GLWG", "STXX", "STXL",
           # bổ sung 4/11 (lượt gắn WDCX theo lệnh Tom): check trực tiếp
           # Robinhood API cùng ngày — WDCX tradable phiên đêm
           "WDCX",
           # bổ sung 5/11 (rà soát 24H toàn bảng — Tom lệnh 11:11 PT):
           # Robinhood instrument API field all_day_tradability, check
           # từng quỹ ngày 5/11 — 21 xe tradable phiên đêm (IRE Tom nêu
           # đúng: Defiance 2X Long IREN chạy đêm thật)
           "IRE", "MSTX", "BABX", "NFXL", "BOEU", "BMNU", "QCMU",
           "ARMG", "APPX", "AMAU", "APLX", "CRCG", "GEVX", "NVOX",
           "QLD", "WULX", "SSO", "BITX", "HIMZ", "MRNX", "UBRL"}
# Huy hiệu 🌙 24H HIGHLIGHT (Tom lệnh 01/12 13:41 — xe chạy đêm phải
# NỔI BẬT với dấu mặt trăng, không chìm dạng chữ thường): nền chàm
# đêm + chữ sáng + đậm, dùng chung mọi dòng xe (khối cặp, _comp_line,
# dải ĐÒN BẨY MẠNH, ô cuối dải highlight của xe).
MOON24_BADGE = (' <span style="background:rgba(79,70,229,.62);'
                'color:#eef2ff;padding:1px 7px;border-radius:4px;'
                'font-weight:900;font-size:13.5px">🌙 24H</span>')
LEV_SELF = {"SOXL": "ETF x3 bán dẫn", "DRAM": "ETF 1x rổ memory"}
# CONY: Tom chốt LẠI tối 3/11 (~22:50) — gom CONY vào khối COIN, nằm
# ngay dưới hàng CONL vì Tom không muốn phải đi tìm riêng (thay quyết
# định khối riêng độc lập buổi sáng). CONY vẫn KHÔNG phải xe x2: nhãn
# riêng ở LEV_VEH_LABEL và không dịch vùng ở LEV_NODERIVE.
LEV_VEH_LABEL = {"CONY": "QUỸ YIELDMAX THU NHẬP QUYỀN CHỌN TRÊN COIN"
                         " — KHÔNG PHẢI XE x2"}
LEV_NODERIVE = {"CONY": "🎯 Quỹ thu nhập — KHÔNG dịch vùng mua/cắt/"
                        "target theo COIN (đi cùng chiều COIN ~0,85x "
                        "biên độ, NAV mòn dần); chỉ theo dõi giá + cổ "
                        "tức tuần"}
LEV_PAIR_JS = (
    "<script>(function(){function mf(v){var s=String(v),p=s.split('.');"
    "p[0]=p[0].replace(/\\B(?=(\\d{3})+(?!\\d))/g,'.');return '$'+p.join(',');}"
    "function f(){fetch('prices.json?x='+Date.now()).then(function(r){return r.json();})"
    ".then(function(d){var q=d.q||{};"
    "function wsf(t){return window.__wsFresh&&window.__wsFresh[t]&&(Date.now()-window.__wsFresh[t]<90000);}"
    "document.querySelectorAll('[data-px]').forEach(function(e){var v=q[e.getAttribute('data-px')];"
    "if(v&&!wsf(e.getAttribute('data-px')))e.textContent=e.getAttribute('data-px')+' '+mf(v[0]);});"
    "document.querySelectorAll('[data-pct]').forEach(function(e){var v=q[e.getAttribute('data-pct')];"
    "if(v&&!wsf(e.getAttribute('data-pct')))e.textContent='('+(v[1]>0?'+':'')+String(v[1]).replace('.',',')+'%)';});"
    "}).catch(function(){});}"
    "setInterval(f,30000);})();</script>")


def _lev_pair_block(u, vehs, z, st, paused, upx, upct, px, badges=""):
    """Khối CẶP mã gốc + xe — TỪ 5/11 THEO MẪU KHỐI 🔥 HOT (Tom duyệt
    ảnh chụp sec-hot, áp thống nhất toàn bảng):
    (1) KHUNG ĐẦU KHỐI zchip màu theo trạng thái: MÃ · trạng thái ·
        Giá · Vùng · Chốt · Cắt (data-achip — _sync_zchips + poller/
        streamer giữ tươi như mọi mục);
    (2) mỗi xe 1 dòng .levveh: chip VÀNG mã gốc + '↳ XE xN · SỔ 3 CHỈ
        DAYTRADE:' + chip XANH DA TRỜI xe (data-px/data-pct) + 🌙 24H
        nếu có + ⚠️ tem riêng + trạng thái + Vùng dịch · Chốt · Cắt xe
        ≈ (dịch theo tỷ lệ realtime, cùng công thức _comp_line);
    (3) ghi chú ngắn (vai trò ETF tự doanh / cảnh báo);
    (4) CHÂN KHỐI 'Giá trực tiếp • cập nhật HH:MM PT DD/MM'.
    Dòng xe dùng class levveh, KHÔNG dùng levcomp: _levcomp_strip của
    companion pass xóa mọi .levcomp toàn bảng rồi chỉ gắn lại trong
    COMP_SECTIONS (sec-leverage không nằm trong đó) -> levcomp ở đây
    sẽ bị xóa trắng ngay lượt refresh kế tiếp."""
    # KHUÔN HIỆN ĐẠI (09/12): khung vàng .gemblock như toàn bảng.
    cls = ("alert levflash gemblock" if st == "IN"
           else "alert levpair gemblock")
    stamp = now_pt().strftime("%H:%M PT %d/%m")
    # VOLUME HIỆN ĐẠI: nạp 1 lần cho cả cặp (gốc + các xe), cache 10'.
    try:
        _vd = _vol_data([u] + list(vehs))
    except Exception:
        _vd = {}
    lines = [f'<div class="{cls}">']
    # (1) khung đầu khối
    if z and z.get("entry"):
        zcls, ztxt = _zone_chip_text(u, upx, _zone_state_of(z, upx), z)
        if u in _top_tickers():
            ztxt = ztxt.replace(
                f'<span class="ai36tk">{u}</span>',
                f'<span class="ai36tk">👑 {u}</span>', 1)
        if badges:
            # HUY HIỆU NGUỒN (tổng hợp 7 mục — Tom duyệt 09/12 ~11:00)
            ztxt = ztxt.replace(
                "</span>",
                f'</span><span class="levsrc">{badges}</span>', 1)
        lines.append(f'<div class="zchip {zcls}" data-achip="{u}">'
                     f'{ztxt}</div>')
        # HIGHLIGHT 4 Ô kiểu Cổ tức (Tom lệnh 01/12 — mục Đòn Bẩy
        # thiếu dải này thì khó coi): ngay dưới khung đầu khối.
        # Ô đầu dải = giá hiện tại (lệnh Tom 01/12 13:39), mở đầu
        # bằng chip tên mã vàng (lệnh Tom 01/12 13:44).
        _pl = _zone_pills_z(z, upx, name_chip=_name_chip_gold(u))
        if _pl:
            lines.append(_pl)
        # THANH VỊ TRÍ: từ spec tổng hợp 09/12 ~11:00, khối đòn bẩy
        # chỉ có ĐÚNG 1 thanh — thanh của XE (dải pill + chấm của
        # chính xe, số dịch) gắn ở dòng xe đầu tiên bên dưới; thanh
        # mã gốc KHÔNG gắn ở đây nữa (đã có ở mục nhà của mã gốc,
        # tránh lặp như vụ ANT/SKHY 09:54).
        # VOLUME HIỆN ĐẠI (Tom lệnh 09/12 ~10:34): dòng + thanh volume
        # cho mã gốc ngay dưới thanh vị trí; volume của từng xe gắn
        # dạng chữ vào dòng xe ở dưới (cache 10 phút — không fetch
        # lại mỗi khối).
        # 09/12 ~11:54: gold=True — thanh PHÁT SÁNG VÀNG khi pace
        # ≥1,5× (bản "hay hơn" Tom duyệt, phong cách Club/Báu Vật).
        _vl = _vol_line_html(u, _vd, gold=True)
        if _vl:
            lines.append(_vl)
    else:
        _bdg = (f'<span class="levsrc">{badges}</span>' if badges
                else "")
        lines.append(f'<div class="zchip zchip-n">{u}{_bdg} · ⚪ '
                     f'CHƯA CÓ VÙNG · Giá {_lt_money(upx)}</div>')
        _vl = _vol_line_html(u, _vd, gold=True)
        if _vl:
            lines.append(_vl)
    gold = ('<span class="baseflash" '
            'style="background:linear-gradient(180deg,#ffe066,#f5c518);'
            'color:#111;font-weight:900;padding:1px 7px;'
            f'border-radius:5px">{u}</span>')
    # (2) dòng xe
    _veh_bar_used = [False]
    for v in vehs:
        if v not in px:
            continue
        vpx, vpct = px[v]
        mult = "x3" if v in LEV_X3 else "x2"
        if v in LEV_VEH_LABEL:
            vlabel = LEV_VEH_LABEL[v]
        elif v in LEV_SHORT:
            vlabel = f"XE {mult} NGƯỢC · SỔ 3 CHỈ DAYTRADE"
        else:
            vlabel = f"XE {mult} · SỔ 3 CHỈ DAYTRADE"
        sky = ('<span style="background:#7dd3fc;color:#131313;'
               'font-weight:900;padding:1px 7px;border-radius:5px">'
               f'<span data-px="{v}" style="font-size:1.22em">'
               f'{v} {_lt_money(vpx)}</span></span>')
        head = (f"{gold} ↳ {vlabel}: {sky} "
                f'<span data-pct="{v}">({fmt_pct_vn(vpct)})</span>')
        # VOLUME của chính xe: THANH INLINE RIÊNG của xe (Tom duyệt
        # 09/12 ~11:51 — xe thanh khoản mỏng = nguy hiểm khi thoát):
        # thanh nhỏ cạnh tên xe, glow VÀNG khi pace xe ≥1,5× TB20
        # của chính xe; xe không lấy được volume -> không gắn gì
        # (giữ nguyên tên xe như cũ).
        _vb = _vbar_inline_html(v, _vd, veh=True)
        if _vb:
            head += " · " + _vb
        if v in LEV_24H:
            head += MOON24_BADGE
        warn = COMP_WARN.get(v)
        if warn:
            head += f" · {warn}"
        if v in LEV_NODERIVE:
            body = LEV_NODERIVE[v]
        elif v in LEV_SHORT:
            body = ("Xe NGƯỢC — chạy ngược mã gốc (gốc rớt thì xe tăng); "
                    "không dịch vùng tuyến tính, chỉ daytrade theo đà "
                    "của mã gốc")
        elif not (z and z.get("entry")):
            body = "⚪ Chưa có vùng duyệt — xe chạy theo đà"
        elif paused:
            body = ("⚪ Chưa có vùng duyệt (vùng cũ tạm treo) "
                    "— chưa dịch giá xe")
        elif upx:
            r = vpx / upx
            lo, hi = z["entry"]
            tg = z.get("targets") or []
            if st == "BROKEN":
                body = ("MÃ GỐC ĐÃ GÃY CẮT — số dịch chỉ tham chiếu · "
                        f"Vùng dịch {_lt_money(lo * r)}–"
                        f"{_lt_money(hi * r)}")
            else:
                body = (f"{_COMP_STATE_LAB[st]} · "
                        f"Vùng dịch {_lt_money(lo * r)}–"
                        f"{_lt_money(hi * r)}")
            if tg:
                body += " · Chốt " + "→".join(
                    _lt_money(t * r) for t in tg[:2])
            if z.get("cut"):
                body += f" · Cắt xe ≈ <{_lt_money(z['cut'] * r)}"
            # HIGHLIGHT XE (Tom lệnh 01/12 13:30 — "ETF x2 thiếu
            # highlight"): dòng xe cũng có dải 4 ô như mã gốc, số dịch
            # theo đúng tỷ lệ r của lượt này. Gãy cắt thì dải vẫn hiện
            # làm tham chiếu (câu chữ phía trên đã cảnh báo).
            _vz = {"entry": [lo * r, hi * r],
                   "targets": [t * r for t in tg[:2]],
                   "cut": (z["cut"] * r) if z.get("cut") else None}
            _vp = _zone_pills_z(_vz, vpx, moon=(v in LEV_24H),
                                name_chip=_name_chip_sky(v))
            if _vp:
                body += f"<br>{_vp}"
            # THANH VỊ TRÍ CỦA CHÍNH XE (spec tổng hợp 09/12 ~11:00):
            # chỉ xe ĐẦU TIÊN có vùng dịch trong khối mang thanh (1
            # khối = 1 thanh, nhãn là số dịch của xe — không lẫn với
            # thanh mã gốc ở mục nhà như vụ trùng 09:54).
            if not _veh_bar_used[0]:
                _vbar = _pos_bar_html(
                    _vz, vpx, prev=_prev_close(vpx, vpct))
                if _vbar:
                    body += f"<br>{_vbar}"
                    _veh_bar_used[0] = True
            # 05/11 (audit điểm 10): số dịch là SNAPSHOT tại lượt refresh
            # này — poller/streamer chỉ cập nhật GIÁ xe (data-px) chứ
            # không tính lại số dịch giữa 2 lượt, nên phải ghi rõ giờ
            # tính để không hiểu nhầm là số realtime tuyệt đối.
            body += f" · (số dịch tính lúc {stamp})"
        else:
            body = "⚪ Chưa có vùng duyệt — xe chạy theo đà"
        lines.append(f'<div class="levveh">{head} · {body}</div>')
    # THANH VỊ TRÍ MÃ GỐC — CHỈ khi khối có vùng duyệt mà CHƯA xe
    # nào mang thanh (mọi xe đều ngược/không dịch/thiếu giá lượt
    # này): nâng nốt các khối còn thiếu thanh vị trí lên khuôn hiện
    # đại (Tom 09/12 ~11:57 — toàn bộ mục Đòn Bẩy cùng 1 khuôn).
    # Vẫn giữ luật 1 khối = 1 thanh: xe đã mang thanh thì không gắn
    # thêm thanh mã gốc (tránh trùng như vụ ANT/SKHY 09:54). Vùng
    # tạm treo (paused) giữ nguyên không vẽ thang.
    if z and z.get("entry") and not paused and not _veh_bar_used[0]:
        _ub2 = _pos_bar_html(z, upx, prev=_prev_close(upx, upct))
        if _ub2:
            lines.append(_ub2)
    # (3) ghi chú vai trò riêng (SOXL/DRAM là ETF, không phải cổ phiếu)
    role = LEV_SELF.get(u)
    if role:
        lines.append(f"<br>{role} — khối cặp đòn bẩy")
    # (4) chân khối + ghi chú kỷ luật Sổ 3 (spec tổng hợp 09/12
    # ~11:00: xe đòn bẩy chỉ daytrade/swing ngắn, cắt cứng theo phiên)
    lines.append('<br><span class="t">⚠️ Sổ 3 — xe đòn bẩy chỉ '
                 'daytrade/swing 1–3 phiên · cắt cứng theo phiên · '
                 'không giữ qua earnings mã gốc</span>')
    lines.append(f'<br><span class="t">Giá trực tiếp • cập nhật '
                 f'{stamp}</span></div>')
    return "".join(lines)


_LEV_SRC_SECTIONS = (("sec-bauvat", "💎"), ("sec-boom", "💥"),
                     ("sec-preboom", "🚀"), ("sec-hot", "🔥"),
                     ("sec-daytrade", "⚡"), ("sec-swing", "📈"),
                     ("sec-longterm", "🌳"))


def _source_membership(h):
    """TỔNG HỢP NGUỒN cho mục Đòn Bẩy (Tom duyệt 09/12 ~11:00): quét
    7 mục nguồn (Báu Vật · Bùng Nổ · Sắp Bùng Nổ · HOT · Daytrade ·
    Swing · Long Term) -> {ticker: [huy hiệu nguồn theo thứ tự]}.
    Nhận diện mã qua data-achip / data-ticker / chip cn-tk."""
    try:
        _zones_m, _excl_m = _zones_local()
    except Exception:
        _excl_m = set()
    mem = {}
    for sid, badge in _LEV_SRC_SECTIONS:
        try:
            if sid == "sec-preboom":
                # GỘP MỤC 09/12: mục sec-preboom không còn — nhóm
                # RADAR X2–X10 nằm trong vùng BOOMRADAR-AUTO của
                # sec-boom; quét đúng vùng đó cho huy hiệu 🚀.
                _i = h.find("<!-- BOOMRADAR-AUTO -->")
                _j = h.find("<!-- /BOOMRADAR-AUTO -->")
                if _i < 0 or _j < _i:
                    continue
                seg = h[_i:_j]
            else:
                b = _sec_bounds(h, sid)
                if not b:
                    continue
                seg = h[b[0]:b[1]]
                if sid == "sec-boom":
                    # Trừ vùng radar khỏi phần pick (💥) — radar đã
                    # tính ở nhánh 🚀 phía trên, tránh gắn 2 huy hiệu.
                    _i = seg.find("<!-- BOOMRADAR-AUTO -->")
                    _j = seg.find("<!-- /BOOMRADAR-AUTO -->")
                    if 0 <= _i < _j:
                        seg = seg[:_i] + seg[_j:]
            ticks = set(re.findall(
                r'data-achip="([A-Z0-9.\-]{1,7})"', seg))
            ticks |= set(re.findall(
                r'data-ticker="([A-Z0-9.\-]{1,7})"', seg))
            ticks |= set(re.findall(
                r'class="cn-tk">(?:👑 )?([A-Z0-9.\-]{1,7})<', seg))
            ticks |= set(re.findall(
                r'<span class="ai36tk">(?:👑 )?([A-Z0-9.\-]{1,7})'
                r'</span>', seg))
            for t in ticks:
                if t in _excl_m:
                    continue
                lst = mem.setdefault(t, [])
                if badge not in lst:
                    lst.append(badge)
        except Exception:
            continue
    return mem


def update_leverage_pairs(h, prices):
    """Khối CẶP MÃ GỐC + XE trong sec-leverage (Tom 02/11). Tự dựng lại mỗi
    lượt từ LEV_MAP + zones.json; thay chip strip data-lchip trong mục này.
    Fail-soft: lỗi thì giữ nguyên bảng."""
    try:
        if ".levpair{" not in h:
            css = (".levpair{border:1px solid #2a3648;border-radius:10px;"
                   "padding:7px 10px;margin:0 0 8px;background:#101725}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        if ".levveh{" not in h:
            # dòng xe trong khối cặp (mẫu HOT 5/11) — style như .levcomp
            css = (".levveh{margin-top:6px;border:1px dashed #f59e0b;"
                   "border-radius:8px;padding:6px 9px;font-size:14px;"
                   "background:rgba(245,158,11,.08)}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        if ".levhot{" not in h:
            # dải ĐÒN BẨY MẠNH đầu mục (Tom lệnh 01/12): mã trong vùng /
            # sắp bùng nổ / sát vùng đưa lên đầu cho thấy ngay
            css = (".levhot{border:2px solid #f59e0b;border-radius:10px;"
                   "padding:8px 11px;margin:0 0 10px;"
                   "background:rgba(245,158,11,.10)}"
                   ".levhot-h{font-weight:900;font-size:16px;"
                   "margin-bottom:4px}"
                   ".levhot-g{font-weight:800;margin-top:6px}"
                   ".levhot-row{font-size:14px;margin:2px 0;"
                   "line-height:1.45}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        if ".levhot-boom{" not in h:
            # hộp riêng từng nhóm trong dải ĐÒN BẨY MẠNH (Tom 01/12
            # 14:12 — mỗi phần phải nhìn tách bạch rõ ràng)
            css = (".levhot-box{border-radius:8px;padding:6px 9px;"
                   "margin-top:8px}"
                   ".levhot-boom{border:2px solid #ef4444;"
                   "background:rgba(239,68,68,.13);"
                   "box-shadow:0 0 10px rgba(239,68,68,.35)}"
                   ".levhot-in{border:1.5px solid rgba(34,197,94,.65);"
                   "background:rgba(34,197,94,.08)}"
                   ".levhot-near{border:1.5px solid rgba(245,158,11,.55);"
                   "background:rgba(245,158,11,.07)}"
                   ".levhot .levhot-g{font-size:15.5px;margin-top:0}"
                   ".levhot-def{font-size:13.5px;opacity:.88;"
                   "margin:2px 0 2px;line-height:1.45}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        if ".levnovehsum{" not in h:
            css = (".levnovehsum{font-size:13.5px;color:#aeb9d6;"
                   "border:1.5px dashed #475569;border-radius:8px;"
                   "padding:6px 9px;margin:2px 0 8px;"
                   "background:rgba(71,85,105,.12)}"
                   ".levsrc{font-size:13px;margin-left:5px}")
            i = h.find("</style>")
            if i > 0:
                h = h[:i] + css + h[i:]
        h = _ensure_baseflash_css(h)
        h = ensure_volmod_css(h)
        b = _sec_bounds(h, "sec-leverage")
        if not b:
            return h, 0
        s, e = b
        seg = h[s:e]
        # Tom 02/11 "sửa phải sửa cho hết": mục ĐÒN BẨY chỉ còn KHỐI CẶP —
        # xóa hẳn khối LEV-AUTO cũ của radar (trùng mã, giá snapshot kẹt)
        # mỗi lượt, dù writer nào lỡ ghi lại.
        seg = re.sub(r"<!-- LEV-AUTO -->.*?<!-- /LEV-AUTO -->", "", seg,
                     flags=re.S)
        zones, _excl = _zones_local()
        groups = {}
        for v, u in LEV_MAP.items():
            groups.setdefault(u, [])
            if v != u and v not in groups[u]:
                groups[u].append(v)
        need = set(groups) | {v for vs in groups.values() for v in vs}
        need.add("LNT")
        px = dict(prices)
        # Fallback chống mất khối cặp (Tom bắt lỗi 12/11 — SNDK/SKHY/STX/
        # META/AMD/NVDA biến khỏi mục Đòn Bẩy dù LEV_MAP có đủ xe): mã gốc
        # nào fetch Yahoo hụt trong lượt (429/timeout khi nhiều writer chạy
        # song song) là mất luôn khối cặp lượt đó; guard bên dưới chỉ giữ
        # được khối còn trong segment, nên 1 lượt writer cũ đè segment là
        # mất hẳn. Lấy giá từ prices.json trên đĩa TRƯỚC (bơm giá 3 phút
        # có đủ 331 mã gồm cả xe — cùng mẫu companion 5/11), Yahoo chỉ
        # còn là đường bổ sung cho mã thật sự thiếu.
        _disk_missing = [t for t in sorted(need) if t not in px]
        if _disk_missing:
            try:
                _pj = json.load(open(os.path.join(
                    os.path.dirname(os.path.abspath(__file__)),
                    "prices.json")))
                for _t in _disk_missing:
                    if _t in _pj.get("q", {}):
                        px[_t] = _pj["q"][_t]
            except Exception as _e:
                print(f"  ! leverage pairs prices.json fallback: {_e}",
                      file=sys.stderr)
        missing = [t for t in need if t not in px]
        if missing:
            try:
                got, _l, _h52 = fetch_prices(sorted(missing))
                px.update(got)
            except Exception:
                pass
        # Mã GỐC còn thiếu sau fetch lớn → fetch lại batch nhỏ ≤6 mã
        # (batch lớn hay rớt lẻ khi Yahoo 429 — cùng bài học companion;
        # thiếu mã gốc = mất cả khối, thiếu xe chỉ mất 1 dòng trong khối).
        _base_missing = [t for t in sorted(groups) if t not in px]
        for _i in range(0, len(_base_missing), 6):
            try:
                _g, _l2, _h2 = fetch_prices(_base_missing[_i:_i + 6])
                px.update(_g)
            except Exception:
                pass
        # TỔNG HỢP 7 MỤC (Tom duyệt 09/12 ~11:00): chỉ mã ĐANG CÓ
        # MẶT ở ≥1 mục nguồn mới dựng khối tổng hợp (kèm huy hiệu
        # nguồn); mã rớt hết mục nguồn thì rớt khỏi mục này. LNT giữ
        # ngoại lệ canh chung đã có từ trước.
        _mem = _source_membership(h)
        try:
            # 09/12 ~11:54: nạp volume cho cả XE (dải TOP gắn thanh
            # volume riêng từng xe — trước đây chỉ nạp mã gốc nên
            # dải TOP không có dữ liệu xe để vẽ thanh).
            _vd_all = _vol_data(
                [u for u in groups if u in _mem]
                + [v for u in groups if u in _mem
                   for v in groups[u]])
        except Exception:
            _vd_all = {}
        order = {"IN": 0, "BELOW": 1, "ABOVE": 2, "PAUSED": 3,
                 "BROKEN": 4, "NOZONE": 5}
        rows = []
        for u, vehs in list(groups.items()) + [("LNT", [])]:
            if u not in px:
                continue
            if u != "LNT" and u not in _mem:
                continue
            # 13/11 (Tom lệnh đưa AMDL vào Đòn Bẩy — dựng lại phát hiện
            # builder KHÔNG lọc _excluded: APP/CRML/MRNA/NET sẽ quay lại
            # thành khối riêng. Mã trong _excluded không được dựng khối
            # riêng; SKHY là ngoại lệ đã ghi — vùng Sổ 3 còn hiệu lực,
            # hiển thị cố ý trong Đòn Bẩy, xem healthcheck check 5).
            if u in _excl and u != "SKHY":
                continue
            upx, upct = px[u]
            z = zones.get(u)
            paused = False
            if z and z.get("entry"):
                note = (z.get("note") or "").upper()
                paused = _zone_paused(note)
                st = "PAUSED" if paused else _zone_state_of(z, upx)
            else:
                st = "NOZONE"
            rows.append((order[st], u, vehs, z, st, paused, upx, upct))
        # XẾP THEO ĐỘ MẠNH trong cùng nhóm trạng thái vùng: % ngày +
        # pace volume ×2 (mã đang chạy + tiền vào lên trước).
        def _strength(r):
            _d = _vd_all.get(r[1])
            _pace = _d[0] if _d else 0.0
            return (r[7] or 0.0) + _pace * 2.0
        rows.sort(key=lambda r: (r[0], -_strength(r), r[1]))
        blocks = []
        for _o, u, vehs, z, st, paused, upx, upct in rows:
            blk = _lev_pair_block(
                u, vehs, z, st, paused, upx, upct, px,
                badges="".join(_mem.get(u, [])))
            if u == "LNT":
                blk = blk.replace(
                    '<br><span class="t">Giá trực tiếp',
                    "<br>· CỔ PHIẾU THƯỜNG (Sổ 1) — Tom xếp canh chung "
                    'mục này<br><span class="t">Giá trực tiếp', 1)
            blocks.append(blk)
        # GUARD ĐƠN ĐIỆU (11/11 — vụ QLD/SSO/NVDA/TSM mất khỏi mục Đòn
        # Bẩy dù LEV_MAP có đủ): fetch hụt 1 lượt (Yahoo 429 khi nhiều
        # writer chạy song song) làm mã gốc rớt khỏi px -> khối cặp biến
        # mất khỏi bảng, mà guard companion không phủ sec-leverage nên
        # không pass nào khôi phục. Khối cũ của mã thiếu giá lượt này
        # được GIỮ NGUYÊN (số cũ 1 nhịp còn hơn mất hẳn khối).
        try:
            _old = re.search(r"<!-- LEV-PAIRS -->(.*?)<!-- /LEV-PAIRS -->",
                             seg, re.S)
            if _old:
                _have = {r[1] for r in rows}
                _kept = []

                def _collect(full, inner):
                    _t = None
                    _m = re.search(r'data-achip="([A-Z]{2,6})"', full)
                    if _m:
                        _t = _m.group(1)
                    else:
                        _m = re.search(r'baseflash[^>]*>([A-Z]{2,6})<', full)
                        if _m:
                            _t = _m.group(1)
                    if _t and _t not in _have and (
                            _t in _mem or _t == "LNT"):
                        _kept.append(full)
                    return full

                sub_balanced_alerts(_old.group(1), _collect)
                if _kept:
                    blocks.extend(_kept)
                    print(f"  leverage pairs guard: giữ {len(_kept)} khối "
                          f"cũ (thiếu giá lượt này)", file=sys.stderr)
        except Exception as _ge:
            print(f"  ! leverage pairs guard skip ({_ge})",
                  file=sys.stderr)
        # DẢI ĐÒN BẨY MẠNH (Tom lệnh 01/12/2026): "các mã đòn bẩy nào
        # mạnh nằm vùng mua hay sắp bùng nổ là lên trên bảng" — dựng từ
        # rows của CHÍNH lượt này (LEV_MAP × zones.json × giá lượt):
        # (1) mã gốc ĐANG TRONG VÙNG MUA, (2) mã trong danh sách BOOM
        # (sắp bùng nổ), (3) mã SÁT VÙNG (dưới mép vùng ≤3%, chưa gãy
        # cắt). Mỗi dòng: mã gốc + giá/% + Vùng/Chốt/Cắt + xe & giá xe.
        # Fail-soft: lỗi thì bỏ dải, khối cặp giữ nguyên.
        try:
            _boom = set()
            try:
                _bw = json.load(open(os.path.join(
                    os.path.dirname(os.path.abspath(__file__)),
                    "boom_watch.json")))
                _items = _bw.get("items") if isinstance(_bw, dict) else None
                if isinstance(_items, list):
                    _boom = {_i.get("ticker") for _i in _items
                             if isinstance(_i, dict) and _i.get("ticker")}
            except Exception:
                _boom = set()

            def _hot_line(r):
                _o, _u, _vehs, _z, _st, _pz, _upx, _upct = r
                _seg = [f"{_name_chip_gold(_u)} {_lt_money(_upx)} "
                        f"({fmt_pct_vn(_upct)})"]
                _vs = [f"{_name_chip_sky(_v)} {_lt_money(px[_v][0])} "
                       f"({fmt_pct_vn(px[_v][1])})"
                       + (MOON24_BADGE if _v in LEV_24H else "")
                       + _vbar_inline_html(_v, _vd_all, veh=True)
                       for _v in _vehs if _v in px]
                if _vs:
                    _seg.append(" · XE: " + " · ".join(_vs))
                # HIGHLIGHT 4 Ô kiểu Cổ tức thay đoạn text Vùng/Chốt/
                # Cắt thường (Tom lệnh 01/12: dải ĐÒN BẨY MẠNH thiếu
                # highlight thì khó coi) — mã chưa có vùng -> ''.
                # Ô đầu dải = giá hiện tại (lệnh Tom 01/12 13:39),
                # mở đầu chip tên mã vàng (lệnh Tom 01/12 13:44).
                _seg.append(_zone_pills_z(_z, _upx,
                                          name_chip=_name_chip_gold(_u)))
                # KHUÔN HIỆN ĐẠI ĐẦY ĐỦ cho dải TOP (Tom chỉ rõ
                # 09/12 ~11:57 — dải TOP vẫn khuôn cũ): THANH VỊ TRÍ
                # GIÁ (chấm màu trạng thái + chấm mờ đóng hôm qua +
                # dòng khoảng cách, đúng _pos_bar_html của Club/Báu
                # Vật) + THANH VOLUME PHÁT SÁNG VÀNG của mã gốc.
                # Thanh volume của từng xe đã gắn ngay sau tên xe ở
                # trên. Mã chưa có vùng -> _pos_bar_html '' (không
                # bịa thang), vẫn còn thanh volume.
                _pb = _pos_bar_html(_z, _upx,
                                    prev=_prev_close(_upx, _upct))
                if _pb:
                    _seg.append(_pb)
                _ub = _vbar_inline_html(_u, _vd_all)
                if _ub:
                    _seg.append(_ub)
                return ('<div class="levhot-row">'
                        + "".join(_seg) + "</div>")

            _in_rows = [r for r in rows if r[4] == "IN" and r[2]]
            _boom_rows = [r for r in rows
                          if r[1] in _boom and r[4] != "IN" and r[2]]
            _near_rows = [r for r in rows
                          if r[4] == "BELOW" and r[2]
                          and r[3] and r[3].get("entry")
                          and r[6] >= r[3]["entry"][0] * 0.97
                          and r[1] not in _boom]
            if _in_rows or _boom_rows or _near_rows:
                # THỨ TỰ + FOCUS (Tom lệnh 01/12 14:12): 💥 SẮP BÙNG
                # NỔ lên ĐẦU dải, mỗi nhóm nằm trong 1 hộp riêng màu
                # riêng để ai nhìn cũng tách được từng phần; kèm 1
                # dòng định nghĩa mục ĐÒN BẨY khác gì BÙNG NỔ/ĐẶC BIỆT.
                _parts = ['<div class="levhot"><div class="levhot-h">'
                          "🔥 ĐÒN BẨY MẠNH — MÃ NÓNG NHẤT LÊN ĐẦU"
                          "</div>"
                          '<div class="levhot-def">Mục ĐÒN BẨY = '
                          "KỆ XE 2X của từng mã gốc · dải này rút mã "
                          "nóng nhất lên đầu: 💥 sắp bùng nổ trước, "
                          "rồi 🟢 đang trong vùng mua, ⏳ sát vùng. "
                          "(Khác mục BÙNG NỔ = coi thời điểm mã sắp "
                          "chạy · mục ĐẶC BIỆT = mã đẹp nhất của ngày)"
                          "</div>"]
                if _boom_rows:
                    _parts.append('<div class="levhot-box levhot-boom">'
                                  '<div class="levhot-g">💥 SẮP '
                                  "BÙNG NỔ (danh sách boom)</div>")
                    _parts += [_hot_line(r) for r in _boom_rows]
                    _parts.append("</div>")
                if _in_rows:
                    _parts.append('<div class="levhot-box levhot-in">'
                                  '<div class="levhot-g">🟢 ĐANG '
                                  "TRONG VÙNG MUA</div>")
                    _parts += [_hot_line(r) for r in _in_rows]
                    _parts.append("</div>")
                if _near_rows:
                    _parts.append('<div class="levhot-box levhot-near">'
                                  '<div class="levhot-g">⏳ SÁT VÙNG '
                                  "(dưới mép ≤3%)</div>")
                    _parts += [_hot_line(r) for r in _near_rows]
                    _parts.append("</div>")
                _parts.append("</div>")
                blocks.insert(0, "".join(_parts))
                print(f"  leverage hot strip: in={len(_in_rows)} "
                      f"boom={len(_boom_rows)} near={len(_near_rows)}",
                      file=sys.stderr)
        except Exception as _he:
            print(f"  ! leverage hot strip: {_he}", file=sys.stderr)
        # DÒNG TỔNG KẾT mã nguồn CHƯA CÓ XE 2X THẬT (Tom duyệt 09/12
        # ~11:00 — không dựng khối, chỉ 1 dòng cuối vùng LEV-PAIRS để
        # biết đã quét qua): mã nguồn không có xe qua đối chiếu
        # LEV_MAP (không nằm trong groups).
        _noveh = sorted(t for t in _mem
                        if t not in groups and t != "LNT"
                        and t not in _excl)
        _sum_html = ""
        if _noveh:
            _sum_html = (
                '<div class="levnovehsum">Chưa có xe 2x: '
                + " · ".join(_noveh)
                + " (đã quét qua 7 mục nguồn — không có xe 2x thật "
                  "đã kiểm chứng nên không dựng khối)</div>")
        inner = "".join(blocks) + _sum_html + LEV_PAIR_JS
        rendered = "<!-- LEV-PAIRS -->" + inner + "<!-- /LEV-PAIRS -->"
        if "<!-- LEV-PAIRS -->" in seg:
            seg = re.sub(r"<!-- LEV-PAIRS -->.*?<!-- /LEV-PAIRS -->",
                         lambda _m: rendered, seg, flags=re.S)
        else:
            # Migration: bỏ chip strip + 2 khối tay INTW/LNT (đã có trong cặp)
            seg = re.sub(r'<div class="zchip [^"]*" data-lchip="[A-Z]+">'
                         r'.*?</div>', "", seg)
            seg = re.sub(r'<div class="alert" style="border:2px solid '
                         r'#f5c86e[^>]*><b>⚡ (?:INTW|LNT) —.*?</div>',
                         "", seg)
            ai = seg.find("<!-- /LEV-AUTO -->")
            pos = ai + len("<!-- /LEV-AUTO -->") if ai >= 0 else len(seg)
            seg = seg[:pos] + rendered + seg[pos:]
        return h[:s] + seg + h[e:], len(blocks)
    except Exception as ex:
        print(f"  ! leverage pairs: {ex}", file=sys.stderr)
        return h, 0



def _sec_bounds(h, sid):
    """(start, end) của 1 section <div class="sec" id="sid">…</div>
    bằng stack-walk (không dùng regex non-greedy — bài học 19/10)."""
    i = h.find('id="%s"' % sid)
    if i < 0:
        return None
    s = h.rfind('<div class="sec"', 0, i)
    if s < 0:
        return None
    depth = 0
    for m in re.finditer(r'</?div\b[^>]*>', h[s:]):
        depth += -1 if m.group(0).startswith('</') else 1
        if depth == 0:
            return s, s + m.end()
    return None


def _dayplan_bounds(h):
    """(start, end) của khối <div class="dayplan" id="dayPlan">…</div>
    bằng stack-walk. dayPlan KHÔNG phải class="sec" nên _sec_bounds
    không dùng được (nó sẽ bắt nhầm section sec đứng trước)."""
    i = h.find('id="dayPlan"')
    if i < 0:
        return None
    s = h.rfind('<div', 0, i)
    if s < 0:
        return None
    depth = 0
    for m in re.finditer(r'</?div\b[^>]*>', h[s:]):
        depth += -1 if m.group(0).startswith('</') else 1
        if depth == 0:
            return s, s + m.end()
    return None


def merge_fresh_sections(h, path):
    """Giữ section của writer khác khỏi bị lượt này ghi đè (race 2/11).
    Đọc lại file tươi ngay trước khi ghi; với sec-crypto và sec-ltalloc —
    2 section quick_refresh KHÔNG sở hữu — nếu bản tươi đầy đủ hơn bản
    trong bộ nhớ thì thay bằng bản tươi. 'Đầy đủ hơn' = đếm marker:
    crypto = số khối alert; ltalloc = số quỹ lta-ret. Lỗi đọc → giữ nguyên.
    BỔ SUNG 2/11 giữa trận: dayPlan cũng được bảo vệ theo cùng luật —
    khối GIỮA TRẬN do worker khác chèn giữa chừng (vd plan-midday-check)
    bị các lượt refresh đọc-stale ghi đè 2 lần trong 1 buổi sáng; nếu
    bản tươi có nhiều alert trong dayPlan hơn bản trong bộ nhớ thì
    giữ nguyên khối dayPlan tươi."""
    try:
        fresh = open(path, encoding="utf-8").read()
    except Exception as e:
        print(f"  ! merge fresh sections: không đọc được {path}: {e}",
              file=sys.stderr)
        return h
    for sid, marker in (("sec-crypto", '<div class="alert'),
                         ("sec-ltalloc", "lta-ret-"),
                         # 12/11 (vụ Swing rỗng + Boom mất xe, Tom báo
                         # 09:52): sec-swing do writer swing sở hữu,
                         # sec-boom do boom_build sở hữu — quick_refresh
                         # chỉ là kẻ qua đường (price pass). Lượt refresh
                         # đọc-stale (chạy 5–9 phút vì pm overlay) ghi đè
                         # đã xóa sạch 7 khối swing 2 lần trong 1 buổi
                         # sáng. Cùng luật "bản tươi đầy đủ hơn thì giữ":
                         # swing đếm 'Vùng mua', boom đếm 'levcomp'.
                         ("sec-swing", "Vùng mua"),
                         ("sec-boom", "levcomp"),
                         # 12/11 (Tom lệnh đưa CSCL vào Đòn Bẩy, soi ra
                         # mục chỉ còn 75/105 khối): sec-leverage do
                         # update_leverage_pairs dựng lại mỗi lượt nhưng
                         # lượt đọc-stale ghi đè vẫn làm RỚT khối cặp
                         # (CSCO/SNDK/AMD/QCOM mất dù LEV_MAP + giá đủ).
                         # Cùng luật: bản tươi nhiều khối hơn thì giữ —
                         # marker = 1 data-achip mỗi khối cặp.
                         ("sec-leverage", "data-achip="),
                         # 23/11 (vụ sec-dividend mất 32/38 khối 06:42 —
                         # prune_old_alerts ăn khối nghiên cứu tĩnh; đã
                         # miễn trừ prune ở trên, thêm lớp chống ghi đè
                         # race ở đây): marker = số dải vàng divhl.
                         ("sec-dividend", "divhl"),
                         # 02/12 (mục 💎 KHO BÁU VẬT — Tom chốt 14:16):
                         # sec-bauvat do gem_section.py sở hữu, sec-radar
                         # do whale_radar + semi_redraw sở hữu — lượt
                         # refresh đọc-stale không được ghi đè bản tươi
                         # (cùng luật sec-boom/sec-swing: đếm levcomp).
                         ("sec-bauvat", "levcomp"),
                         ("sec-radar", "levcomp")):
        try:
            fb = _sec_bounds(fresh, sid)
            hb = _sec_bounds(h, sid)
            if not fb or not hb:
                continue
            fseg, hseg = fresh[fb[0]:fb[1]], h[hb[0]:hb[1]]
            # (3/11 ~23:24: khối tóm tắt lta-flow/lta-count đã bỏ hẳn
            # theo lệnh Tom — không còn guard giữ header ở đây.)
            # FIX 4/11: dòng gán fresher bị xóa nhầm trong commit f6767f10
            # (lượt dọn lta-flow) làm NameError mỗi lượt → section tươi
            # của writer khác bị bỏ qua, crypto/ltalloc bị ghi đè trắng.
            fresher = fseg.count(marker) > hseg.count(marker)
            if fresher:
                # 01/12 (dải ĐÒN BẨY MẠNH — Tom lệnh): dải strip không mang
                # data-achip nên đếm marker không thấy nó; bản tươi nhiều
                # khối hơn mà thay cả section sẽ NUỐT MẤT strip vừa dựng.
                # Giữ strip từ bản nhớ sang bản tươi trước khi thay.
                if sid == "sec-leverage" and 'class="levhot"' in hseg \
                        and 'class="levhot"' not in fseg:
                    try:
                        _si = hseg.find('<div class="levhot">')
                        _depth = 0
                        _sj = _si
                        for _mm in re.finditer(r'</?div\b[^>]*>',
                                               hseg[_si:]):
                            _depth += -1 if _mm.group(0).startswith('</') \
                                else 1
                            if _depth == 0:
                                _sj = _si + _mm.end()
                                break
                        _strip = hseg[_si:_sj]
                        _anchor = '<!-- LEV-PAIRS -->'
                        if _anchor in fseg and _strip:
                            fseg = fseg.replace(_anchor,
                                                _anchor + _strip, 1)
                            print("  merge fresh: giữ dải ĐÒN BẨY MẠNH "
                                  "sang bản tươi sec-leverage", flush=True)
                    except Exception as _se:
                        print(f"  ! merge fresh levhot keep ({_se})",
                              file=sys.stderr)
                h = h[:hb[0]] + fseg + h[hb[1]:]
                print(f"  merge fresh: giữ {sid} bản tươi "
                      f"({fseg.count(marker)} > {hseg.count(marker)} marker)",
                      flush=True)
        except Exception as e:
            print(f"  ! merge fresh {sid}: {e}", file=sys.stderr)
    # dayPlan: khối do worker khác sở hữu (kế hoạch sáng + giữa trận) —
    # cùng luật "bản tươi đầy đủ hơn thì giữ", marker = số khối alert.
    try:
        fb = _dayplan_bounds(fresh)
        hb = _dayplan_bounds(h)
        if fb and hb:
            fseg, hseg = fresh[fb[0]:fb[1]], h[hb[0]:hb[1]]
            if fseg.count('<div class="alert"') > hseg.count('<div class="alert"'):
                h = h[:hb[0]] + fseg + h[hb[1]:]
                print("  merge fresh: giữ dayPlan bản tươi "
                      f"({fseg.count(chr(60)+'div class=\"alert\"')} > "
                      f"{hseg.count(chr(60)+'div class=\"alert\"')} alert)",
                      flush=True)
    except Exception as e:
        print(f"  ! merge fresh dayPlan: {e}", file=sys.stderr)
    # VÁ 23/11 ~10:40 PT (vụ 20 rule .divg-* màu nhóm sec-dividend bị lượt
    # đọc-stale ghi đè mất: lượt full 18:20 đọc file TRƯỚC khi sửa tay
    # 18:21, lúc ghi lại merge này chỉ giữ SECTION tươi (divhl 44 > 38)
    # mà giữ nguyên <style> trong bộ nhớ → CSS bay sạch, chip về vàng mặc
    # định; muc.html không bị vì pipeline không viết lại nó): giữ lại các
    # rule CSS tay thêm trong <style> tươi mà bản trong bộ nhớ thiếu.
    # CHỈ giữ selector thuộc KEEP_CSS_PREFIXES (hiện chỉ .divg- — màu nhóm
    # sec-dividend, Tom 23/11); KHÔNG hợp nhất toàn bộ style (lượt chạy tự
    # xóa @keyframes basePulse/levPulse có chủ đích — hợp nhất mù sẽ hồi
    # sinh chúng). Rule nào đã có trong bản nhớ (so theo selector) thì bỏ qua.
    try:
        fm = re.search(r'<style>(.*?)</style>', fresh, re.S)
        hm = re.search(r'<style>(.*?)</style>', h, re.S)
        if fm and hm:
            fresh_css, mem_css = fm.group(1), hm.group(1)
            # (bỏ comment /* */ trước khi tách rule — không thì rule đầu
            # tiên sau comment bị nuốt cả comment vào selector và trượt lọc)
            fresh_nocom = re.sub(r'/\*.*?\*/', '', fresh_css, flags=re.S)
            keep = []
            for rule in re.findall(r'[^{}]*\{[^{}]*\}', fresh_nocom):
                sel = rule.split('{', 1)[0].strip()
                if any(sel.startswith(p) for p in ('.divg-', '.levhot')):
                    if sel not in mem_css:
                        keep.append(rule.strip())
            if keep:
                add = ('\n/* giữ rule CSS tay thêm (merge_fresh_sections 23/11) */\n'
                       + '\n'.join(keep))
                h = h[:hm.start(1)] + mem_css + add + h[hm.end(1):]
                print(f"  merge fresh: giữ {len(keep)} rule CSS (.divg-/.levhot) bản tươi",
                      flush=True)
    except Exception as e:
        print(f"  ! merge fresh CSS: {e}", file=sys.stderr)
    return h


def assembly_gates(h, prices, repo_dir=None):
    """CỔNG RÁP CUỐI — single-writer 1/12. Chạy cuối pipeline, trước
    strip_pin_gate/validate: (a) sec-news chỉ giữ tin NGÀY HÔM NAY
    (item mang mốc ngày • DD/MM • khác hôm nay thì loại) + dedupe
    alert trùng nội dung; (b) sec-plan chỉ giữ kế hoạch từ hôm nay
    trở đi (kế hoạch ngày mai chuẩn bị từ tối nay được giữ, cái cũ
    hơn hôm nay thì loại); (c) UAL phải có khối tiêu đề ở sec-swing
    (mục nhà Sổ 2); (d) báo cáo mã có vùng (không excluded) mà 0
    khối tiêu đề trên toàn bảng. Fail-soft: lỗi thì giữ nguyên h.
    Trả (h, report)."""
    rep = {"news_dropped": [], "news_dedup": 0, "plan_dropped": [],
           "urgent_dropped": [], "hot_dropped": [],
           "ual_home": False, "missing_titled": []}
    try:
        zones, excl = _zones_local()
        now = now_pt()
        today = (now.month, now.day)
        today_ord = now.toordinal()

        def _drop_old_dated(seg, allow_future, rep_key, dedup_key):
            """Loại alert mang mốc ngày cũ + trùng lặp trong 1 section.
            Mốc ngày = '• DD/MM •' (dấu ngày của inserter gap/shark/
            news). Tìm trong TOÀN khối: khối có zchip + dải xe đẩy mốc
            ngày xuống sau ~600 ký tự (vụ SMMT/STX/WDC 30/11 nằm ở
            sec-urgent, ngoài tầm 200 ký tự đầu)."""
            spans = _alert_spans(seg)
            drop = set()
            seen = set()
            for s0, s1 in spans:
                blk = seg[s0:s1]
                dm = re.search(r"•\s*(\d{1,2})/(\d{1,2})\s*•",
                               blk)
                if dm:
                    try:
                        _ord = now.replace(
                            month=int(dm.group(2)),
                            day=int(dm.group(1))).toordinal()
                    except Exception:
                        _ord = today_ord
                    if _ord < today_ord or (
                            not allow_future and _ord != today_ord):
                        _tm = re.search(r"<b>([A-Z]{2,6})</b>", blk)
                        rep[rep_key].append(
                            _tm.group(1) if _tm else "?")
                        drop.add((s0, s1))
                        continue
                key = re.sub(r"\s+", " ",
                             re.sub(r"<[^>]+>", "", blk)).strip()
                if key and key in seen:
                    rep[dedup_key] += 1
                    drop.add((s0, s1))
                    continue
                if key:
                    seen.add(key)
            if not drop:
                return seg
            out, pos = [], 0
            for s0, s1 in spans:
                if (s0, s1) in drop:
                    continue
                out.append(seg[pos:s1])
                pos = s1
            out.append(seg[pos:])
            return "".join(out)

        for sid, allow_future, rk, dk in (
                ("sec-news", False, "news_dropped", "news_dedup"),
                ("sec-plan", True, "plan_dropped", "news_dedup"),
                ("sec-urgent", False, "urgent_dropped", "news_dedup"),
                ("sec-hot", False, "hot_dropped", "news_dedup")):
            try:
                b = _sec_bounds(h, sid)
                if not b:
                    continue
                s, e = b
                seg2 = _drop_old_dated(h[s:e], allow_future, rk, dk)
                if seg2 != h[s:e]:
                    h = h[:s] + seg2 + h[e:]
            except Exception as ex:
                print(f"  ! assembly_gates {sid}: {ex}", file=sys.stderr)

        # (b2) sec-urgent / sec-hot: gỡ ITEM gap/shark cũ NẰM TRONG khối
        # (khối còn chứa zchip + dải vùng tươi của hôm nay nên KHÔNG xóa
        # cả khối — chỉ gỡ đúng mẩu gap: heat + headline GAP PREMARKET +
        # dòng ngày '🦈 Cá mập • DD/MM •'). Vụ SMMT/STX/WDC 30/11.
        _gap_pat = re.compile(
            r'<span class="heat[^>]*>[^<]*</span><br>\s*'
            r'<b>[^<]*?GAP PREMARKET[^<]*?—\s*([A-Z]{2,6})\s+gap[^<]*'
            r'</b><br>\s*'
            r'<span class="t">🦈 Cá mập •\s*(\d{1,2})/(\d{1,2})\s*•'
            r'[^<]*</span>(<br>)?', re.S)

        def _gap_rep(m, _rk):
            try:
                _ord = now.replace(month=int(m.group(3)),
                                   day=int(m.group(2))).toordinal()
            except Exception:
                return m.group(0)
            if _ord != today_ord:
                rep[_rk].append(m.group(1))
                return ""
            return m.group(0)

        for sid, rk in (("sec-urgent", "urgent_dropped"),
                        ("sec-hot", "hot_dropped")):
            try:
                b = _sec_bounds(h, sid)
                if not b:
                    continue
                s, e = b
                seg2 = _gap_pat.sub(lambda m: _gap_rep(m, rk), h[s:e])
                if seg2 != h[s:e]:
                    h = h[:s] + seg2 + h[e:]
            except Exception as ex:
                print(f"  ! assembly_gates gap {sid}: {ex}",
                      file=sys.stderr)

        # (c) UAL — mục nhà sec-swing (Sổ 2).
        try:
            if zones.get("UAL", {}).get("entry") and "UAL" not in excl:
                b = _sec_bounds(h, "sec-swing")
                if b:
                    s, e = b
                    seg = h[s:e]
                    if ('data-achip="UAL"' not in seg
                            and 'data-t="UAL"' not in seg):
                        px = (prices or {}).get("UAL")
                        if px and px[0]:
                            skel = ('<div class="alert"><b>UAL</b> · Giá '
                                    f'${px[0]:g}</div>')
                            blk = _unified_rebuild(skel, "UAL", prices,
                                                   zones, pills=True)
                            if 'data-achip="UAL"' in blk:
                                j = seg.find("</h2>")
                                if j >= 0:
                                    seg = (seg[:j + 5] + blk
                                           + seg[j + 5:])
                                    h = h[:s] + seg + h[e:]
                                    rep["ual_home"] = True
        except Exception as ex:
            print(f"  ! assembly_gates UAL: {ex}", file=sys.stderr)

        # (d) mã có vùng (không excluded) mà 0 khối tiêu đề — chỉ báo cáo.
        try:
            for t, z in zones.items():
                if not isinstance(z, dict) or not z.get("entry"):
                    continue
                if t in excl:
                    continue
                if (f'data-achip="{t}"' not in h
                        and f'data-t="{t}"' not in h
                        and not re.search(r"<tr><td><b>" + t +
                                          r"</b></td>", h)):
                    rep["missing_titled"].append(t)
        except Exception as ex:
            print(f"  ! assembly_gates census: {ex}", file=sys.stderr)
    except Exception as e:
        print(f"  ! assembly_gates: {e}", file=sys.stderr)
    return h, rep


def _earnings_guard_apply(h):
    """🛡️ CHỐT TỰ LÀNH MỤC EARNINGS (Tom duyệt 9/12/2026): ngay trước
    mỗi lượt ghi canon, đối chiếu mục EARNINGS EPS trong h với
    tinhhoa.json; lệch (nhãn NGÀY MAI sai ngày / thiếu entry / entry
    lạ) thì dựng lại khối bằng renderer chính chủ. FAIL-OPEN: mọi lỗi
    của chốt đều giữ nguyên h — chốt không bao giờ được chặn lượt ghi."""
    try:
        import earnings_guard as _eg
        h2, _fixed, _reasons = _eg.guard(h)
        if _fixed:
            print(f"  🛡️ earnings-guard TỰ SỬA: {_reasons}", flush=True)
        return h2
    except Exception as _e:
        print(f"  ! earnings-guard skip ({_e})", file=sys.stderr)
        return h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", required=True)
    ap.add_argument("--repo-dir", required=True)
    ap.add_argument("--mode", default="price", choices=["price", "full", "close"])
    a = ap.parse_args()

    if a.mode != "close" and not in_window():
        print("ngoài giờ giao dịch — thoát im lặng")
        return 0

    # NGOÀI PHIÊN CHÍNH (04:30–06:30 PT) → LITE: chỉ làm tươi Bull & Bear
    # (đọc futures) + fear gauge + badge. TUYỆT ĐỐI không chạy scanner
    # intraday (bounce/dòng tiền/capitulation/klaxon/shark): ngoài giờ, giá
    # Yahoo = đóng cửa hôm trước → scanner bắn tín hiệu "tươi" GIẢ từ dữ
    # liệu cũ (sự cố 22/10: banner REBOUND TOÀN MARKET giả giữa premarket
    # ngày dump). Giá trên bảng giữ nguyên số đóng cửa tới khi mở phiên.
    # 26/11/2026: NGÀY LỄ thị trường Mỹ (Thanksgiving) cũng đi nhánh LITE
    # dù trong khung 06:30–13:00 — không có phiên, dữ liệu Yahoo = đóng
    # cửa hôm trước, scanner full-path sẽ bắn tín hiệu GIẢ (cùng lỗi
    # gap-scan sáng nay: 8 gap giả ≥9%). Danh sách lễ đồng bộ với
    # gap_scan.py + bounce_radar.py + check 8c board_healthcheck.py.
    _hm = now_pt().hour * 60 + now_pt().minute
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    _is_hol = now_pt().strftime("%Y-%m-%d") in _HOL
    if a.mode != "close" and (not (6 * 60 + 30 <= _hm < 13 * 60) or _is_hol):
        h = open(a.html, encoding="utf-8").read()
        _base_version = board_io.board_version(h)  # single-writer 1/12
        h = ensure_gate_css(h)
        h, _nvix, _vix_num = fear_gauge(h)
        h, _nfg = fear_greed_gauge(h, _vix_num, a.repo_dir)
        # 👑 FOCUS cá mập cũng phải sống ngoài giờ (Tom bắt lỗi 22/10 ~06:25):
        # giá premarket-aware + trạng thái vùng tính lại theo giá premarket.
        load_zones(a.repo_dir)
        _pm = fetch_pm_prices([t for t, _, _ in SHARK_FOCUS])
        if _pm:
            h, _nfoc = shark_focus_update(h, _pm, pm=True)
            print(f"lite premarket: {_nfoc} (giá premarket)", flush=True)
        # 🕸️ LƯỚI THÉP cũng phải sống premarket (Tom bắt lỗi 26/10: mục onsale
        # đông cứng ở giá đóng cửa thứ Sáu 13:05 suốt premarket vì lite bỏ qua).
        # Giá premarket thật + đỉnh 52w từ cache của lượt full gần nhất (đỉnh
        # 52w biến chậm, cache là chấp nhận được). Chỉ cập nhật khi lấy đủ giá —
        # fetch lỗi thì GIỮ bảng cũ, tuyệt đối không xóa trắng section.
        try:
            _h52c = {}
            _cf = os.path.join(a.repo_dir, "highs52_cache.json")
            if os.path.exists(_cf):
                _h52c = json.load(open(_cf))
            _sec = re.search(r'id="sec-steelnet">(.*?)</div>\n', h, re.S)
            _rows = re.findall(r"<tr><td><b>([A-Z]{2,5})</b></td>",
                               _sec.group(1)) if _sec else []
            _uni = sorted(set(ZONES.keys()) | STEEL_QUALITY | set(_rows))
            _spm = fetch_pm_prices(_uni)
            if len(_spm) >= 10 and _h52c:
                h, _nsteel = steel_net_update(h, _spm, _h52c, pm=True)
                print(f"lite premarket: {_nsteel} (giá premarket)", flush=True)
            else:
                print(f"lite premarket: steelnet giữ nguyên (pm={len(_spm)}, "
                      f"cache={len(_h52c)})", flush=True)
        except Exception as _e:
            print(f"lite premarket: steelnet skip ({_e})", flush=True)
        try:
            _chip_px = {}
            for _d in (_spm, _pm):
                try:
                    _chip_px.update(_d)
                except Exception:
                    pass
            if _chip_px:
                # ĐỒNG BỘ SỐ 04/11: lite phải phủ giá cho MỌI mã có số
                # in trong các mục đích — chỉ bằng fetch_pm_prices
                # (NGUỒN DUY NHẤT ngoài giờ). Thiếu mã, updater con tự
                # fetch bằng fetch_prices (giá ĐÓNG CỬA) -> trộn 2
                # nguồn trong 1 lượt = AMD 3 nơi 3 số. Bổ sung tại đây.
                try:
                    _tgt = set(COMP_MAP) | set(COMP_MAP.values()) \
                        | set(LEV_MAP) | set(LEV_MAP.values()) \
                        | set(DAY_HOT_POOL) | {"LNT"}
                    for _sid in SYNC_SECS + ("sec-tinhhoa",):
                        _bb = _sec_bounds(h, _sid)
                        if _bb:
                            _sg = h[_bb[0]:_bb[1]]
                            _tgt |= set(re.findall(
                                r'data-(?:px|pct|achip|lchip|fchip)='
                                r'"([A-Z]{1,6})"', _sg))
                            _tgt |= set(re.findall(
                                r"<tr><td><b>([A-Z]{2,6})</b></td>",
                                _sg))
                    _miss = [t for t in sorted(_tgt) if t not in _chip_px]
                    if _miss:
                        _chip_px.update(fetch_pm_prices(_miss))
                except Exception as _e2:
                    print(f"lite premarket: pm universe skip ({_e2})",
                          flush=True)
                h, _nh1 = update_hot_entries(h, _chip_px)
                h, _nh2 = update_tables(h, _chip_px)
                h, _nh3 = update_dash_prices(h, _chip_px)
                h, _nday = rebuild_daytrade(h, _chip_px)
                h, _nch = update_zone_chips(h, _chip_px)
                h, _nlv = update_leverage_signals(h, _chip_px)
                h, _nlp = update_leverage_pairs(h, _chip_px)
                h, _ncomp, _compc = update_companion_lines(h, _chip_px)
                h, _nuni = normalize_unified_blocks(h, _chip_px)
                h, _nfch = update_focus_chips(h, _chip_px)
                h, _nach = update_alert_chips(h, _chip_px)
                h, _ncln2 = clean_shark_layers(h)
                if _ncln2:
                    print(f"lite premarket: dọn lớp cá mập {', '.join(_ncln2)}",
                          flush=True)
                h, _nlt = update_ltalloc_signals(h, _chip_px)
                h, _nsync = sync_static_numbers(h, _chip_px)
                print(f"lite premarket: chips {_nch} bảng + {_nfch} FOCUS"
                      f" + {_nach} alert + daytrade {_nday} khối"
                      f" + sync {_nsync} chỗ", flush=True)
        except Exception as _e:
            print(f"lite premarket: chips skip ({_e})", flush=True)
        try:
            _allpx = {}
            for _d in (_chip_px, _pm, _spm):
                try:
                    _allpx.update(_d)
                except Exception:
                    pass
            write_prices_cache(a.repo_dir, _allpx)
        except Exception:
            pass
        h = bull_bear_update(h, a.repo_dir)
        h = render_regime_strip(h, a.repo_dir)
        h = ensure_compact_css(h)
        h = board_compact(h)
        h = ensure_block_footers(h)
        h = ensure_lang_toggle(h)
        h = ensure_share_gate(h)
        h = ensure_ws_live(ensure_yahoo_live(h))
        h = bump_badge(h, "premarket — Bull & Bear theo futures")
        # CỔNG DÒNG XE (6/11): nhánh lite cũng compact SAU companion —
        # cùng cổng cuối như nhánh chính, fail-soft theo giá premarket.
        try:
            if _chip_px:
                h = vehicle_gate(h, _chip_px, "lite")
        except Exception as _ge:
            print(f"lite premarket: vehicle gate skip ({_ge})",
                  file=sys.stderr)
        # TỰ CHỮA 23/11: cùng pass board_fix_2311 như nhánh chính (xem cuối
        # main) — giữ sec-ai36/sec-dram đúng ở cả lượt lite, fail-soft.
        try:
            import sys as _sys2311
            _bd2311 = os.path.dirname(os.path.abspath(__file__))
            if _bd2311 not in _sys2311.path:
                _sys2311.path.insert(0, _bd2311)
            import board_fix_2311 as _bf2311
            h = _bf2311.fix_all(h, _chip_px)
        except Exception as _e2311:
            print(f"lite: board_fix_2311 skip ({_e2311})",
                  file=sys.stderr)
        h, _ag = assembly_gates(h, _chip_px, a.repo_dir)
        if (_ag["news_dropped"] or _ag["news_dedup"]
                or _ag["urgent_dropped"] or _ag["hot_dropped"]
                or _ag["ual_home"]):
            print(f"lite premarket: assembly {_ag}", flush=True)
        h = strip_pin_gate(h)
        ok, why = validate(h)
        if not ok:
            print(f"VALIDATE FAIL: {why}", file=sys.stderr)
            return 2
        h = boom_reapply(h)
        h = restyle_pills(h)
        h = ensure_sec_deflines(h)
        h = sync_dividend_live(h)
        h = convert_longterm_blocks(h)
        h = _sync_modern_extras(h)
        h = dash_top_merge(h)
        h = _earnings_guard_apply(h)
        # GHI QUA CỔNG DUY NHẤT board_io: flock + version guard + ghi
        # nguyên tử + stamp trong lock. STALE -> bỏ lượt, không ghi đè
        # bản mới (lượt cron 5 phút sau chạy lại từ bản mới).
        okw, _vres = board_io.write_canon(h, _base_version)
        if not okw:
            print(f"BOARD WRITE FAIL (lite): {_vres}", file=sys.stderr)
            return 4
        publish_yahoo_live()
        res = git_push(a.repo_dir,
                       f"refresh {now_pt().strftime('%d/%m %H:%M')} PT (lite premarket)")
        print(f"lite premarket: bull&bear + fear gauge tươi | git: {res}",
              flush=True)
        return 0 if res in ("pushed", "nothing-to-commit") else 3

    load_zones(a.repo_dir)

    tickers = discover_tickers(open(a.html, encoding="utf-8").read())
    print(f"quét thấy {len(tickers)} mã trên bảng", flush=True)
    print(f"lấy giá {len(tickers)} mã...", flush=True)
    prices, daylows, highs52 = fetch_prices(tickers)
    print(f"ok {len(prices)}/{len(tickers)}", flush=True)
    # Cache đỉnh 52w cho lượt lite premarket dùng (steelnet sống ngoài giờ).
    try:
        json.dump(highs52, open(os.path.join(a.repo_dir, "highs52_cache.json"), "w"))
    except Exception:
        pass
    if not prices:
        print("không lấy được giá nào — thoát", file=sys.stderr)
        return 1

    h = open(a.html, encoding="utf-8").read()
    _base_version = board_io.board_version(h)  # single-writer 1/12
    # CHẶN DẢI SOCIAL TÁI XUẤT (lệnh gỡ của Tom 10/11/2026, nhắc lại 11/11):
    # dải trắng mạng xã hội (Instagram/Threads/Facebook + @paulvu2211 +
    # @chandatravel) đã bị job plan-midday-check (bước 1f cũ) và các lượt
    # ghi đè từ bản chụp cũ đưa trở lại bảng 2 lần. Mọi lượt refresh tự gỡ
    # sạch nếu nó xuất hiện — chặn tái diễn ở cổng pipeline, không dọn tay.
    h, _nsoc = re.subn(
        r"<!-- SOCIAL-LAYER-START -->.*?<!-- SOCIAL-LAYER-END -->\n?", "",
        h, flags=re.S)
    if "socialstrip" in h:
        h, _nsoc2 = re.subn(r'<div class="socialstrip".*?</div>\n?', "",
                            h, flags=re.S)
        _nsoc += _nsoc2
    if _nsoc:
        print(f"  social strip: đã gỡ {_nsoc} khối theo lệnh Tom 10/11",
              flush=True)
    # NHÃN TARGET RIÊNG (luật HIGHLIGHT ĐỦ BỘ — Tom 11/11): khối ghi tay /
    # writer ngoài còn dùng mẫu cũ "Chốt $A→$B" (Target chìm trong chuỗi
    # Chốt, không nhãn riêng) → chuẩn hoá tại cổng: "Bán $A · Target $A→$B".
    # Chip do pipeline sinh ra đã mang mẫu mới từ _zone_chip_text nên lượt
    # này chỉ chạm phần ghi tay; chạy lại vô hại (không còn "Chốt $" khớp).
    h = re.sub(r"Chốt \$([\d.,]+)→\$([\d.,]+)",
               r"Bán $\1 · Target $\1→$\2", h)
    h = re.sub(r"Chốt \$([\d.,]+)(?![\d.,→])",
               r"Bán $\1 · Target $\1", h)
    # header ngày của cột giá theo đúng hôm nay (fix 14/10: kẹt "Giá 13/10")
    h = re.sub(r"<th>Giá \d{2}/\d{2}</th>",
               f"<th>Giá {now_pt().strftime('%d/%m')}</th>", h)
    h, n1 = update_hot_entries(h, prices)
    h, n2 = update_tables(h, prices)
    # Khuôn "<b>MÃ</b> — $X (Y%)" (sec-ltalloc/sec-lt9 — Tom lệnh giá real-time
    # trong từng ô LONG TERM 29/10): mã nào chưa có giá (vd SGOV không nằm ở
    # bảng/hot entries nào) thì fetch bổ sung, lỗi thì updater tự giữ nguyên.
    _dash_t = sorted(set(m.group(2) for m in DASH_PRICE_PAT.finditer(h)))
    _dash_missing = [t for t in _dash_t if t not in prices]
    if _dash_missing:
        try:
            _dx, _, _ = fetch_prices(_dash_missing)
            prices = {**prices, **_dx}
        except Exception as e:
            print(f"  ! dash prices extra: {e}", file=sys.stderr)
    h, n3 = update_dash_prices(h, prices)
    h, n4 = update_ltalloc_signals(h, prices)
    if n4:
        print(f"  ltalloc signals: {n4} ô cập nhật màu theo giá", flush=True)
    h, n5 = update_zone_chips(h, prices)
    h, nlv = update_leverage_signals(h, prices)
    h, ncomp, compc = update_companion_lines(h, prices)
    if n5:
        print(f"  zone chips: {n5} khung đầu hàng Sổ 1/2/3", flush=True)
    print(f"đã sửa {n1} hot entries, {n2} table cells, {n3} dash prices",
          flush=True)

    # NHỊP THỊ TRƯỜNG — xếp hạng lại mỗi lượt (mục focus #1)
    try:
        nhip_extra, nhip_lows, nhip_highs = fetch_prices(NHIP_EXTRA)
    except Exception as e:
        print(f"  ! nhip extra: {e}", file=sys.stderr)
        nhip_extra, nhip_lows = {}, {}
    # 💪 lấy % SPY để dò relative strength (mã khỏe hơn market)
    try:
        _mkt, _, _ = fetch_prices(["SPY"])
        spy_pc = _mkt.get("SPY", (0, 0))[1]
    except Exception:
        spy_pc = None
    h, nn = refresh_nhip(h, {**prices, **nhip_extra}, spy_pc)
    print(f"nhịp thị trường: {nn}", flush=True)

    # 🔄 ĐANG BOUNCE — Tom lệnh 15/10: market rebound phải bắt kịp signal.
    # Mã hồi ≥3% từ đáy ngày -> card riêng, không chờ vào vùng.
    h, nb = refresh_bounce(h, {**prices, **nhip_extra}, {**daylows, **nhip_lows},
                         a.repo_dir)
    print(f"bounce: {nb}", flush=True)

    # tự dọn mã trùng / chết — cho đúng Live
    h, cleaned = auto_cleanup(h, prices, tickers, a.repo_dir)
    if cleaned:
        print(f"tự dọn: {', '.join(cleaned)}", flush=True)

    # QUÉT MÃ CŨ KHÔNG ĐỦ ĐIỀU KIỆN — Tom lệnh 16/10: tự động xóa, không cần nhắc
    h, swept = sweep_stale_tickers(h, a.repo_dir)
    if swept:
        print(f"quét mã cũ: xóa {', '.join(swept)}", flush=True)
        # chạy lại auto_cleanup để xóa dòng của mã vừa bị loại
        h, cleaned2 = auto_cleanup(h, prices, tickers, a.repo_dir)
        if cleaned2:
            print(f"tự dọn: {', '.join(cleaned2)}", flush=True)

    # tự dọn TIN CŨ — Tom lệnh 15/10: tin cũ phải biến mất, xử tự động mỗi 5 phút
    h, n_pruned = prune_old_alerts(h)
    if n_pruned:
        print(f"dọn tin cũ: {n_pruned} tin", flush=True)

    # BẢN ĐỒ SECTOR — dòng tiền đi đâu, mỗi lượt
    try:
        sec_prices, _, _ = fetch_prices([etf for _, etf in SECTOR_CARDS])
    except Exception as e:
        print(f"  ! sector: {e}", file=sys.stderr)
        sec_prices = {}
    h, ns = refresh_sectors(h, sec_prices)
    print(f"bản đồ sector: {ns}", flush=True)

    tag = "giá"
    zone_events = None
    if a.mode in ("full", "close"):
        state_path = os.path.join(a.repo_dir, "zone_state.json")
        h, events = update_zone_badges(h, prices, state_path)
        # NOTE 21/10: ensure_zone_rows KHÔNG chạy ở đây nữa — nó chạy SAU steel_net_update
        # (cuối pipeline). Lý do: steel_net_update dựng lại lưới có thể RỚT mã đang IN
        # (vd STX vào vùng $695–720 thì discount chỉ còn -38.5% < ngưỡng 40%); ensure chạy
        # trước thấy dòng steelnet còn đó nên skip tạo dòng Sổ, rồi steelnet rớt mã →
        # mã IN mất dòng trên bảng (healthcheck NGUY HIỂM 06:50 21/10).
        zone_events = events
        if events:
            # 💎 VÙNG ƯU ĐÃI ĐẶC BIỆT — Tom 19/10 (~13:30): mã vào vùng + discount ≥40% + mồi tươi
            special = special_deal_set({**prices, **nhip_extra}, {**highs52, **nhip_highs})
            if special:
                print(f"💎 vùng ưu đãi đặc biệt: {sorted(special)}", flush=True)
            h = add_signals(h, events, special)
            h = add_dram_signals(h, events)
            tag = "tín hiệu vùng"
            print(f"tín hiệu vùng mới: {[(t, s) for t, _, s, _, _ in events]}", flush=True)

    # 💰 DÒNG TIỀN VÀO — Tom lệnh 15/10: script PRO bắt tiền thật ngay lập tức.
    # Quét vol spike trên toàn vũ trụ 115+ mã, chỉ mã đang có đà.
    all_px = {**prices, **nhip_extra}
    all_low = {**daylows, **nhip_lows}
    try:
        flows = detect_money_flow(all_px, all_low, a.repo_dir)
    except Exception as e:
        print(f"  ! money flow: {e}", file=sys.stderr)
        flows = []
    print(f"dòng tiền: {', '.join(f'{t} {r}x' for t, r, *_ in flows[:5]) or 'chưa có vol spike'}",
          flush=True)

    # 📡 RADAR WATCHLIST — Tom lệnh 15/10: signal chậm = đu đỉnh. Radar 3 phút
    # chỉ quét mã đang yếu (đỏ ≥3%) để bắt tier SỚM (+1.5% từ đáy), không chờ xác nhận.
    try:
        watch = [t for t, (px, pc) in all_px.items() if pc <= -3.0][:25]
        json.dump({"date": now_pt().strftime("%Y-%m-%d"),
                   "time": now_pt().isoformat(), "tickers": watch},
                  open(os.path.join(a.repo_dir, "radar_watchlist.json"), "w"))
    except Exception as e:
        print(f"  ! radar watchlist: {e}", file=sys.stderr)

    # 😱→🛒 CAPITULATION — Tom lệnh 15/10 (Buffett): hoảng loạn + tay to đỡ = lúc gom hàng
    try:
        caps = detect_capitulation(all_px, all_low, a.repo_dir)
    except Exception as e:
        print(f"  ! capitulation: {e}", file=sys.stderr)
        caps = []
    print(f"capitulation: {', '.join(f'{t} {r}x' for t, _, r, _, _ in caps) or 'chưa có'}",
          flush=True)

    # 🔄 ĐẢO CHIỀU XÁC NHẬN — Tom lệnh 15/10: lỡ chuyến đò sáng, từ giờ canh bắt đáy
    try:
        revs = detect_reversal(all_px, all_low, a.repo_dir)
    except Exception as e:
        print(f"  ! reversal: {e}", file=sys.stderr)
        revs = []
    print(f"đảo chiều: {', '.join(f'{t} +{b:.1f}%' for t, _, b, _, _, _ in revs) or 'chưa có'}",
          flush=True)
    if revs or caps:
        # 🔕 ÍT CHUÔNG — CHẮC TAY (Tom chốt 12/12/2026, hiệu lực T2 14/12):
        # trong 🔴, 🎯 BOTTOM SIGNAL (chuông chat) chỉ còn mã CHẤT LƯỢNG có
        # vùng duyệt đang trong/sát vùng (capitulation/reversal đủ chuẩn
        # loại 2). Mã ngoài vùng/chưa có vùng: vẫn lên bảng, in BOARD-ONLY,
        # KHÔNG gắn cờ báo chat. Ngoài 🔴 giữ nguyên.
        _chat, _board = [], []
        try:
            import bell_gate as _bg
            _red = _bg.regime(a.repo_dir) == "RED"
            _zones_bg = _bg.load_zones(a.repo_dir) if _red else {}
        except Exception:
            _red, _zones_bg = False, {}
        for _t, *_rest in revs:
            _px = _rest[3] if len(_rest) > 3 else None
            if not _red or (_px and _bg.quality_in_zone(_t, _px, _zones_bg)):
                _chat.append(_t)
            else:
                _board.append(_t)
        for _t, *_rest in caps:
            _px = _rest[3] if len(_rest) > 3 else None
            if not _red or (_px and _bg.quality_in_zone(_t, _px, _zones_bg)):
                _chat.append(_t)
            else:
                _board.append(_t)
        if _board:
            print(f"🎯 BOTTOM BOARD-ONLY (🔴 ít chuông — KHÔNG nhắn chat): {_board}",
                  flush=True)
        if _chat:
            print(f"🎯 BOTTOM SIGNAL: {_chat} — báo chat Tom ngay",
                  flush=True)

    # 😨 VIX FEAR GAUGE — thước đo nỗi sợ market
    h = ensure_gate_css(h)  # CSS chớp nháy cổng săn (idempotent)
    h, nvix, vix_num = fear_gauge(h)
    # 🧭 FEAR & GREED GAUGE — Tom 19/10 (Chiến lược sống còn): cổng săn cùng VIX
    h, nfg = fear_greed_gauge(h, vix_num, a.repo_dir)
    h, nsancm = sancam_update(h)
    print(f"fear gauge: {nvix} | {nfg}", flush=True)

    # 🏷️ HÀNG GIẢM GIÁ — shopping list lúc hoảng loạn (discount vs đỉnh 52w)
    h, nd = discount_card(h, prices, {**highs52, **nhip_highs})
    print(f"hàng giảm giá: {nd}", flush=True)

    # 🕸️ LƯỚI THÉP — Tom lệnh 19/10 (~12:40): mã đạt chuẩn onsale 40–95% TỰ ĐỘNG vào lưới
    h, nsteel = steel_net_update(h, {**prices, **nhip_extra}, {**highs52, **nhip_highs})
    print(f"lưới thép: {nsteel}", flush=True)

    # 🕸️ LƯỚI THÉP (bổ sung dòng còn thiếu) — CHẠY SAU steel_net_update (fix 21/10, xem NOTE ở trên):
    # mã IN/BROKEN mà steelnet vừa rớt (vd STX vào vùng nên discount <40%), hoặc chưa có
    # dòng ở bất kỳ đâu → tự tạo dòng ở mục Sổ đúng book. VÁ 09/11: "đã có dòng"
    # soi TRONG ĐÚNG MỤC SỔ — dòng ở steelnet/etf KHÔNG còn đè mất dòng Sổ (vụ URA).
    if a.mode in ("full", "close"):
        h = ensure_zone_rows(h, prices, os.path.join(a.repo_dir, "zone_state.json"))

    # 🦈 CÁ MẬP GOM THẦM — Tom lệnh 20/10: focus 5 mã có bằng chứng gom âm thầm (dòng tiền lớn)
    h, nfoc = shark_focus_update(h, {**prices, **nhip_extra})
    print(f"shark focus: {nfoc}", flush=True)

    # 🚨 TÍN HIỆU KHẨN — Tom lệnh 15/10: chớp nháy khẩn cho mọi người kiếm tiền
    # PRO: quét toàn vũ trụ (không chỉ 51 mã bảng) + tầng BOUNCE MẠNH + DÒNG TIỀN + CAPITULATION + ĐẢO CHIỀU
    # 🧭 LUẬT CHẾ ĐỘ — tính đèn từ nến ngày hoàn tất TRƯỚC khâu tín hiệu khẩn:
    # 🔴 PHÒNG THỦ thì refresh_urgent tự tắt toàn bộ alert mua mới.
    _regime_st = compute_regime(a.repo_dir)
    _regime = _regime_st.get("regime") if isinstance(_regime_st, dict) else None
    print(f"chế độ thị trường: {_regime_st.get('label') if isinstance(_regime_st, dict) else '?'}",
          flush=True)
    load_trust(a.repo_dir)  # 🎓 điểm tin cậy 30 ngày cho alert khẩn
    h, nu = refresh_urgent(h, all_px, all_low, zone_events, a.repo_dir, flows, caps, revs,
                           regime=_regime)
    print(f"tín hiệu khẩn: {nu}", flush=True)

    # 🔥 CÒI REBOUND TOÀN MARKET — Tom lệnh 15/10: bounce lan rộng + đa số sector
    # xanh thì báo KHẨN ngay, không chờ ai nhắc. Quét toàn vũ trụ 115+ mã.
    h, nbr = broad_rebound_klaxon(h, {**prices, **nhip_extra},
                                  {**daylows, **nhip_lows}, sec_prices, a.repo_dir)
    print(f"còi rebound rộng: {nbr}", flush=True)

    # mỗi mã một vị trong mục tín hiệu vùng + mã nóng (giữ cái mới nhất) —
    # chạy SAU khi chèn tín hiệu mới để trùng trong cùng lượt cũng biến mất
    h, c1 = dedup_section_alerts(h, "🚨 TÍN HIỆU VÙNG")
    h, c2 = dedup_section_alerts(h, "🔥 MÃ NÓNG")
    h, c3 = dedup_urgentbox(h)
    # Tom bắt lỗi 30/10: cùng mã lặp 2–3 lần trong swing/daytrade/dram —
    # mỗi mã chỉ giữ alert MỚI NHẤT trong các mục tín hiệu này.
    _cd = []
    for _sec in ("sec-swing", "sec-daytrade", "sec-dram"):
        h, _cx = dedup_alert_section(h, _sec)
        _cd += [f"{t}@{_sec}" for t in _cx]
    if c1 or c2 or c3 or _cd:
        print(f"tự dọn trùng: {', '.join(c1 + c2 + c3 + _cd)}", flush=True)

    # 🔥 HOT FEED TĨNH — dựng sẵn nội dung #hotFeed để trang riêng cũng có
    # mã (JS buildHotFeed chỉ chạy trên bảng chính). Chạy sau dedup để
    # nguồn alert đã sạch trùng.
    h, nhf = build_hot_feed(h, prices)
    print(f"hot feed tĩnh: {nhf}", flush=True)
    h, nls = build_live_strip(h, prices)
    print(f"live strip tĩnh: {nls}", flush=True)

    # 🎯 GẮN VÙNG GIÁ + TP vào alert khẩn — Tom góp ý 15/10 (~13:00):
    # HOT feed clone alert nên tự có dòng Chốt/Cắt theo.
    h = attach_zone_tp(h)

    # 🦈 CÁ MẬP x3 — Tom duyệt 15/10 tối: ĐÃ VỀ ĐIỂM CHỜ + Sóng thứ mấy + Cá mập của ngày
    h, nwait = mark_back_to_wait(h, all_px, a.repo_dir)
    print(f"về điểm chờ: {nwait}", flush=True)
    h, nwave = mark_wave_count(h, a.repo_dir)
    print(f"sóng: {nwave}", flush=True)
    h, ntop = shark_of_day(h, a.repo_dir)
    print(f"cá mập của ngày: {ntop}", flush=True)

    if a.mode == "close":
        h = close_headers(h)
        tag = "chốt phiên"
        print("đã đổi header sang đóng cửa", flush=True)

    # còi báo động market — chạy mọi mode, không chờ ai nhắc
    h, regime = market_klaxon(h, a.repo_dir)
    if regime:
        tag = "còi market"
        print(f"market klaxon: {regime}", flush=True)

    # ⚔️ BULL vs BEAR — dải verdict phe thắng, tự cập nhật mỗi lượt (Tom hỏi 21/10)
    h = bull_bear_update(h, a.repo_dir)
    print("bull vs bear: đã cập nhật dải verdict", flush=True)

    # 🧭 Dải đèn CHẾ ĐỘ — nằm ngay dưới Bull & Bear (Luật Chế Độ 23/10)
    h = render_regime_strip(h, a.repo_dir)

    # DAYTRADE dựng lại từ giá hiện tại TRƯỚC chặng 2 để companion/
    # alert-chip gắn tiếp lên khối mới (Tom lệnh 04/11: mâm daytrade
    # phải đầy đủ ~18–22 khối, số từ nguồn duy nhất của lượt).
    h, _nday = rebuild_daytrade(h, {**prices, **nhip_extra})
    if _nday:
        print(f"  daytrade: dựng lại {_nday} khối mã nóng", flush=True)

    # KHUNG ĐẦU KHỐI chặng 2 (Tom 30/10) — chạy LẠI cuối pipeline để phủ
    # lưới thép vừa dựng lại + ETF16 + dòng Sổ ensure vừa thêm + FOCUS.
    h, nch2 = update_zone_chips(h, {**prices, **nhip_extra})
    h, nlv2 = update_leverage_signals(h, {**prices, **nhip_extra})
    h, npr = update_leverage_pairs(h, {**prices, **nhip_extra})
    print(f"  leverage pairs: {npr} khối cặp mã gốc + xe", flush=True)
    h, ncomp2, compc2 = update_companion_lines(h, {**prices, **nhip_extra})
    h, _nuni2 = normalize_unified_blocks(h, {**prices, **nhip_extra})
    h, nfch = update_focus_chips(h, {**prices, **nhip_extra})
    h, nach = update_alert_chips(h, {**prices, **nhip_extra})
    h, _ncln = clean_shark_layers(h)
    if _ncln:
        print(f"  dọn lớp cá mập: {', '.join(_ncln)}", flush=True)
    print(f"  zone chips chặng 2: {nch2} bảng + {nfch} FOCUS + {nach} alert",
          flush=True)
    print(f"  companion xe x2: {ncomp2} dòng {compc2}", flush=True)

    # ĐỒNG BỘ SỐ TĨNH — pass cuối: mọi số in còn sót trong các mục
    # đích tính lại từ cùng bộ giá của lượt + zones.json (04/11).
    h, _nsync = sync_static_numbers(h, {**prices, **nhip_extra})
    print(f"  đồng bộ số tĩnh: {_nsync} chỗ sửa", flush=True)

    h = ensure_compact_css(h)
    h = board_compact(h)
    h = ensure_block_footers(h)
    h = ensure_lang_toggle(h)
    h = ensure_share_gate(h)
    h = ensure_ws_live(ensure_yahoo_live(h))
    write_prices_cache(a.repo_dir, {**prices, **nhip_extra})
    h = bump_badge(h, tag)
    # CHỐNG GHI ĐÈ RACE (Tom 2/11 — 2 lần clobber trong 1 buổi sáng):
    # lượt này đọc file từ đầu lượt; nếu giữa chừng có writer khác (crypto/
    # ltalloc) khôi phục section mà lượt này không sở hữu, bản ghi cuối sẽ
    # xóa sạch công khôi phục đó. Trước khi ghi: đọc lại file TƯƠI, giữ lại
    # section đầy đủ hơn cho sec-crypto (khối coin) và sec-ltalloc (hàng quỹ).
    h = merge_fresh_sections(h, a.html)
    # CỔNG DÒNG XE (6/11): đo + tự chữa dòng xe trên output CUỐI —
    # pass cuối cùng trước validate/ghi file, sau mọi pass khác.
    h = vehicle_gate(h, {**prices, **nhip_extra}, a.mode)
    # NHÃN TARGET RIÊNG — CHỐT CUỐI (luật HIGHLIGHT ĐỦ BỘ, Tom 11/11):
    # các generator chạy SAU điểm chuẩn hoá đầu main() (ensure_zone_rows,
    # dải xe dịch, leverage, ltalloc...) vẫn phát mẫu cũ "Chốt $A→$B" —
    # chuẩn hoá lần nữa trên output cuối để MỌI dải đều có nhãn Bán +
    # Target riêng. Idempotent: mẫu mới không còn "Chốt $" để khớp.
    h = re.sub(r"Chốt \$([\d.,]+)→\$([\d.,]+)",
               r"Bán $\1 · Target $\1→$\2", h)
    h = re.sub(r"Chốt \$([\d.,]+)(?![\d.,→])",
               r"Bán $\1 · Target $\1", h)
    # TỰ CHỮA 23/11 (audit toàn bảng — lệnh Tom "chỗ nào sai sửa hết"):
    # sec-ai36 giá tĩnh slide 09/11 + mã _excluded còn sót dòng giao dịch;
    # sec-dram bị các pass dọn dẹp ăn hết hàng mà không writer nào dựng lại.
    # board_fix_2311 chạy CUỐI pipeline (sau auto_cleanup + mọi pass giá),
    # fail-soft, chỉ sửa đúng 2 mục đó.
    try:
        import sys as _sys2311
        _bd2311 = os.path.dirname(os.path.abspath(__file__))
        if _bd2311 not in _sys2311.path:
            _sys2311.path.insert(0, _bd2311)
        import board_fix_2311 as _bf2311
        h = _bf2311.fix_all(h, {**prices, **nhip_extra})
    except Exception as _e2311:
        print(f"  board_fix_2311 skip ({_e2311})", file=sys.stderr)
    h, _ag = assembly_gates(h, {**prices, **nhip_extra}, a.repo_dir)
    if (_ag["news_dropped"] or _ag["news_dedup"]
            or _ag["urgent_dropped"] or _ag["hot_dropped"]
            or _ag["ual_home"] or _ag["missing_titled"]):
        print(f"assembly: {_ag}", flush=True)
    h = strip_pin_gate(h)
    ok, why = validate(h)
    if not ok:
        print(f"VALIDATE FAIL: {why}", file=sys.stderr)
        return 2

    # đóng dấu version để bảng tự phát hiện bản mới (fix kẹt cache — Tom 15/10)
    h = boom_reapply(h)
    h = restyle_pills(h)
    h = ensure_sec_deflines(h)
    h = sync_dividend_live(h)
    # BẢNG SỔ 1 -> KHỐI (09/12 12:50): chuyển sec-longterm khỏi dạng
    # bảng TRƯỚC lớp phủ khuôn chung để khối mới nhận volume ngay.
    h = convert_longterm_blocks(h)
    # KHUÔN CHUNG (09/12 12:09): gắn thanh vị trí + thanh volume VÀNG
    # cho các mục builder riêng còn thiếu (Daytrade · Swing · Đặc Biệt
    # · HOT · Sắp Bùng Nổ · Bùng Nổ · Crypto · Báu Vật).
    h = _sync_modern_extras(h)
    h = dash_top_merge(h)
    h = _earnings_guard_apply(h)
    # GHI QUA CỔNG DUY NHẤT board_io (xem chú thích nhánh lite).
    okw, _vres = board_io.write_canon(h, _base_version)
    if not okw:
        print(f"BOARD WRITE FAIL: {_vres}", file=sys.stderr)
        return 4

    msg = f"refresh {now_pt().strftime('%d/%m %H:%M')} PT ({tag})"
    publish_yahoo_live()
    res = git_push(a.repo_dir, msg)
    print("git:", res, flush=True)
    return 0 if res in ("pushed", "nothing-to-commit") else 3


if __name__ == "__main__":
    sys.exit(main())
