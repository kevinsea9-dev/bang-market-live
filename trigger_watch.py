#!/usr/bin/env python3
"""🔔 TRIGGER WATCH — CHUÔNG MỐC KÍCH HOẠT VÙNG CÓ ĐIỀU KIỆN (Tom, 09/11/2026).

Bệnh cũ: các vùng chờ có điều kiện vẽ 06/11 ghi mốc kích hoạt "đóng lấy lại
$X" chỉ bằng chữ tự do trong note của zones.json — không có chuông nào canh
mốc đó trong phiên. Sáng 09/11 AMD/AVGO/TSLA/TSM/MU xuyên mốc từ ~06:35 PT
mà không có alert kích hoạt nào bắn ra; parent chỉ nhắc lại trong bản tin
tổng kết thường kỳ. Chuông này canh đúng các mốc đó mỗi lượt chạy (cron 3
phút, T2–T6 06:30–13:00 PT):

- Mốc (level): HARDCODED dưới đây — đối chiếu nguyên văn note zones.json
  ngày 09/11/2026 (xem comment từng mã). Vùng vào/chốt/cắt: ĐỌC TỪ
  zones.json ở mỗi lượt chạy (nguồn sự thật duy nhất cho bộ 3 số).
- BẮN khi giá mới nhất XUYÊN LÊN trên mốc: giá lượt trước ≤ mốc < giá nay.
  Lượt chạy ĐẦU TIÊN trong ngày mà giá đã ở trên mốc → bắn catch-up
  (đánh dấu [catch-up]) để không sót mã đã xuyên trước khi chuông lên.
- 👀 BÁO TRƯỚC (Tom lệnh 09/11 sau vụ AMD: "có cho biết trước đâu — khi
  chạy rồi mới nói"): mã CHƯA xuyên mà giá đã vào vùng cách mốc ≤2%
  phía dưới → bắn 1 dòng "👀 SẮP TỚI ĐIỂM" để Tom chuẩn bị TRƯỚC.
  Mỗi mã 1 lần khi vào vùng; rớt xuống dưới mốc×0,97 thì re-arm.
- Mỗi mã bắn tối đa 1 lần/ngày (state trigger_state.json theo ngày).
- Xuyên trong phiên CHƯA phải kích hoạt — phán quyết ở NẾN ĐÓNG (điều kiện
  KT trong zones.json luôn là "đóng lấy lại"). Mọi dòng bắn đều mang câu cố
  định đó. KHÔNG verdict mua/bán.
- Ngoài khung T2–T6 06:30–13:00 PT → in OUTSIDE, exit 0. Không mã nào bắn
  → in OK.
🔕 ÍT CHUÔNG (Tom chốt 12/12/2026, hiệu lực T2 14/12): trong 🔴, xuyên mốc
  TRONG PHIÊN và 👀 sắp tới điểm chỉ in "BOARD-ONLY" — chuông chat phá mốc
  chỉ khi nến ĐÓNG trên mốc kèm volume (lượt chốt phiên lo). Ngoài 🔴 như cũ.
"""
import json
import os
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
PT = ZoneInfo("America/Los_Angeles")
STATE_PATH = os.path.join(HERE, "trigger_state.json")
ZONES_PATH = os.path.join(HERE, "zones.json")

PHRASE = "MỐC KÍCH HOẠT ĐÃ XUYÊN — CHƯA XÁC NHẬN, PHÁN QUYẾT Ở NẾN ĐÓNG"

# Mốc kích hoạt "đóng lấy lại $X" — trích nguyên văn ĐIỀU KIỆN KÍCH HOẠT
# trong note của zones.json (đối chiếu 09/11/2026):
TRIGGERS = {
    "AMD": 463.0,     # note AMD: "đóng lấy lại $463 (qua kệ $451–463)"
    "AVGO": 311.50,   # note AVGO: "đóng lấy lại $311,50"
    "TSLA": 372.0,    # note TSLA: "đóng lấy lại $372 (MA50)"
    "TSM": 390.0,     # note TSM: "đóng lấy lại $390"
    "MU": 724.80,     # note MU: "ĐIỀU KIỆN KÍCH HOẠT: ... đóng lấy lại $724,80"
    "NVDA": 185.0,    # note NVDA: "đóng lấy lại $185 (đáy vùng gom LT)"
    "SNDK": 912.0,    # note SNDK: "ĐIỀU KIỆN KÍCH HOẠT: ... đóng lấy lại $912"
    "SKHY": 133.45,   # note SKHY: "ĐIỀU KIỆN KÍCH HOẠT: ... đóng lấy lại $133,45"
    "SOFI": 16.35,    # note SOFI: "Kích hoạt: ... đóng lấy lại MA50 $16,35"
    "CEG": 263.47,    # note CEG: "KÍCH HOẠT: ... đóng lấy lại MA20 $263,47"
    "NRG": 90.04,     # note NRG: "KÍCH HOẠT: ... đóng lấy lại $90,04 (đỉnh 06/11)"
    "BE": 190.0,      # note BE: "KÍCH HOẠT: ... đóng lấy lại $190"
}


def last_price(tk):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}"
           "?range=1d&interval=1m&includePrePost=true")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.load(urllib.request.urlopen(req, timeout=20))
    r = d["chart"]["result"][0]
    closes = [c for c in r["indicators"]["quote"][0]["close"] if c]
    return closes[-1] if closes else None


def fmt(v):
    """Số vùng/mốc: bỏ số 0 thừa (463 · 311.50 · 16.35 · 14.95)."""
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s


def main():
    now = datetime.now(PT)
    if now.weekday() >= 5:
        print("OUTSIDE")
        return
    # 26/11/2026: Thanksgiving — thị trường NGHỈ, Yahoo chart 1m chỉ trả nến
    # thứ Tư 25/11 → script bắn catch-up GIẢ (TSLA/NRG 06:30 PT). Ngày lễ
    # thoát im lặng như ngoài khung. Danh sách lễ đồng bộ gap_scan.py +
    # bounce_radar.py + quick_refresh.py + check 8c board_healthcheck.py.
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if now.strftime("%Y-%m-%d") in _HOL:
        print("OUTSIDE")
        return
    hhmm = now.hour * 60 + now.minute
    if hhmm < 6 * 60 + 30 or hhmm > 13 * 60:
        print("OUTSIDE")
        return

    zones = json.load(open(ZONES_PATH, encoding="utf-8"))
    today = now.strftime("%Y-%m-%d")
    try:
        state = json.load(open(STATE_PATH, encoding="utf-8"))
    except Exception:
        state = {}
    if state.get("date") != today:
        state = {"date": today, "tickers": {}}
    tickers_state = state.setdefault("tickers", {})

    def zone_bits(tk):
        z = zones.get(tk) or {}
        entry = z.get("entry") or []
        targets = z.get("targets") or []
        cut = z.get("cut")
        entry_s = (f"${fmt(entry[0])}–{fmt(entry[1])}"
                   if len(entry) == 2 else "⚪ chưa có vùng")
        tgt_s = ("→".join(f"${fmt(t)}" for t in targets)
                 if targets else "—")
        cut_s = f"<${fmt(cut)}" if cut is not None else "—"
        return entry_s, tgt_s, cut_s

    fires = []
    near_fires = []
    for tk, level in TRIGGERS.items():
        try:
            px = last_price(tk)
        except Exception:
            px = None
        if px is None:
            continue
        st = tickers_state.setdefault(tk, {"fired": False, "last": None})
        prev = st.get("last")
        fired = st.get("fired", False)
        catchup = False
        fire = False
        near_fire = False
        if not fired:
            if prev is None:
                # Lượt đầu tiên trong ngày: giá đã trên mốc = catch-up fire
                if px > level:
                    fire = True
                    catchup = True
            elif prev <= level < px:
                fire = True
            # 👀 Báo trước: chưa xuyên, giá vào vùng ≤2% dưới mốc
            if not fire and px < level:
                if px < level * 0.97:
                    st["near"] = False  # rớt xa → re-arm
                elif px >= level * 0.98 and not st.get("near", False):
                    near_fire = True
        st["last"] = round(px, 2)
        st["level"] = level
        if fire:
            st["fired"] = True
            st["fired_at"] = now.strftime("%H:%M PT")
            entry_s, tgt_s, cut_s = zone_bits(tk)
            tag = " [catch-up]" if catchup else ""
            fires.append(
                f"{tk} ${px:,.2f} @{now:%H:%M} PT{tag} — xuyên mốc kích "
                f"hoạt ${fmt(level)} · Vùng {entry_s} · Chốt {tgt_s} · "
                f"Cắt đóng {cut_s} · {PHRASE}")
        elif near_fire:
            st["near"] = True
            st["near_at"] = now.strftime("%H:%M PT")
            entry_s, tgt_s, cut_s = zone_bits(tk)
            dist = (level - px) / level * 100
            near_fires.append(
                f"👀 {tk} ${px:,.2f} @{now:%H:%M} PT — SẮP TỚI ĐIỂM: "
                f"cách mốc kích hoạt ${fmt(level)} chỉ {dist:.1f}% · "
                f"Vùng {entry_s} · Chốt {tgt_s} · Cắt đóng {cut_s} · "
                f"CHƯA XUYÊN — PHÁN QUYẾT Ở NẾN ĐÓNG")

    state["updated"] = now.isoformat(timespec="seconds")
    json.dump(state, open(STATE_PATH, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    if fires or near_fires:
        _red = False
        try:
            import bell_gate
            _red = bell_gate.regime() == "RED"
        except Exception:
            pass
        if _red:
            print("BOARD-ONLY (🔴 ít chuông — xuyên mốc trong phiên chưa phải "
                  "phá mốc đóng, KHÔNG nhắn chat)")
        else:
            print("ALERT" if fires else "NEAR")
        for line in fires:
            print(line)
        for line in near_fires:
            print(line)
    else:
        print("OK")


if __name__ == "__main__":
    main()
