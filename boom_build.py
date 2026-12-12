#!/usr/bin/env python3
"""💥 MỤC SẮP BÙNG NỔ (sec-boom) — Tom lệnh 11/11/2026 ~09:54 PT:
pick NHANH các mã + ETF x2 có khả năng bùng nổ, lên web/mục đặc biệt.

Nguồn pick: boom_picks.json (parent/cron ghi sau khi soi: catalyst có ngày
rõ ≤7 ngày + giá trong/sát vùng duyệt trong zones.json + có đà/dòng tiền).
Script này chỉ RENDER + chèn/thay sec-boom + stamp + deploy — không tự chọn
mã. Khối theo chuẩn HIGHLIGHT ĐỦ BỘ (Tom 11/11): chip mã VÀNG + dải đủ 4
thành phần Vùng mua · Bán · Target · Cắt ngay tại khối; xe x2 chip xanh da
trời kèm Vùng dịch/Chốt/Cắt xe tính theo tỉ lệ giá xe/giá gốc (cùng cách
mục đòn bẩy vẫn dùng). Mã không có xe 2x thật: ghi chú 1 lần "Không có xe 2x".

sec-boom đã được miễn trừ khỏi luật dọn theo ngày trong quick_refresh.py
(prune_old_alerts) + board_healthcheck.py (placeholder @@SEC-BOOM-KEEP@@) —
ngày trong khối là ngày CATALYST tương lai, không phải ngày hết hạn alert.
"""
import json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(HERE, "index.html")
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")
PICKS = os.path.join(HERE, "boom_picks.json")
GOLD = ("background:linear-gradient(180deg,#ffe066,#f5c518);color:#111;"
        "font-weight:900;padding:1px 7px;border-radius:5px")
BLUE = ("background:#7dd3fc;color:#131313;font-weight:900;"
        "padding:1px 7px;border-radius:5px")


# BẢN SẮC MỤC SAU GỘP (Tom chốt 09/12 16:50 PT): mục mang tên +
# dòng mô tả đầu mục của RADAR X2–X10 (nhóm chính); phần pick của
# script này là NHÓM PHỤ phía dưới. Dòng mô tả để ngay sau h2, trước
# vùng radar — quick_refresh.ensure_sec_deflines dùng cùng nội dung
# này làm lưới an toàn cho sec-boom.
SECDEF_BOOM = (
    "💥 MỤC NÀY COI <b>MÃ X2–X10 SẮP BÙNG NỔ</b>: radar quét "
    "<b>SECTOR</b> trước → mở xuống mã đang <b>NÉN</b> nền → chấm "
    "100 điểm → canh <b>ĐIỂM KÍCH HOẠT</b>, nạp theo nấc "
    "1/3–1/3–1/3. 🚀 Nhóm RADAR X2–X10 ngay dưới là nhóm chính; "
    "nhóm phụ pick sự kiện + dòng tiền gom nằm ở cuối mục.")


def fmt(x):
    """Số kiểu bảng: dấu phẩy thập phân, bỏ .00 thừa cho số nguyên."""
    if abs(x - round(x)) < 0.005:
        return f"{int(round(x)):,}".replace(",", ".")
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pills_for(zone, px):
    """Dải highlight khuôn mới (chip giá đầu dải) — dùng chung renderer
    của quick_refresh để MỌI mục cùng 1 khuôn đọc dễ."""
    import quick_refresh as qr
    return qr._zone_pills_z(zone, px)


def _veh_line(t, zone, px, prices):
    """Dòng xe x2 khuôn mục Đòn Bẩy: chip tên xe xanh + giá + ô trăng
    24H + dải highlight DỊCH theo tỉ lệ xe/gốc. Không xe thật ->
    ghi chú 1 lần (luật xe Tom 06/11)."""
    import quick_refresh as qr
    # NGUỒN XE DUY NHẤT = COMP_MAP (Tom lệnh 12/11 vụ CSCO: companion
    # pass strip toàn bảng rồi gắn lại theo COMP_MAP — _veh_line mà
    # tra LEV_MAP thì lệch nguồn: LEV_MAP thiếu AMZN/SNOW/OKTA nên
    # in oan "Không có xe 2x" trong khi companion pass gắn AMZU/SNOU/
    # OKTG thật, thành mâu thuẫn 2 dòng trong cùng 1 khối 01/12).
    v = qr.COMP_MAP.get(t)
    if not v:
        _lv = qr.LEV_MAP.get(t) or []
        v = _lv[0] if _lv else None
    if not v or v not in prices:
        return '<div class="t">Không có xe 2x</div>'
    vpx, vpct = prices[v]
    r = vpx / px if px else 0
    vz = None
    if zone and zone.get("entry") and r:
        vz = {"entry": [zone["entry"][0] * r, zone["entry"][1] * r],
              "targets": [x * r for x in (zone.get("targets") or [])],
              "cut": (zone.get("cut") or 0) * r or None}
    moon = qr.MOON24_BADGE if v in qr.LEV_24H else ""
    vp = qr._zone_pills_z(vz, vpx, moon=(v in qr.LEV_24H),
                          name_chip=qr._name_chip_sky(v)) if vz else ""
    return (f'<div class="levcomp levflash">'
            f'{qr._name_chip_gold(t)} ↳ XE X2 · SỔ 3 CHỈ DAYTRADE: '
            f'<span style="background:#7dd3fc;color:#131313;padding:1px 7px;'
            f'border-radius:5px;font-weight:900">'
            f'<span data-px="{v}" style="font-size:1.22em">{v} '
            f'${qr._lt_money(vpx)}</span></span> '
            f'<span data-pct="{v}">({qr.fmt_pct_vn(vpct)})</span>{moon}'
            f'{vp}</div>')


def _flow_picks(exclude, prices, limit=6):
    """NHÓM B — 🦈 DÒNG TIỀN LỚN ĐANG GOM (Tom lệnh 01/12 13:53: mục
    Bùng Nổ phải gom thêm mã sắp nổ + dòng tiền lớn đang gom, không
    chỉ mã có sự kiện). Nguồn: signal_journal (money_flow ≤5 ngày,
    lấy vol x cao nhất) + giá hôm nay; điều kiện cứng: có vùng duyệt
    trong zones.json + trạng thái IN/BELOW (trong vùng hoặc sát dưới
    vùng) + có bằng chứng dòng tiền (money_flow gần đây HOẶC hôm nay
    bay ≥+4%). Mã BROKEN/ABOVE không vào nhóm này."""
    import datetime as _dt
    try:
        zones = json.load(open(os.path.join(HERE, "zones.json"),
                               encoding="utf-8"))
        zstate = json.load(open(os.path.join(HERE, "zone_state.json"),
                                encoding="utf-8"))
    except Exception:
        return []
    excluded = set(zones.get("_excluded") or [])
    today = _dt.date.today()
    cutoff = (today - _dt.timedelta(days=5)).isoformat()
    mf = {}
    try:
        with open(os.path.join(HERE, "signal_journal.jsonl"),
                  encoding="utf-8") as f:
            for ln in f:
                try:
                    d = json.loads(ln)
                except Exception:
                    continue
                if d.get("type") != "money_flow":
                    continue
                if str(d.get("date", "")) < cutoff:
                    continue
                t = d.get("ticker")
                m = re.search(r"vol\s+([\d.]+)x", str(d.get("extra", "")))
                vx = float(m.group(1)) if m else 0.0
                if t and (t not in mf or vx > mf[t][0]):
                    mf[t] = (vx, str(d.get("date", "")),
                             str(d.get("extra", "")))
    except Exception:
        pass
    scored = []
    for t, z in zones.items():
        if t.startswith("_") or t in excluded or t in exclude:
            continue
        if not isinstance(z, dict) or not z.get("entry"):
            continue
        st = (zstate.get(t) or {}).get("state")
        if st not in ("IN", "BELOW"):
            continue
        if t not in prices:
            continue
        px, pct = prices[t]
        # 09/12: ĐÃ CHẠY thì loại — giá live đã >5% trên mép vùng (luật pick:
        # chỉ giữ nếu catalyst CÒN ở phía trước; nhóm flow không có catalyst
        # dated nên >5% trên mép = đã nổ xong, không gắn nhãn "ĐANG TRONG
        # VÙNG" theo nến đóng cũ). Vd AVAV 09/12: đóng $104,64 trong vùng
        # nhưng premarket $120,86 (+11,9% trên mép $108, vượt chốt 1 $115).
        _hi = (z.get("entry") or [None, None])[1]
        if _hi and px > _hi * 1.05:
            continue
        vx, mdate, mextra = mf.get(t, (0.0, "", ""))
        if vx >= 1.8:
            score = 100 + vx * 10
        elif pct >= 4.0:
            score = 50 + pct
        else:
            continue
        scored.append((score, t, z, st, px, pct, vx, mdate, mextra))
    scored.sort(key=lambda r: (-r[0], r[1]))
    out = []
    for _s, t, z, st, px, pct, vx, mdate, mextra in scored[:limit]:
        ev = []
        if vx:
            dstr = f"{mdate[8:10]}/{mdate[5:7]}" if len(mdate) >= 10 else ""
            ev.append(f"💰 Dòng tiền vào {dstr}: {mextra}")
        if pct >= 4.0:
            ev.append(f"hôm nay bay {pct:+.1f}%")
        elif pct <= -4.0:
            ev.append(f"hôm nay xả {pct:+.1f}% — canh nhịp hồi trong vùng")
        out.append({"ticker": t, "zone": z, "state": st, "price": px,
                    "pct": pct, "evidence": " · ".join(ev)})
    return out


def build_section(data):
    import quick_refresh as qr
    upd = data["updated_pt"]
    try:
        prices = {k: tuple(v) for k, v in
                  json.load(open(os.path.join(HERE, "prices.json"),
                                 encoding="utf-8"))["q"].items()}
    except Exception:
        prices = {}
    out = ['<div class="sec" id="sec-boom">',
           '<h2>💥 SẮP BÙNG NỔ X2–X10</h2>',
           ('<div class="alert secdef" style="border-left:5px solid '
            '#f59e0b;background:rgba(245,158,11,.09);font-size:14px;'
            'line-height:1.5">' + SECDEF_BOOM + '</div>'),
           # Vùng RADAR X2–X10 (nhóm chính) — _apply_boom lấp slot này
           # bằng vùng marker BOOMRADAR-AUTO của bản cũ; radar chỉ ghi
           # trong marker, boom_build không bao giờ đụng vào.
           '<!-- BOOMRADAR-SLOT -->',
           # Vùng 🎰 LOTO X2–X10 (Tom duyệt 12/12/2026) — _apply_boom
           # giữ nguyên vùng marker LOTO-AUTO của bản cũ, như BOOMRADAR.
           '<!-- LOTO-SLOT -->',
           ('<div style="background:rgba(249,115,22,.20);color:#ffedd5;'
            'font-weight:900;padding:4px 9px;border-radius:6px;'
            'margin:10px 0 4px">💥 NHÓM PHỤ — PICK CANH NỔ: '
            'SỰ KIỆN SẮP TỚI & DÒNG TIỀN GOM</div>'),
           ('<div class="alert" style="border:1.5px solid #ef4444;'
            'background:rgba(239,68,68,.10)"><b>🎯 NHÓM PHỤ COI '
            'THỜI ĐIỂM:</b> mã nào SẮP CHẠY trong vài ngày tới. '
            'Khác ⭐ ĐẶC BIỆT (mã đẹp nhất của ngày) và 🔥 ĐÒN BẨY '
            '(kệ xe 2x để tra cứu).</div>'),
           ('<div class="alert"><b>💥 HAI NHÓM CANH NỔ:</b> '
            '⏰ SỰ KIỆN SẮP TỚI — catalyst có ngày rõ trong ≤7 ngày tới '
            '(earnings / PDUFA / sự kiện lớn) + giá trong hoặc sát vùng '
            'duyệt + có đà / dòng tiền vào. '
            '🦈 DÒNG TIỀN LỚN ĐANG GOM — mã có vùng duyệt, đang trong '
            'vùng hoặc sát vùng, vừa có dòng tiền lớn vào (volume gấp '
            'nhiều lần trung bình) hoặc đang bay mạnh hôm nay. '
            'Pick mỗi sáng, soi lại trong phiên.<br>'
            '🔴 Chế độ PHÒNG THỦ — đây là danh sách CANH NỔ: vùng giá '
            'chỉ là tham chiếu kỹ thuật, nến ĐÓNG mới là phán quyết; '
            'mã đã chạy xa vùng ghi rõ ĐÃ CHẠY — không đuổi.<br>'
            f'<span class="t">Cập nhật {upd} · Giá Yahoo cùng ngày</span></div>')]
    picks = data["picks"]
    flow = _flow_picks({p["ticker"] for p in picks}, prices)
    if not picks and not flow:
        out.append(
            '<div class="alert"><b>⛔ HÔM NAY KHÔNG CÓ PICK ĐẠT ĐỦ CHUẨN</b> — '
            'không nới chuẩn để lấp đủ. Danh sách trống là đúng kỷ luật, '
            'đứng ngoài cũng là một quyết định.<br>'
            f'{data.get("note", "")}<br>'
            f'<span class="t blkfoot">Cập nhật {upd}</span></div>')
    _DIV = ('<div style="background:rgba(249,115,22,.20);color:#ffedd5;'
            'font-weight:900;padding:4px 9px;border-radius:6px;'
            'margin:10px 0 4px">')
    if picks:
        out.append(_DIV + '⏰ SỰ KIỆN SẮP TỚI</div>')
    for i, p in enumerate(picks, 1):
        t = p["ticker"]
        lo, hi = p["zone"]
        zone = {"entry": [lo, hi], "targets": list(p["targets"]),
                "cut": p["cut"]}
        px, pct = prices.get(t, (p["price"], p["pct"]))
        pills = qr._zone_pills_z(zone, px,
                                 name_chip=qr._name_chip_gold(t))
        veh_html = _veh_line(t, zone, px, prices)
        # KHUÔN HIỆN ĐẠI (09/12): khung vàng + thanh vị trí giá + dòng
        # khoảng cách — cùng _pos_bar_html của quick_refresh toàn bảng
        # (chấm màu trạng thái + chấm mờ đóng hôm qua từ % ngày).
        bar = qr._pos_bar_html(zone, px,
                               prev=qr._prev_close(px, pct))
        _crown = "👑 " if t in qr._top_tickers() else ""
        out.append(
            f'<div class="alert special-deal gemblock">'
            f'<div class="specpick">💥 SẮP NỔ — {p["catalyst"]} 💥</div>'
            f'{pills}{veh_html}{bar}'
            f'<b>💥 #{i} {_crown}{t} — {p["book"]} · {p["status"]}</b><br>'
            f'{p["reason"]}<br>'
            f'<span class="t blkfoot">Giá trực tiếp • cập nhật {upd}</span>'
            f'</div>')
    if flow:
        out.append(_DIV + '🦈 DÒNG TIỀN LỚN ĐANG GOM</div>')
    for j, f in enumerate(flow, 1):
        t = f["ticker"]
        z = f["zone"]
        st_lbl = ("🟢 ĐANG TRONG VÙNG" if f["state"] == "IN"
                  else "⏳ DƯỚI VÙNG — SẮP VÀO")
        pills = qr._zone_pills_z(z, f["price"],
                                 name_chip=qr._name_chip_gold(t))
        veh_html = _veh_line(t, z, f["price"], prices)
        _fp = prices.get(t) if isinstance(prices, dict) else None
        bar = qr._pos_bar_html(
            z, f["price"],
            prev=qr._prev_close(f["price"],
                                _fp[1] if _fp and len(_fp) > 1 else None))
        _crown = "👑 " if t in qr._top_tickers() else ""
        out.append(
            f'<div class="alert special-deal gemblock">'
            f'<div class="specpick">🦈 DÒNG TIỀN GOM — {f["evidence"]} 🦈</div>'
            f'{pills}{veh_html}{bar}'
            f'<b>🦈 #{j} {_crown}{t} — {z.get("book", "")} · {st_lbl}</b><br>'
            f'Mã có vùng duyệt và dòng tiền lớn đang vào — canh nổ khi '
            f'giá giữ vùng và volume tiếp tục xác nhận; gãy cắt thì ra '
            f'khỏi danh sách ngay.<br>'
            f'<span class="t blkfoot">Giá trực tiếp • cập nhật {upd}</span>'
            f'</div>')
    out.append('</div>')
    return "\n".join(out)


def _apply_boom(h, sec):
    """Áp sec-boom mới lên 1 bản HTML (thay mục cũ hoặc chèn sau
    sec-special) + thêm nút nav nếu thiếu. Idempotent.
    GỘP MỤC 09/12: vùng RADAR X2–X10 giữa marker BOOMRADAR-AUTO của
    sec-boom cũ được GIỮ NGUYÊN 100% — sec mới chỉ thay phần pick
    NGOÀI marker (slot BOOMRADAR-SLOT trong build_section)."""
    assert "BOARD_PIN" not in h, "PIN gate còn sót — đã lệnh gỡ hẳn"
    # Nav: thêm nút 💥 SẮP BÙNG NỔ sau nút AI 36 nếu chưa có
    if 'muc.html?s=sec-boom' not in h:
        anchor = '<a href="muc.html?s=sec-ai36" class="tnav">🧠 AI 36</a>'
        assert anchor in h, "không thấy nav AI36"
        h = h.replace(anchor, anchor +
                      '\n<a href="muc.html?s=sec-boom" class="tnav">💥 SẮP BÙNG NỔ</a>', 1)
    # Gỡ nút nav sec-preboom nếu còn sót (mục đã gộp vào sec-boom)
    h = re.sub(r'\s*<a href="muc\.html\?s=sec-preboom"[^>]*>[^<]*</a>',
               '', h)
    s = h.find('<div class="sec" id="sec-boom">')
    _region = '<!-- BOOMRADAR-AUTO --><!-- /BOOMRADAR-AUTO -->'
    if s != -1:
        _e0 = h.find('<div class="sec" id=', s + 10)
        if _e0 == -1:
            _e0 = h.find('<div class="footer"', s + 10)
        _old = h[s:_e0 if _e0 != -1 else len(h)]
        _m = re.search(r'<!-- BOOMRADAR-AUTO -->.*?'
                       r'<!-- /BOOMRADAR-AUTO -->', _old, re.S)
        if _m:
            _region = _m.group(0)
    sec = sec.replace('<!-- BOOMRADAR-SLOT -->', _region, 1)
    _loto = '<!-- LOTO-AUTO --><!-- /LOTO-AUTO -->'
    if s != -1:
        _lm = re.search(r'<!-- LOTO-AUTO -->.*?<!-- /LOTO-AUTO -->',
                        _old, re.S)
        if _lm:
            _loto = _lm.group(0)
    sec = sec.replace('<!-- LOTO-SLOT -->', _loto, 1)
    if s != -1:  # thay mục cũ
        e = h.find('<div class="sec" id=', s + 10)
        if e == -1:
            e = h.find('<div class="footer"', s + 10)
        h = h[:s] + sec + "\n" + h[e:]
    else:  # chèn ngay sau sec-special
        sp = h.find('<div class="sec" id="sec-special">')
        assert sp != -1, "không thấy sec-special"
        e = h.find('<div class="sec" id=', sp + 10)
        assert e != -1, "không thấy mục sau sec-special"
        h = h[:e] + sec + "\n" + h[e:]
    return h


def main():
    sys.path.insert(0, HERE)
    import board_io
    import quick_refresh as qr
    data = json.load(open(PICKS, encoding="utf-8"))
    sec = build_section(data)
    assert sec.count("<div") == sec.count("</div>"), "khối boom lệch div"
    # GHI QUA CỔNG DUY NHẤT board_io (single-writer 1/12) — đời trước ghi
    # trực tiếp open('w') nên bị cron 5-phút ghi đè (race 1/12 11:41).
    # Tối đa 3 vòng: STALE -> đọc lại canon mới nhất rồi áp lại.
    v = None
    for attempt in range(1, 4):
        h, base = board_io.read_canon_guarded()
        h = _apply_boom(h, sec)
        ok, why = qr.validate(h)
        assert ok, f"validate fail: {why}"
        assert h.count("<div") == h.count("</div>"), "lệch div toàn bảng"
        okw, vres = board_io.write_canon(h, base)
        if okw:
            v = vres
            break
        print(f"BOOM write attempt {attempt} fail: {vres}", flush=True)
        if not str(vres).startswith("STALE"):
            raise SystemExit(f"BOOM ABORT: {vres}")
    else:
        raise SystemExit("BOOM ABORT: STALE 3 lần — canon đổi liên tục")
    r = subprocess.run([sys.executable, os.path.join(HERE, "deploy.py")],
                       capture_output=True, text=True, timeout=600)
    print(f"BOOM OK version={v} picks={len(data['picks'])} deploy_rc={r.returncode}")
    if r.returncode not in (0, 1):
        print("deploy stdout tail:", (r.stdout or "")[-300:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
