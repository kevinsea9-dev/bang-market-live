#!/usr/bin/env python3
"""YAHOO NEWS — đưa nguồn tin Yahoo Finance vào mục TIN LỚN của Bảng Live
(Tom lệnh 1/11/2026: ứng dụng Yahoo Finance vào cả news; vá lỗ hổng tối
Chủ Nhật — breaking-watch chỉ chạy T2–T6 nên cuối tuần bảng đói tin).

Hai chế độ:
  --fetch   : kéo tin từ Yahoo search API theo danh sách chủ đề/mã, lọc
              ≤30 giờ + nhà xuất bản có tín hiệu + khử trùng (seen file +
              trùng headline đã có trên bảng) → in JSON ứng viên.
  --insert F: nhận file JSON các tin ĐÃ duyệt (title_vi, gloss_vi, title_en,
              publisher, ts_pt, emoji) → chèn lên ĐẦU sec-news (mới nhất
              lên đầu), stamp cặp atomic, deploy.py, verify live, ghi seen.

Yahoo search API không có CORS nhưng script chạy phía máy chủ nên không
vấn đề. Tin feature/opinion rác (Motley Fool, 24/7 Wall St...) bị loại
trừ khi là tin dây (wire) hoặc tin riêng của mã trong ≤6 giờ.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(HERE, "index.html")
CANON = ("/home/hatch/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/"
         "files/bang-market-live.html")
SEEN = os.path.join(HERE, "yahoo_news_seen.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
PT = ZoneInfo("America/Los_Angeles")

QUERIES = ["AAPL", "PLTR", "AMD", "NVDA", "QQQ", "SPY", "BA", "TSLA",
           "QCOM", "ARM", "MELI", "IREN", "IONQ", "VST", "OKLO",
           "oil prices", "Federal Reserve", "Asia stocks"]
WIRE = {"Reuters", "Bloomberg", "Associated Press", "AP News", "CNBC",
        "Dow Jones", "MarketWatch", "Barron's", "The Wall Street Journal",
        "Investing.com", "Yahoo Finance", "Benzinga", "TheStreet",
        "Seeking Alpha", "TipRanks", "Business Insider", "Forbes"}
LOW_SIGNAL = {"Motley Fool", "24/7 Wall St.", "Zacks", "Simply Wall St",
              "Stocktwits", "Investor's Business Daily"}


def norm_title(t):
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).split()


def overlap(a, b):
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def load_seen():
    try:
        return json.load(open(SEEN))
    except Exception:
        return {}


def board_headlines():
    try:
        h = open(INDEX, encoding="utf-8").read()
        m = re.search(r'id="sec-news">(.*?)<div class="sec"', h, re.S)
        seg = m.group(1) if m else ""
        text = re.sub(r"<[^>]+>", " ", seg)
        return [norm_title(x) for x in re.split(r"[.!?]\s", text) if len(x) > 25]
    except Exception:
        return []


def fetch():
    seen = load_seen()
    board = board_headlines()
    now = datetime.now(timezone.utc).timestamp()
    out, used = [], set()
    for q in QUERIES:
        try:
            url = ("https://query1.finance.yahoo.com/v1/finance/search"
                   f"?q={quote(q)}&newsCount=8&quotesCount=0")
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                news = json.load(r).get("news", [])
        except Exception:
            continue
        for n in news:
            uid = n.get("uuid", "")
            title = n.get("title", "").strip()
            pub = n.get("publisher", "")
            ts = n.get("providerPublishTime", 0)
            age_h = (now - ts) / 3600 if ts else 999
            if not title or uid in used or uid in seen:
                continue
            if age_h > 30:
                continue
            wire = pub in WIRE
            if pub in LOW_SIGNAL and not wire and age_h > 6:
                continue
            tk = norm_title(title)
            if any(overlap(tk, b) > 0.7 for b in board):
                continue
            used.add(uid)
            out.append({
                "uuid": uid, "title": title, "publisher": pub,
                "link": n.get("link", ""),
                "age_h": round(age_h, 1),
                "ts_pt": datetime.fromtimestamp(ts, PT).strftime("%d/%m %H:%M"),
                "tickers": [(t.get("symbol") if isinstance(t, dict) else t)
                            for t in n.get("relatedTickers", [])][:4],
                "query": q, "wire": wire,
            })
    out.sort(key=lambda x: x["age_h"])
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def insert(path):
    items = json.load(open(path))
    if not items:
        print("YAHOO NEWS: không có tin để chèn")
        return 0
    sys.path.insert(0, HERE)
    import board_io  # cổng ghi duy nhất, job single-writer 1/12
    h, base_version = board_io.read_canon_guarded(INDEX)
    assert "BOARD_PIN" not in h, "PIN gate còn sót — đã lệnh gỡ hẳn"
    i = h.find('id="sec-news"')
    assert i != -1
    _mk = h.find('<!-- SECNEWS-HEAD-END -->', i)
    if _mk != -1:
        j = _mk + len('<!-- SECNEWS-HEAD-END -->')  # 19/11: chen sau header TIN LON (accordion)
    else:
        j = h.find(">", i) + 1  # dau section = tin moi nhat len dau (bai hoc 1/11:
    # </h2> dau tien trong sec-news la tieu de con "TIN LON (ngay cu)" o giua muc)
    blocks = ""
    for it in items:
        url = (it.get("url") or it.get("link") or "").strip()
        title_en = it["title_en"]
        if url.startswith("http"):
            href = url.replace("&", "&amp;").replace('"', "%22")
            title_html = (
                f'<a href="{href}" target="_blank" rel="noopener" '
                f'style="color:#9fc1ff;text-decoration:underline">'
                f'“{title_en}” 🔗</a>')
        else:
            title_html = f'“{title_en}”'
        # 05/11 (audit điểm 13): chân tin thống nhất format mẫu
        # "cập nhật HH:MM PT DD/MM" (ts_pt gốc từ fetch là "DD/MM HH:MM").
        _ts = str(it["ts_pt"]).strip()
        _m = re.match(r'(\d{1,2}/\d{1,2})\s+(\d{1,2}:\d{2})', _ts)
        _stamp = (f"cập nhật {_m.group(2)} PT {_m.group(1)}"
                  if _m else _ts)
        blocks += (
            f'<div class="alert"><b>{it["emoji"]} {it["title_vi"]}</b><br>'
            f'{it["gloss_vi"]}<br>'
            f'<span style="color:#8fa3c8">• {_stamp} · Yahoo Finance '
            f'qua {it["publisher"]} — {title_html}</span></div>')
    h = h[:j] + '\n' + blocks + h[j:]
    ok, why = board_io.validate_html(h)
    assert ok, f"validate fail: {why}"
    assert h.count("<div") == h.count("</div>"), "lệch div"
    # Cổng ghi duy nhất (job single-writer 1/12): lock + version guard;
    # STALE -> in rõ + exit lỗi, KHÔNG ghi đè bản mới.
    ok_w, v = board_io.write_canon(h, base_version)
    if not ok_w:
        print(f"YAHOO NEWS FAIL write: {v} — KHÔNG ghi")
        return 1
    r = subprocess.run([sys.executable, os.path.join(HERE, "deploy.py")],
                       capture_output=True, text=True, timeout=600)
    seen = load_seen()
    now = datetime.now(timezone.utc).timestamp()
    for it in items:
        if it.get("uuid"):
            seen[it["uuid"]] = now
    seen = {k: t for k, t in seen.items() if now - t < 7 * 86400}
    json.dump(seen, open(SEEN, "w"))
    print(f"YAHOO NEWS OK version={v} inserted={len(items)}")
    if r.returncode not in (0, 1):
        print("deploy stdout tail:", (r.stdout or "")[-200:])
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--fetch":
        sys.exit(fetch())
    if len(sys.argv) >= 3 and sys.argv[1] == "--insert":
        sys.exit(insert(sys.argv[2]))
    print("usage: yahoo_news.py --fetch | --insert <file.json>")
    sys.exit(2)
