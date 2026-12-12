#!/usr/bin/env python3
"""🔕 CỔNG ÍT CHUÔNG — CHẮC TAY (Tom chốt 12/12/2026, hiệu lực từ T2 14/12).

Audit tuần 7–11/12: 958 tín hiệu khử trùng, bounce đúng 23,2% bình quân
−0,92% tới đóng, gap đúng 23,6% bình quân −1,40%. Trong 🔴, chuông CHAT
chỉ còn 3 loại:
  1. cut_break / shelf_break — gãy cắt/gãy kệ, bảo vệ vốn, không bao giờ tắt.
  2. capitulation_quality — mã chất lượng có vùng duyệt rơi sâu VÀO vùng +
     xả cạn/capitulation + tiền lớn thật, kèm kế hoạch trinh sát 1/3.
  3. close_breakout — phá mốc xác nhận bằng nến ĐÓNG trên mốc kèm volume.
Bounce/ngóc đầu, gap, money-flow: chỉ hiện trên bảng Live, KHÔNG nhắn chat.
Giữ nguyên: tin nóng, earnings, 💎 mới, LOTO 3 chuông, crypto, breaking.
Loại nào audit cuối tuần chứng minh xứng đáng mới được chuông lại —
sửa BOARD_ONLY_KINDS kèm số audit, không mở miệng bằng cảm tính.
"""
import json
import os

REPO = os.path.expanduser("~/workspace/market-board")

# Chỉ lên bảng trong 🔴 — không gắn cờ BÁO CHAT.
BOARD_ONLY_KINDS = {
    "bounce", "bounce_watch", "sprout", "sprout_vol", "wave",
    "confirm", "strong", "verystrong", "reversal",
    "gap", "money_flow", "urgent_bounce", "shark_tier", "broad_rebound",
}
# Luôn được chuông chat, mọi chế độ.
ALWAYS_KINDS = {
    "cut_break", "shelf_break", "breakdown",
    "news", "earnings", "gem", "loto", "crypto", "breaking",
    "capitulation_quality", "close_breakout",
}


def regime(repo_dir=None):
    """Đèn chế độ từ regime_state.json (nến ngày hoàn tất). Lỗi đọc → None."""
    try:
        p = os.path.join(repo_dir or REPO, "regime_state.json")
        return json.load(open(p, encoding="utf-8")).get("regime")
    except Exception:
        return None


def chat_allowed(kind, regime_name=None, repo_dir=None):
    """True nếu loại tín hiệu được gắn cờ BÁO CHAT trong chế độ hiện tại.

    Ngoài 🔴 giữ nguyên hành vi cũ (mọi loại được chuông).
    Trong 🔴 chỉ ALWAYS_KINDS; loại lạ mặc định KHÔNG chuông (fail-closed
    cho chuông, nhưng tín hiệu vẫn lên bảng — không mất thông tin).
    """
    if regime_name is None:
        regime_name = regime(repo_dir)
    if regime_name != "RED":
        return True
    return kind in ALWAYS_KINDS


def quality_in_zone(ticker, px, zones):
    """Mã chất lượng (có vùng duyệt) và giá đang trong/sát vùng, trên cắt.

    Sát vùng = không cao hơn mép trên +2% và không thấp hơn mép dưới −2%
    (rơi sâu vào vùng, chưa thủng cắt). Không có vùng → False.
    """
    z = (zones or {}).get(ticker)
    if not isinstance(z, dict) or not z.get("entry") or not px:
        return False
    try:
        lo, hi = float(z["entry"][0]), float(z["entry"][1])
        cut = float(z["cut"]) if z.get("cut") else None
    except Exception:
        return False
    if cut and px < cut:
        return False
    return lo * 0.98 <= px <= hi * 1.02


def load_zones(repo_dir=None):
    try:
        p = os.path.join(repo_dir or REPO, "zones.json")
        raw = json.load(open(p, encoding="utf-8"))
        return {k: v for k, v in raw.items() if not k.startswith("_")}
    except Exception:
        return {}
