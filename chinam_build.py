#!/usr/bin/env python3
"""📖 CHỈ NAM — bài chia sẻ market (Tom lệnh 15:36 PT 12/12/2026).

Tom: viết lại bài chỉ nam cho hay, nhiều tình cảm, chia sẻ market cho
mọi người — năm nay thua quá nặng nề, phải làm gì khi market biến
động như vậy — rồi thay vào mục trang riêng.

Mục riêng sec-chinam (đã có sẵn) + nút nav 📖 CHỈ NAM mở
muc.html?s=sec-chinam (trang riêng, không anchor). Nút được đưa lên
ngay sau 🎰 LOTO ở hàng đầu cho dễ thấy — bài này là bài đọc trước
khi ra tay, không chôn cuối hàng.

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

NAV = '<a href="muc.html?s=sec-chinam" class="tnav">📖 CHỈ NAM</a>'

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


ARTICLE = "\n".join([
    _p("Gửi anh, và gửi mọi người đang đọc bảng này cùng nhau."),
    _p("Nhìn lại một năm qua, thiệt tình là một năm quá nhiều biến động. "
       "Chiến tranh chưa yên, thiên tai dồn dập, tin xấu nối tin xấu. "
       "Lạm phát tăng cao, "
       "giá cả mọi thứ đều tăng — tiền chợ, tiền xăng, tiền nhà, "
       "cái gì cũng mắc hơn, trong khi tiền kiếm được thì khó hơn. "
       "Ngoài đời đã chật vật, bước vào market lại thêm sóng gió: "
       "lãi suất cao, tin tức giật cục, giá lên xuống không cho ai "
       "kịp thở."),
    _p("Trong một năm như vậy, thua không phải lỗi riêng của ai. "
       "Người giỏi cũng đau, người cẩn thận cũng mất. Tiền khó kiếm "
       "mà dễ mất — đó là bức tranh chung của năm nay, không phải "
       "một mình mình kém. Hiểu vậy để bớt tự trách, rồi mới tỉnh táo "
       "nghĩ tiếp: giờ phải làm gì để giữ vốn và đi tiếp cho vững."),
    _p("Market trong một năm qua cũng y như vậy: sóng gió nối sóng gió. "
       "Có đợt lên ào ào làm ai cũng tưởng mùa xuân tới, rồi quay đầu "
       "xuống không phanh. Có đợt đỏ dài ngày, vừa hồi một chút đã bị "
       "tin chiến tranh, số lạm phát, hay một cơn thiên tai ở đâu đó "
       "kéo sập lại. Lên xuống thất thường như vậy, người trong market "
       "mệt không chỉ vì mất tiền, mà vì không biết ngày mai tin gì tới."),
    _p("Vậy mình làm gì trong market, theo hướng chỉ nam nào? "
       "Câu trả lời của mình sau một năm sóng gió chỉ gọn trong mấy chữ: "
       "<b>giữ vốn trước, ít chuông chắc tay, chỉ ra tay khi giá về vùng "
       "đã vẽ và có mốc cắt cứng, ba sổ tách bạch, nến đóng là phán "
       "quyết, chuẩn bị sẵn cả hai chiều lên và xuống — và nhớ rằng "
       "đứng ngoài cũng là một vị thế.</b> Phần dưới đây là cách mình "
       "đi theo hướng đó, chia sẻ thiệt lòng với mọi người."),
    _p("Năm nay thua nặng thiệt. Nói thẳng vậy cho nhẹ lòng, "
       "chứ giấu trong bụng chỉ thêm mệt. Có những tuần mở tài khoản ra "
       "là thấy đỏ, đóng lại vẫn thấy đỏ trong đầu. Tiền mất đã đau, "
       "mà đau hơn là cảm giác mình cố hết sức rồi vẫn thua, "
       "không biết sai ở đâu."),
    _p("Bài này không hứa gỡ vốn. Không ai hứa được chuyện đó cho "
       "trung thực. Bài này chỉ chia sẻ một điều mình học được bằng "
       "tiền thật năm nay: <b>khi market biến động dữ, cách sống sót "
       "không phải là nhanh hơn — mà là chậm lại, ít ra tay hơn, "
       "và chắc tay hơn.</b>"),
    _h("🌊 Vì sao market lúc này giết tiền"),
    _p("Market năm nay không đi một chiều cho mình dễ thở. "
       "Sáng xanh, trưa đỏ, chiều lại xanh. Giá vừa nhích lên tưởng "
       "bùng nổ, quay đầu rơi liền. Vừa rơi tưởng sập, lại bật lên "
       "làm mình tiếc."),
    _p("Cái bẫy nằm ở chỗ đó. Thấy xanh thì sợ lỡ, nhảy vào. "
       "Vừa vào thì đỏ, sợ mất thêm, bán ra. Bán xong nó xanh lại, "
       "tức, vào lại giá cao hơn. Cứ vậy, mỗi vòng mất một ít. "
       "Không phải mình dở. Là nhịp đảo chiều nhanh quá, "
       "tay mình chạy theo từng nhịp thì tiền rỉ ra từng giọt."),
    _p("Mình đã ngồi đếm lại thiệt kỹ những tiếng chuông báo trong "
       "tuần vừa rồi. Kết quả buồn mà thật: <b>chuông reo quá nhiều, "
       "và trong market đảo chiều liên tục, phần lớn chuông đến trễ "
       "hoặc sai nhịp.</b> Theo chuông mà vào ra liên tục thì thua "
       "thêm, chứ không đỡ thua. Nhận ra điều đó đau, nhưng nhận ra "
       "được là bắt đầu sửa được."),
    _p("Đèn của bảng mình vẫn là 🔴 <b>PHÒNG THỦ</b> từ ngày 23/10. "
       "Đóng cửa ngày 11/12, hai chỉ số lớn SPY và QQQ vẫn nằm dưới "
       "đường trung bình 20 phiên. Nói dễ hiểu: xu hướng ngắn hạn "
       "chưa lành. Trong mùa này, đánh như mùa nắng là tự làm khó mình."),
    _h("🔕 Ý hay nhất mình rút ra: ít chuông — chắc tay"),
    _p("Từ thứ Hai 14/12, mình đổi cách canh. Không còn reo chuông "
       "cho mọi nhịp nhích giá nữa. Trong đèn đỏ, chuông chỉ reo khi "
       "thiệt sự đáng: giá gãy mốc cắt phải bảo vệ vốn, mã tốt rơi sâu "
       "vào vùng mua mà tiền lớn thiệt sự vào đỡ, hoặc giá phá mốc "
       "bằng nến đóng cửa kèm dòng tiền mạnh."),
    _p("Còn những nhịp bật nhỏ, những cú nhảy đầu phiên, tiền vào "
       "thoáng qua — vẫn hiện trên bảng cho mọi người xem, nhưng "
       "không reo chuông kéo tay mình nữa. <b>Ít chuông không phải "
       "là bỏ mặc. Ít chuông là để mỗi tiếng chuông còn đáng nghe.</b>"),
    _p("Và mỗi cuối tuần, mình đếm lại chuông đúng bao nhiêu, "
       "sai bao nhiêu, nói rõ với nhau. Cái nào sai hoài thì tắt. "
       "Cái nào đúng thiệt mới được reo tiếp. Mình học bằng số thật, "
       "không học bằng cảm giác."),
    _h("🛡️ Phải làm gì khi market biến động như vậy"),
    _p("<b>1. Giữ vốn trước, kiếm tiền sau.</b> Còn vốn là còn cơ hội. "
       "Mất vốn rồi, cơ hội đẹp tới cũng chỉ đứng nhìn. Trong mùa bão, "
       "giữ được tiền đã là một thắng lợi."),
    _p("<b>2. Đứng ngoài cũng là một vị thế.</b> Tiền mặt nằm yên "
       "không phải là thua. Nó là đạn còn nguyên trong túi, chờ đúng "
       "lúc mới dùng. Không ai bắt mình phải có mặt trong mọi phiên."),
    _p("<b>3. Chỉ ra tay khi đủ điều kiện.</b> Mã phải tốt, giá phải "
       "về vùng mua đã vẽ sẵn, tiền lớn phải thiệt sự vào, và phải có "
       "mốc cắt cứng rõ ràng. Thiếu một điều thì chỉ xem, không vào. "
       "Đẹp mà chưa đủ điều kiện thì vẫn là chưa."),
    _p("<b>4. Vào thì vào từng phần.</b> Chia làm ba, vào trước một "
       "phần nhỏ để thăm dò. Đúng hướng mới thêm. Sai thì mất ít, "
       "còn đường lui. Đừng dồn hết một lần rồi ngồi cầu nguyện."),
    _p("<b>5. Cắt cứng không thương lượng, nến đóng là phán quyết.</b> "
       "Trong phiên giá giật lên giật xuống làm mình hoảng. "
       "Nhưng quyết định lớn thì chờ nến đóng cửa nói. "
       "Gãy mốc cắt thì ra, không cãi, không hy vọng thêm một ngày nữa. "
       "Cắt lỗ không phải thất bại — cắt lỗ là tiền bảo hiểm cho vốn."),
    _p("<b>6. Ba sổ tách bạch, không lấy sổ này gỡ sổ kia.</b> "
       "Sổ dài hạn 70 phần, sổ lướt sóng 20 phần, sổ mạo hiểm 10 phần. "
       "Sổ mạo hiểm thua thì để nó thua trong phần của nó, "
       "không rút tiền dài hạn ra gỡ. Vé số nhân hai nhân mười, "
       "nếu có chơi, chỉ bằng tiền vé nhỏ của sổ mạo hiểm — "
       "coi như tiền đã mất, trúng thì vui, không trúng không đau thêm. "
       "Tuyệt đối không gỡ vốn bằng vé số."),
    _p("<b>7. Chuẩn bị từ tối hôm trước.</b> Market lên thì làm gì, "
       "market xuống thì làm gì, mã nào về vùng, mã nào gãy cắt — "
       "viết sẵn khi đầu còn tỉnh. Sáng ra chỉ làm theo kịch bản. "
       "Quyết định lúc đang hoảng là quyết định mắc nhất."),
    _h("🚫 Những điều mình thôi không làm nữa"),
    _p("Không đuổi theo giá xanh vì sợ lỡ. Không mua thêm khi giá "
       "đang rơi tự do mà chưa có nền đỡ. Không vào ra liên tục theo "
       "từng tiếng chuông. Không tự trách mình cả đêm rồi sáng hôm sau "
       "đánh gấp đôi để gỡ. Và không giấu thua — thua thì ghi lại, "
       "nhìn thẳng, học một điều, rồi đi tiếp."),
    _h("🌱 Lời cuối, gửi nhau"),
    _p("Thua một năm nặng không nói lên mình là người thua. "
       "Nó chỉ nói năm nay market khó, và cách đánh cũ không còn hợp nữa. "
       "Mình đổi cách: chậm lại, giữ vốn, ít chuông, chắc tay, "
       "chuẩn bị trước cho cả hai chiều lên và xuống."),
    _p("Bảng này làm ra với một mong muốn giản dị: "
       "<b>mọi người cùng nhau kiếm tiền, và bảo quản vốn của mình.</b> "
       "Đi đường dài với nhau, qua mùa bão này, còn vốn, còn niềm tin, "
       "còn nhau — vậy là còn tất cả để làm lại cho đúng."),
    _key("🔑 Nhớ một câu thôi: <b>Ít chuông — chắc tay. "
         "Giữ vốn trước. Đứng ngoài cũng là một vị thế.</b>"),
    _p('<span style="opacity:.75;font-size:14px">Vùng mua, chốt và cắt '
       "trên bảng là mốc tham chiếu kỹ thuật để mình chuẩn bị kịch bản, "
       "không phải lệnh mua hay bán. Mỗi người giữ tiền của mình "
       "bằng kỷ luật của mình.</span>"),
])

SECTION = (
    '<div class="sec" id="sec-chinam">\n'
    "<h2>📖 CHỈ NAM — NĂM NAY THUA NẶNG, MÌNH ĐI TIẾP SAO CHO VỮNG</h2>\n"
    "<!-- CHINAM-AUTO -->\n"
    '<div class="guide" style="border:2px solid rgba(245,197,24,.65);'
    "border-radius:14px;padding:16px 16px 6px;"
    'background:rgba(245,197,24,.05);font-size:16.5px;line-height:1.65">\n'
    + ARTICLE
    + "\n</div>\n<!-- /CHINAM-AUTO -->\n</div>"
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


def ensure_chinam(html):
    """Idempotent: sec-chinam = SECTION, nút nav ngay sau 🎰 LOTO."""
    # 1) Nội dung mục: thay nguyên khối sec-chinam (cân bằng div),
    #    chưa có thì chèn trước sec-hot.
    m = re.search(r'<div class="sec" id="sec-chinam">', html)
    if m:
        end = _balanced_end(html, m.start())
        if end:
            html = html[:m.start()] + SECTION + html[end:]
    else:
        anchor = html.find('<div class="sec" id="sec-hot">')
        if anchor != -1:
            html = html[:anchor] + SECTION + "\n\n" + html[anchor:]
    # 2) Nút nav: gỡ mọi nút chinam cũ, gắn 1 nút ngay sau LOTO
    #    (chưa có LOTO thì sau NEWS). Luôn mở trang riêng muc.html.
    needle = '<a href="muc.html?s=sec-chinam"'
    while needle in html:
        i = html.find(needle)
        j = html.find("</a>", i)
        if j == -1:
            break
        html = html[:i].rstrip() + html[j + 4:]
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
