#!/usr/bin/env python3
"""🎰 Canh 3 chuông rổ LOTO X2–X10 (Tom duyệt 12/12/2026).
Chuông: VÀO VÙNG / PHÁ MỐC (xuyên chốt 1) / GÃY CẮT. Chỉ báo khi đổi
trạng thái, watermark chống spam. ANT chỉ tính VÀO VÙNG từ 15/12/2026
(sau unlock). Không verdict mua/bán — vùng là tham chiếu, cắt theo đóng.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/hidden_files/"
    "loto_watch_state.json")
TICKERS = ["PRAX", "BBIO", "ANT", "GRAL", "ABVX"]


def cook_rows():
    rows = []
    for fn, kind in (("loto_cook.json", "ĐANG NẤU"),
                     ("loto_fda.json", "FDA DUYỆT"),
                     ("loto_hunt.json", "ĐANG SĂN")):
        try:
            d = json.load(open(os.path.join(HERE, fn),
                               encoding="utf-8"))
            for r in d.get("rows", []):
                r = dict(r); r["_kind"] = kind; rows.append(r)
        except Exception:
            pass
    return rows


def fetch_pace(t, now):
    """Volume hôm nay (nến 5m) so bình quân 20 phiên, chỉnh theo
    phần phiên đã trôi qua. None nếu không lấy được."""
    def chart(rng, iv):
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
               f"?range={rng}&interval={iv}")
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r)
        q = d["chart"]["result"][0]["indicators"]["quote"][0]
        return [v for v in q.get("volume", []) if v]
    today = sum(chart("1d", "5m"))
    daily = chart("3mo", "1d")[-21:-1]
    if not today or len(daily) < 10:
        return None
    avg = sum(daily) / len(daily)
    mins = max(5, min(390, (now.hour * 60 + now.minute) - 390))
    return today / (avg * mins / 390)


def fetch_px(t):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{t}"
           "?range=1d&interval=5m")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    res = d["chart"]["result"][0]
    closes = [c for c in res["indicators"]["quote"][0]["close"]
              if c is not None]
    return closes[-1] if closes else None


def main():
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    if now.weekday() >= 5 or not (6 * 60 + 30 <= now.hour * 60 + now.minute
                                  <= 13 * 60 + 5):
        print("LOTO WATCH ngoài giờ giao dịch — im lặng")
        return 0
    zones = json.load(open(os.path.join(HERE, "zones.json"),
                           encoding="utf-8"))
    state = {}
    if os.path.exists(STATE):
        state = json.load(open(STATE, encoding="utf-8"))
    alerts = []
    for t in TICKERS:
        z = zones[t]
        lo, hi = [float(v) for v in z["entry"][:2]]
        t1, t2 = [float(v) for v in z["targets"][:2]]
        cut = float(z["cut"])
        try:
            px = fetch_px(t)
        except Exception as e:
            print(f"{t} fetch lỗi: {e}")
            continue
        if px is None:
            continue
        if px < cut:
            cur = "CUT"
        elif px >= t1:
            cur = "BREAK"
        elif lo <= px <= hi:
            cur = "IN"
        elif px < lo:
            cur = "BELOW"
        else:
            cur = "ABOVE"
        prev = state.get(t, {}).get("state")
        state[t] = {"state": cur, "px": px,
                    "ts": now.strftime("%Y-%m-%d %H:%M PT")}
        if prev is None or prev == cur:
            continue
        zone_txt = (f"Vùng ${lo:g}–${hi:g} · Chốt ${t1:g}→${t2:g} · "
                    f"Cắt đóng <${cut:g} (Sổ 3)")
        if cur == "IN" and not (t == "ANT"
                                and now.strftime("%Y-%m-%d") < "2026-12-15"):
            alerts.append(f"🎰 {t} VÀO VÙNG ${px:,.2f} lúc "
                          f"{now:%H:%M} PT — {zone_txt}")
        elif cur == "BREAK":
            alerts.append(f"🚀 {t} PHÁ MỐC chốt 1 ${px:,.2f} lúc "
                          f"{now:%H:%M} PT — {zone_txt} · chạy 30–50% "
                          "chốt bớt lấy vốn về")
        elif cur == "CUT":
            alerts.append(f"🔻 {t} GÃY CẮT ${px:,.2f} lúc {now:%H:%M} PT "
                          f"— {zone_txt} · đóng dưới cắt là bỏ vé, "
                          "không nạp thêm gỡ")
    # 🚀 ĐANG NẤU kiểu MRNA/SMMT (Tom 12/12): chỉ reo khi PHÁ MỐC
    # kích hoạt kèm volume ≥1,5x (thăng vé chính), VÀO VÙNG, hoặc
    # GÃY CẮT. Không reo bounce/gap — ÍT CHUÔNG, CHẮC TAY.
    for r in cook_rows():
        t = r["ticker"]
        if t not in zones:
            continue
        z = zones[t]
        lo, hi = [float(v) for v in z["entry"][:2]]
        t1, t2 = [float(v) for v in z["targets"][:2]]
        cut = float(z["cut"])
        trigger = float(r.get("trigger") or t1)
        try:
            px = fetch_px(t)
        except Exception as e:
            print(f"{t} fetch lỗi: {e}")
            continue
        if px is None:
            continue
        pace = None
        if px >= trigger:
            try:
                pace = fetch_pace(t, now)
            except Exception:
                pace = None
        if px < cut:
            cur = "CUT"
        elif px >= trigger and pace is not None and pace >= 1.5:
            cur = "PROMO"
        elif lo <= px <= hi:
            cur = "IN"
        elif px < lo:
            cur = "BELOW"
        else:
            cur = "ABOVE"
        key = f"cook:{t}"; kind = r.get("_kind", "ĐANG NẤU")
        prev = state.get(key, {}).get("state")
        state[key] = {"state": cur, "px": px, "pace": pace,
                      "ts": now.strftime("%Y-%m-%d %H:%M PT")}
        if prev is None or prev == cur:
            continue
        zone_txt = (f"Vùng ${lo:g}–${hi:g} · Chốt ${t1:g}→${t2:g} · "
                    f"Cắt đóng <${cut:g} (Sổ 3) · mốc thăng vé "
                    f"${trigger:g}")
        if cur == "PROMO":
            alerts.append(
                f"🚀 {t} {kind} PHÁ MỐC ${px:,.2f} lúc {now:%H:%M} "
                f"PT, tiền vào gấp {pace:.1f} lần ngày thường — THĂNG "
                f"VÉ CHÍNH · {zone_txt}")
        elif cur == "IN":
            alerts.append(f"🚀 {t} {kind} VÀO VÙNG ${px:,.2f} lúc "
                          f"{now:%H:%M} PT — {zone_txt}")
        elif cur == "CUT":
            alerts.append(f"🔻 {t} {kind} GÃY CẮT ${px:,.2f} lúc "
                          f"{now:%H:%M} PT — {zone_txt} · bỏ khỏi "
                          "nhóm nấu, không nạp thêm gỡ")
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    if alerts:
        print("BÁO CHAT NGAY — 🎰 LOTO X2–X10")
        print("\n".join(alerts))
    else:
        print("LOTO WATCH không đổi trạng thái — im lặng")
    return 0


if __name__ == "__main__":
    sys.exit(main())
