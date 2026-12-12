#!/usr/bin/env python3
"""📉 AUDIT ALERT CUỐI TUẦN — thước đo hiệu quả (Tom chốt 12/12/2026).

Đếm đúng/sai theo loại từ signal_journal.jsonl: khử trùng ngày+loại+mã
(bản đầu), kết quả = ret đã chấm (giá đóng cùng ngày vs giá lúc tín hiệu,
signal_score.py chấm lúc chốt phiên). In 3-4 số cốt lõi để báo Tom +
ghi alert_audit_YYYY-MM-DD.md. Loại nào muốn chuông lại trong 🔴 phải
chứng minh ở đây trước (đúng cao + bình quân dương, mẫu đủ lớn).
"""
import json
import os
import statistics
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
REPO = os.path.expanduser("~/workspace/market-board")


def audit(recs, start, end):
    """Khử trùng ngày+loại+mã, chỉ bản đã có ret, trong [start, end]."""
    seen, rows = set(), []
    for r in recs:
        d = r.get("date", "")
        if not (start <= d <= end) or "ret" not in r:
            continue
        k = (d, r.get("type"), r.get("ticker"))
        if k in seen:
            continue
        seen.add(k)
        rows.append(r)
    by = {}
    for r in rows:
        by.setdefault(r["type"], []).append(r)
    out = {}
    for t, rs in sorted(by.items()):
        rets = [float(r["ret"]) for r in rs]
        wins = sum(1 for r in rs if r.get("win"))
        out[t] = {"n": len(rs), "win_pct": round(wins / len(rs) * 100, 1),
                  "avg": round(statistics.mean(rets), 2),
                  "median": round(statistics.median(rets), 2)}
    return len(rows), out


def main():
    repo = sys.argv[1] if len(sys.argv) > 1 else REPO
    jp = os.path.join(repo, "signal_journal.jsonl")
    if not os.path.exists(jp):
        print("AUDIT: chưa có signal_journal.jsonl")
        return 0
    recs = [json.loads(l) for l in open(jp, encoding="utf-8") if l.strip()]
    today = datetime.now(PT).date()
    # tuần giao dịch vừa xong: T2–T6 gần nhất (chạy thứ Bảy)
    end = today - timedelta(days=(today.weekday() - 4) % 7)
    start = end - timedelta(days=4)
    total, by = audit(recs, start.isoformat(), end.isoformat())
    lines = [f"# Alert audit — tuần {start:%d/%m}–{end:%d/%m/%Y} "
             f"(chạy {today:%d/%m/%Y})",
             "",
             "Khử trùng ngày+loại+mã; kết quả giá đóng cùng ngày vs giá lúc "
             "tín hiệu. Tín hiệu trên bảng, không phải lãi/lỗ thật của Tom.",
             "",
             f"Tổng: {total} tín hiệu khử trùng.",
             "",
             "| Loại | n | Đúng | Bình quân tới đóng | Trung vị |",
             "|---|---:|---:|---:|---:|"]
    for t, a in by.items():
        lines.append(f"| {t} | {a['n']} | {a['win_pct']}% | "
                     f"{a['avg']:+.2f}% | {a['median']:+.2f}% |")
    lines += ["",
              "🔕 Ít chuông trong 🔴: bounce/gap/money-flow chỉ lên bảng. "
              "Loại nào muốn chuông lại phải đúng cao + bình quân dương "
              "ở audit này, mẫu đủ lớn."]
    path = os.path.join(repo, f"alert_audit_{today.isoformat()}.md")
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    core = " · ".join(f"{t} {a['n']} lần đúng {a['win_pct']}% "
                       f"bình quân {a['avg']:+.2f}%"
                       for t, a in list(by.items())[:4])
    print(f"AUDIT TUẦN {start:%d/%m}–{end:%d/%m}: {total} tín hiệu khử trùng"
          + (f" | {core}" if core else " | chưa có tín hiệu đã chấm")
          + f" | file {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
