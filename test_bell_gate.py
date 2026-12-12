#!/usr/bin/env python3
"""Test offline cổng ÍT CHUÔNG: bounce/gap/money-flow trong 🔴 không chuông;
gãy cắt/capitulation đủ chuẩn/phá mốc đóng vẫn chuông."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bell_gate as bg
from alert_audit_weekly import audit

fails = []


def chk(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# Trong 🔴: bounce/gap/money-flow KHÔNG chuông chat
for kind in ("bounce", "sprout", "sprout_vol", "wave", "confirm",
             "strong", "verystrong", "reversal", "gap", "money_flow",
             "bounce_watch", "broad_rebound", "shark_tier"):
    chk(f"RED {kind} board-only", bg.chat_allowed(kind, "RED") is False)
# Trong 🔴: 3 loại được chuông + giữ nguyên
for kind in ("cut_break", "shelf_break", "breakdown",
             "capitulation_quality", "close_breakout",
             "news", "earnings", "gem", "loto", "crypto", "breaking"):
    chk(f"RED {kind} chat", bg.chat_allowed(kind, "RED") is True)
# Loại lạ trong 🔴: fail-closed cho chuông
chk("RED unknown board-only", bg.chat_allowed("whatever", "RED") is False)
# Ngoài 🔴: giữ nguyên hành vi cũ
for kind in ("bounce", "gap", "money_flow"):
    chk(f"GREEN {kind} chat", bg.chat_allowed(kind, "GREEN") is True)
    chk(f"YELLOW {kind} chat", bg.chat_allowed(kind, "YELLOW") is True)

# quality_in_zone: trong vùng / sát vùng / ngoài vùng / dưới cắt / không vùng
zones = {"AAA": {"entry": [100, 110], "cut": 95, "targets": [125, 140]}}
chk("in-zone", bg.quality_in_zone("AAA", 105, zones))
chk("sat vung tren +2%", bg.quality_in_zone("AAA", 112, zones))
chk("ngoai vung tren", not bg.quality_in_zone("AAA", 120, zones))
chk("duoi cat", not bg.quality_in_zone("AAA", 94, zones))
chk("khong vung", not bg.quality_in_zone("ZZZ", 105, zones))
chk("gia None", not bg.quality_in_zone("AAA", None, zones))

# audit khử trùng ngày+loại+mã
recs = [
    {"date": "2026-12-07", "type": "bounce", "ticker": "AAA", "ret": -1.0, "win": False},
    {"date": "2026-12-07", "type": "bounce", "ticker": "AAA", "ret": 5.0, "win": True},
    {"date": "2026-12-08", "type": "bounce", "ticker": "AAA", "ret": 1.0, "win": True},
    {"date": "2026-12-08", "type": "gap", "ticker": "BBB", "ret": -2.0, "win": False},
    {"date": "2026-12-08", "type": "gap", "ticker": "CCC"},  # chưa chấm
]
total, by = audit(recs, "2026-12-07", "2026-12-11")
chk("audit total dedupe", total == 3)
chk("audit bounce n=2", by["bounce"]["n"] == 2)
chk("audit bounce win 50%", by["bounce"]["win_pct"] == 50.0)

print("ALL PASS" if not fails else f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
