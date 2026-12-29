#!/usr/bin/env python3
"""GAP SCAN — Tom lệnh 15/10/2026: "tiền ngon nhất ở mở cửa + premarket, xanh hay đỏ đều ăn".
Hai lượt:
  --mode premarket (~06:00 PT): quét gap premarket -> alert 🔔 PREMARKET
  --mode open      (~06:32 PT): quét gap mở cửa + đà đầu phiên -> alert 🔔 MỞ CỬA
Ngưỡng: |gap| >= 2%. Chỉ chạy trong khung giờ của mode, ngoài khung thoát im lặng.
Alert prepend vào 🚨 TÍN HIỆU VÙNG (merge, không overwrite), dedup theo ngày+mã+mode.
🔕 ÍT CHUÔNG (Tom chốt 12/12/2026): trong 🔴 gap CHỈ lên bảng, KHÔNG chuông
chat (audit tuần 7–11/12: gap đúng 23,6%, bình quân −1,40% tới đóng).
"""
import argparse, json, os, re, sys, datetime
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
# 2026-11-02 FIX: PT từng hardcode UTC-7 (PDT) nên mùa đông (PST, UTC-8, DST
# kết thúc 1/11) đồng hồ script chạy nhanh hơn giờ PT thật 1 tiếng và lượt
# premarket 06:00 PT luôn bị loại là "ngoài khung". Dùng ZoneInfo để tự
# đổi PDT/PST theo mùa.
try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo("America/Los_Angeles")
except Exception:
    PT = datetime.timezone(datetime.timedelta(hours=-8))
GAP_MIN = 2.0


def now_pt():
    return datetime.datetime.now(datetime.timezone.utc).astimezone(PT)


def discover_tickers(h):
    found = re.findall(r"<tr><td><b>([A-Z]{2,5})</b></td>", h)
    # vũ trụ mở rộng (đồng bộ với NHIP_EXTRA của quick_refresh.py) —
    # Tom 15/10: miss CRM/AAP/TGTX/WMT/TGT vì chỉ quét mã trên bảng
    extra = ["SKHY", "SMMT", "AMAT", "WDC",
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
    # 30/11/2026 (lệnh Tom 10:51 PT): đồng bộ vũ trụ WATCH-ONLY watch_extra.json
    # (~120 mã giám sát mở rộng) để gap scan cũng canh gap các mã này.
    try:
        _we = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "watch_extra.json")))
        _we_t = _we.get("tickers", []) if isinstance(_we, dict) else _we
        extra += [x for x in _we_t if isinstance(x, str) and x]
    except Exception:
        pass
    return sorted(set(found) | set(extra))


def fetch_candles(ticker):
    # 27/11/2026 (vá gốc vụ gap GIẢ 26/11 lặp lại 27/11): range=1d NEO VÀO PHIÊN
    # HOÀN TẤT gần nhất — sáng premarket sau ngày lễ nó trả nến THỨ TƯ 25/11,
    # script tưởng là premarket hôm nay → 8 gap GIẢ ≥9% (SNDK -24,4%...)
    # lên bảng. Dùng cửa sổ period như fetch_pm_prices/drift_watch: chỉ nến
    # từ 4 ngày trước tới nay, rồi lọc theo NGÀY trong scan().
    _now = datetime.datetime.now(datetime.timezone.utc)
    p1 = int((_now - datetime.timedelta(days=4)).timestamp())
    p2 = int((_now + datetime.timedelta(minutes=3)).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?interval=5m&period1={p1}&period2={p2}&includePrePost=true")
    try:
        req = Request(url, headers=UA)
        with urlopen(req, timeout=15) as r:
            d = json.load(r)["chart"]["result"][0]
        meta = d["meta"]
        # prev = đóng cửa phiên trước: lấy từ nến NGÀY gần nhất.
        # meta chartPreviousClose của Yahoo có lúc STALE (sáng 19/10 trả về giá thứ Năm
        # trong khi nến ngày đã có giá thứ Sáu → gap sai cả dấu). Chỉ dùng meta làm fallback.
        prev = 0.0
        prev_date = ""
        try:
            dreq = Request(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
                           "?interval=1d&range=5d", headers=UA)
            with urlopen(dreq, timeout=12) as dr:
                dd = json.load(dr)["chart"]["result"][0]
            dts = dd["timestamp"]
            dqr = dd["indicators"]["quote"][0]
            today_s = datetime.datetime.now(PT).strftime("%Y-%m-%d")
            # 23/10/2026: dcloses[-1] sau ~06:30 PT là nến HÔM NAY đang giao dịch (Yahoo đã
            # thêm nến ngày mới vào range=5d) → prev thành giá live, gap SAI CẢ DẤU
            # (MRNA báo +4.9% trong khi gap thật -2.9%). Luôn lấy nến hoàn tất gần nhất.
            for t_, c_ in zip(dts, dqr["close"]):
                if c_ is None:
                    continue
                ds = datetime.datetime.fromtimestamp(
                    t_, datetime.timezone.utc).astimezone(PT).strftime("%Y-%m-%d")
                if ds < today_s:
                    prev = float(c_)
                    prev_date = ds
        except Exception:
            pass
        ts = d["timestamp"]
        q = d["indicators"]["quote"][0]
        out = []
        for i, t in enumerate(ts):
            o, c = q["open"][i], q["close"][i]
            if o is None or c is None:
                continue
            lt = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).astimezone(PT)
            out.append((lt, float(o), float(c)))
        # 27/11/2026: nến ngày Yahoo THIẾU sau split (SNDK: hết 19/11,
        # closes[-1]=$94,39 tiền-split trong khi đóng thật 25/11 ~$73,48).
        # Dự phòng: đóng phiên thường gần nhất từ chính nến 5m. Nếu ngày của
        # prev-ngày KHÁC ngày của prev-5m → nến ngày stale, dùng prev-5m.
        today_s = datetime.datetime.now(PT).strftime("%Y-%m-%d")
        prev_1m = 0.0
        prev_1m_date = ""
        for lt, o, c in out:
            ds = lt.strftime("%Y-%m-%d")
            if ds < today_s and (lt.hour > 6 or (lt.hour == 6 and lt.minute >= 30)) \
                    and lt.hour < 13:
                prev_1m = c
                prev_1m_date = ds
        if prev_1m and prev_date and prev_1m_date and prev_date != prev_1m_date:
            prev = prev_1m
        elif not prev and prev_1m:
            prev = prev_1m
        if not prev:
            prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or 0)
        return ticker, prev, out
    except Exception as e:
        print(f"  ! {ticker}: {e}", file=sys.stderr)
        return ticker, 0, []


def split_adjust(prev, ref_px):
    """05/11/2026: SOXX/ITA tách 3:1 — Yahoo chưa điều chỉnh nến ngày cũ
    (prev 450.41 pre-split vs giá mở post-split ~143) nên gap -68% GIẢ lên
    cả bảng live + journal. Yahoo chart cũng không trả events split (null)
    và adjclose cũng chưa điều chỉnh, nên chỉ còn cách nhận diện bằng tỉ lệ:
    gap thô vượt ±40% VÀ tỉ lệ prev/giá khớp một tỉ lệ tách thường gặp
    (2/3/4/5/6/10/20, hoặc tách gộp 1/2..1/20) trong ±8% → chia prev theo
    tỉ lệ đó. Gap thật -68% trong 1 đêm ở mã thanh khoản gần như không xảy
    ra; tỉ lệ khớp số nguyên là dấu hiệu tách, không phải crash."""
    if not prev or not ref_px or ref_px <= 0:
        return prev
    g = (ref_px - prev) / prev
    if abs(g) <= 0.40:
        return prev
    ratio = prev / ref_px
    cands = [2, 3, 4, 5, 6, 10, 20, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10, 1 / 20]
    for r in cands:
        if abs(ratio - r) / r < 0.08:
            return prev / r
    return prev


def gap_pct(px, prev):
    return (px - prev) / prev * 100 if prev else 0.0


def scan(tickers, mode):
    """Trả về list dict gap."""
    rows = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        data = list(ex.map(fetch_candles, tickers))
    for t, prev, candles in data:
        if not prev or not candles:
            continue
        today_s = datetime.datetime.now(PT).strftime("%Y-%m-%d")
        if mode == "premarket":
            pm = [(lt, o, c) for lt, o, c in candles
                  if lt.strftime("%Y-%m-%d") == today_s
                  and (lt.hour < 6 or (lt.hour == 6 and lt.minute < 30))]
            if not pm:
                continue
            last_close = pm[-1][2]
            prev = split_adjust(prev, last_close)
            g = gap_pct(last_close, prev)
            if abs(g) >= GAP_MIN:
                rows.append({"t": t, "gap": g, "px": last_close, "prev": prev})
        else:  # open
            reg = [(lt, o, c) for lt, o, c in candles
                   if lt.strftime("%Y-%m-%d") == today_s
                   and (lt.hour > 6 or (lt.hour == 6 and lt.minute >= 30))]
            if not reg:
                continue
            open_px = reg[0][1]
            cur = reg[-1][2]
            prev = split_adjust(prev, open_px)
            g = gap_pct(open_px, prev)
            if abs(g) >= GAP_MIN:
                mom = gap_pct(cur, open_px)
                rows.append({"t": t, "gap": g, "px": cur, "open": open_px,
                             "prev": prev, "mom": mom})
    rows.sort(key=lambda r: abs(r["gap"]), reverse=True)
    return rows


def fmt_pct(p):
    return ("+" if p > 0 else "") + f"{p:.1f}%"


def build_alert(rows, mode, n):
    stamp = n.strftime("%H:%M")
    date_s = n.strftime("%d/%m")
    if mode == "premarket":
        title = f"🔔 PREMARKET {stamp} PT — gap hình thành trước giờ mở"
        lines = []
        for r in rows[:8]:
            d = "gap lên" if r["gap"] > 0 else "gap xuống"
            lines.append(f"{r['t']} {d} {fmt_pct(r['gap'])} (~${r['px']:,.2f})")
        hint = "Gap premarket ±2%+: mở cửa dễ chạy tiếp hoặc lấp gap — canh 15 phút đầu, không đuổi."
    else:
        title = "🔔 MỞ CỬA — gap + đà đầu phiên"
        lines = []
        for r in rows[:8]:
            g, m = r["gap"], r["mom"]
            if g > 0 and m > 0:
                tag = "gap-and-go 🟢"
            elif g > 0:
                tag = "đang lấp gap 🟡"
            elif m > 0:
                tag = "hồi từ gap đỏ 🟡"
            else:
                tag = "gap-and-drop 🔴"
            lines.append(f"{r['t']} gap {fmt_pct(g)} — {tag} (đà {fmt_pct(m)})")
        hint = "Xanh hay đỏ đều có tiền: gap-and-go thì theo đà, lấp gap thì chờ cạn."
    body = "<br>".join(lines)
    return (f'<div class="alert"><b>{title}</b> — {body}<br>'
            f'<span class="t">{hint} • {date_s} • gap-scan tự động • chỉ tham khảo</span></div>\n')


def dedup_key(mode, t, date_s):
    return f"GAP-{mode}-{t}-{date_s}"


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--mode", choices=["premarket", "open"], required=True)
    a.add_argument("--html", required=True)
    a.add_argument("--repo-dir", required=True)
    a = a.parse_args()
    n = now_pt()
    if n.weekday() > 4:
        return 0
    # 26/11/2026: Thanksgiving — thị trường NGHỈ, Yahoo không có nến 5m hôm nay
    # nên scan tính gap từ nến cũ → 8 gap GIẢ ≥9% (SNDK -24,4%...) lên cả bảng
    # live, phải gỡ tay. Từ nay: ngày lễ thị trường Mỹ thì thoát im lặng,
    # không fetch, không chèn. Danh sách đồng bộ với check 8c trong
    # board_healthcheck.py — cập nhật khi có lịch mới.
    _HOL = {datetime.date(2026, 11, 26), datetime.date(2026, 12, 25),
            datetime.date(2027, 1, 1), datetime.date(2027, 1, 18),
            datetime.date(2027, 2, 15), datetime.date(2027, 3, 26),
            datetime.date(2027, 5, 31), datetime.date(2027, 6, 18),
            datetime.date(2027, 7, 5), datetime.date(2027, 9, 6),
            datetime.date(2027, 11, 25), datetime.date(2027, 12, 24)}
    if n.date() in _HOL:
        print("ngày lễ thị trường Mỹ — không giao dịch, thoát im lặng")
        return 0
    hm = n.hour * 60 + n.minute
    if a.mode == "premarket" and not (3 * 60 + 30 <= hm < 6 * 60 + 30):
        print("ngoài khung premarket — thoát im lặng")
        return 0
    if a.mode == "open" and not (6 * 60 + 30 <= hm < 7 * 60 + 15):
        print("ngoài khung mở cửa — thoát im lặng")
        return 0

    h = open(a.html, encoding="utf-8").read()
    # PIN gate: Tom 19/11 lệnh GỠ HẲN cổng mật khẩu (nhắc lại 1/12) — bảng còn sót mã gate là không được push
    # (đồng bộ với validate() trong quick_refresh.py; marker PIN-GATE-OFF = dấu mốc đã gỡ)
    if "BOARD_PIN" in h:
        print("PIN gate còn sót trên bảng — không push", file=sys.stderr)
        return 2
    tickers = discover_tickers(h)
    print(f"gap scan {a.mode}: {len(tickers)} mã...", flush=True)
    rows = scan(tickers, a.mode)
    date_s = n.strftime("%d/%m")
    # dedup: bỏ mã đã có alert gap cùng mode hôm nay
    fresh = [r for r in rows
             if dedup_key(a.mode, r["t"], date_s) not in h]
    if not fresh:
        print(f"không có gap mới (|gap|>={GAP_MIN}% hoặc đã báo hôm nay) — thoát")
        return 0
    # đánh dấu dedup bằng comment ẩn trong alert
    alert = build_alert(fresh, a.mode, n)
    marks = "".join(f"<!-- {dedup_key(a.mode, r['t'], date_s)} -->" for r in fresh)
    anchor = "<h2>🦈 CÁ MẬP GOM HÀNG"  # có <h2> để không nhầm comment CSS chứa cùng chữ
    i = h.find(anchor)
    if i != -1:
        j = h.find("</h2>", i) + len("</h2>")
    else:
        # 29/12: tiêu đề h2 mục Cá Mập bị mất khỏi canon (sec-urgent còn nguyên)
        # → chèn ngay sau thẻ mở sec-urgent, không để cả lượt gap chết vì anchor.
        sec = '<div class="sec" id="sec-urgent">'
        i = h.find(sec)
        if i == -1:
            print("không thấy anchor CÁ MẬP GOM HÀNG lẫn sec-urgent", file=sys.stderr)
            return 2
        j = i + len(sec)
    h = h[:j] + "\n" + marks + alert + h[j:]

    # 🦈 Tom lệnh 16/10: gap premarket ≥4% là tín hiệu cá mập — đưa thẳng vào urgentBox ngay,
    # không chờ cron 5 phút. Mỗi mã 1 alert, có data-ticker để daily reset dọn được.
    # 05/11 (audit 27 mục): CHẶN mã CHƯA CÓ VÙNG DUYỆT trong zones.json
    # (vd CRWV — zones.json chưa có entry) — alert cá mập không số vùng sẽ
    # tái xuất mỗi lượt gap và vi phạm chuẩn khối (mọi alert phải có
    # Vùng/Chốt/Cắt). Mã chưa có vùng: chỉ ghi log, KHÔNG chèn urgentBox,
    # cho tới khi zones.json có entry cho mã đó.
    try:
        _zones = json.load(open(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "zones.json"),
            encoding="utf-8"))
    except Exception:
        _zones = {}
    big_all = [r for r in fresh if abs(r["gap"]) >= 4.0][:6]
    big = []
    for r in big_all:
        if isinstance(_zones.get(r["t"]), dict):
            big.append(r)
        else:
            print(f"  ⛔ skip shark alert {r['t']}: chưa có vùng duyệt "
                  "trong zones.json — chặn tái xuất sec-urgent",
                  flush=True)
    if big:
        sharks = []
        for r in big:
            d = "lên" if r["gap"] > 0 else "xuống"
            heat = "heat-green" if r["gap"] > 0 else "heat-red"
            sharks.append(
                f'<div class="alert urgent" data-ticker="{r["t"]}" data-sig-px="{r["px"]:.2f}">'
                f'<span class="heat {heat}">{"🟢 GAP LÊN" if r["gap"] > 0 else "🔴 COI CHỪNG"}</span><br>'
                f'<b>🦈🦈 GAP PREMARKET {fmt_pct(r["gap"])} — {r["t"]} gap {d} mạnh (~${r["px"]:,.2f})</b><br>'
                f'<span class="t">🦈 Cá mập • {date_s} • gap premarket {a.mode} • chỉ tham khảo</span></div>')
        ub = h.find('<div id="urgentBox">')
        if ub != -1:
            # chèn sau sharkday (nếu có) hoặc ngay sau mở div
            ins = h.find('<div class="alert urgent"', ub)
            if ins == -1:
                ins = h.find('>', ub) + 1
            h = h[:ins] + "\n".join(sharks) + "\n" + h[ins:]
            print(f"  + {len(sharks)} shark alert vào urgentBox", flush=True)
        else:
            # 19/10: đã từng mất urgentBox mà skip im lặng → báo to để worker xử lý
            print("WARN: không thấy <div id=\"urgentBox\"> — shark alert KHÔNG chèn được", file=sys.stderr)

    # validate nhanh
    if h.count("<div") < h.count("</div>") - 5:
        print("VALIDATE FAIL: div mất cân", file=sys.stderr)
        return 2
    # 20/10: stamp version TRƯỚC khi ghi — fix reload-loop (meta ≠ version.json)
    # do commit đè canon cũ không re-stamp
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from quick_refresh import stamp_version
        h, _v = stamp_version(h, a.repo_dir)
    except Exception as e:
        print(f"  ! stamp_version: {e}", file=sys.stderr)
    # ghi an toàn: file tạm + rename (không open 'w' trực tiếp — bài học 19/10)
    assert "BOARD_PIN" not in h, "PIN gate còn sót trước khi ghi!"
    for _p in {os.path.abspath(a.html),
               os.path.join(a.repo_dir, "index.html")}:
        _tmp = _p + ".tmpgap"
        open(_tmp, "w", encoding="utf-8").write(h)
        assert "BOARD_PIN" not in open(_tmp, encoding="utf-8").read()
        os.replace(_tmp, _p)
    # git push (không add .github)
    cwd = os.getcwd()
    os.chdir(a.repo_dir)
    msg = f"gap scan {a.mode} {n.strftime('%d/%m %H:%M')} PT"
    res = "failed"
    for attempt in range(3):
        os.system("git add index.html version.json zone_state.json market_state.json >/dev/null 2>&1")
        rc = os.system(f'git -c user.email="tom@local" -c user.name="Tom" commit -qm "{msg}" >/dev/null 2>&1')
        rc = os.system("git pull --rebase origin main >/dev/null 2>&1")
        rc = os.system("git push origin main >/dev/null 2>&1")
        if rc == 0:
            res = "pushed"
            break
    os.chdir(cwd)
    gaps = ", ".join(f"{r['t']} {fmt_pct(r['gap'])}" for r in fresh[:8])
    _red = False
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import bell_gate
        _red = bell_gate.regime(a.repo_dir) == "RED"
    except Exception:
        pass
    if _red:
        print(f"gap {a.mode} BOARD-ONLY (🔴 ít chuông — KHÔNG nhắn chat): {gaps} | git: {res}",
              flush=True)
    else:
        print(f"gap {a.mode}: {gaps} | git: {res}", flush=True)
    # 📓 ghi signal vào journal để học (Tom lệnh 15/10: script phải học)
    try:
        jp = os.path.join(a.repo_dir, "signal_journal.jsonl")
        n = now_pt()
        with open(jp, "a", encoding="utf-8") as f:
            for r in fresh:
                rec = {"ts": n.isoformat(), "date": n.strftime("%Y-%m-%d"),
                       "type": "gap", "ticker": r["t"],
                       "price": round(float(r.get("open", r["px"])), 2),
                       "extra": f"gap {r['gap']:+.1f}%"}
                f.write(json.dumps(rec) + "\n")
    except Exception as e:
        print(f"  ! gap journal: {e}", file=sys.stderr)
    return 0 if res in ("pushed", "nothing-to-commit") else 3


if __name__ == "__main__":
    sys.exit(main())
