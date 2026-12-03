#!/usr/bin/env python3
"""👀 PHÒNG CHỜ — nguồn thành viên cho dải ⏳ SẮP ĐẠT của mục 💎 BÁU VẬT
(sec-bauvat, Tom chốt 02/12/2026 14:16 — thay thế sec-watch).

Script này CHỈ còn giữ logic thành viên (watch_room.json):
- TỰ RA ở mỗi lượt chạy (3 mốc xoay mã 06:07 · 09:42 · 12:07 + chạy tay):
  * TỐT NGHIỆP: zones.json có vùng LIVE (không VOID/điều kiện/tạm treo)
    -> mã thuộc mục chính, rời phòng chờ.
  * LOẠI: mã nằm trong _excluded của zones.json.
- KHÔNG ghi bảng trực tiếp nữa (02/12): mục 💎 BÁU VẬT do
  gem_section.py dựng (đọc watch_room.json cho dải ⏳).
- gem_section.py import prune_members() từ đây — 1 logic duy nhất.
In ra các thay đổi IN/OUT để job gọi nó gắn vào báo cáo xoay mã.
"""
import datetime
import json
import os
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOM_PATH = os.path.join(HERE, "watch_room.json")
ZONES_PATH = os.path.join(HERE, "zones.json")
PT = ZoneInfo("America/Los_Angeles")

VOID_MARKS = ("VO HIEU", "VÔ HIỆU", "TAM VO", "TẠM TREO", "CHỜ DỰNG NỀN",
              "CHO DUNG NEN", "VOID", "BROKEN", "⏸", "ĐIỀU KIỆN", "DIEU KIEN",
              "KT:", "CHỜ KÍCH HOẠT")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def zone_is_live(z):
    if not z or not z.get("entry"):
        return False
    note = (z.get("note") or "").upper()
    return not any(m in note for m in VOID_MARKS)


def prune_members(members, zones, excluded):
    """(kept, changes): loại mã TỐT NGHIỆP (đã có vùng LIVE) hoặc bị LOẠI
    (_excluded). Không đụng tới bảng — chỉ trả danh sách + thay đổi."""
    kept, changes = [], []
    for m in members or []:
        t = m["ticker"]
        if t in excluded:
            changes.append(f"RA: {t} — bị loại khỏi vũ trụ theo dõi (_excluded)")
            continue
        if zone_is_live(zones.get(t)):
            changes.append(f"RA: {t} — TỐT NGHIỆP: đã có vùng hiệu lực, thuộc mục chính")
            continue
        kept.append(m)
    return kept, changes


def main():
    now = datetime.datetime.now(PT)
    room = load_json(ROOM_PATH, {"members": []})
    zones = load_json(ZONES_PATH, {})
    excluded = set(zones.get("_excluded", []))
    kept, changes = prune_members(room.get("members", []), zones, excluded)
    if len(kept) != len(room.get("members", [])):
        room["members"] = kept
        tmp = ROOM_PATH + ".tmp-watchroom"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(room, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ROOM_PATH)
    for c in changes:
        print("WATCHROOM " + c)
    print(f"WATCHROOM MEMBERS: {', '.join(m['ticker'] for m in kept) or '(trống)'}")
    print(f"WATCHROOM OK (chỉ giữ thành viên — bảng do gem_section.py dựng)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
