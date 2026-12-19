#!/usr/bin/env python3
"""BOARD HEALTHCHECK — Tom lệnh 16/10 (~09:35):
Hệ thống tự động kiểm tra bảng Live, KHÔNG để tái diễn vấn đề trùng lặp / ứ đọng.
Chạy mỗi 15 phút trong phiên (cron riêng). Tự sửa được thì sửa, không sửa được thì báo.

KIỂM TRA:
1. Urgent alert: 1 mã = 1 alert (theo data-ticker), giữ mới nhất
2. Shark-of-day: không mã nào lặp 2 lần
3. Tin tức: tối đa 30 tin, không trùng nội dung
4. Alert/tin cũ (không phải hôm nay): xóa
5. Mã trong _excluded không được xuất hiện lại
6. HTML hợp lệ: div cân bằng, còn marker PIN-GATE-OFF
7. version.json tươi (trong phiên phải <20 phút)

Tự sửa + deploy qua deploy.py (Git Data API, 1 commit gộp) nếu có thay đổi.
Đường git push/commit cũ đã bỏ 09/11 — repo local diverged mãn tính, push
non-fast-forward kẹt commit (vụ 06:34 09/11). In HEALTHCHECK: OK hoặc liệt
kê vấn đề.
"""
import re, json, os, sys, subprocess, fcntl, time
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# PT thật theo múi giờ America/Los_Angeles (DST-aware). Trước đây hardcode -7 (PDT)
# nên sau khi Mỹ hết DST (1/11/2026, PT = UTC-8) script tưởng 23:xx PT là 00:xx ngày
# hôm sau và gắn cờ hóa thạch sai cho alert đúng ngày. Vá 2/11 ~23:36 PT.
PT = ZoneInfo("America/Los_Angeles")
REPO = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(REPO, "index.html")
CANON = os.path.expanduser("~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")

def now_pt():
    return datetime.now(PT)

def _drop_special_prose(h):
    """Gỡ khối prose giới thiệu dài khỏi sec-special (luật Tom 5/11
    21:36: mục ĐẶC BIỆT chỉ có khối mã + divider DỰ BỊ, không có khối
    văn xuôi giải thích ở đầu mục). Khối alert top-level trong
    sec-special không có data-achip, không phải divider DỰ BỊ mà text
    > 400 ký tự thì gỡ. Trả về html mới (giữ nguyên nếu không có gì gỡ).
    """
    m = re.search(r'<div class="sec" id="sec-special"', h)
    if not m:
        return h
    nxt = h.find('<div class="sec" id="sec-', m.start() + 10)
    end = nxt if nxt > 0 else len(h)
    seg = h[m.start():end]
    starts = [mm.start() for mm in re.finditer(r'<div class="alert', seg)]
    spans, covered = [], -1
    for s in starts:
        if s <= covered:
            continue
        depth, j = 0, s
        while j < len(seg):
            if seg.startswith('<div', j):
                depth += 1
                j += 4
            elif seg.startswith('</div>', j):
                depth -= 1
                j += 6
                if depth == 0:
                    break
            else:
                j += 1
        spans.append((s, j))
        covered = j
    drop = []
    for (s, e) in spans:
        b = seg[s:e]
        if 'data-achip=' in b:
            continue
        txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', b)).strip()
        # divider DỰ BỊ mở đầu bằng "🔹 DỰ BỊ —" (40 ký tự đầu); khối
        # giới thiệu nhắc "DỰ BỊ" ở giữa văn nên không thoát luật gỡ.
        if len(txt) > 400 and 'DỰ BỊ' not in txt[:40]:
            drop.append((s, e))
    if not drop:
        return h
    out, last = [], 0
    for (s, e) in drop:
        out.append(seg[last:s])
        last = e
    out.append(seg[last:])
    return h[:m.start()] + "".join(out) + h[end:]

def main():
    # 26/11/2026: Thanksgiving — thị trường NGHỈ, không có dữ liệu phiên mới;
    # các bước dọn theo ngày (tin chỉ giữ hôm nay, alert cũ) sẽ xóa nội dung
    # của phiên giao dịch gần nhất. Ngày lễ thị trường Mỹ thì thoát im lặng,
    # không đọc/ghi/deploy gì. Danh sách đồng bộ gap_scan.py +
    # bounce_radar.py + drift_watch.py + quick_refresh.py + trigger_watch.py
    # + price_pump.py + ma20_reclaim_watch.py.
    _HOL = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
            "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
            "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
    if now_pt().strftime("%Y-%m-%d") in _HOL:
        print("ngày lễ thị trường Mỹ — không giao dịch, thoát im lặng")
        return 0
    issues, fixed = [], []
    h = open(CANON).read()
    today = now_pt().strftime("%d/%m")
    # 0. CHỐT CUỐI (12/12/2026): healthcheck ghi trực tiếp (không qua
    # board_io) nên phải tự áp cùng final gate trước mọi kiểm tra/ghi:
    # gỡ khối excluded, đồng bộ giá/vùng in, bổ sung khối nhà mã trong
    # vùng, dọn dayPlan cũ. Gate lỗi thì ghi issue rõ ràng, không chết.
    try:
        from board_final_gate import apply_final_gate as _afg
        _h_gate, _gate_rep = _afg(h)
        if _h_gate != h:
            h = _h_gate
            fixed.append(f"FINAL-GATE: {_gate_rep}")
    except Exception as _e_gate:
        issues.append(f"final gate lỗi: {_e_gate} — NGUY HIỂM, xem tay")

    # 0. Chặn tái diễn LIVE STRIP giả (Tom bắt lỗi lệch Yahoo 3/11 ~19:42):
    # script fetch qua proxy allorigins chỉ lấy regularMarketPrice (đóng
    # cửa) đánh nhau với poller prices.json — đã gỡ 3/11 ~19:56. Xuất hiện
    # lại là gắn cờ ngay để gỡ trước khi Tom thấy số lệch.
    if "allorigins" in h:
        issues.append("LIVE STRIP giả quay lại (allorigins) — gỡ script strip ngay")

    # 0a. CHỐT CANH MỤC CỔ TỨC (Tom lệnh 24/11 sau vụ nhóm LONG TERM bị cắt
    # 10→2 khối 2 lần trong 2 ngày — 23/11 và sáng 24/11; khôi phục lên live
    # rồi mà canon vẫn bị ghi đè bản cắt nên tái diễn). Đếm chip ai36tk trong
    # từng group divg-* của sec-dividend bằng trích xuất cân bằng thẻ div
    # (KHÔNG cắt lát theo độ dài — lát tràn từng đếm oan BABA vệ tinh ngoài
    # group thành 7 mã nhóm NĂM). Dưới sàn = có writer đang cắt khối: gắn cờ
    # NGUY HIỂM để parent báo chat ngay. Sàn hiện tại (24/11, sau khôi phục):
    # THÁNG 18 · QUÝ 11 · NĂM 6 · LONG TERM 10 · CÔNG TY LT (ltco) 21. Khi Tom duyệt thêm mã vào
    # group nào thì NÂNG sàn của group đó trong dict này cùng lượt.
    try:
        _DIV_MIN = {"thang": 18, "quy": 11, "nam": 6, "lt": 10, "ltco": 21}
        for _g, _min in _DIV_MIN.items():
            _i = h.find(f'<div class="divg-{_g}">')
            if _i < 0:
                issues.append(
                    f"mục Cổ tức: MẤT HẲN nhóm divg-{_g} — NGUY HIỂM, "
                    "khôi phục ngay từ bản tốt gần nhất")
                continue
            _depth, _n = 0, None
            for _m in re.finditer(r"<div|</div>", h[_i:]):
                if _m.group(0) == "<div":
                    _depth += 1
                else:
                    _depth -= 1
                    if _depth == 0:
                        _n = h[_i:_i + _m.end()].count('class="ai36tk"')
                        break
            if _n is None:
                issues.append(
                    f"mục Cổ tức: nhóm divg-{_g} vỡ cấu trúc div — "
                    "NGUY HIỂM, cần xem tay")
            elif _n < _min:
                issues.append(
                    f"mục Cổ tức: nhóm divg-{_g} chỉ còn {_n}/{_min} khối "
                    "— NGUY HIỂM mất khối cổ tức, khôi phục ngay")
    except Exception as _e:
        issues.append(f"chốt canh mục Cổ tức không chạy được: {_e}")

    # 0b. Cặp gốc/xe (Tom bắt lỗi 5/11 ~14:04 — khối NVDA bị dán nhầm xe METU
    # của META do script sửa tay copy dòng companion; nguy hiểm vì người đọc
    # có thể mua nhầm xe). Chạy pair_audit.py (nguồn sự thật COMP_MAP trong
    # quick_refresh.py): cặp sai = NGUY HIỂM, thiếu dòng xe = issue thường.
    try:
        import subprocess as _sp
        _pa = _sp.run(["python3",
                       "/home/hatch/workspace/market-board/pair_audit.py",
                       CANON], capture_output=True, text=True, timeout=60)
        for _ln in (_pa.stdout or "").splitlines():
            if "ERROR:" in _ln:
                issues.append(
                    "cặp gốc/xe SAI trên bảng: " + _ln.split("ERROR:", 1)[1].strip()
                    + " — NGUY HIỂM, cần xem tay")
            elif "GAP:" in _ln:
                issues.append(
                    "thiếu dòng xe ở khối có xe thật: "
                    + _ln.split("GAP:", 1)[1].strip())
        _tc = _sp.run(["python3",
                       "/home/hatch/workspace/market-board/table_census.py",
                       CANON], capture_output=True, text=True, timeout=60)
        for _ln in (_tc.stdout or "").splitlines():
            _lm = re.search(r"\('(sec-[a-z0-9]+)', '([A-Z0-9.]+)', (\d+)\)",
                            _ln)
            if _lm:
                issues.append(
                    f"thiếu dòng xe ở nhóm bảng {_lm.group(1)}: "
                    f"{_lm.group(2)} x{_lm.group(3)}")
    except Exception as _e:
        issues.append(f"pair_audit/table_census không chạy được: {_e}")

    # 0b2. block_census — phép đo dòng xe THEO MỤC + TỰ CHỮA (6/11):
    # bước 0b chỉ chạy pair_audit (khối alert có baseflash) +
    # table_census (nhóm hàng trong <table>) — CẢ HAI đều mù trước
    # hàng .lta-row của sec-ltalloc (div, không phải table) và khối mã
    # có chip trong sec-news: đúng lớp lỗi dòng xe on/off tái diễn
    # nhiều ngày (IBIT/QQQM/VOO ở ltalloc + VST ở news mất dòng xe mà
    # healthcheck vẫn báo OK). block_census.py phủ cả 2 dạng trình bày
    # đó. Thiếu -> TỰ GẮN LẠI bằng update_companion_lines (giá lấy từ
    # prices.json) rồi đo lại trên file tạm; gắn đủ thì ghi fixed, còn
    # thiếu mới báo issue. (quick_refresh cũng có vehicle_gate ở điểm
    # ra — đây là lưới thứ 2 cho writer ngoài pipeline refresh.)
    try:
        import subprocess as _spb
        _bc = _spb.run(["python3",
                        "/home/hatch/workspace/market-board/block_census.py",
                        CANON], capture_output=True, text=True, timeout=60)
        _bmiss = []
        for _ln in (_bc.stdout or "").splitlines():
            _bm = re.match(r"\s+(sec-[a-z0-9]+): \d+ -> (.+)", _ln)
            if _bm:
                _bmiss.append((_bm.group(1),
                               [t.strip() for t in _bm.group(2).split(",")]))
        if _bmiss:
            _healed = False
            try:
                _pq2 = {}
                _pf2 = os.path.join(REPO, "prices.json")
                if os.path.exists(_pf2):
                    _pq2 = json.load(open(_pf2)).get("q") or {}
                if _pq2:
                    from quick_refresh import update_companion_lines as _ucl
                    _h3, _n3, _c3 = _ucl(h, _pq2)
                    if _h3 != h:
                        _tf2 = CANON + ".veh.tmp"
                        open(_tf2, "w").write(_h3)
                        _bc2 = _spb.run(
                            ["python3",
                             "/home/hatch/workspace/market-board/block_census.py",
                             _tf2], capture_output=True, text=True,
                            timeout=60)
                        os.remove(_tf2)
                        if "TONG: 0" in (_bc2.stdout or ""):
                            h = _h3
                            _healed = True
                            fixed.append(
                                "tự gắn lại dòng xe thiếu (block_census): "
                                + "; ".join(f"{s}: {', '.join(ts)}"
                                            for s, ts in _bmiss))
            except Exception as _he:
                print(f"! veh heal: {_he}", file=sys.stderr)
            if not _healed:
                issues.append(
                    "thiếu dòng xe (block_census): "
                    + "; ".join(f"{s}: {', '.join(ts)}"
                                for s, ts in _bmiss))
    except Exception as _e2:
        issues.append(f"block_census không chạy được: {_e2}")

    # 0c. Mẫu khối thống nhất — NỘI DUNG header (Tom bắt lỗi lần 2 tối
    # 5/11 ở sec-special + sec-watch: khối STX/MRVL/SOXL header chỉ còn
    # "VÙNG TẠM TREO · Giá" — mất Vùng/Chốt/Cắt; TMDX/TNA thiếu dòng xe).
    # Census cũ chỉ đếm sự hiện diện của header/chân nên đo 0 lỗi trong
    # khi lỗi thật. strict_audit.py soi nội dung từng khối; có lỗi thì
    # TỰ CHỮA ngay bằng normalize_unified_blocks (renderer chung trong
    # quick_refresh.py) rồi soi lại — còn lỗi mới báo (header thiếu bộ 3
    # = NGUY HIỂM). Đây là lưới chặn tái diễn cho cả writer sau giờ đóng
    # cửa (quick_refresh chỉ chạy 01:00–13:00 PT).
    try:
        import subprocess as _sp3
        _SA = "/home/hatch/workspace/market-board/strict_audit.py"
        _sa = _sp3.run(["python3", _SA, CANON],
                       capture_output=True, text=True, timeout=60)
        _defs = [ln.split("STRICT-DEFECT:", 1)[1].strip()
                 for ln in (_sa.stdout or "").splitlines()
                 if "STRICT-DEFECT:" in ln]
        if _defs:
            try:
                _pq = {}
                _pf3 = os.path.join(REPO, "prices.json")
                if os.path.exists(_pf3):
                    _pq = json.load(open(_pf3)).get("q") or {}
                _chg = False
                if any("INTRO-BLOCK" in d for d in _defs):
                    # Luật Tom 5/11 21:36: sec-special không có khối prose
                    # giới thiệu — tự gỡ trước khi normalize.
                    _h0 = _drop_special_prose(h)
                    if _h0 != h:
                        h = _h0
                        _chg = True
                        fixed.append(
                            "gỡ khối prose giới thiệu khỏi sec-special "
                            "(luật Tom 5/11)")
                from quick_refresh import normalize_unified_blocks as _nub
                _h2, _cnt = _nub(h, _pq)
                if _h2 != h:
                    h = _h2
                    _chg = True
                    fixed.append(
                        "strict-normalize ép mẫu thống nhất: "
                        + ", ".join(f"{k}:{v}" for k, v in _cnt.items()
                                    if v))
                if _chg:
                    _tf = CANON + ".strict.tmp"
                    open(_tf, "w").write(h)
                    _sa2 = _sp3.run(["python3", _SA, _tf],
                                    capture_output=True, text=True,
                                    timeout=60)
                    os.remove(_tf)
                    _defs = [ln.split("STRICT-DEFECT:", 1)[1].strip()
                             for ln in (_sa2.stdout or "").splitlines()
                             if "STRICT-DEFECT:" in ln]
            except Exception as _he:
                print(f"! strict-normalize: {_he}", file=sys.stderr)
        if _defs:
            _hdr = [d for d in _defs if "HDR-" in d or "NO-HEADER" in d]
            _rst = [d for d in _defs
                    if "HDR-" not in d and "NO-HEADER" not in d]
            if _hdr:
                issues.append(
                    "header khối thiếu bộ 3 (Vùng/Chốt/Cắt): "
                    + "; ".join(_hdr[:6]) + " — NGUY HIỂM, cần xem tay")
            if _rst:
                issues.append("khối lệch mẫu thống nhất: "
                              + "; ".join(_rst[:6]))
    except Exception as _e3:
        issues.append(f"strict_audit không chạy được: {_e3}")

    # 1. Urgent: 1 mã 1 alert (giữ mới nhất theo data-ts)
    alerts = list(re.finditer(
        r'<!-- ([A-Z-]+) --><div class="alert urgent" data-ticker="([A-Z]{2,6})"[^>]*data-ts="([^"]*)"[^>]*>.*?</div>|'
        r'<div class="alert urgent" data-ticker="([A-Z]{2,6})"[^>]*data-ts="([^"]*)"[^>]*>.*?</div>',
        h, re.S))
    by_ticker = {}
    for m in alerts:
        t = m.group(2) or m.group(4)
        ts = m.group(3) or m.group(5) or ""
        by_ticker.setdefault(t, []).append((ts, m.group(0)))
    for t, lst in by_ticker.items():
        if len(lst) > 1:
            issues.append(f"trùng alert {t} x{len(lst)}")
            lst.sort(key=lambda x: x[0])
            for _, old_html in lst[:-1]:  # giữ mới nhất
                h = h.replace(old_html, "", 1)
            fixed.append(f"gộp {t} còn 1 alert")

    # 2. Shark-of-day: mã không lặp
    m = re.search(r'(<div class="sharkday".*?</div>\s*</div>)', h, re.S)
    if m:
        sd = m.group(1)
        rows = re.findall(r'<div class="sd-row">.*?</div>', sd, re.S)
        seen, new_rows, dup = set(), [], False
        for r in rows:
            mt = re.search(r'<b>([A-Z]{2,6})</b>', r)
            t = mt.group(1) if mt else ""
            if t and t in seen:
                dup = True
                issues.append(f"sharkday trùng {t}")
                continue
            seen.add(t)
            new_rows.append(r)
        if dup:
            h = h.replace(sd, sd.replace("".join(rows), "".join(new_rows)))
            fixed.append("sharkday hết trùng")

    # 2b. Mục Cá Mập (Tom bắt lỗi 2/11 ~19:28 — trùng triền miên + trạng
    # thái ngược nhau + hóa thạch): 3 lớp lỗi phải TỰ BẮT ở đây nếu
    # clean_shark_layers trong quick_refresh bị regression.
    try:
        _ui = h.find('id="sec-urgent"')
        if _ui != -1:
            _uj = h.find('<div class="sec"', _ui + 10)
            _useg = h[_ui:_uj if _uj != -1 else len(h)]
            _fchip = set(re.findall(r'data-fchip="([A-Z]{2,6})"', _useg))
            # chỉ alert THƯỜNG (không phải 'alert urgent' tín hiệu thật)
            _achip = set(re.findall(
                r'<div class="alert"><div class="zchip[^"]*" '
                r'data-achip="([A-Z]{2,6})"', _useg))
            _both = sorted(_fchip & _achip)
            if _both:
                issues.append(
                    f"mục Cá Mập: mã vừa ở FOCUS vừa ở alert riêng: {_both}")
            _stale = re.findall(
                r'—\s*[🟢🟡🔴⚪⏸️]+\s*(?:TRONG VÙNG|DƯỚI VÙNG|TRÊN VÙNG|'
                r'QUANH MÉP|GÃY VÙNG|SÁT)\s*\$[\d,]+–\$?[\d,]+', _useg)
            # 02/12: quét cả bảng h bắt oan 5 câu hợp lệ ngoài sec-urgent
            # (nhật ký SPCX có ngày + dòng trạng thái hiện tại của khối
            # đòn bẩy) — check này chỉ thuộc mục Cá Mập nên quét _useg.
            if _stale:
                issues.append(
                    f"câu trạng thái cũ cạnh chip mới x{len(_stale)} — "
                    "1 khối 2 trạng thái ngược nhau")
            for _am in re.finditer(r'<div class="alert">', _useg):
                _chunk = _useg[_am.start():_am.start() + 1500]
                _tm = re.search(r'<span class="t">(.*?)</span>', _chunk, re.S)
                if _tm:
                    _ds = re.findall(r'(\d{1,2})/(\d{1,2})', _tm.group(1))
                    if _ds and f"{int(_ds[0][0]):02d}/{int(_ds[0][1]):02d}" != today:
                        issues.append(
                            f"hóa thạch trong mục Cá Mập: alert ngày "
                            f"{_ds[0][0]}/{_ds[0][1]} (hôm nay {today})")
                        break
    except Exception as e:
        issues.append(f"check cá mập lỗi: {e}")

    # 2c. Mục LONG TERM bị CLOBBER (Tom bắt lỗi 2/11 ~20:21 — sec-ltalloc
    # mất gần hết quỹ 3 lần trong ngày vì writer ghi đè từ bản đọc cũ):
    # đủ 12 hàng quỹ mới coi là nguyên vẹn (tóm tắt lta-flow đã bỏ 3/11).
    try:
        _li = h.find('id="sec-ltalloc"')
        if _li == -1:
            issues.append("mất hẳn mục LONG TERM (sec-ltalloc) — NGUY HIỂM")
        else:
            _lj = h.find('<div class="sec" id="', _li + 10)
            _lseg = h[_li:_lj if _lj != -1 else len(h)]
            _rows = len(re.findall(r'id="lta-row-', _lseg))
            if _rows < 12:
                issues.append(
                    f"mục LONG TERM thiếu quỹ: còn {_rows}/12 hàng — "
                    "NGUY HIỂM, cần khôi phục từ bản sao gần nhất")
    except Exception as e:
        issues.append(f"check long term lỗi: {e}")

    # 2c2. MỤC GIAO DỊCH RỖNG (Tom bắt lỗi 12/11 ~09:52 — sec-swing còn
    # 0 khối mã cả buổi sáng mà không chuông nào kêu; sec-boom mất sạch
    # dòng xe): mục còn header/prose nhưng 0 khối mã = NGUY HIỂM.
    try:
        for _sid, _marker, _label in (
                ("sec-swing", "Vùng mua", "SWING"),
                ("sec-loto", "VÉ SỐ X2", "🎰 LOTO"),
                ("sec-boom", "levcomp", "SẮP BÙNG NỔ")):
            _si = h.find(f'id="{_sid}"')
            if _si == -1:
                issues.append(f"mất hẳn mục {_label} ({_sid}) — NGUY HIỂM")
                continue
            _sj = h.find('<div class="sec" id="', _si + 10)
            _sseg = h[_si:_sj if _sj != -1 else len(h)]
            if _sseg.count(_marker) == 0:
                # VÁ 19/11 ~05:55 PT — sec-boom "KHÔNG CÓ PICK" là trạng
                # thái HỢP LỆ (Tom: không nới chuẩn để lấp đủ): boom-picks
                # ghi khối giải thích có ngày HÔM NAY thì không phải rỗng
                # hỏng. Khôi phục pick cũ (PANW đã chạy xa/SNDK gãy cắt)
                # mới là sai. Chỉ báo NGUY HIỂM khi không có cả khối đó.
                if (_sid == "sec-boom" and "KHÔNG CÓ PICK" in _sseg
                        and today in _sseg):
                    continue
                if _sid == "sec-boom" and "KHÔNG CÓ PICK" in _sseg:
                    # VÁ 23/11 ~02:20 PT — trước giờ pick sáng (05:37 PT),
                    # khối KHÔNG CÓ PICK của phiên giao dịch gần nhất vẫn
                    # là trạng thái hợp lệ (pick hôm nay chưa chạy). Chấp
                    # nhận note dated trong 3 ngày gần nhất; sau 05:37 vẫn
                    # đòi đúng ngày hôm nay (check trên) — pick chạy lỗi thì
                    # vẫn báo NGUY HIỂM như cũ.
                    _n = now_pt()
                    if (_n.hour, _n.minute) < (5, 37) and any(
                            (_n - timedelta(days=_k)).strftime("%d/%m") in _sseg
                            for _k in (1, 2, 3)):
                        continue
                issues.append(
                    f"mục {_label} ({_sid}) RỖNG: 0 khối mã/dòng xe — "
                    "NGUY HIỂM, cần khôi phục từ bản tốt gần nhất")
    except Exception as e:
        issues.append(f"check mục rỗng lỗi: {e}")

    # 2c3. MỤC AI 36 BỊ XÓA (08/12 ~05:43 PT — commit tinhhoa update xóa cả
    # mục NGHIÊN CỨU sec-ai36 trong khi nút 🧠 AI 36 trên topnav vẫn còn,
    # thành nút chết; đã khôi phục từ commit cha cùng ngày). Mất hẳn mục
    # là NGUY HIỂM vì writer khác sẽ không tự dựng lại.
    try:
        if 'id="sec-ai36"' not in h:
            issues.append("mất hẳn mục AI 36 (sec-ai36) — NGUY HIỂM, "
                          "cần khôi phục từ bản tốt gần nhất")
    except Exception as e:
        issues.append(f"check ai36 lỗi: {e}")

    # 2d. CRYPTO 2 poller đánh nhau + % sai nguồn (Tom bắt lỗi 2/11 ~20:21;
    # fix ~20:35: prices.json là chủ DUY NHẤT — cg từ CoinGecko phía server,
    # % 24h thật; poller CoinGecko trong trang chỉ là dự phòng khi
    # prices.json không có cg, đèn LIVE chỉ chạy khi có giá thật cập nhật).
    try:
        if 'id="sec-crypto"' in h:
            if "if(window.__yhOk&&YH[" in h:
                issues.append(
                    "poller crypto CŨ quay lại (2 poller giành 6 coin neo, "
                    "% từ 00:00 UTC đội lốt 24h) — NGUY HIỂM, cần vá lại")
            if "if(window.__yhOk)return;var upd=0;" not in h:
                issues.append(
                    "thiếu luật poller crypto mới (prices.json làm chủ) — "
                    "NGUY HIỂM, cần xem tay")
    except Exception as e:
        issues.append(f"check crypto lỗi: {e}")

    # 2e. Mã có nhãn giá trực tiếp nhưng KHÔNG có trong prices.json
    # (Tom bắt lỗi đòn bẩy 2/11 ~20:40 — TQQQ/TNA/IWM đóng băng vì
    # universe() của yahoo_live.py không quét data-px/data-pct):
    # nhãn nào thiếu nguồn bơm là nhãn đó đứng yên giữa các lượt refresh.
    try:
        _pj = os.path.join(REPO, "prices.json")
        if os.path.exists(_pj):
            _q = set((json.load(open(_pj)).get("q") or {}).keys())
            _live = set()
            for _attr in ("data-lchip", "data-achip", "data-fchip",
                          "data-px", "data-pct"):
                _live |= set(re.findall(_attr + r'="([A-Z]{1,6})"', h))
            _miss = sorted(t for t in _live - _q if t not in ("SPY", "QQQ"))
            if _miss:
                issues.append(
                    f"nhãn giá thiếu nguồn prices.json: {_miss} — "
                    "NGUY HIỂM, các nhãn này đóng băng, cần bổ sung universe")
    except Exception as e:
        issues.append(f"check prices.json lỗi: {e}")

    # 3. Tin tức: tối đa 30, không trùng
    ni = h.find('id="sec-news"')
    if ni != -1:
        nj = h.find('</div>', h.find('</ul>', ni))
        sec = h[ni:nj]
        lis = list(re.finditer(r'<li[^>]*>.*?</li>', sec, re.S))
        if len(lis) > 30:
            issues.append(f"tin ứ đọng {len(lis)}")
            for mm in reversed(lis[30:]):
                sec = sec[:mm.start()] + sec[mm.end():]
            fixed.append(f"cắt tin còn 30 (xóa {len(lis)-30})")
        # trùng nội dung
        seen_c, dups = set(), 0
        def dedup_li(mm):
            nonlocal dups
            txt = re.sub(r'<[^>]+>', '', mm.group(0)).strip()[:70].lower()
            txt = re.sub(r'\s+', ' ', txt)
            if txt in seen_c:
                dups += 1
                return ""
            seen_c.add(txt)
            return mm.group(0)
        sec2 = re.sub(r'<li[^>]*>.*?</li>', dedup_li, sec, flags=re.S)
        if dups:
            issues.append(f"tin trùng nội dung x{dups}")
            fixed.append(f"xóa {dups} tin trùng")
        # Tom 21/10: TIN LỚN chỉ giữ tin TRONG NGÀY — xóa mọi <li> mà stamp
        # (span.t hoặc ngày đầu trong nội dung) không phải hôm nay; tin không
        # có stamp nào cũng xóa (nguồn ứ đọng tồn kho trước đây).
        def _news_today(mm):
            inner = mm.group(0)
            tm = re.search(r'<span class="t">(\d{1,2})/(\d{1,2})', inner)
            dm = tm if tm else re.search(r'(\d{1,2})/(\d{1,2})', inner)
            if not dm:
                return ""
            stamp = f"{int(dm.group(1)):02d}/{int(dm.group(2)):02d}"
            return mm.group(0) if stamp == today else ""
        _n_before = len(re.findall(r'<li[^>]*>', sec2))
        sec2 = re.sub(r'<li[^>]*>.*?</li>', _news_today, sec2, flags=re.S)
        _n_after = len(re.findall(r'<li[^>]*>', sec2))
        if _n_after < _n_before:
            issues.append(f"tin không phải hôm nay x{_n_before - _n_after}")
            fixed.append(f"xóa {_n_before - _n_after} tin cũ (chỉ giữ tin {today})")
            sec2 = sec2.replace(' class="newsold"', '')
        # Quét MẢNH MỒ CÔI: thân tin mất thẻ <li> mở nằm ngoài mọi <li> trong
        # <ul> của mục tin (regex theo cặp thẻ không bắt được) -> dựng lại body.
        _ul_m = re.search(r'<ul>(.*)</ul>', sec2, flags=re.S)
        if _ul_m:
            _body = _ul_m.group(1)
            _residue = re.sub(r'<li[^>]*>.*?</li>', '', _body, flags=re.S)
            if _residue.strip():
                _clean = '\n'.join(re.findall(r'<li[^>]*>.*?</li>', _body, flags=re.S))
                sec2 = (sec2[:_ul_m.start(1)] + '\n' + _clean + '\n' +
                        sec2[_ul_m.end(1):])
                issues.append("mảnh tin mồ côi trong TIN LỚN")
                fixed.append("xóa mảnh tin mồ côi")
        h = h[:ni] + sec2 + h[nj:]

    # 4. Alert/tin cũ không phải hôm nay
    # (06:04 3/11: old_alert từng xóa nhầm cả khối 💥 MÃ SẮP BUNG vì so ngày
    #  '03/11' (%d/%m, có đệm 0) với dạng không đệm '3/11' trong thân alert.
    #  Vá 2 lớp: (a) boom-item không bao giờ bị quét ngày; (b) ngày hôm nay
    #  chấp nhận cả 2 dạng đệm/không đệm.)
    def old_alert(mm):
        full = mm.group(0)
        if 'boom-item' in full:
            return full
        # VÁ 01/12 ~06:10 PT (gốc vụ "HTML vỡ div — NGUY HIỂM" giả 2 lượt
        # liên tiếp: alert KHÔNG có </span> — header 🐋 WHALE-AUTO ngày
        # 30/11 — regex (.*?</span>)</div> tràn qua </div> của chính nó,
        # nuốt luôn <div id="hotFeed"> + đầu khối HOT BBAI tới </span></div>
        # đầu tiên, để lại 2 </div> mồ côi trong bộ nhớ → cổng chặn div vỡ
        # từ chối ghi/commit, healthcheck kẹt, 2 alert cũ không dọn được.
        # Khớp mà mất cân bằng div = khớp tràn — KHÔNG xóa, để writer sở
        # hữu (whale_radar.py) xoay khối của nó.)
        if full.count('<div') != full.count('</div>'):
            return full
        # MIỄN QUÉT NGÀY (vá 3/11 ~22:2x PT — Tom bắt lỗi mục đòn bẩy mất
        # Coinbase): khối CẶP ĐÒN BẨY do update_leverage_pairs sở hữu chứa
        # tem cảnh báo có ngày KHÁC hôm nay (CONY "kỳ 29/10", COHX
        # "earnings 4/11", LITX "earnings 5/11") → old_alert tưởng alert cũ
        # và XÓA CẢ KHỐI COIN/COHR/LITE mỗi lượt (chiều tối không có
        # quick_refresh dựng lại vì cổng giờ trong phiên). Khối có data-px
        # là khối giá do renderer sở hữu — không bao giờ quét theo ngày,
        # cùng luật miễn trừ boom-item/crypto/ltalloc.
        # VÁ 06/11 02:08 PT (gốc vụ mất 5 quỹ LT đêm 5→6/11 — parent xác minh
        # bằng thí nghiệm: old_alert xóa đúng DFAW/SMH/VCRB/VTV/VUG vì khối
        # lta-row chứa ngày 05/11 mà không có data-px): hàng quỹ LONG TERM
        # (id lta-row-*) KHÔNG BAO GIỜ bị quét theo ngày — ngày trong khối
        # là ngày cập nhật vùng/lãi, không phải ngày hết hạn của alert.
        # VÁ 06/11 ~06:05 PT (gốc vụ mất phiếu MCD 06/11: healthcheck 05:55
        # xóa alert phiếu vì t-line ghi "Q3 beat 4/11" — ngày trong phiếu
        # là ngày earnings/kích hoạt CÓ CHỦ Ý, không phải alert cũ):
        # khối PHIẾU LỆNH (🎫) KHÔNG BAO GIỜ bị quét theo ngày.
        if 'data-px=' in full or 'levpair' in full or 'levflash' in full \
                or 'data-achip=' in full or 'DAY-HOT-AUTO' in full \
                or 'lta-row' in full or '🎫' in full:
            return full
        inner = mm.group(1)
        if 'TÂM ĐIỂM' in inner or 'chưa phải tâm điểm' in inner:
            return full
        _d, _m = today.split('/')
        today_u = f"{int(_d)}/{int(_m)}"
        if 'Cú Đêm' in inner or today in inner or today_u in inner:
            return full
        if re.search(r'\d{1,2}/\d{1,2}', inner):
            return ""
        return full
    # 12:5x 04/11: alert có div lồng (zchip/levcomp) — pattern cũ dừng ở </div>
    # đầu tiên (= đóng của div lồng) nên xóa nửa khối, sót đuôi mồ côi
    # (ANET preclose 04/11). Khớp trọn khối tới </span></div> mới được xóa;
    # alert không có </span> thì không khớp = không bao giờ bị xóa.
    # VÁ 10/11 ~07:05 PT (gốc vụ mất mục AI 36 2 lần trong ngày 10/11 — thí
    # nghiệm tái hiện: old_alert xóa cả 15 khối sec-ai36 vì chứa ngày 09/11
    # mà không có data-px; segment chỉ có 1 </span> nên regex nuốt trọn 15
    # khối trong 1 match): sec-ai36 là mục NGHIÊN CỨU — ngày trong khối là
    # ngày nghiên cứu/vẽ vùng, không phải ngày hết hạn của alert — KHÔNG BAO
    # GIỜ quét theo ngày (miễn trừ cùng họ lta-row/🎫/boom-item).
    _ai_s = h.find('<div class="sec" id="sec-ai36">')
    _ai_seg = ''
    if _ai_s != -1:
        _ai_e = h.find('<div class="sec" id=', _ai_s + 10)
        if _ai_e == -1:
            _ai_e = h.find('<div class="footer"', _ai_s + 10)
        if _ai_e == -1:
            _ai_e = len(h)
        _ai_seg = h[_ai_s:_ai_e]
        h = h[:_ai_s] + '@@SEC-AI36-KEEP@@' + h[_ai_e:]
    # VÁ 11/11 ~09:57 PT (mục 💥 SẮP BÙNG NỔ — Tom lệnh 09:54 PT): sec-boom là
    # mục PICK theo CATALYST — ngày trong khối là ngày sự kiện TƯƠNG LAI
    # (earnings/PDUFA), không phải ngày hết hạn alert — miễn trừ quét theo
    # ngày như sec-ai36: tách ra rồi gắn lại nguyên vẹn sau lượt quét.
    _bm_s = h.find('<div class="sec" id="sec-boom">')
    _bm_seg = ''
    if _bm_s != -1:
        _bm_e = h.find('<div class="sec" id=', _bm_s + 10)
        if _bm_e == -1:
            _bm_e = h.find('<div class="footer"', _bm_s + 10)
        if _bm_e == -1:
            _bm_e = len(h)
        _bm_seg = h[_bm_s:_bm_e]
        h = h[:_bm_s] + '@@SEC-BOOM-KEEP@@' + h[_bm_e:]
    # VÁ 24/11 ~09:20 PT (GỐC RỄ vụ divg-lt 10→2 + divg-ltco mất hẳn TÁI
    # DIỄN 5 lần trong ngày 24/11 — chính healthcheck là kẻ cắt: lượt
    # 09:04 xóa "alert cũ x31" = 29 khối cổ tức (8 LT + 21 LTCO) + 2 alert
    # thật, rồi deploy luôn bản cắt lên live 17:08:29. Các khối divg-* là
    # <div class="alert"> tĩnh chứa ngày trả cổ tức/ngày nghiên cứu
    # (VD "23/11") mà KHÔNG có data-px → old_alert tưởng alert cũ và xóa.
    # quick_refresh đã miễn trừ sec-dividend từ 23/11, healthcheck thì
    # chưa — lệch này là gốc rễ. Miễn trừ y hệt sec-ai36/sec-boom: tách
    # cả mục ra rồi gắn lại nguyên vẹn sau lượt quét.)
    _dv_s = h.find('<div class="sec" id="sec-dividend">')
    _dv_seg = ''
    if _dv_s != -1:
        _dv_e = h.find('<div class="sec" id=', _dv_s + 10)
        if _dv_e == -1:
            _dv_e = h.find('<div class="footer"', _dv_s + 10)
        if _dv_e == -1:
            _dv_e = len(h)
        _dv_seg = h[_dv_s:_dv_e]
        h = h[:_dv_s] + '@@SEC-DIVIDEND-KEEP@@' + h[_dv_e:]
    # VÁ 02/12 (mục 💎 KHO BÁU VẬT thay sec-watch — Tom chốt 14:16):
    # sec-bauvat mang ngày NGHIÊN CỨU (dòng 🏆 thành tích 01/12, ngày
    # đạt 💎, mốc chấm) + sec-radar mang ngày nến đóng — KHÔNG phải
    # ngày hết hạn alert. Miễn trừ quét theo ngày như sec-boom.
    _gv_s = h.find('<div class="sec" id="sec-bauvat">')
    _gv_seg = ''
    if _gv_s != -1:
        _gv_e = h.find('<div class="sec" id=', _gv_s + 10)
        if _gv_e == -1:
            _gv_e = h.find('<div class="footer"', _gv_s + 10)
        if _gv_e == -1:
            _gv_e = len(h)
        _gv_seg = h[_gv_s:_gv_e]
        h = h[:_gv_s] + '@@SEC-BAUVAT-KEEP@@' + h[_gv_e:]

    # VÁ 12/12 (🎰 sec-loto mục riêng — ngày trong khối là ngày sự kiện
    # TƯƠNG LAI FDA/earnings + giá đóng 11/12, không phải hạn alert —
    # miễn trừ quét theo ngày như sec-boom. Tách SAU sec-bauvat (sec-loto
    # nằm ngay sau bauvat; tách trước thì đoạn bauvat nuốt placeholder),
    # gắn lại TRƯỚC bauvat — ngược thứ tự tách.)
    _lt_seg = ''
    _lt_s = h.find('<div class="sec" id="sec-loto">')
    if _lt_s != -1:
        _lt_e = h.find('<div class="sec" id=', _lt_s + 10)
        if _lt_e == -1:
            _lt_e = h.find('<div class="footer"', _lt_s + 10)
        if _lt_e == -1:
            _lt_e = len(h)
        _lt_seg = h[_lt_s:_lt_e]
        h = h[:_lt_s] + '@@SEC-LOTO-KEEP@@' + h[_lt_e:]
    # VÁ 18/12 (🌳 sec-lt17 mục riêng 17 mã Long Term — ngày trong khối là
    # ngày đóng/lợi tức nghiên cứu, không phải hạn alert): miễn trừ quét
    # theo ngày như sec-loto, tách cả mục ra rồi gắn lại nguyên vẹn.
    _l17_seg = ''
    _l17_s = h.find('<div class="sec" id="sec-lt17">')
    if _l17_s != -1:
        _l17_e = h.find('<div class="sec" id=', _l17_s + 10)
        if _l17_e == -1:
            _l17_e = h.find('<div class="footer"', _l17_s + 10)
        if _l17_e == -1:
            _l17_e = len(h)
        _l17_seg = h[_l17_s:_l17_e]
        h = h[:_l17_s] + '@@SEC-LT17-KEEP@@' + h[_l17_e:]
    # VÁ 18/12 (👑 sec-lt-tinhhoa rổ Long Term Tinh Hoa — ngày trong khối là
    # ngày đóng nghiên cứu, không phải hạn alert): miễn trừ quét theo ngày.
    _lth_seg = ''
    _lth_s = h.find('<div class="sec" id="sec-lt-tinhhoa">')
    if _lth_s != -1:
        _lth_e = h.find('<div class="sec" id=', _lth_s + 10)
        if _lth_e == -1:
            _lth_e = h.find('<div class="footer"', _lth_s + 10)
        if _lth_e == -1:
            _lth_e = len(h)
        _lth_seg = h[_lth_s:_lth_e]
        h = h[:_lth_s] + '@@SEC-LTTH-KEEP@@' + h[_lth_e:]
    _rd_s = h.find('<div class="sec" id="sec-radar">')
    _rd_seg = ''
    if _rd_s != -1:
        _rd_e = h.find('<div class="sec" id=', _rd_s + 10)
        if _rd_e == -1:
            _rd_e = h.find('<div class="footer"', _rd_s + 10)
        if _rd_e == -1:
            _rd_e = len(h)
        _rd_seg = h[_rd_s:_rd_e]
        h = h[:_rd_s] + '@@SEC-RADAR-KEEP@@' + h[_rd_e:]
    h2 = re.sub(r'<div class="alert[^"]*">(.*?</span>)</div>', old_alert, h, flags=re.S)
    n_old = h.count('<div class="alert') - h2.count('<div class="alert')
    # VÁ 08/12 ~09:00 PT (GỐC RỄ vụ mất mục AI 36 tái diễn trong ngày —
    # healthcheck 08:57 tự ăn mất mục vừa khôi phục 08:55): thứ tự tách/gắn
    # NGƯỢC nhau là sai — tách ai36 TRƯỚC rồi tách boom SAU thì đoạn boom
    # nuốt luôn placeholder @@SEC-AI36-KEEP@@ (ranh giới tìm '<div
    # class="sec" id=' kế tiếp mà ai36 đã thành placeholder nên không thấy);
    # gắn lại ai36 TRƯỚC thì placeholder còn giấu trong biến _bm_seg nên
    # replace trượt, mục mất hẳn, chỉ còn placeholder trơ trên bảng.
    # GẮN LẠI NGƯỢC THỨ TỰ TÁCH (đoạn tách sau gắn trước): đoạn nào nuốt
    # placeholder của đoạn khác được gắn trước để lộ placeholder ra, rồi
    # đoạn bị nuốt mới gắn được. Không bao giờ gắn ai36 trước boom nữa.
    if _rd_seg:
        h2 = h2.replace('@@SEC-RADAR-KEEP@@', _rd_seg, 1)
    if _l17_seg:
        h2 = h2.replace('@@SEC-LT17-KEEP@@', _l17_seg, 1)
        h2 = h2.replace('@@SEC-LTTH-KEEP@@', _lth_seg, 1)
    if _lt_seg:
        h2 = h2.replace('@@SEC-LOTO-KEEP@@', _lt_seg, 1)
    if _gv_seg:
        h2 = h2.replace('@@SEC-BAUVAT-KEEP@@', _gv_seg, 1)
    if _dv_seg:
        h2 = h2.replace('@@SEC-DIVIDEND-KEEP@@', _dv_seg, 1)
    if _bm_seg:
        h2 = h2.replace('@@SEC-BOOM-KEEP@@', _bm_seg, 1)
    if _ai_seg:
        h2 = h2.replace('@@SEC-AI36-KEEP@@', _ai_seg, 1)
    if n_old:
        issues.append(f"alert cũ x{n_old}")
        fixed.append(f"xóa {n_old} alert cũ")
    h = h2

    # 4b. Cú Đêm: chỉ giữ entry ĐÊM HIỆN TẠI (Tom 21/10) — tối đa 3 entry mới
    #     nhất, không entry nào cũ hơn entry mới nhất 12 giờ. Healthcheck chạy
    #     15 phút cả đêm nên vá được khoảng trống 01:37–06:30 mà quick_refresh
    #     (chỉ chạy trong phiên) không phủ.
    from datetime import datetime as _dt

    def _trim_cudem(m):
        header, body = m.group(1), m.group(2)
        alerts = re.findall(r'(<div class="alert[^"]*">.*?</div>)\s*', body, re.S)
        if not alerts:
            return m.group(0)

        def _entry_dt(a):
            tm = re.search(r'<span class="t">(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2}) PT', a)
            if not tm:
                return None
            d, mo, hh, mm = map(int, tm.groups())
            try:
                return _dt(now_pt().year, mo, d, hh, mm)
            except ValueError:
                return None

        dts = [_entry_dt(a) for a in alerts]
        known = [x for x in dts if x]
        keep = alerts
        if known:
            newest = max(known)
            keep = [a for a, x in zip(alerts, dts)
                    if x is None or (newest - x).total_seconds() <= 12 * 3600]
        keep = keep[:3]
        if len(keep) != len(alerts):
            issues.append(f"Cú Đêm thừa {len(alerts) - len(keep)} entry cũ")
            fixed.append("dọn Cú Đêm: chỉ giữ entry đêm hiện tại (≤3)")
            return header + '\n'.join(keep) + '\n</div>\n'
        return m.group(0)

    h = re.sub(r'(<div class="sec"[^>]*>\s*<h2>🌙 CÚ ĐÊM.*?</h2>)(.*?)(?=<div class="sec"|<div class="footer")',
               _trim_cudem, h, flags=re.S)

    # 4c. 05/11 (audit 27 mục): sec-ahshark — nội dung AH phải HẾT HẠN
    #     THEO NGÀY như sec-news. Prose AH trần nằm ngay sau </h2> của
    #     mục, KHÔNG bọc trong div alert nên old_alert (bước 4) không
    #     bắt được — vụ prose VST đóng 30/10 treo 6 ngày. Đoạn prose
    #     chứa ngày DD/MM khác hôm nay -> cắt bỏ cả đoạn. Khối AH-AUTO
    #     rỗng -> ghi dòng trạng thái rõ thay vì để trống. Tương tự
    #     sec-asia khi ASIA-AUTO rỗng (chưa tới phiên Á ~16:00 PT).
    def _has_old_date(txt):
        for _d, _mth in re.findall(r'(\d{1,2})/(\d{1,2})', txt):
            if f"{int(_d):02d}/{int(_mth):02d}" != today:
                return True
        return False

    _ahm = re.search(r'(<div class="sec" id="sec-ahshark"><h2>.*?</h2>)'
                     r'(.*?)(</div>)', h, flags=re.S)
    if _ahm:
        _abody = _ahm.group(2)
        if _abody.strip() and _has_old_date(_abody):
            h = h[:_ahm.start(2)] + h[_ahm.end(2):]
            issues.append("sec-ahshark: prose AH khác ngày còn treo")
            fixed.append("xóa prose AH hết hạn trong sec-ahshark")
    _am = re.search(r'(<!-- AHSHARK-AUTO-START -->)(.*?)'
                    r'(<!-- AHSHARK-AUTO-END -->)', h, flags=re.S)
    if _am and not _am.group(2).strip():
        h = (h[:_am.start(2)]
             + '\n<div class="note">⏳ Chưa có dòng tiền lớn phiên AH '
               'hôm nay — phiên after-hours 13:00–17:00 PT, khối tự nạp '
               'khi có tín hiệu.</div>\n'
             + h[_am.end(2):])
        fixed.append("sec-ahshark: ghi trạng thái khi AH-AUTO rỗng")
    _sm = re.search(r'(<!-- ASIA-AUTO-START -->)(.*?)'
                    r'(<!-- ASIA-AUTO-END -->)', h, flags=re.S)
    if _sm and not _sm.group(2).strip():
        h = (h[:_sm.start(2)]
             + '\n<div class="note">⏳ Chưa tới phiên Á hôm nay — phiên Á '
               'bắt đầu ~16:00 PT, khối tự nạp khi có mã Á chạy mạnh.'
               '</div>\n'
             + h[_sm.end(2):])
        fixed.append("sec-asia: ghi trạng thái khi ASIA-AUTO rỗng")

    # 5. Mã excluded không được quay lại (30/10: MIỄN TRỪ sec-tinhhoa — luật 27/10:
    #    loader earnings nạp mã Tom canh BẤT KỂ _excluded, entry tự ghi rõ "chỉ theo dõi số";
    #    GD 30/10 bị flag oan nhiều lần vì thế. Chỉ soi dòng vùng/Sổ ngoài mục earnings.)
    #    30/10 (tiếp): MIỄN TRỪ dấu "LOẠI KHỎI MÂM" — dòng ghi nhận mã đã bị loại
    #    (INTC 30/10: thesis gãy, watch-only) không phải mã quay lại; chỉ flag khi
    #    quanh <b>MÃ</b> không có marker này (dòng FOCUS cũ vẫn flag đúng).
    try:
        excluded = json.load(open(os.path.join(REPO, "zones.json"))).get("_excluded", [])
        # 12/11: MIỄN TRỪ SKHY — Tom đích thân đưa vào _excluded (~27/10) NHƯNG vùng
        # Sổ 3 vẫn hiệu lực (vẽ lại 06/11, kích hoạt 09/11, vượt chốt 1 $141 ngày 11/11)
        # và mã vẫn hiển thị cố ý trong khung semi (sec-dram/sec-watch) + đòn bẩy.
        # Đây là trạng thái đã biết do Tom đặt, không phải writer đưa mã quay lại.
        excluded = [t for t in excluded if t != "SKHY"]
        h_no_tinhhoa = re.sub(r'<div class="sec" id="sec-tinhhoa">.*?(?=<div class="sec" id=)', '', h, flags=re.S)
        back = []
        for t in excluded:
            # Structured trading presentations, not only <b>T</b>:
            # achip/fchip/ticker blocks, radar near-miss chips and the
            # leverage no-vehicle summary all count as "quay lại".
            if (re.search(r'data-(?:achip|fchip|ticker)="'
                          + re.escape(t) + r'"', h_no_tinhhoa)
                    or re.search(r'class="pb-near-chip"><b>'
                                 + re.escape(t) + r'</b>', h_no_tinhhoa)
                    or re.search(r'class="levnovehsum">[^<]*\b'
                                 + re.escape(t) + r'\b', h_no_tinhhoa)):
                back.append(t)
                continue
            for m in re.finditer(r'<b>' + re.escape(t) + r'</b>', h_no_tinhhoa):
                if 'LOẠI KHỎI MÂM' in h_no_tinhhoa[max(0, m.start() - 200):m.end() + 200]:
                    continue
                back.append(t)
                break
        if back:
            issues.append(f"mã excluded quay lại: {back} — NGUY HIỂM, cần xem tay")
    except Exception as e:
        issues.append(f"không đọc được zones.json: {e}")

    # 5b. Tom 16/10: không còn nút chết — mọi href="#sec-*" phải có section tương ứng
    links = set(re.findall(r'href="#(sec-[a-z0-9]+)"', h)) | set(re.findall(r'muc\.html\?s=(sec-[a-z0-9]+)', h))
    ids = set(re.findall(r'id="(sec-[a-z0-9]+)"', h))
    dead = links - ids
    if dead:
        issues.append(f"nút chết: {sorted(dead)} — bấm không đi đâu")

    # 5c. Tom 16/10: không trùng id (VIX từng bị 2 thẻ)
    for _id in ["vix-gauge", "sysCheck"]:
        _c = h.count(f'id="{_id}"')
        if _c > 1:
            issues.append(f"trùng id {_id} x{_c}")
            h = re.sub(f'<div[^>]*id="{_id}">.*?</div>', "", h, count=_c-1, flags=re.S)

    # 5d. Tom 16/10: mã IN zone phải có dòng trong bảng (từng sót 5 mã)
    # 20/10 ~10:37 (lần 2): dòng shark-focus thực tế là <div ...>🦈🦈 <b>T</b> (Tom 10:31
    # lệnh xếp dọc khung vàng — không còn <td>), nên regex cũ vẫn false positive
    # AVGO/GOOGL/NVDA → NGUY HIỂM giả. Chấp nhận cả 2 dạng dòng hợp lệ.
    # 05/11 ~04:05 (lần 3): BABA chỉ còn dạng zchip
    # <div class="zchip" data-achip="BABA">BABA · ⚪ TRÊN VÙNG · Giá $110,4</div>
    # (zone_state IN stale từ tối 4/11 $105,29; giá đã lên trên mép vùng $110)
    # → NGUY HIỂM giả. Chấp nhận thêm dạng data-achip.
    # 02/12 ~08:35 (lần 4): F chỉ còn dạng ai36tk trong khối cổ tức ltco
    # <span class="ai36tk">F</span> — Ford · $11,88 (khối divg-ltco, có đủ
    # dải Vùng mua/Bán/Cắt) → NGUY HIỂM giả. Chấp nhận thêm dạng ai36tk.
    try:
        # Derive IN from current price + zones.json (zone_state.json can
        # be stale) and require the block in the ticker's HOME book
        # section — a chip elsewhere does not satisfy the home book
        # (vụ UNH trong vùng mà Sổ 1 thiếu khối, 11/12).
        _zones_all = json.load(open(os.path.join(REPO, "zones.json")))
        _excl = set(_zones_all.get("_excluded", []))
        _pj_home = json.load(open(os.path.join(REPO, "prices.json")))
        _q_home = _pj_home.get("q") or {}
        _book_sec = {"Sổ 1": "sec-longterm", "Sổ 2": "sec-so2",
                     "Sổ 3": "sec-so3"}
        _sec_marks = [(m.group(1), m.start()) for m in re.finditer(
            r'<div class="sec" id="([^"]+)"', h)]
        _secs = {}
        for _i, (_sid, _st) in enumerate(_sec_marks):
            _en = (_sec_marks[_i + 1][1] if _i + 1 < len(_sec_marks)
                   else len(h))
            _secs[_sid] = h[_st:_en]
        _missing = []
        for t, z in _zones_all.items():
            if t.startswith("_") or t in _excl or not isinstance(z, dict):
                continue
            if not z.get("entry") or t not in _q_home:
                continue
            _px = float(_q_home[t][0])
            if not (float(z["entry"][0]) <= _px
                    <= float(z["entry"][1])):
                continue
            if z.get("cut") and _px < float(z["cut"]):
                continue
            _sid = _book_sec.get(z.get("book", ""))
            if not _sid:
                continue
            _seg = _secs.get(_sid, "")
            if not re.search(
                    r'data-(?:achip|ticker)="' + re.escape(t) + r'"'
                    r'|<b>' + re.escape(t) + r'</b>'
                    r'|ai36tk"[^>]*>(?:👑 )?' + re.escape(t) + r'<',
                    _seg):
                _missing.append(t)
        if _missing:
            issues.append(f"IN zone mà thiếu khối ở mục nhà: {sorted(_missing)} — NGUY HIỂM")
    except Exception as _e:
        issues.append(f"không kiểm được khối nhà mã IN: {_e}")

    # 6. HTML hợp lệ
    # 04/11 ~09:00 PT: đếm thô trên toàn file gây NGUY HIỂM GIẢ — chuỗi
    # '</div>' nằm trong <script> (JS tự dựng HTML) hoặc comment cũng bị đếm
    # (vụ 08:49 PT: 612 mở vs 613 đóng nhưng parser HTML xác nhận cấu trúc
    # cân bằng, chỉ thừa 1 </span> vô hại trong 1 dòng). Bóc script/style/
    # comment ra trước khi đếm.
    _h_noscript = re.sub(r'<script.*?</script>', '', h, flags=re.S)
    _h_noscript = re.sub(r'<style.*?</style>', '', _h_noscript, flags=re.S)
    _h_noscript = re.sub(r'<!--.*?-->', '', _h_noscript, flags=re.S)
    # 09/11 ~00:15 PT — CỔNG CHẶN DIV VỠ: vụ healthcheck 00:04 xóa 276 alert cũ
    # làm mất 1 <div> mở (alert không tự đóng, dựa vào </div> chung cuối khối)
    # rồi vẫn commit + ghi đèn báo, đưa bản vỡ div lên live. Từ giờ _div_broken
    # chặn CẢ commit (bước dưới) lẫn ghi đèn báo (cuối hàm): giữ bản đĩa cũ.
    _div_broken = _h_noscript.count('<div') != _h_noscript.count('</div>')
    if _div_broken:
        issues.append("HTML vỡ div — NGUY HIỂM, cần xem tay")
    # Tom 19/11 + 1/12: cổng mật khẩu đã GỠ HẲN — còn sót mã gate là lỗi.
    if 'BOARD_PIN' in h or 'id="pinGate"' in h:
        issues.append("PIN gate còn sót trên bảng — Tom đã lệnh gỡ hẳn — NGUY HIỂM")

    # 7. version.json tươi (trong phiên 06:30-13:00)
    try:
        v = json.load(open(os.path.join(REPO, "version.json")))["v"]
        vdt = datetime.strptime(v, "%Y%m%d%H%M%S").replace(tzinfo=PT)
        age = (now_pt() - vdt).total_seconds() / 60
        wd = now_pt().weekday()
        hm = now_pt().hour * 60 + now_pt().minute
        in_session = wd < 5 and 390 <= hm <= 780
        if in_session and age > 20:
            issues.append(f"version cũ {age:.0f} phút — refresh 5m có thể kẹt")
    except Exception as e:
        issues.append(f"version.json lỗi: {e}")

    # 8. Khối tĩnh có ngày (bài học xương máu 26/10): dayPlan + tiêu đề TIN LỚN
    # không được cron nào tự xoay — ngày lệch hôm nay (T2–T6, từ 06:00 PT) là NGUY HIỂM.
    # NGOẠI LỆ (28/10): từ 13:00 PT (sau đóng cửa) kế hoạch được soạn TRƯỚC cho ngày
    # giao dịch kế tiếp — dayPlan mang ngày mai là HỢP LỆ, không phải ứ đọng.
    # Vụ badge đỏ oan tối 28/10: bản THỨ NĂM 29/10 soạn tối 28/10 bị check này gắn
    # NGUY HIỂM suốt buổi tối dù nội dung đúng chủ ý.
    try:
        _now = now_pt()
        if _now.weekday() < 5 and (_now.hour * 60 + _now.minute) >= 360:
            _today = f"{_now.day}/{_now.month}"
            _ok_plan = {_today}
            if (_now.hour * 60 + _now.minute) >= 780:
                _tmr = _now + timedelta(days=1)
                _ok_plan.add(f"{_tmr.day}/{_tmr.month}")
            # 10/11: dayPlan mở đầu bằng alert recap "SAU ĐÓNG CỬA 9/11" —
            # ngày ĐẦU TIÊN trong khối là ngày recap hôm qua, không phải ngày
            # kế hoạch (báo oan NGUY HIỂM mỗi sáng). Neo vào ngày trong
            # tiêu đề KẾ HOẠCH TÁC CHIẾN; chỉ fallback quét đầu khối khi
            # không có tiêu đề đó.
            _dm = re.search(r'KẾ HOẠCH TÁC CHIẾN.{0,200}?(\d{1,2})/(\d{1,2})', h, re.S)
            if not _dm:
                _dm = re.search(r'id="dayPlan".{0,4000}?(\d{1,2})/(\d{1,2})', h, re.S)
            if _dm:
                _dp = f"{int(_dm.group(1))}/{int(_dm.group(2))}"
                if _dp not in _ok_plan:
                    issues.append(f"dayPlan còn ngày {_dp} (hôm nay {_today}) — NGUY HIỂM, cần xoay kế hoạch ngày")
            _nm = re.search(r'TIN LỚN \((\d{1,2})/(\d{1,2})\)', h)
            if _nm:
                _nd = f"{int(_nm.group(1))}/{int(_nm.group(2))}"
                if _nd != _today:
                    issues.append(f"tiêu đề TIN LỚN còn ngày {_nd} (hôm nay {_today}) — NGUY HIỂM, cần xoay ngày")
    except Exception as e:
        issues.append(f"check khối tĩnh lỗi: {e}")

    # 8b. MÃ NÓNG HÔM NAY (sec-daytrade) — chủ sở hữu xoay lúc 06:37 PT;
    # từ 06:45 mà tiêu đề còn ngày cũ = NGUY HIỂM (bài học nối tiếp 26/10).
    try:
        _now2 = now_pt()
        if _now2.weekday() < 5 and (_now2.hour * 60 + _now2.minute) >= 405:
            _tm = re.search(r'MÃ NÓNG HÔM NAY.{0,60}?(\d{1,2})/(\d{1,2})', h, re.S)
            if _tm:
                _td = f"{int(_tm.group(1))}/{int(_tm.group(2))}"
                if _td != f"{_now2.day}/{_now2.month}":
                    issues.append(f"MÃ NÓNG HÔM NAY còn ngày {_td} — NGUY HIỂM, cần xoay strip daytrade")
    except Exception as e:
        issues.append(f"check daytrade lỗi: {e}")

    # 8c. NẠP TRƯỚC EARNINGS NGÀY MAI TRÊN LIVE (Tom quở 12/11: "mỗi ngày tự
    # động lên schedule ngày mai vào mục earnings, em quên hoài vậy"): từ
    # 15:00 PT ngày giao dịch, mục EARNINGS trên LIVE (không phải canon —
    # vụ 12/11 canon có lúc 13:44 mà live kẹt tới 13:47, Tom mở bảng không
    # thấy) phải có khối NGÀY MAI mang ngày chờ kết quả SỚM NHẤT trong
    # tinhhoa.json + ít nhất 1 mã CHỜ KẾT QUẢ. Ngày đó KHÔNG nhất thiết là
    # ngày mai: lễ (Tạ Ơn 26/11/2026 — thị trường nghỉ, không có earnings)
    # hay ngày không mã đạt chuẩn (27/11, 30/11) thì khối phải nhảy tới
    # ngày có số thật (01/12). 25/11: check cũ chỉ trừ T7/CN nên đòi
    # "26/11" trong mục → NGUY HIỂM GIẢ; từ nay đối chiếu ngày PENDING
    # sớm nhất còn trong tương lai, và ngày giao dịch kế cũng trừ ngày lễ.
    try:
        _now4 = now_pt()
        if _now4.weekday() < 5 and (_now4.hour * 60 + _now4.minute) >= 900:
            import urllib.request as _ur
            from datetime import date as _date
            # Ngày lễ thị trường Mỹ (nghỉ giao dịch) — cập nhật khi có lịch mới.
            _HOL = {_date(2026, 11, 26), _date(2026, 12, 25),
                    _date(2027, 1, 1), _date(2027, 1, 18), _date(2027, 2, 15),
                    _date(2027, 3, 26), _date(2027, 5, 31), _date(2027, 6, 18),
                    _date(2027, 7, 5), _date(2027, 9, 6), _date(2027, 11, 25),
                    _date(2027, 12, 24)}
            _today4 = _now4.date()
            # Ngày chờ kết quả sớm nhất còn trong tương lai (tinhhoa.json).
            _exp = None
            try:
                _th = json.load(open(os.path.join(REPO, "tinhhoa.json")))
                _pend = []
                for _e in _th.get("entries", []):
                    try:
                        if _e.get("status") == "PENDING" and _e.get("date"):
                            _pend.append(_date.fromisoformat(str(_e["date"])[:10]))
                    except Exception:
                        continue
                _fut = sorted(_d for _d in _pend if _d > _today4)
                if _fut:
                    _exp = _fut[0]
            except Exception:
                _exp = None
            _req = _ur.Request(
                "https://kevinsea9-dev.github.io/bang-market-live/?hc="
                + str(int(time.time())), headers={"User-Agent": "Mozilla/5.0"})
            _lh = _ur.urlopen(_req, timeout=30).read().decode("utf-8", "ignore")
            _ti4 = _lh.find('id="sec-tinhhoa"')
            _tj4 = _lh.find('id="sec-', _ti4 + 10)
            _ts4 = _lh[_ti4:_tj4] if _ti4 >= 0 and _tj4 > _ti4 else ""
            _bm = re.search(r"NGÀY MAI.{0,80}?(\d{1,2})/(\d{1,2})", _ts4, re.S)
            _bd = None
            if _bm:
                try:
                    _bd = _date(_today4.year, int(_bm.group(2)), int(_bm.group(1)))
                    if _bd <= _today4:
                        _bd = _date(_today4.year + 1, int(_bm.group(2)),
                                    int(_bm.group(1)))
                except ValueError:
                    _bd = None
            if _exp is not None:
                _ok4 = bool(_ts4 and _bd == _exp and "CHỜ KẾT QUẢ" in _ts4)
                _want = f"{_exp.day}/{_exp.month}"
            else:
                # Không đọc được tinhhoa.json: giữ check cũ (ngày giao dịch kế).
                _nxt = _today4 + timedelta(days=1)
                while _nxt.weekday() >= 5 or _nxt in _HOL:
                    _nxt += timedelta(days=1)
                _want = f"{_nxt.day}/{_nxt.month}"
                _ok4 = bool(_ts4 and "NGÀY MAI" in _ts4 and _want in _ts4
                            and "CHỜ KẾT QUẢ" in _ts4)
            if not _ok4:
                issues.append(
                    "mục EARNINGS trên live chưa có lịch nạp trước ngày chờ kết quả "
                    f"sớm nhất ({_want}) — NGUY HIỂM, cần nạp + deploy ngay trong tối")
    except Exception as e:
        issues.append(f"check nạp earnings lỗi: {e}")

    # 8. AUDIT SỐ LIỆU (Tom bắt lỗi 04/11 05:36 PT — LUẬT KIỂM MỚI):
    # mọi giá IN trên từng mục phải khớp prices.json + zones.json tại
    # thời điểm kiểm; version khớp / div cân bằng / mục hiện diện KHÔNG
    # thay được kiểm số (vụ AMD 3 nơi 3 số, MU swing vùng cũ $890–920
    # lọt qua mọi healthcheck cũ). Lệch nặng -> gắn cờ trong handoff
    # (không đóng băng bảng: quick_refresh tự đồng bộ lại mỗi 5 phút;
    # cờ còn lặp ở lượt healthcheck sau = writer hỏng thật, xem tay).
    try:
        import audit_numbers as _an
        _pj = None
        _pf = os.path.join(REPO, "prices.json")
        if os.path.exists(_pf):
            _d = json.load(open(_pf))
            if _d.get("ts_epoch") and \
                    datetime.now(timezone.utc).timestamp() \
                    - _d["ts_epoch"] < 1200:
                _pj = _d
        if _pj is None:
            _pj = json.loads(_an.fetch(_an.LIVE_BASE + "/prices.json"))
        _zones = json.load(open(os.path.join(REPO, "zones.json")))
        _rep = _an.audit(h, _pj.get("q") or {}, _zones)
        _hv = _an.heavy(_rep)
        if _hv:
            _det = []
            for _sid in _hv:
                _r = _rep[_sid]
                _det.append(f"{_sid}: {len(_r['bad'])} mã lệch>1%"
                            + (f" + vùng sai {list(_r['zone_bad'])}"
                               if _r["zone_bad"] else ""))
            issues.append("⚠️ AUDIT SỐ lệch nặng — " + "; ".join(_det)
                          + " (sync 5 phút sẽ tự sửa; lặp lại ở lượt "
                            "healthcheck sau = writer hỏng, xem tay)")
    except Exception as e:
        print(f"! audit số: {e}", file=sys.stderr)

    # 9. FRESHNESS GATE (Tom 2/12 06:24 PT — "kiểm tra trước khi đưa lên
    # web, không chắp vá mỗi ngày"): nội dung THEO NGÀY trong dayPlan +
    # sec-plan phải là của HÔM NAY. Sáng 2/12 dayPlan chất chồng kế hoạch
    # 3 ngày vì job xóa 17:05 chỉ phủ sec-plan. Job clear-battle-plan-daily
    # 17:05 là lớp dọn chính; gate này là LỚP 2 trong ngày: khối alert ghi
    # NGÀY CŨ RÕ RÀNG ở đầu khối (SÁNG/MÃ CANH/EARNINGS/LỊCH/PHIẾU/
    # TRƯỚC-SAU ĐÓNG CỬA…) thì tự xóa tại đây rồi đi qua đúng đường
    # stamp+ghi+deploy gom ở cuối hàm như mọi fix khác. Khối không marker
    # ngày / ngày tương lai / ghi chú lịch sử trong thân thì KHÔNG đụng
    # (luật bảo thủ trong freshness_gate.py). Gate lỗi thì bỏ qua, TUYỆT
    # ĐỐI không làm chết healthcheck.
    try:
        import freshness_gate as _fg
        _stale_fg = _fg.check_html(h, now_pt())
        if _stale_fg:
            _h_fg, _n_fg = _fg.clean_html(h, now_pt())
            if _n_fg:
                h = _h_fg
                fixed.append(f"FRESHNESS: cleaned {_n_fg} stale blocks")
                print(f"FRESHNESS: cleaned {_n_fg} stale blocks")
            else:
                print("FRESHNESS: OK")
        else:
            print("FRESHNESS: OK")
    except Exception as _e_fg:
        print(f"FRESHNESS: gate lỗi ({_e_fg}) — bỏ qua, healthcheck chạy tiếp",
              file=sys.stderr)

    # Cờ đẩy lên live — deploy gom 1 lần ở CUỐI hàm (sau khối đèn báo cũng
    # stamp lại), để bản lên origin là bản cuối cùng, cặp meta==version khớp.
    need_deploy = False
    if fixed and _div_broken:
        # CỔNG CHẶN DIV VỠ 09/11: không commit bản vỡ — giữ bản đĩa cũ (bản tốt),
        # để pipeline/lượt sau xử lý. Ghi rõ để không ai tưởng "đã sửa xong".
        issues.append("bỏ commit — div vỡ, giữ bản đĩa cũ (không đẩy HTML vỡ lên live)")
        fixed = [f + " (chưa commit — div vỡ)" for f in fixed]
    if fixed and not _div_broken:
        # LUẬT STAMP 20/10: mọi commit chạm index.html phải stamp_version() NGAY TRƯỚC
        # commit (meta board-v + version.json cùng 1 giá trị). Ghi qua file tạm + rename.
        # Đẩy lên live bằng deploy.py (Git Data API, 1 commit gộp, flock) — KHÔNG
        # dùng git push local nữa (repo diverged, push non-fast-forward kẹt 09/11).
        from quick_refresh import stamp_version
        h, _v = stamp_version(h, REPO)
        for _p in (CANON, HTML):
            _tmp = _p + ".tmp"
            open(_tmp, "w").write(h)
            os.replace(_tmp, _p)
            assert "BOARD_PIN" not in open(_p, encoding="utf-8").read(), f"PIN gate còn sót {_p}"
        need_deploy = True

    if issues:
        print("HEALTHCHECK ISSUES: " + " | ".join(issues))
    if fixed:
        print("HEALTHCHECK FIXED: " + " | ".join(fixed))
    if not issues and not fixed:
        print("HEALTHCHECK: OK ✓")

    # Tom 16/10: gắn ĐÈN BÁO trạng thái lên bảng để nhìn thấy hệ thống đang chạy
    # CỔNG CHẶN DIV VỠ 09/11: div vỡ thì KHÔNG ghi đèn báo (ghi = đẩy HTML vỡ
    # ra đĩa, pipeline deploy sau sẽ đưa lên live) — giữ bản đĩa cũ.
    if _div_broken:
        print("đèn báo: div vỡ — bỏ ghi, giữ bản đĩa cũ", file=sys.stderr)
    else:
        try:
            now_s = now_pt().strftime("%d/%m %H:%M")
            if any("NGUY HIỂM" in i for i in issues):
                badge = f'<div id="sysCheck" style="text-align:center;font-size:12px;color:#f87171;padding:4px">🔴 Hệ thống tự kiểm tra: CÓ VẤN ĐỀ ({now_s}) — đang xử lý</div>'
            elif fixed:
                badge = f'<div id="sysCheck" style="text-align:center;font-size:12px;color:#fbbf24;padding:4px">🟡 Hệ thống tự kiểm tra: đã tự sửa {len(fixed)} mục ({now_s})</div>'
            else:
                badge = f'<div id="sysCheck" style="text-align:center;font-size:12px;color:#4ade80;padding:4px">🟢 Hệ thống tự kiểm tra: bảng sạch ({now_s})</div>'
            # Tom 1/11: BỎ đèn báo sysCheck khỏi đầu bảng — title CHIẾN LƯỢC SỐNG CÒN
            # phải đứng đầu bảng. Healthcheck chỉ GỠ div sysCheck nếu còn, không gắn lại.
            if 'id="sysCheck"' in h:
                h = re.sub(r'<div id="sysCheck".*?</div>', '', h, flags=re.S)
            # LUẬT STAMP 20/10: mọi lần ghi HTML phải stamp_version() TRƯỚC
            # (gắn đèn báo mà không stamp làm meta board-v lệch version.json → reload-loop)
            from quick_refresh import stamp_version
            h, _v = stamp_version(h, REPO)
            for _p in (CANON, HTML):
                open(_tmp2 := (_p + ".tmp"), "w").write(h)
                os.replace(_tmp2, _p)
                assert "BOARD_PIN" not in open(_p, encoding="utf-8").read(), f"PIN gate còn sót {_p}"
            print("đèn báo trạng thái đã gắn lên bảng")
        except Exception as e:
            print(f"! gắn đèn báo: {e}", file=sys.stderr)

    # ĐẨY LÊN LIVE qua deploy.py (thay git push — 09/11): chỉ khi có sửa thật
    # và không vỡ div. Dùng push_all() thay api_first() để phân biệt
    # 'unverified' (đã lên origin, live lag do Pages — KHÔNG phải lỗi) với
    # 'failed' thật; api_first() gộp cả hai thành False sẽ báo oan khi Pages
    # nghẽn (xảy ra liên tục sáng 09/11).
    if need_deploy and not _div_broken:
        _lock = open("/tmp/deploy-board.lock", "w")
        _got = False
        for _ in range(30):
            try:
                fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _got = True
                break
            except BlockingIOError:
                time.sleep(5)
        if not _got:
            issues.append("deploy lock bận >150s — bản sửa còn kẹt local, lượt sau đẩy tiếp")
        else:
            try:
                import deploy
                _st = deploy.push_all()
            finally:
                fcntl.flock(_lock, fcntl.LOCK_UN)
                _lock.close()
            if _st == "verified":
                fixed.append("đã deploy — live khớp cặp")
            elif _st == "unverified":
                fixed.append("đã lên origin, live đang bắt kịp (Pages lag)")
            else:
                issues.append("deploy thất bại — cần xem tay")

    return 0 if not any("NGUY HIỂM" in i for i in issues) else 1

if __name__ == "__main__":
    sys.exit(main())
