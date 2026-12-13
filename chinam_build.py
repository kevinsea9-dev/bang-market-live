#!/usr/bin/env python3
"""📖 CHỈ NAM — BÀI CŨ khôi phục theo lệnh Tom 16:26 PT 12/12/2026.

Tom không thích bài mới viết 15:36 PT 12/12, thích bài cũ
("CHỈ NAM KIẾM TIỀN — đọc để tồn tại trong market", khôi phục nguyên
văn từ .en_work/index_20261212_1536.html, bản gốc lưu ở
chinam_old_goc_20261212.html). Chỉ chỉnh tối thiểu cho đúng hiện
tại: bối cảnh năm sóng gió/chiến tranh/lạm phát/thiên tai, đèn đỏ
phòng thủ, ít chuông chắc tay từ 14/12. Giữ nguyên hồn, giọng,
cấu trúc bài cũ — không viết lại thành bài mới.

Mục sec-chinam nằm trực tiếp trên bảng chính. Tom sửa 16:28 PT
12/12 và nhắc lại 16:36 PT: "bỏ mục trang riêng đi, thay vào
chỉ nam" — tức bỏ nút nav 📄 TRANG RIÊNG TỪNG MỤC (href muc.html,
nằm sau ETF/LONG TERM, trước DRAM) và đưa nút 📖 CHỈ NAM vào
đúng chỗ của nút bị bỏ đó. Chỉ còn 1 nút Chỉ Nam duy nhất, neo
thẳng tới mục #sec-chinam trên bảng, không mở muc.html nữa.

Bền vững: ensure_chinam() là hàm thuần idempotent, board_final_gate
gọi ở chốt cuối mỗi lượt ghi (marker CHINAM-AUTO) — writer nào dựng
lại/xóa mục cũng được gắn lại nguyên vẹn. Không dùng class alert nên
prune/healthcheck quét alert cũ không đụng tới. Không verdict mua/bán,
không hứa gỡ vốn, không hứa nhân hai nhân mười.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

NAV = '<a href="#sec-chinam" class="tnav">📖 CHỈ NAM</a>'

_P = 'style="margin:0 0 12px"'
_H = ('style="margin:20px 0 8px;font-size:19px;line-height:1.35;'
      'color:#f5c518"')
_KEY = ('style="margin:14px 0;padding:12px 14px;border:1px solid '
        'rgba(245,197,24,.55);border-radius:10px;'
        'background:rgba(245,197,24,.08);font-weight:700"')


def _p(text):
    return f"<p {_P}>{text}</p>"


def _h(text):
    return f"<h3 {_H}>{text}</h3>"


def _key(text):
    return f"<p {_KEY}>{text}</p>"


# Tom 17:12-17:13 PT 12/12/2026: nội dung CHÍNH bài cũ, trình bày
# đẹp dễ xem, giọng tình cảm hay, thuyết phục cao. Không quay lại
# bài mới dài Tom đã chê; không lịch tuần, không mã stocks.
def _card(title, body):
    return ('<div class="cn-card"><h3>' + title + '</h3><p>' + body
            + '</p></div>')


ARTICLE = chr(10).join([
    '<p class="cn-open">Gửi anh, và gửi mọi người đang đọc bảng này '
    'cùng nhau. Một năm sóng gió nối sóng gió: chiến tranh chưa yên, '
    'lạm phát cao, giá cả mọi thứ đều tăng, thiên tai dồn dập. '
    'Ngoài đời đã khó, vào market lại thêm lên xuống thất thường. '
    '<b>Năm nay thua nặng không phải lỗi riêng của ai</b> — người '
    'giỏi cũng đau. Hiểu vậy để bớt tự trách, rồi giữ vốn mà đi '
    'tiếp cho vững.</p>',
    _card("📊 Một năm có bao nhiêu sóng?",
          "S&amp;P 500 từ 1950: trung bình <b>3–5 lần</b> rũ 5%+, "
          "<b>~1 lần</b> chỉnh 10%+ mỗi năm, <b>cứ 4–7 năm</b> một "
          "đợt gấu 20%+. <b>Đỏ là bình thường — xanh mới là phần "
          "thưởng.</b> Sóng tới không phải để mình hoảng, mà để mình "
          "biết chờ đúng lúc."),
    _card("🗓️ Tháng nào làm gì",
          "<b>Tháng 9</b> tệ nhất lịch sử → giữ tiền. <b>Tháng 10</b> "
          "là tháng của đáy (1987, 2008, 2022) → canh bắt đáy, đừng "
          "sợ đỏ. <b>Tháng 11→4</b> thường là mùa ăn, <b>nhưng năm "
          "nay chưa:</b> đèn 🔴 <b>PHÒNG THỦ</b> từ 23/10, đóng "
          "11/12 SPY $705,29 / QQQ $640,57 vẫn dưới MA20 → phòng "
          "thủ trước. <b>Tháng 5→8</b> lình xình → chọn lọc, giữ vốn."),
    _card("🎯 Cơ hội đến lúc nào",
          "😨 <b>VIX &gt; 25–30</b> = hoảng loạn = lúc ngửi mùi tiền. "
          "😱 <b>Capitulation</b> — rớt sâu, volume lớn, tay to đỡ — "
          "là lúc gom. 🏷️ <b>Hàng giảm giá</b> ≥20% so đỉnh 52 tuần "
          "là đồ hiệu sale. Giá về <b>vùng mua</b> mới xét, không "
          "đuổi theo xanh. Và từ Thứ Hai 14/12: <b>ít chuông — chắc "
          "tay</b>, chỉ reo khi thiệt sự đáng; cuối tuần đếm đúng/sai "
          "chuông, học bằng số thật."),
    _card("💀 Bài học xương máu",
          "① Không cắt lỗ — lỗ 10% thành 50%. ② Trung bình giá dao "
          "đang rơi không kế hoạch. ③ Đu đỉnh FOMO — mua đỉnh của "
          "người khác. ④ All-in một lần — hết đạn đúng lúc cơ hội "
          "thật tới. ⑤ Thiếu kiên nhẫn — cơ hội thật chỉ đến vài "
          "lần/năm. ⑥ Nghe chuông quá nhiều — vào ra liên tục, tiền "
          "rỉ từng giọt."),
    _card("🛡️ Bảo quản vốn",
          "Còn vốn là còn cơ hội. <b>Cắt cứng không thương lượng</b> "
          "• 3 sổ <b>70/20/10</b> tách bạch, không bù lỗ chéo • giá "
          "về vùng mua, chốt/cắt vẽ sẵn, <b>nến đóng là phán "
          "quyết</b> • tiền mặt cũng là một vị thế — <b>đứng ngoài "
          "cũng là một vị thế</b>."),
    '<p class="keyline cn-key"><b>🔑 KEY:</b> Kiên nhẫn &gt; thông '
    'minh. Vốn &gt; lợi nhuận. Cắt lỗ là bảo hiểm, không phải thất '
    'bại. Mỗi năm chỉ cần đúng 2–3 sóng lớn là đủ sống.</p>',
    '<p class="cn-close">Thua một năm nặng không nói lên mình là '
    'người thua. Mình chậm lại, giữ vốn, ít chuông, chắc tay — '
    '<b>mọi người cùng nhau kiếm tiền, và bảo quản vốn của mình</b>. '
    'Qua mùa bão này, còn vốn, còn niềm tin, còn nhau là còn tất '
    'cả để làm lại cho đúng. 🌱</p>',
    '<p class="disclaimer">Vùng giá chỉ là tham chiếu kỹ thuật, '
    'không phải lệnh mua/bán. Mỗi người giữ tiền của mình bằng kỷ '
    'luật của mình.</p>',
])


# Tom 16:48 PT 12/12/2026: "Anh mo mục chi nam co bai viet thôi" —
# trong mục sec-chinam CHỈ còn bài viết (tiêu đề + toàn văn +
# disclaimer). Style/script nhảy neo nằm NGOÀI mục, cuối trang.
SECTION = (
    '<div class="sec" id="sec-chinam">\n'
    "  <h2>📖 CHỈ NAM KIẾM TIỀN — đọc để tồn tại trong market</h2>\n"
    '  <div class="guide">\n  '
    + ARTICLE
    + "\n  </div>\n</div>"
)

JUMP = (
    "<!-- CHINAM-JUMP -->\n"
    # margin-bottom: bài ngắn ở cuối bảng, cần khoảng cuộn để tiêu
    # đề lên được đầu màn hình — không thì mục ngay trên (lịch tuần/
    # mã) còn hiện trong khung nhìn, Tom tưởng nằm trong Chỉ Nam
    # (17:11 PT 12/12: "Sao có lịch tuần này trong mục chi nam vậy").
    "<style>#sec-chinam{scroll-margin-top:130px;margin-bottom:55vh}#sec-chinam .guide{font-size:16.5px;line-height:1.65}#sec-chinam .cn-open{margin:0 0 14px}#sec-chinam .cn-card{border:1px solid rgba(245,197,24,.35);border-radius:12px;padding:12px 14px;margin:0 0 12px;background:rgba(245,197,24,.05)}#sec-chinam .cn-card h3{margin:0 0 6px;font-size:18px;color:#f5c518}#sec-chinam .cn-card p{margin:0}#sec-chinam .cn-key{border:1px solid rgba(245,197,24,.6);border-radius:12px;padding:12px 14px;background:rgba(245,197,24,.1)}#sec-chinam .cn-close{margin:14px 0}</style>\n"
    "<script>(function(){"
    "function go(){var e=document.getElementById('sec-chinam');"
    "if(e)e.scrollIntoView({behavior:'smooth',block:'start'});}"
    "document.addEventListener('click',function(ev){"
    "var a=ev.target.closest&&ev.target.closest('a[href=\"#sec-chinam\"]');"
    "if(a){try{sessionStorage.setItem('chinamJump',String(Date.now()));}catch(e){}"
    "setTimeout(go,50);}});"
    "function restore(){var t=0;"
    "try{t=+sessionStorage.getItem('chinamJump')||0;}catch(e){}"
    "if(location.hash==='#sec-chinam'||(t&&Date.now()-t<180000)){"
    "try{sessionStorage.setItem('chinamJump',String(Date.now()));}catch(e){}"
    "setTimeout(go,350);}}"
    "if(document.readyState==='loading')"
    "document.addEventListener('DOMContentLoaded',restore);else restore();"
    "})();</script>\n"
    "<!-- /CHINAM-JUMP -->"
)


def _balanced_end(html, start, tag="div"):
    depth = 0
    for m in re.finditer(rf"<{tag}\b[^>]*>|</{tag}>", html[start:]):
        if m.group(0).startswith("</"):
            depth -= 1
            if depth == 0:
                return start + m.end()
        else:
            depth += 1
    return None


def _relocate_lich_tuan(html):
    """📅 LỊCH TUẦN NÀY về đúng nhà: ngay sau sec-plan (Kế Hoạch).

    Tom 17:11 PT 12/12: "Sao có lịch tuần này trong mục chi nam
    vậy" — khối lịch (div.sec không id) nằm cuối bảng ngay trước
    sec-chinam nên mở Chỉ Nam thấy lịch lẫn vào. Không xóa lịch
    khỏi bảng, chỉ dời về mục kế hoạch. Idempotent."""
    m = re.search(r"<h2>📅 LỊCH TUẦN NÀY</h2>", html)
    if not m:
        return html
    start = html.rfind('<div class="sec">', 0, m.start())
    if start == -1:
        return html
    end = _balanced_end(html, start)
    if not end:
        return html
    block = html[start:end]
    html = html[:start] + html[end:]
    p = re.search(r'<div class="sec" id="sec-plan">', html)
    if not p:
        # Không có sec-plan: trả lịch về chỗ cũ, không làm mất lịch.
        return html[:start] + block + html[start:]
    pend = _balanced_end(html, p.start())
    if not pend:
        return html[:start] + block + html[start:]
    return html[:pend] + "\n" + block + html[pend:]


def ensure_chinam(html):
    """Idempotent: sec-chinam = SECTION; bỏ nút 📄 TRANG RIÊNG TỪNG
    MỤC, nút 📖 CHỈ NAM thay đúng chỗ của nó (Tom 16:36 PT 12/12)."""
    # 0) Lịch tuần về mục Kế Hoạch, không nằm cạnh/trong Chỉ Nam.
    html = _relocate_lich_tuan(html)
    # 1) Nội dung mục: gỡ nguyên khối sec-chinam (cân bằng div) ở
    #    bất kỳ đâu — writer nào chèn khối mã vào mục cũng bị gỡ —
    #    rồi đặt mục ở CUỐI bảng. Tom 16:49 PT 12/12: mở Chỉ Nam
    #    thấy mã stocks trong đó (mục HOT đầy mã nằm ngay dưới bài
    #    cũ). Ở cuối bảng, dưới bài không còn mục mã nào nữa.
    while True:
        m = re.search(r'<div class="sec" id="sec-chinam">', html)
        if not m:
            break
        end = _balanced_end(html, m.start())
        if not end:
            break
        html = html[:m.start()] + html[end:]
    # 1b) Style/script nhảy neo: ngoài mục, cuối trang, đúng 1 bản.
    html = re.sub(r"<!-- CHINAM-JUMP -->.*?<!-- /CHINAM-JUMP -->\n?",
                  "", html, flags=re.S)
    block = SECTION + "\n" + JUMP + "\n"
    if "</body>" in html:
        html = html.replace("</body>", block + "</body>", 1)
    else:
        html = html + "\n" + block
    # 2) Nút nav: gỡ mọi nút chinam cũ trước.
    for needle in ('<a href="muc.html?s=sec-chinam"',
                   '<a href="#sec-chinam"'):
        while needle in html:
            i = html.find(needle)
            j = html.find("</a>", i)
            if j == -1:
                break
            html = html[:i].rstrip() + html[j + 4:]
    # Bảng tự reload khi version đổi: giữ nguyên #hash để đang đọc
    # Chỉ Nam không bị văng về đầu trang (Tom bỏ trang riêng 16:28).
    html = html.replace(
        "location.href=location.pathname+'?v='+Date.now();",
        "location.href=location.pathname+'?v='+Date.now()+location.hash;")
    # 3) Bỏ nút 📄 TRANG RIÊNG TỪNG MỤC, Chỉ Nam thay đúng chỗ đó
    #    (Tom nhắc lại 16:36 PT 12/12). Writer nào dựng lại nút
    #    trang riêng cũng bị thay ở chốt cuối này.
    trang_rieng = re.compile(
        r'<a[^>]+href="muc\.html"[^>]*>[^<]*TRANG RIÊNG[^<]*</a>')
    html, n = trang_rieng.subn(NAV, html, count=1)
    html = trang_rieng.sub("", html)  # bản sao thừa nếu có
    if n == 0:
        # Không còn nút trang riêng (đã thay ở lượt trước): giữ
        # Chỉ Nam ở chỗ cũ của nó — ngay trước nút DRAM nếu có,
        # không thì sau LOTO.
        dram = html.find('<a href="muc.html?s=sec-dram"')
        if dram != -1:
            html = html[:dram] + NAV + "\n  " + html[dram:]
        else:
            loto = html.find('<a href="muc.html?s=sec-loto"')
            if loto != -1:
                j = html.find("</a>", loto)
                if j != -1:
                    html = html[:j + 4] + "\n  " + NAV + html[j + 4:]
    return html


def main():
    sys.path.insert(0, HERE)
    import board_io
    for attempt in range(3):
        html, ver = board_io.read_canon_guarded()
        out = ensure_chinam(html)
        ok, why = board_io.write_canon(out, ver)
        print(f"CHINAM attempt={attempt + 1} ok={ok} {why}")
        if ok:
            return 0
        if "STALE" not in str(why):
            return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
