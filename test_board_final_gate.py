#!/usr/bin/env python3
"""Tests for board_final_gate + audit classification + drift extractor.

Run: python3 test_board_final_gate.py
Synthetic fixtures only — no network, no board writes.
"""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from board_final_gate import FinalGate, apply_final_gate  # noqa: E402
import audit_numbers as A  # noqa: E402
import drift_watch as D  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 12, 7, 0, tzinfo=PT)
PRICES = {
    "UNH": [341.69, -1.25], "UNHG": [14.0, -2.86],
    "APP": [448.53, 1.0], "NET": [309.43, 1.0], "BIIB": [220.0, 0.5],
    "XOM": [152.54, -5.26], "TSLA": [349.17, 0.37],
    "SGOV": [100.55, 0.05], "ES": [69.04, -1.88],
    "LTC": [42.65, -0.91], "MU": [756.75, 6.62],
    "SNDK": [85.59, 0.19], "UAL": [113.19, 10.81],
}
ZONES = {
    "UNH": {"book": "Sổ 1", "entry": [335, 350],
            "targets": [370, 386], "cut": 325},
    "APP": {"book": "Sổ 3", "entry": [255, 270],
            "targets": [305, 338], "cut": 245},
    "NET": {"book": "Sổ 3", "entry": [245, 265],
            "targets": [298, 328], "cut": 238},
    "XOM": {"book": "Sổ 1", "entry": [155, 164],
            "targets": [173, 188], "cut": 147},
    "SNDK": {"book": "Sổ 3", "entry": [86, 91],
             "targets": [101, 108], "cut": 85},
    "UAL": {"book": "Sổ 2", "entry": [88, 94],
            "targets": [115, 130], "cut": 84},
}
EXCLUDED = {"APP", "NET", "BIIB", "RCL"}

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name +
          (f" — {extra}" if extra and not cond else ""))
    if not cond:
        fails.append(name)


def gate(html):
    return FinalGate(PRICES, ZONES, EXCLUDED, NOW).apply(html)


# 1. Excluded trading blocks removed; news mention preserved.
html = (
    '<div class="sec" id="sec-topfocus"><h2>TOP</h2>'
    '<div class="alert"><div class="zchip zchip-n" data-achip="APP">'
    '<span class="ai36tk">APP</span> · Giá <b>$448,53</b> · '
    'Vùng mua $255–$270</div></div>'
    '<div class="alert"><div class="zchip zchip-n" data-achip="NET">'
    '<span class="ai36tk">NET</span> · Giá <b>$309,43</b></div></div>'
    '</div>'
    '<div class="sec" id="sec-boom"><h2>BOOM</h2>'
    '<span class="pb-near-chip"><b>BIIB</b> 53đ</span></div>'
    '<div class="sec" id="sec-leverage"><h2>LEV</h2>'
    '<div class="levnovehsum">Chưa có xe 2x: BIIB · RCL · XOM</div></div>'
    '<div class="sec" id="sec-news"><h2>NEWS</h2>'
    '<div class="alert">APP ký hợp đồng mới (11/12)</div></div>')
out, rep = gate(html)
check("excluded APP block removed", 'data-achip="APP"' not in out)
check("excluded NET block removed", 'data-achip="NET"' not in out)
check("excluded BIIB near chip removed", "BIIB" not in out)
check("excluded RCL noveh removed", "RCL" not in out)
check("news APP mention preserved", "APP ký hợp đồng" in out)
check("excluded report", set(rep["excluded_removed"]) >=
      {"APP", "NET", "BIIB", "RCL"}, str(rep))

# 2. UNH home block created in Sổ 1 modern section.
html = ('<div class="sec" id="sec-longterm"><h2>SỔ 1</h2>'
        '<div class="secsummary">tóm tắt</div></div>')
out, rep = gate(html)
check("UNH home created", "UNH" in rep["home_created"], str(rep))
check("UNH block complete",
      'data-achip="UNH"' in out and "$341,69" in out
      and "Vùng mua $335–$350" in out and "Cắt <$325" in out)
out2, rep2 = gate(out)
check("UNH not duplicated", out2.count('data-achip="UNH"') == 1)

# 3. Stale structured price/zone rebuilt; nested levcomp preserved.
html = (
    '<div class="sec" id="sec-special"><h2>SP</h2>'
    '<div class="alert"><div class="zchip zchip-y" data-achip="SNDK">'
    '<span class="ai36tk">SNDK</span> · Giá <b>$70,00</b> · '
    'Vùng mua $101–$108 · Cắt <$99'
    '<div class="levcomp">XE</div></div></div></div>')
out, _ = gate(html)
check("stale chip price fixed", "$85,59" in out and "$70,00" not in out)
check("stale chip zone fixed", "Vùng mua $86–$91" in out)
check("nested levcomp preserved", '<div class="levcomp">XE</div>' in out)
check("div balanced", out.count("<div") == out.count("</div>"))

# 4. Dividend one-decimal heading + divhl rebuild.
html = (
    '<div class="sec" id="sec-dividend"><h2>DIV</h2>'
    '<div class="alert"><b><span class="ai36tk">XOM</span> — Exxon · '
    '$162,3 · 🛡️</b><br><span class="divhl"><b>Vùng mua $155–164 · '
    'Bán $173→$153,62 · Cắt đóng <$147 (Sổ 1)</b></span><br>'
    'Cổ tức $4,00/năm · lợi tức 2,46%</div></div>')
out, _ = gate(html)
check("dividend heading price fixed", "$152,54" in out
      and "$162,3" not in out)
check("dividend divhl target fixed", "Bán $173→$188" in out
      and "$153,62" not in out)

# 5. Shark rank + swing prose current prices.
html = (
    '<div class="sec" id="sec-urgent"><h2>URG</h2>'
    '<div class="srk-line">16. <b>UAL</b> $103.74 (+2.7%) · '
    'cắt &lt;$95.60</div></div>'
    '<div class="sec" id="sec-swing"><h2>SW</h2>'
    '<div class="alert"><b>UAL</b> · Giá $107.60</div></div>')
out, _ = gate(html)
check("shark rank synced", "$113.19" in out and "$103.74" not in out)
check("signal cut preserved", "$95.60" in out)
check("swing prose synced", "Giá $113,19" in out)

# 6. dayPlan stale fragments cleaned, Monday placeholder kept.
html = (
    '<div class="dayplan" id="dayPlan">'
    '<div class="alert">Kế hoạch Thứ Hai 14/12 đang chuẩn bị</div>'
    '<h2>KẾ HOẠCH — THỨ HAI 14/12</h2>'
    '<!-- GEM-TODAY-START -->cũ<!-- GEM-TODAY-END -->'
    'Nguồn 03:45 PT 11/12 · quyết định là của Tom · Chốt trận 13:37 PT 11/12'
    '</div>')
out, rep = gate(html)
check("dayplan cleaned", rep["dayplan_cleaned"]
      and "quyết định là của Tom" not in out
      and "14/12" in out and "GEM-TODAY-START" in out)

# 7. Client JS regex handles Giá <b>.
html = ("<script>el.innerHTML=el.innerHTML.replace(/(Giá )\\\\$[\\\\d.,]+/,"
        "function(m,g){return g+fmtP(d[0]);});</script>")
out, rep = gate(html)
check("client JS fixed", rep["client_js_fixed"] >= 1
      and "(?:<b[^>]*>)?" in out)

# 8. Idempotence on a composite fixture.
html = (
    '<div class="sec" id="sec-longterm"><h2>SỔ 1</h2>'
    '<div class="alert"><div class="zchip zchip-g" data-achip="XOM">'
    '<span class="ai36tk">XOM</span> · Giá <b>$161,88</b></div>'
    '<div class="gembar"><div class="gembar-track"></div>'
    '<div class="gembar-lbl"><span>Cắt $147</span>'
    '<span>Vùng $155–$164</span><span>Chốt $173→$188</span></div></div>'
    '</div></div>'
    '<div class="sec" id="sec-so3"><h2>SỔ 3</h2><table>'
    '<tr><th>Mã</th></tr>'
    '<tr><td><b>SNDK</b></td><td>$80.00 <span class="up">+1.0%</span></td>'
    '<td><span class="zone">Vùng mua $101–$108 • Bán $120 · '
    'Target $120→$130 • <span class="cut">Cắt <$99</span></span>'
    ' — ghi chú cũ</td><td><span class="badge b-out">⚪</span></td></tr>'
    '</table></div>')
out, _ = gate(html)
out2, _ = gate(out)
check("idempotent", out == out2)
check("no mask placeholder", "\x01" not in out)
check("table zone fixed", "Vùng mua $86–$91" in out
      and "ghi chú cũ" in out)

# 9. Audit classification: PT / contribution / futures / crypto / AH.
html = (
    '<div class="sec" id="sec-so3"><h2>S3</h2>'
    'CLSA nâng TSLA Outperform PT $520. PT TSLA $520.</div>'
    '<div class="sec" id="sec-ltalloc"><h2>LT</h2>'
    'SGOV 💰 Góp tháng: $50 — $100,55 (+0,05%)</div>'
    '<div class="sec" id="sec-club"><h2>CLUB</h2>'
    'ES $7.082,75 (13:59 PT) 🌙 MU 🌙 Giá đêm $765,1 (16:59 PT)</div>'
    '<div class="sec" id="sec-crypto"><h2>CR</h2>'
    'LTC $39.680 Litecoin</div>'
    '<div class="sec" id="sec-news"><h2>NEWS</h2>'
    'AMD ký deal AI $8,2 tỷ. JPMorgan cắt giá mục tiêu Oklo từ $83 '
    'xuống $34.</div>')
prices = dict(PRICES)
prices.update({"AMD": [420.28, 1.0], "OKLO": [18.13, 1.0]})
rep = A.audit(html, prices, ZONES)
bad = sum(len(v["bad"]) for v in rep.values())
exc = sum(len(v.get("exceptions", [])) for v in rep.values())
check("audit exceptions classified, no bad", bad == 0 and exc >= 4,
      f"bad={bad} exc={exc} {rep}")

# 10. Drift extractor sees Giá <b> and data-px.
html = ('<div class="zchip zchip-g" data-achip="UNH">UNH · Giá '
        '<b style="x">$341,69</b></div>'
        '<span data-px="UNHG">UNHG $14,00</span>')
tickers, pairs = D.extract_rendered(html)
check("drift extractor achip", pairs.get("UNH") == [("zchip", 341.69)],
      str(pairs))
check("drift extractor data-px", ("data-px", 14.0) in pairs.get("UNHG", []),
      str(pairs))

# 11. LOTO state label follows synced price (14/12 PRAX in-zone, label
# kept "TRÊN VÙNG MUA" from build day).
html = ('<div class="sec" id="sec-loto"><h2>LOTO</h2>'
        '<div class="alert" data-ticker="UNH"><div class="cn-hdr">'
        '<div class="cn-hdr-l1"><span class="cn-tk">UNH</span> · 🎰 LOTO'
        ' · Giá <b>$385,18</b> <span class="cn-pct cn-up">+4,6%</span>'
        ' · ⚪ TRÊN VÙNG MUA — chờ chỉnh về</div>'
        '<div class="cn-hdr-l2">Vùng mua $335–$350 · Bán $370 · '
        'Target $370→$386 · Cắt &lt;$325 · Sổ 1</div></div></div></div>')
out, _ = gate(html)
check("loto label in-zone", "🟢 TRONG VÙNG MUA" in out
      and "TRÊN VÙNG MUA" not in out, out[:400])
check("loto price synced", "$341,69" in out, out[:400])

# 12. Dividend monthly-plan heading price/pct sync, stale tail dropped
# (14/12 VOO $645,33 "giá đóng cửa 09/12" vs close $641,02).
html = ('<div class="sec" id="sec-dividend"><h2>DIV</h2>'
        '<div class="alert"><span class="ai36tk">UNH</span> '
        '<b style="color:#f87171">🔴 GÃY CẮT</b> — $645,33 '
        '(+0,03% hôm nay · giá đóng cửa 09/12)<br>'
        '<span class="divhl"><b>Vùng mua $335–$350</b></span>'
        '</div></div>')
out, _ = gate(html)
check("dividend plan heading synced", "$341,69" in out
      and "645,33" not in out and "09/12" not in out, out[:400])

# 13. LOTO 🎰 pill price + vehicle đóng line follow quote book
# (15/12: ANT pill $121,64 vs close $129,22; ANTO đóng 11/12 fossil).
PRICES["ANTO"] = [29.64, 9.37]
html = ('<div class="sec" id="sec-loto"><h2>LOTO</h2>'
        '<div class="alert" data-ticker="UNH"><div class="cn-hdr">'
        '<div class="cn-hdr-l1"><span class="cn-tk">UNH</span> · 🎰 LOTO'
        ' · Giá <b>$385,18</b> <span class="cn-pct cn-up">+4,6%</span>'
        ' · ⚪ TRÊN VÙNG MUA — chờ chỉnh về</div></div>'
        '<span>🎰 UNH</span> · <span>💲 Giá $385,18</span> · '
        'Xe 2x: ANTO $26,42 (+9,6% đóng 11/12)</div></div>')
out, _ = gate(html)
check("loto pill price synced", "💲 Giá $341,69" in out, out[:500])
check("loto vehicle synced", "ANTO $29,64 (+9,4% đóng 12/12)" in out,
      out[:600])

# 14. ai36tk dash state label follows zone (15/12 VTV in-zone labelled
# TRÊN VÙNG; AVMC below cut labelled DƯỚI VÙNG).
html = ('<div class="sec" id="sec-lt9"><div class="alert"><b>'
        '<span class="ai36tk">UNH</span> — $341,69 · 🛡️ Phòng thủ · '
        '🟡 TRÊN VÙNG — trên vùng gom, chưa tới bán $370</b></div></div>')
out, _ = gate(html)
check("dash label in-zone", "🟢 TRONG VÙNG" in out
      and "TRÊN VÙNG" not in out, out[:400])

# 15. Leverage no-zone zchip + cn vehicle (giá bảng) price sync.
html = ('<div class="sec" id="sec-leverage"><div class="zchip zchip-n">'
        'UNH<span class="levsrc">🔥</span> · ⚪ CHƯA CÓ VÙNG · '
        'Giá $165,97</div>'
        '<span class="cn-veh-tk">UNHG</span> '
        '<span class="cn-veh-tk">$9,14</span> '
        '<span class="cn-tick">(giá bảng)</span></div>')
out, _ = gate(html)
check("lev noveh price synced", "Giá $341,69" in out, out[:400])
check("cn veh price synced", ">$14</span>" in out or ">$14,00</span>" in out,
      out[:400])

print(f"\n{len(fails)} FAIL" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
