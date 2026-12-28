#!/usr/bin/env python3
"""🎰 LOTO X2–X10 — TRÚNG LỚN (Tom duyệt 12/12/2026).
Rổ vé số 5 mã Sổ 3 trong MỤC RIÊNG sec-loto (12/12/2026 Tom báo
không thấy khi nằm sâu trong sec-boom -> đưa ra mục riêng + nút nav
🎰 LOTO ngay sau 📰 NEWS hàng đầu). Vùng marker LOTO-AUTO trong
sec-loto; boom_build KHÔNG còn chèn LOTO vào sec-boom. Khối khuôn
hiện đại Club/Báu Vật.
Số liệu: báo cáo loto-x2x10-2026-12-12.md (đóng 11/12/2026) + zones.json.
Giá/vùng được board_final_gate đồng bộ mỗi lượt ghi khi mã có trong
prices.json. Không verdict mua/bán, không cam kết trúng.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import board_io

# ticker, giá đóng 11/12, % phiên, pace volume (None = không có số),
# dòng thuốc/chuyện, ghi chú ngắn, xe 2x (None = không có)
ROWS = [
    ("PRAX", 385.18, 4.64, 1.35,
     "💊 Relutrigine — trị động kinh di truyền hiếm · FDA quyết định "
     "27/12/2026 · Ulixacaltamide — trị run vô căn · FDA quyết định "
     "29/01/2027",
     "Hai thuốc đầu tiên của hãng, duyệt là có doanh thu thật. "
     "FDA từ chối là rơi sâu — vé nhị phân thiệt.", None),
    ("BBIO", 89.86, 0.99, 1.03,
     "💊 Infigratinib (uống) — trị bệnh lùn bẩm sinh ở trẻ em · "
     "FDA quyết định 04/02/2027",
     "Đã có thuốc bán thật đỡ lưng. Công ty đã lớn nên nhân đôi "
     "rất khó — vé nổ vừa.", None),
    ("ANT", 121.64, 4.68, None,
     "🤖 Anthropic — vào rổ Nasdaq-100 hiệu lực 21/12/2026, quỹ "
     "chỉ số phải mua · nhưng 15/12 mở khóa 303 triệu cổ phiếu",
     "Chỉ tính sau ngày mở khóa 15/12: giá chỉnh về vùng mà giữ "
     "được mới đẹp. Thủng cắt là kèo chết.",
     "ANTO $26,42 (+9,6% đóng 11/12) · ANTC $35,17 (+9,8% đóng 11/12)"),
    ("GRAL", 90.49, -8.9, 4.5,
     "🩸 Galleri — xét nghiệm máu sàng lọc nhiều loại ung thư, "
     "FDA ĐÃ DUYỆT 15/12/2026, đầu tiên và duy nhất · người từ "
     "50 tuổi · giá tự trả $799",
     "Tom lệnh 17/12 đưa vào thay KMTS (vé đã gãy cắt). Giá ngồi "
     "ngay kệ phát hành thêm $91 — vùng mua là retest kệ này. "
     "Vốn hóa ~$4 tỷ nên vé nổ vừa, x2 rất khó. Bảo hiểm chưa "
     "chắc trả tiền xét nghiệm là rủi ro lớn nhất.", None),
    ("ABVX", 72.00, 0.11, 0.52,
     "💊 Obefazimod — trị viêm loét đại tràng · nộp hồ sơ FDA "
     "cuối 12/2026 · kết quả dự kiến 14/12 (chưa xác minh)",
     "Giá đang bị báo cáo bán khống đè. Hồ sơ sạch là gỡ đè, "
     "FDA soi kỹ là gãy.", None),
]


def cook_rows():
    """Nhóm 🚀 ĐANG NẤU KIỂU MRNA/SMMT (Tom lệnh 12/12/2026 tối):
    mã vốn hóa nhỏ, giá chưa chạy, tin lớn 1–3 tháng, tiền vào sớm.
    Dữ liệu ở loto_cook.json để loto_watch.py dùng chung 1 nguồn."""
    try:
        d = json.load(open(os.path.join(HERE, "loto_cook.json"),
                           encoding="utf-8"))
        return d.get("rows", [])
    except Exception:
        return []

def fda_rows():
    """Nhóm ✅ FDA ĐÃ DUYỆT — GIÁ SẬP (Tom lệnh 17/12/2026)."""
    try:
        d = json.load(open(os.path.join(HERE, "loto_fda.json"),
                           encoding="utf-8"))
        return d.get("rows", [])
    except Exception:
        return []

def hunt_rows():
    """Nhóm 🎯 ĐANG SĂN (Tom lệnh săn x2-x10 17/12/2026)."""
    try:
        d = json.load(open(os.path.join(HERE, "loto_hunt.json"),
                           encoding="utf-8"))
        return d.get("rows", [])
    except Exception:
        return []


def money(x):
    s = f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if s.endswith(",00"):
        s = s[:-3]
    return "$" + s


def pct(x):
    return ("+" if x >= 0 else "−") + f"{abs(x):.1f}".replace(".", ",") + "%"


def block(t, px, pc, pace, drug, note, veh, z, cook=False, trigger=None, fda=False, hunt=False, pace_date="11/12"):
    lo, hi = [float(v) for v in z["entry"][:2]]
    t1, t2 = [float(v) for v in z["targets"][:2]]
    cut = float(z["cut"])
    # thanh vị trí: thang cắt -> chốt 2
    span = t2 - cut
    def pos(v):
        return max(0.0, min(100.0, (v - cut) / span * 100))
    prev = px / (1 + pc / 100.0)
    if px < cut:
        state, dot = "🔴 DƯỚI CẮT", "#f87171"
    elif lo <= px <= hi:
        state, dot = "🟢 TRONG VÙNG MUA", "#4ade80"
    elif px < lo:
        state, dot = "🔵 DƯỚI VÙNG MUA", "#60a5fa"
    else:
        state, dot = "⚪ TRÊN VÙNG MUA — chờ chỉnh về", "#e5e7eb"
    pill = ('background:rgba({c},.55);color:#fff;padding:2px 8px;'
            'border-radius:5px;font-weight:800;font-size:15px')
    pills = (
        '<div class="zonepills" style="margin:3px 0 1px;line-height:2">'
        '<span style="background:linear-gradient(180deg,#ffe066,#f5c518);'
        'color:#111;padding:2px 9px;border-radius:5px;font-weight:900;'
        f'font-size:15.5px">🎰 {t}</span> · '
        f'<span style="{pill.format(c="2,132,199")}">💲 Giá {money(px)}</span> · '
        f'<span style="{pill.format(c="22,163,74")}">🎯 Vùng mua '
        f'{money(lo)}–{money(hi)}</span> · '
        f'<span style="{pill.format(c="220,38,38")}">🔴 Chốt {money(t1)}</span> · '
        f'<span style="{pill.format(c="202,138,4")}">🏁 Chốt xa '
        f'{money(t1)}→{money(t2)}</span> · '
        f'<span style="{pill.format(c="234,88,12")}">⛔ Cắt đóng '
        f'&lt;{money(cut)}</span></div>')
    bar = (
        '<div class="gembar"><div class="gembar-track">'
        f'<div class="gembar-seg" style="left:0%;width:{pos(lo):.1f}%;'
        'background:#dc2626"></div>'
        f'<div class="gembar-seg" style="left:{pos(lo):.1f}%;'
        f'width:{pos(hi)-pos(lo):.1f}%;background:#eab308"></div>'
        f'<div class="gembar-seg" style="left:{pos(hi):.1f}%;'
        f'width:{100-pos(hi):.1f}%;background:#16a34a"></div>'
        f'<div class="gembar-ghost" style="left:{pos(prev):.1f}%"></div>'
        f'<div class="gembar-dot" style="left:{pos(px):.1f}%;'
        f'background:{dot};border-color:{dot};'
        f'box-shadow:0 0 10px 3px {dot}"></div></div>'
        f'<div class="gembar-lbl"><span>Cắt {money(cut)}</span>'
        f'<span>Vùng {money(lo)}–{money(hi)}</span>'
        f'<span>Chốt {money(t1)}→{money(t2)}</span></div></div>')
    if pace is None:
        vol = ('<div class="gemvol">💰 Dòng tiền ' + pace_date + ': 138 triệu '
               'cổ phiếu đổi tay — tiền vào rất mạnh</div>')
    else:
        word = ("rất mạnh" if pace >= 2 else "mạnh" if pace >= 1.5
                else "bình thường" if pace >= 0.8 else "yếu")
        glow = " gld" if pace >= 1.5 else ""
        vol = (f'<div class="gemvol">💰 Dòng tiền {pace_date}: tiền vào '
               f'{word} — gấp {str(pace).replace(".", ",")} lần '
               f'ngày thường</div>'
               f'<div class="gemvolbar"><div class="gemvolbar-track">'
               f'<div class="gemvolbar-fill{glow}" '
               f'style="width:{min(100, pace/2.5*100):.0f}%"></div></div>'
               f'<span class="gemvolbar-txt">gấp '
               f'{str(pace).replace(".", ",")} lần ngày thường</span></div>')
    veh_line = (f'<div class="cn-veh">🚗 Xe 2x: {veh}</div>' if veh
                else f'<div class="cn-noveh"><span class="cn-tk">{t}</span>'
                     ' · Không có xe 2x</div>')
    ladder = (
        '<div class="pb-ladder">'
        '<span class="pb-step on-cook"><span class="pb-step-name">'
        '🎟️ VÉ 1</span><span class="pb-step-cap">Vào vùng · 1/3</span></span>'
        '<span class="pb-arrow">→</span>'
        '<span class="pb-step"><span class="pb-step-name">🔥 CHẠY ĐÚNG'
        '</span><span class="pb-step-cap">Phá mốc · tổng 2/3</span></span>'
        '<span class="pb-arrow">→</span>'
        '<span class="pb-step"><span class="pb-step-name">🚀 TRÚNG LỚN'
        '</span><span class="pb-step-cap">Đủ 100% · chốt bớt lấy vốn'
        '</span></span></div>')
    badge = ('🎯 ĐANG SĂN — CHỜ CHỖ TRỐNG LÊN VÉ · Sổ 3 · tiền vé nhỏ'
             if hunt else
             '✅ FDA ĐÃ DUYỆT — GIÁ SẬP VỀ ĐÁY · Sổ 3 · tiền vé nhỏ'
             if fda else
             '🚀 ĐANG NẤU KIỂU MRNA/SMMT · Sổ 3 · chưa phải vé chính'
             if cook else
             '🎰 VÉ SỐ X2–X10 · Sổ 3 · tiền vé nhỏ, coi như mất')
    grp = '🎯 ĐANG SĂN' if hunt else '✅ FDA DUYỆT' if fda else '🚀 ĐANG NẤU' if cook else '🎰 LOTO'
    trig = (f' · Mốc thăng vé {money(trigger)} + tiền vào gấp 1,5 lần'
            if (cook or fda or hunt) and trigger else '')
    return (
        f'<div class="alert gemblock pb-block" data-ticker="{t}" '
        f'data-lo="{lo}" data-hi="{hi}" data-cut="{cut}" '
        f'data-t1="{t1}" data-t2="{t2}">'
        f'<div class="specpick">{badge}</div>'
        f'<div class="cn-hdr"><div class="cn-hdr-l1">'
        f'<span class="cn-tk">{t}</span> · {grp} · Giá '
        f'<b>{money(px)}</b> <span class="cn-pct cn-'
        f'{"up" if pc >= 0 else "dn"}">{pct(pc)}</span> · {state}</div>'
        f'<div class="cn-hdr-l2">Vùng mua {money(lo)}–{money(hi)} · '
        f'Bán {money(t1)} · Target {money(t1)}→{money(t2)} · '
        f'Cắt &lt;{money(cut)} · Sổ 3{trig}</div></div>'
        f'<div class="pb-drug">{drug}</div>'
        f'{veh_line}{pills}{bar}{vol}'
        f'<div class="gemreason">📝 {note}</div>'
        '<div class="pb-stage">🧩 NẠP TỪ TỪ: giá về vùng mua mới '
        'vào 1/3 · chạy đúng phá mốc kèm tiền vào mới thêm tới 2/3 · '
        'chạy 30–50% chốt bớt lấy vốn về, phần còn lại để mơ trúng lớn · '
        f'đóng dưới cắt {money(cut)} là bỏ vé, không nạp thêm gỡ.</div>'
        f'{ladder}'
        '<br><span class="t blkfoot">Giá đóng 11/12/2026 · '
        + ('nhóm ĐANG NẤU kiểu MRNA/SMMT, Tom lệnh 12/12'
           if cook else 'rổ vé số Tom duyệt 12/12')
        + '</span></div>')


def render():
    zones = json.load(open(os.path.join(HERE, "zones.json"),
                           encoding="utf-8"))
    blocks = "".join(block(t, px, pc, pace, drug, note, veh, zones[t])
                     for t, px, pc, pace, drug, note, veh in ROWS)
    cook = "".join(
        block(r["ticker"], r["px"], r["pc"], r.get("pace"), r["drug"],
              r["note"], r.get("veh"), zones[r["ticker"]], cook=True,
              trigger=r.get("trigger"),
              pace_date=r.get("pace_date", "11/12"))
        for r in cook_rows() if r["ticker"] in zones)
    if cook:
        blocks += (
            '<!-- LOTO-COOK -->'
            '<div class="pb-group-h" style="margin-top:14px">'
            '🚀 ĐANG NẤU KIỂU MRNA/SMMT — CHƯA CHẠY, CHỜ BÙNG NỔ</div>'
            '<div class="alert secdef" style="border-left:5px solid '
            '#f5c518;background:rgba(245,197,24,.10);font-size:14px;'
            'line-height:1.5">🚀 <b>ĐANG NẤU</b> — mã kiểu MRNA chạy '
            '$25→$250, SMMT chạy $9→$27 lúc còn nhỏ: <b>vốn hóa nhỏ · '
            'giá chưa chạy · tin lớn 1–3 tháng tới · tiền bắt đầu vào '
            'sớm</b>. Chưa phải vé chính. Mã nào <b>phá mốc kích hoạt '
            'kèm tiền vào gấp 1,5 lần ngày thường</b> mới thăng lên vé '
            'chính và reo chuông. Gãy cắt là bỏ. Không ai cam kết '
            'nhân đôi, nhân mười.</div>'
            + cook + '<!-- /LOTO-COOK -->')
    fda = "".join(
        block(r["ticker"], r["px"], r["pc"], r.get("pace"), r["drug"],
              r["note"], r.get("veh"), zones[r["ticker"]], fda=True,
              trigger=r.get("trigger"),
              pace_date=r.get("pace_date", "11/12"))
        for r in fda_rows() if r["ticker"] in zones)
    if fda:
        blocks += (
            '<!-- LOTO-FDA -->'
            '<div class="pb-group-h" style="margin-top:14px">'
            '✅ FDA ĐÃ DUYỆT — GIÁ SẬP VỀ ĐÁY, CHỜ TIỀN THẬT</div>'
            '<div class="alert secdef" style="border-left:5px solid '
            '#4ade80;background:rgba(74,222,128,.10);font-size:14px;'
            'line-height:1.5">✅ <b>FDA ĐÃ DUYỆT</b> — rủi ro bị từ chối '
            'đã qua, nhưng giá sập về gần đáy sau tin vì bán tin tốt, '
            'phát hành thêm cổ phiếu hoặc kiện tụng. Cửa chính là '
            '<b>x2 từ đáy</b> khi doanh thu bán thuốc chứng minh được, '
            'không hứa x10. Phá mốc kèm tiền vào gấp 1,5 lần mới thăng '
            'vé chính. Gãy cắt là bỏ.</div>'
            + fda + '<!-- /LOTO-FDA -->')
    hunt = "".join(
        block(r["ticker"], r["px"], r["pc"], r.get("pace"), r["drug"],
              r["note"], r.get("veh"), zones[r["ticker"]], hunt=True,
              trigger=r.get("trigger"),
              pace_date=r.get("pace_date", "11/12"))
        for r in hunt_rows() if r["ticker"] in zones)
    if hunt:
        blocks += (
            '<!-- LOTO-HUNT -->'
            '<div class="pb-group-h" style="margin-top:14px">'
            '🎯 ĐANG SĂN — MÃ MỚI QUÉT ĐƯỢC, CHỜ LÊN VÉ</div>'
            '<div class="alert secdef" style="border-left:5px solid '
            '#f472b6;background:rgba(244,114,182,.10);font-size:14px;'
            'line-height:1.5">🎯 <b>ĐANG SĂN</b> — Iggy quét lịch FDA '
            '90 ngày tới mỗi tuần: vốn hóa nhỏ, ngày quyết định rõ, '
            'giá chưa chạy. Vé chính hoặc Đang Nấu trống chỗ, hoặc mã '
            'này phá mốc kèm tiền vào gấp 1,5 lần, là thăng lên. '
            'Chưa phải vé chính.</div>'
            + hunt + '<!-- /LOTO-HUNT -->')
    return ('<!-- LOTO-AUTO -->'
            '<div class="boomradar"><div class="pb-group-h">'
            '🎰 LOTO X2–X10 — TRÚNG LỚN</div>'
            '<div class="alert secdef" style="border-left:5px solid '
            '#f5c518;background:rgba(245,197,24,.10);font-size:14px;'
            'line-height:1.5">🎰 <b>RỔ VÉ SỐ 5 MÃ</b> — tiền vé nhỏ cố '
            'định của Sổ 3, coi như mất từ đầu, <b>không nạp thêm gỡ</b>. '
            'Mỗi vé một chuyện lớn sắp xảy ra. Chạy 30–50% chốt bớt lấy '
            'vốn về, phần còn lại để mơ nhân đôi, nhân mười. Gãy cắt là '
            'bỏ vé. Không ai cam kết trúng — vé số là cược chuyện lớn '
            'nổ ra.</div>'
            + blocks + '</div><!-- /LOTO-AUTO -->')


NAV_LINK = ('<a href="muc.html?s=sec-loto" class="tnav">'
            '🎰 LOTO</a>')


def render_section():
    return ('<div class="sec" id="sec-loto">\n'
            '<h2>🎰 LOTO X2–X10 — TRÚNG LỚN</h2>\n'
            + render() + '\n</div>')


def _balanced_end(html, start):
    depth = 0
    for m in re.finditer(r'<div\b[^>]*>|</div>', html[start:]):
        depth += -1 if m.group(0).startswith('</') else 1
        if depth == 0:
            return start + m.end()
    return None


def apply(html):
    """Đưa LOTO ra mục riêng sec-loto + nút nav đầu hàng. Idempotent:
    gỡ sec-loto cũ, gỡ vùng LOTO-AUTO cũ trong sec-boom, gỡ nút nav
    LOTO cũ rồi chèn lại đúng 1 bản mỗi thứ."""
    # 1. Gỡ mục sec-loto cũ (span cân bằng div).
    while True:
        i = html.find('<div class="sec" id="sec-loto">')
        if i == -1:
            break
        e = _balanced_end(html, i)
        assert e is not None, "sec-loto cũ lệch div"
        if html[e:e + 1] == "\n":
            e += 1
        html = html[:i] + html[e:]
    # 2. Gỡ vùng LOTO-AUTO cũ còn nằm trong sec-boom (không trùng lặp).
    html = re.sub(r"<!-- LOTO-AUTO -->.*?<!-- /LOTO-AUTO -->", "",
                  html, flags=re.S)
    # 3. Nút nav 🎰 LOTO ngay sau 📰 NEWS (hàng đầu, thấy ngay),
    #    mở trang riêng muc.html?s=sec-loto — không anchor trong trang.
    html = re.sub(r'\s*<a href="muc\.html\?s=sec-loto"[^>]*>[^<]*</a>',
                  '', html)
    m = re.search(r'<a href="#" class="tnav" id="newsToggle".*?</a>',
                  html, re.S)
    assert m, "không thấy nút NEWS trên topnav"
    html = html[:m.end()] + "\n  " + NAV_LINK + html[m.end():]
    # 4. Chèn sec-loto trước sec-special (ngay sau sec-bauvat) —
    #    tránh span sec-special->sec-boom mà lượt dựng sáng thay nguyên
    #    khối, và tránh span sec-bauvat của gem_section.
    sec = render_section()
    for anchor in ('<div class="sec" id="sec-special">',
                   '<div class="sec" id="sec-boom">',
                   '<div class="footer"'):
        i = html.find(anchor)
        if i != -1:
            return html[:i] + sec + "\n" + html[i:]
    raise AssertionError("không thấy điểm chèn sec-loto")


def ensure_loto(html):
    """Final gate gọi mỗi lượt ghi: sec-loto + nút nav + nhóm ĐANG NẤU
    còn nguyên thì không đụng (giữ giá đã đồng bộ); thiếu là dựng lại
    nguyên mục từ builder. Idempotent."""
    if ('id="sec-loto"' in html and 'muc.html?s=sec-loto' in html
            and (not cook_rows() or 'LOTO-COOK' in html)
            and (not fda_rows() or 'LOTO-FDA' in html)
            and (not hunt_rows() or 'LOTO-HUNT' in html)):
        return html
    return apply(html)


def main():
    for attempt in range(3):
        html, base = board_io.read_canon_guarded()
        new = apply(html)
        ok, v = board_io.write_canon(new, base)
        if ok:
            print(f"LOTO OK version={v}")
            return 0
        print(f"LOTO retry {attempt+1}: {v}")
    print("LOTO FAIL ghi bảng không được sau 3 lần")
    return 1


if __name__ == "__main__":
    sys.exit(main())
