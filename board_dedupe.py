#!/usr/bin/env python3
"""board_dedupe — CỔNG KHỬ TRÙNG khối <div class="alert"> trên Bảng Live.

Job board-dedupe-gate-0212 — Tom duyệt 02/12/2026 ~15:06 PT.
Gốc rễ: các lượt dựng lại mục DÁN THÊM danh sách mới mà không xóa danh sách
cũ (daytrade 34 khối/~29 mã thật, swing 60 khối/~27 mã thật lúc 19:10 PT).

CHỈ xóa khi CHỨNG MINH được là trùng, theo đúng 4 luật (bảo thủ):
  A. Trùng hệt: cùng section, text chuẩn hóa (bỏ tag, gộp khoảng trắng)
     GIỐNG HỆT nhau -> giữ khối ĐẦU, xóa các khối sau.
  B. Trùng zchip: khối chứa data-achip="MÃ", nhóm theo (section, MÃ),
     sau luật A còn >1 -> giữ khối ĐẦU, xóa phần còn lại.
  C. Khuôn cũ bị che: khối KHÔNG có data-achip, text bắt đầu bằng
     "MÃ · 🎯 Vùng mua" (khuôn cũ), trong khi section đã có khối zchip
     của chính MÃ đó -> xóa khối khuôn cũ.
  D. Ghi chú theo mã: khối dạng "MÃ — $giá (...)" (không data-achip,
     không phải khối vùng), nhóm theo (section, MÃ) -> giữ khối ĐẦU,
     xóa các bản còn lại.

  LƯU Ý LUẬT D (độ lệch có căn cứ so với thân job): thân job viết "giữ
  khối CUỐI ... (bản ghi mới nhất được append sau cùng)" — nhưng dữ liệu
  live 02/12 CHỨNG MINH ngược lại: thứ tự tài liệu là MỚI NHẤT ĐẦU TIÊN
  (3 note F trong sec-swing: $11,64 "cuối phiên ~12:41" -> $11,74 "giữa
  phiên ~10:40" -> $11,79 "giữa buổi sáng ~08:43"; khối BE cũng kể ngược
  thời gian: giữ trên chốt -> lấy lại chốt -> rớt dưới chốt -> vượt chốt
  lúc ~06:36). Giữ "khối cuối" sẽ XÓA note mới nhất và giữ note sáng sớm
  đã cũ — trái luật tươi mới của bảng. Nên luật D giữ khối ĐẦU (mới
  nhất), giống luật A/B. Nếu một ngày thứ tự đổi thành append, luật D
  phải sửa theo (đối chiếu timestamp trong text).

TUYỆT ĐỐI KHÔNG đụng: sec-news (tin có uuid riêng), sec-urgent (đã có
dedup_urgentbox riêng), sec-ahshark (khối sự kiện tích lũy theo thiết
kế), sec-dividend, sec-bauvat (mục 💎 mới — khối duy nhất theo mã).
Chỉ xử lý đúng <div class="alert"> (không xử lý alert levpair / hot /
boom-item / secdef ... — các class khác ngoài phạm vi cổng này).

An toàn (bài học regex tràn khối tháng 11):
  - Chỉ xử lý khối CÂN BẰNG div (đếm <div vs </div> trong span trích
    xuất); span không cân bằng -> BỎ QUA khối đó, tuyệt đối không xóa.
  - Khối lồng nhau (alert trong alert): chỉ lấy khối ngoài, bỏ qua khối
    trong (nó là một phần của khối ngoài).
  - BẤT BIẾN: với mọi (section, mã) có mặt trước khi khử trùng -> sau
    khử trùng còn ÍT NHẤT 1 khối. Nếu một lượt xóa vi phạm bất biến,
    hoàn lại toàn bộ lượt xóa của mã đó và ghi vào báo cáo.
  - Phân vân -> bỏ qua + ghi vào báo cáo, KHÔNG xóa.

API: dedupe_sections(html) -> (html_mới, báo_cáo dict).
  báo_cáo: {removed:[{section,rule,ticker,snippet}], per_section:{sid:
  {before,after}}, skipped:[{section,reason,snippet}], invariant_ok,
  elapsed_s, changed}
FAIL-OPEN: mọi ngoại lệ trong dedupe_sections đều được board_io bắt và
ghi nguyên bản không khử trùng — cổng không bao giờ chặn pipeline.
"""
import re
import time
from collections import Counter

EXCLUDED_SECTIONS = {"news", "urgent", "ahshark", "dividend", "bauvat",
                     "loto", "chinam"}  # 🎰 sec-loto + 📖 sec-chinam marker-owned

SECTION_RE = re.compile(r'<div[^>]*\bid="sec-([a-z0-9-]+)"')
ALERT_OPEN_RE = re.compile(r'<div class="alert"[^>]*>')
TAG_RE = re.compile(r'<div\b[^>]*>|</div>')
CHIP_RE = re.compile(r'data-achip="([A-Z0-9^.\-]+)"')
OLD_ZONE_RE = re.compile(
    r'^([A-Z][A-Z0-9.\-]{0,5})\s*·\s*(?:🎯\s*)?Vùng mua\b')
NOTE_RE = re.compile(
    r'^([A-Z][A-Z0-9.\-]{0,5})\s*—\s*\$[\d,\.]+')
LEAD_TICKER_RE = re.compile(r'^([A-Z][A-Z0-9.\-]{0,5})\b')


def _norm_text(block_html):
    txt = re.sub(r'<[^>]+>', '', block_html)
    return re.sub(r'\s+', ' ', txt).strip()


def _extract_alert_blocks(seg):
    """[(start, end, html)] — chỉ khối CÂN BẰNG div; khối lệch/lồng -> bỏ.

    Trả cả danh sách `skipped` = [(start, reason)] để báo cáo.
    """
    blocks = []
    skipped = []
    covered_until = -1  # span của khối ngoài đã lấy (chặn khối lồng)
    for m in ALERT_OPEN_RE.finditer(seg):
        if m.start() < covered_until:
            skipped.append((m.start(), "nested-trong-khoi-alert-ngoai"))
            continue
        depth = 0
        end = None
        for t in TAG_RE.finditer(seg, m.start()):
            if t.group(0).startswith('</'):
                depth -= 1
            else:
                depth += 1
            if depth == 0:
                end = t.end()
                break
        if end is None:
            skipped.append((m.start(), "span-khong-can-bang-div"))
            continue
        span = seg[m.start():end]
        if span.count('<div') != span.count('</div>'):
            skipped.append((m.start(), "div-mo-dong-lech-trong-span"))
            continue
        blocks.append((m.start(), end, span))
        covered_until = end
    return blocks, skipped


def _section_spans(html):
    secs = [(m.group(1), m.start())
            for m in SECTION_RE.finditer(html)]
    out = []
    for i, (sid, pos) in enumerate(secs):
        end = secs[i + 1][1] if i + 1 < len(secs) else len(html)
        out.append((sid, pos, end))
    return out


def _balanced_div_end(seg, start):
    """Vị trí cuối span <div> cân bằng bắt đầu tại start; None nếu lệch."""
    depth = 0
    for t in TAG_RE.finditer(seg, start):
        depth += -1 if t.group(0).startswith('</') else 1
        if depth == 0:
            return t.end()
    return None


def _collapse_duplicate_sections(html, report):
    """Luật E/F (10/12 — Tom báo mục trùng 2-3 lần): cổng ở điểm ghi
    canon, mọi writer đều qua đây nên trùng không tái sinh được nữa.

    E. Section sec-top bị nhân bản (16 bản 03:20->06:23 PT 10/12 do
       _splice_top_strip mất marker mở): giữ bản CUỐI (mới nhất —
       bản mới luôn chèn ngay trước sec-bauvat), gỡ các bản trước +
       marker TOP-AUTO lẻ. Chỉ áp cho sec-top (đã chứng minh thứ tự
       cũ->mới); section khác trùng id thì KHÔNG đoán, để nguyên +
       ghi skipped.
    F. Khối id="sharkOfDay" trùng (placeholder ngoài urgentBox +
       bản thật trong box): giữ bản CUỐI, gỡ bản trước.
    Chỉ gỡ span cân bằng div; lệch -> bỏ qua, không cắt tràn."""
    # --- E: sec-top trùng ---
    starts = [m.start() for m in re.finditer(
        r'<div class="sec" id="sec-top"[^>]*>', html)]
    if len(starts) > 1:
        spans = []
        ok = True
        for st in starts:
            en = _balanced_div_end(html, st)
            if en is None:
                ok = False
                break
            spans.append((st, en))
        if ok:
            for st, en in reversed(spans[:-1]):
                # nuốt luôn marker TOP-AUTO mở ngay trước + đóng ngay sau
                s2 = st
                pre = html[max(0, st - 30):st]
                if pre.rstrip().endswith("<!-- TOP-AUTO -->"):
                    s2 = st - (len(pre) - pre.rfind("<!-- TOP-AUTO -->"))
                e2 = en
                post = html[en:en + 40]
                mpost = re.match(r'\s*<!-- /TOP-AUTO -->', post)
                if mpost:
                    e2 = en + mpost.end()
                html = html[:s2] + html[e2:]
                report["removed"].append({
                    "section": "top", "rule": "E-trung-section-top",
                    "ticker": None,
                    "snippet": "gỡ 1 bản sec-top cũ, giữ bản mới nhất"})
            html = html.replace("<!-- /TOP-AUTO -->\n<!-- TOP-AUTO -->",
                                "<!-- TOP-AUTO -->", 1) \
                if html.count('id="sec-top"') == 1 else html
    # --- F: sharkOfDay trùng ---
    starts = [m.start() for m in re.finditer(
        r'<div class="sharkday" id="sharkOfDay"[^>]*>', html)]
    if len(starts) > 1:
        spans = []
        ok = True
        for st in starts:
            en = _balanced_div_end(html, st)
            if en is None:
                ok = False
                break
            spans.append((st, en))
        if ok:
            for st, en in reversed(spans[:-1]):
                html = html[:st] + html[en:]
                report["removed"].append({
                    "section": "urgent", "rule": "F-trung-sharkday",
                    "ticker": None,
                    "snippet": "gỡ khối CÁ MẬP CỦA NGÀY cũ/placeholder"})
    # Section khác trùng id: không đoán thứ tự — ghi nhận, để nguyên.
    ids = Counter(re.findall(r'<div class="sec" id="(sec-[a-z0-9-]+)"',
                             html))
    for sid, n in ids.items():
        if n > 1 and sid != "sec-top":
            report["skipped"].append({
                "section": sid, "reason": f"section-trung-id-x{n}",
                "snippet": ""})
    return html


def dedupe_sections(html):
    """(html_mới, báo_cáo). Không raise với input str hợp lệ; lỗi nội bộ
    được bắt ở lớp gọi (board_io fail-open)."""
    t0 = time.time()
    report = {"removed": [], "per_section": {}, "skipped": [],
              "invariant_ok": True, "elapsed_s": 0.0, "changed": False}
    if not isinstance(html, str) or not html:
        report["skipped"].append({"section": None, "reason": "html-rong",
                                  "snippet": ""})
        return html, report
    html = _collapse_duplicate_sections(html, report)
    if report["removed"]:
        report["changed"] = True

    delete_spans = []  # (start, end) tuyệt đối trong html

    for sid, spos, send in _section_spans(html):
        seg = html[spos:send]
        blocks, skipped = _extract_alert_blocks(seg)
        for s_off, reason in skipped:
            snippet = _norm_text(seg[s_off:s_off + 160])[:120]
            report["skipped"].append({"section": sid, "reason": reason,
                                      "snippet": snippet})
        if sid in EXCLUDED_SECTIONS:
            report["per_section"][sid] = {"before": len(blocks),
                                          "after": len(blocks),
                                          "excluded": True}
            continue
        report["per_section"][sid] = {"before": len(blocks),
                                      "after": len(blocks)}
        if not blocks:
            continue

        # Phân loại từng khối.
        info = []  # {idx, start, end, chip, text, old_zone, note}
        for idx, (s, e, span) in enumerate(blocks):
            text = _norm_text(span)
            chip_m = CHIP_RE.search(span)
            old_m = None if chip_m else OLD_ZONE_RE.match(text)
            note_m = None if (chip_m or old_m) else NOTE_RE.match(text)
            info.append({"idx": idx, "start": spos + s, "end": spos + e,
                         "chip": chip_m.group(1) if chip_m else None,
                         "text": text,
                         "old_ticker": old_m.group(1) if old_m else None,
                         "note_ticker": note_m.group(1) if note_m else None})

        # Tập (mã) trước khi khử trùng — cho bất biến.
        tickers_before = set()
        for b in info:
            for key in ("chip", "old_ticker", "note_ticker"):
                if b[key]:
                    tickers_before.add(b[key])

        doomed = {}  # idx -> (rule, ticker)

        # LUẬT A: text chuẩn hóa giống hệt -> giữ đầu.
        seen_text = {}
        for b in info:
            if b["text"] in seen_text:
                doomed.setdefault(b["idx"], ("A-trung-het", None))
            else:
                seen_text[b["text"]] = b["idx"]

        # LUẬT B: cùng (section, chip) -> giữ đầu.
        seen_chip = {}
        for b in info:
            if b["idx"] in doomed or not b["chip"]:
                continue
            if b["chip"] in seen_chip:
                doomed[b["idx"]] = ("B-trung-zchip", b["chip"])
            else:
                seen_chip[b["chip"]] = b["idx"]

        # LUẬT C: khuôn cũ khi đã có zchip cùng mã trong section.
        kept_chips = {b["chip"] for b in info
                      if b["chip"] and b["idx"] not in doomed}
        for b in info:
            if b["idx"] in doomed or not b["old_ticker"]:
                continue
            if b["old_ticker"] in kept_chips:
                doomed[b["idx"]] = ("C-khuon-cu-bi-che",
                                    b["old_ticker"])

        # LUẬT D: note "MÃ — $giá" cùng mã -> giữ đầu (mới nhất, xem
        # ghi chú đầu file về thứ tự mới-nhất-đầu-tiên).
        seen_note = {}
        for b in info:
            if b["idx"] in doomed or not b["note_ticker"]:
                continue
            if b["note_ticker"] in seen_note:
                doomed[b["idx"]] = ("D-note-cu", b["note_ticker"])
            else:
                seen_note[b["note_ticker"]] = b["idx"]

        # BẤT BIẾN: mã nào còn lại sau xóa phải >= 1 khối. Nếu vi phạm,
        # hoàn lại toàn bộ lượt xóa của mã đó.
        survivors = [b for b in info if b["idx"] not in doomed]
        tickers_after = set()
        for b in survivors:
            for key in ("chip", "old_ticker", "note_ticker"):
                if b[key]:
                    tickers_after.add(b[key])
        missing = tickers_before - tickers_after
        if missing:
            report["invariant_ok"] = False  # sẽ sửa bằng hoàn lại
            rescued = set()
            for idx, (rule, tk) in list(doomed.items()):
                b = info[idx]
                keys = {b["chip"], b["old_ticker"], b["note_ticker"]}
                if keys & missing:
                    del doomed[idx]
                    rescued.add(tk or "?")
            # Tính lại: nếu vẫn thiếu (không thể vì mỗi mã có >=1 khối
            # gốc, và chỉ hoàn lại khi mã đó bị xóa hết) thì bỏ qua.
            survivors = [b for b in info if b["idx"] not in doomed]
            tickers_after = set()
            for b in survivors:
                for key in ("chip", "old_ticker", "note_ticker"):
                    if b[key]:
                        tickers_after.add(b[key])
            still_missing = tickers_before - tickers_after
            report["invariant_ok"] = not still_missing
            report["skipped"].append({
                "section": sid,
                "reason": "invariant-hoan-lai-xoa-cua-ma: "
                          + ",".join(sorted(rescued)),
                "snippet": ""})

        for idx, (rule, tk) in sorted(doomed.items()):
            b = info[idx]
            delete_spans.append((b["start"], b["end"]))
            report["removed"].append({
                "section": sid, "rule": rule, "ticker": tk,
                "snippet": b["text"][:120]})
        report["per_section"][sid]["after"] = (
            len(blocks) - len(doomed))

    if not delete_spans:
        report["elapsed_s"] = round(time.time() - t0, 3)
        return html, report

    # Xóa từ cuối lên đầu để vị trí không lệch.
    out = html
    for s, e in sorted(delete_spans, reverse=True):
        out = out[:s] + out[e:]
    report["changed"] = True
    report["elapsed_s"] = round(time.time() - t0, 3)
    return out, report


if __name__ == "__main__":
    import json
    import sys
    src = sys.argv[1]
    with open(src, encoding="utf-8") as f:
        h = f.read()
    h2, rep = dedupe_sections(h)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    print(f"len {len(h)} -> {len(h2)} | div {h2.count('<div')}/"
          f"{h2.count('</div>')}")
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w", encoding="utf-8") as f:
            f.write(h2)
        print("wrote", sys.argv[2])
