#!/usr/bin/env python3
"""⚡ LIVE 24H — dải giá chạy tươi cho mã giao dịch 24h (Tom lệnh 26/11/2026 ~21:24 PT).

Ý của Tom: mã nào giao dịch 24h (futures, dầu, vàng, crypto) thì giá trên bảng
phải CHẠY TƯƠI liên tục; mã nào sàn đóng thì đứng yên ở giá đóng cửa — và phải
NÓI RÕ đang đứng yên từ lúc nào. Script này render 1 strip riêng giữa 2 marker
<!-- LIVE24-START --> / <!-- LIVE24-END --> ngay trước sec-asia, server-render
mỗi lượt chạy (không JS client fetch; bảng tự reload theo version.json).

Nguồn: Yahoo chart API.
- Giá hiện tại = meta regularMarketPrice + regularMarketTime của CHÍNH mã đó
  (range=1d&interval=1m&includePrePost=true).
- % ngày = so với close của nến NGÀY gần nhất ĐÃ HOÀN TẤT (nến ngày range=5d:
  nếu nến cuối là nến của phiên hiện tại thì lấy close[-2], không thì close[-1]).
  TUYỆT ĐỐI không dùng meta chartPreviousClose (bài học 19/10: meta stale cả dấu).
- Độ tươi: tick cuối cách hiện tại >20 phút → chip ghi "⏸ đứng yên từ HH:MM PT".
  Không bao giờ in giá mà không có mốc giờ tick.

Ghi an toàn (theo bài học AGENTS.md):
- Chờ writer khác (quick_refresh/breaking_bar/yahoo_news/crypto_update/
  ltalloc_update/deploy) chạy xong mới ghi — chống race read-modify-write.
- Assert KHÔNG còn mã PIN gate trong canon (Tom đã lệnh gỡ hẳn 19/11 + 1/12; còn sót → DỪNG, báo rõ, không ghi).
- Mọi lần ghi đi qua board_io.write_canon (cổng ghi duy nhất, job
  single-writer 1/12): flock + version guard, ghi nguyên tử cả canon lẫn
  repo index.html; STALE -> đọc lại bản mới, áp lại (tối đa 3 lần).
- Deploy CHỈ qua deploy.py (git push đã chết). Verify LIVE: cặp
  meta==version.json khớp + marker LIVE24 trên live = 1.
- No-change (giá + % + giờ tick + trạng thái tươi/đứng yên giống hệt lượt
  trước) → thoát im lặng, không ghi/deploy, không commit thừa.

Output: "LIVE24 OK version=<v> ..." | "LIVE24 no-change" | "LIVE24 FAIL ...".
"""
import concurrent.futures
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_io  # noqa: E402  (cong ghi duy nhat, job single-writer 1/12)

REPO = os.path.dirname(os.path.abspath(__file__))
REPO_HTML = os.path.join(REPO, "index.html")
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")
STATE = os.path.join(REPO, "live24_state.json")
LIVE_BASE = "https://kevinsea9-dev.github.io/bang-market-live"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
PT = datetime.timezone(datetime.timedelta(hours=-8))  # PST (bảng chạy giờ PT)
ET = datetime.timezone(datetime.timedelta(hours=-5))  # EST cho nến ngày CME
STALE_MIN = 20

# (symbol, nhãn hiển thị, tiền tố $, múi giờ xác định "ngày" của nến ngày)
SYMBOLS = [
    ("ES=F",    "ES",       "",  ET),
    ("NQ=F",    "NQ",       "",  ET),
    ("YM=F",    "DOW FUT",  "",  ET),
    ("CL=F",    "WTI",      "$", ET),
    # BZ=F (Brent Yahoo) BỎ khỏi strip 26/11: feed Yahoo là HĐ kỳ tháng 2, lệch
    # ~$3 so với front-month Reuters $96,19 đang in ở mục Á → 2 số Brent trên
    # cùng bảng. Brent chuẩn sống ở sec-asia (Reuters); strip chỉ giữ WTI.
    ("GC=F",    "VÀNG",     "$", ET),
    ("BTC-USD", "BTC",      "$", datetime.timezone.utc),
    ("ETH-USD", "ETH",      "$", datetime.timezone.utc),
]

WRITER_SCRIPTS = ("quick_refresh.py", "breaking_bar.py", "yahoo_news.py",
                  "crypto_update.py", "ltalloc_update.py", "deploy.py",
                  "live24_update.py")


def writers_busy():
    """Có writer khác đang chạy không? Chỉ tính tiến trình python chạy đúng
    script writer; loại trừ chính tiến trình này + tiến trình cha (shell bọc)."""
    try:
        out = subprocess.run(["ps", "-eo", "pid,ppid,comm,args"],
                             capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return False
    skip = {str(os.getpid()), str(os.getppid())}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4 or parts[0] in skip:
            continue
        comm, args = parts[2], parts[3]
        # Chỉ tính khi comm THẬT là python — tránh vỏ bash -c "sleep ...;
        # python3 breaking_bar.py" (script chưa chạy nhưng chuỗi đã có trong
        # args của bash, gây busy giả suốt 13 phút — bắt được ở lượt test đầu).
        if not comm.startswith("python"):
            continue
        if any(s in args for s in WRITER_SCRIPTS):
            return True
    return False


def fetch_json(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_symbol(sym, day_tz):
    """Trả dict(price, tick_ts, prev_close) hoặc raise."""
    q = urllib.parse.quote(sym, safe="")
    meta_url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{q}"
                "?range=1d&interval=1m&includePrePost=true")
    d = fetch_json(meta_url)
    res = d["chart"]["result"][0]
    meta = res["meta"]
    price = meta.get("regularMarketPrice")
    tick = meta.get("regularMarketTime")
    if price is None or tick is None:
        raise ValueError(f"{sym}: meta thiếu price/time")
    day_url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{q}"
               "?range=5d&interval=1d")
    d2 = fetch_json(day_url)
    res2 = d2["chart"]["result"][0]
    stamps = res2.get("timestamp") or []
    closes = res2["indicators"]["quote"][0]["close"]
    pairs = [(t, c) for t, c in zip(stamps, closes) if c is not None]
    if len(pairs) < 2:
        raise ValueError(f"{sym}: không đủ nến ngày")
    # Nến ngày cuối thuộc phiên hiện tại (ngày của nó >= hôm nay theo tz sàn)
    # → nến hoàn tất gần nhất là nến áp chót; ngược lại là chính nến cuối.
    last_day = datetime.datetime.fromtimestamp(pairs[-1][0], day_tz).date()
    today = datetime.datetime.now(day_tz).date()
    prev = pairs[-2][1] if last_day >= today else pairs[-1][1]
    return {"price": float(price), "tick": int(tick), "prev": float(prev)}


def fmt_num(x, dec=2):
    """Định dạng kiểu bảng: 7.327,25 / 50.777 / 85,85."""
    s = f"{x:,.{dec}f}"  # 7,327.25
    s = s.replace(",", " ").replace(".", ",").replace(" ", ".")
    return s


def fmt_pct(p):
    sign = "+" if p >= 0 else "−"
    return f"{sign}{fmt_num(abs(p))}%"


def build_strip(data, now_pt):
    chips = []
    for sym, label, cur, _tz in SYMBOLS:
        d = data[sym]
        pct = (d["price"] / d["prev"] - 1.0) * 100.0
        tick_pt = datetime.datetime.fromtimestamp(d["tick"], PT)
        age_min = (time.time() - d["tick"]) / 60.0
        stale = age_min > STALE_MIN
        cls = "" if stale else (" up" if pct >= 0 else " dn")
        price_s = cur + fmt_num(d["price"], 0 if d["price"] >= 10000 else 2)
        if stale:
            sub = (f"<span>⏸ đứng yên</span><br>"
                   f"<span class=\"mkt-chg\">từ {tick_pt.strftime('%H:%M')} PT</span>")
        else:
            sub = (f"<span>{fmt_pct(pct)}</span><br>"
                   f"<span class=\"mkt-chg\">{tick_pt.strftime('%H:%M')} PT</span>")
        chips.append(
            f"<div class=\"mkt-cell{cls}\"><div class=\"mkt-sym\">{label}</div>"
            f"<div class=\"mkt-px\">{price_s}</div>"
            f"<div class=\"mkt-sub\">{sub}</div></div>")
    head = (f"<div style=\"font-size:11px;color:#8fa3c8;margin:1px 2px 3px\">"
            f"⚡ LIVE 24H — cập nhật {now_pt.strftime('%H:%M')} PT · "
            f"mã chạy 24h chạy tươi, sàn nghỉ thì đứng yên (có ghi giờ tick)</div>")
    strip = ("<!-- LIVE24-START -->\n"
             f"<div class=\"live24\">{head}"
             f"<div class=\"mktstrip\" id=\"live24Strip\">{''.join(chips)}</div></div>\n"
             "<!-- LIVE24-END -->")
    return strip


def signature(data):
    """Chữ ký no-change theo đúng lệnh: giá + % (làm tròn 2 số lẻ). Cộng thêm
    cờ đứng yên — để khoảnh khắc feed đóng băng >20 phút vẫn có đúng 1 lượt
    ghi chuyển chip sang trạng thái '⏸ đứng yên', sau đó im lặng hẳn."""
    sig = {}
    now = time.time()
    for sym, _label, _cur, _tz in SYMBOLS:
        d = data[sym]
        pct = (d["price"] / d["prev"] - 1.0) * 100.0
        stale = (now - d["tick"]) / 60.0 > STALE_MIN
        sig[sym] = [round(d["price"], 2), round(pct, 2), stale]
    return sig


WRITER_WAIT_BUDGET = 120  # 04/12: trần chờ writer — wrapper cron nay giết ở
# 480s (Tom duyệt 6/12/2026, nâng từ 280s vì deploy con cần tới 420s);
# fetch hết ~10–30s nên chờ tối đa 120s vẫn còn dư để in FAIL rõ ràng
# trước khi bị giết (bản 300s của 26/11 làm lượt chạy bị giết im lặng,
# không output — parent không phân biệt được kẹt writer hay chết máy).


def wait_writers_quiet(max_wait=WRITER_WAIT_BUDGET):  # 26/11: từng nâng
    # 150→300s vì deploy.py cooldown 2–5 phút; 04/12 hạ về ngân sách 120s
    # theo trần wrapper ở trên — thà FAIL rõ ràng rồi lượt sau thử lại.
    waited = 0
    while writers_busy() and waited < max_wait:
        time.sleep(5)
        waited += 5
    return not writers_busy()


def splice(h, strip):
    a = h.find("<!-- LIVE24-START -->")
    b = h.find("<!-- LIVE24-END -->")
    if a >= 0 and b > a:
        return h[:a] + strip + h[b + len("<!-- LIVE24-END -->"):]
    anchor = '<div class="sec" id="sec-club">'
    i = h.find(anchor)
    assert i >= 0, "không tìm thấy anchor sec-club trong canon"
    return h[:i] + strip + "\n" + h[i:]


def verify_live(version, expect_snippets):
    """Poll live: cặp meta==version.json + marker LIVE24 = 1 + số trong strip."""
    for _ in range(24):  # ~120s
        try:
            vj = fetch_json(LIVE_BASE + "/version.json?x=" + str(int(time.time())))
            html = urllib.request.urlopen(
                urllib.request.Request(LIVE_BASE + "/index.html?x=" + str(int(time.time())),
                                       headers=UA), timeout=20).read().decode("utf-8", "replace")
            import re
            m = re.search(r'board-v" content="([0-9]+)"', html)
            meta = m.group(1) if m else None
            if (vj.get("v") == version and meta == version
                    and html.count("<!-- LIVE24-START -->") == 1
                    and all(s in html for s in expect_snippets)):
                return True
        except Exception:
            pass
        time.sleep(5)
    return False


def main():
    now = time.time()
    now_pt = datetime.datetime.fromtimestamp(now, PT)
    data = {}
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_symbol, sym, tz): sym for sym, _l, _c, tz in SYMBOLS}
        for f in concurrent.futures.as_completed(futs):
            sym = futs[f]
            try:
                data[sym] = f.result()
            except Exception as e:
                errors.append(f"{sym}: {e}")
    if errors or len(data) != len(SYMBOLS):
        print("LIVE24 FAIL fetch: " + "; ".join(errors))
        return 1

    sig = signature(data)
    try:
        old_sig = json.load(open(STATE))
    except Exception:
        old_sig = None
    if old_sig == sig:
        print("LIVE24 no-change")
        return 0

    if not wait_writers_quiet():
        print(f"LIVE24 FAIL writer-busy: writer khác chạy quá "
              f"{WRITER_WAIT_BUDGET}s, lượt sau thử lại")
        return 1

    strip = build_strip(data, now_pt)
    v = None
    for attempt in range(3):
        h, base_version = board_io.read_canon_guarded(CANON)
        assert "BOARD_PIN" not in h, \
            "PIN GATE còn sót trong canon (Tom đã lệnh gỡ hẳn) — DỪNG, không ghi"
        h_new = splice(h, strip)
        assert h_new.count("<!-- LIVE24-START -->") == 1, "LIVE24 marker != 1 sau splice"
        assert h_new.count('id="sec-club"') == 1, "sec-club != 1 sau splice"
        # Cổng ghi duy nhất (job single-writer 1/12): lock + version guard
        # nằm trong board_io.write_canon; STALE -> đọc lại bản mới nhất
        # rồi áp lại thay đổi (tối đa 3 lần), KHÔNG ghi đè bản mới.
        ok, res = board_io.write_canon(h_new, base_version)
        if ok:
            v = res
            break
        print(f"  LIVE24 write attempt {attempt + 1}/3 thất bại: {res}")
    else:
        print("LIVE24 FAIL race: canon đổi liên tục 3 lần / cổng ghi từ chối, "
              "lượt sau thử lại")
        return 1

    r = subprocess.run([sys.executable, os.path.join(REPO, "deploy.py")],
                       capture_output=True, text=True, timeout=420)
    tail = (r.stdout.strip().splitlines() or [""])[-1]
    print(f"  deploy exit={r.returncode} | {tail}")
    snippets = []
    for sym, label, cur, _tz in SYMBOLS:
        d = data[sym]
        snippets.append(fmt_num(d["price"], 0 if d["price"] >= 10000 else 2))
    ok = verify_live(v, snippets)
    parts = []
    for sym, label, cur, _tz in SYMBOLS:
        d = data[sym]
        pct = (d["price"] / d["prev"] - 1.0) * 100.0
        tick_pt = datetime.datetime.fromtimestamp(d["tick"], PT)
        stale = (time.time() - d["tick"]) / 60.0 > STALE_MIN
        parts.append(f"{label} {cur}{fmt_num(d['price'], 0 if d['price'] >= 10000 else 2)} "
                     f"{fmt_pct(pct)} @{tick_pt.strftime('%H:%M')}PT"
                     f"{' STALE' if stale else ''}")
    if not ok:
        print(f"LIVE24 FAIL verify-live: đã stamp v={v} + deploy exit={r.returncode} "
              f"nhưng live chưa khớp trong 120s | " + " · ".join(parts))
        return 1
    # Chỉ ghi signature SAU KHI verify live thành công — ghi trước làm lượt sau
    # in no-change và không đẩy lại bản đã stamp nhưng chưa lên live (bẫy 7/12:
    # dải 24H kẹt 12:45 PT ~55 phút vì signature 13:25 đã ghi dù deploy kẹt).
    json.dump(sig, open(STATE, "w"))
    print(f"LIVE24 OK version={v} | " + " · ".join(parts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
