#!/usr/bin/env python3
"""💎 KHO BÁU VẬT — sec-bauvat trên Bảng Live (Tom chốt 02/12/2026 14:16).

Thay thế mục 👀 THEO DÕI (sec-watch) bằng mục 💎 BÁU VẬT:
- Vị trí nổi bật: ngay sau dayPlan (⚔️ KẾ HOẠCH TÁC CHIẾN), trước sec-news.
- Nhiệm vụ: SOI toàn vũ trụ (mọi mục + zones.json + watchlist), gom mọi mã
  đạt chuẩn 💎 về đây — hệ 1 (chấm 5 mục, gem_state.json) + hệ 2 (earnings
  4 điều kiện, gem_earnings_state.json).
- Mỗi khối 💎: chip vàng · giá tươi · dải Vùng/Chốt/Target/Cắt · THANH VỊ
  TRÍ GIÁ (● giá hiện tại · ○ giá lúc đạt 💎) · khối xe 2x đầy đủ khi có
  · hàng chứng nhận · nhãn HIẾM/MỚI.
- Dải ⏳ SẮP ĐẠT cuối mục: mã thiếu đúng 1 điều kiện ở mốc chấm gần nhất
  + thành viên phòng chờ cũ (watch_room.json). Mục KHÔNG BAO GIỜ trống.
- Chạy ở 3 mốc chấm 💎 (06:07 · 09:42 · 12:07) + 2 làn earnings tối
  (13:37 · 15:37). Ghi CHỈ qua board_io (flock + version guard), deploy
  bằng deploy.py, verify live độc lập (cặp meta==version.json + nội dung).

Chuyển đổi một lần (idempotent): sec-watch cũ -> sec-radar (giữ nguyên
khối REBOUND-AUTO + SEMI-WATCH ở vị trí cũ, ngoài sec-bauvat) — xem
migrate_watch().

Khối 💎 được thiết kế để sống chung với quick_refresh: header/pills/dòng
xe dùng đúng helper thống nhất của quick_refresh nên các pass giá/companion/
normalize giữ nguyên được nội dung (thanh giá + hàng chứng nhận nằm trong
thân khối, normalize không đụng tới).
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import board_io  # noqa: E402
import quick_refresh as qr  # noqa: E402
from watch_room import load_json as _load_json  # noqa: E402
from watch_room import prune_members, zone_is_live  # noqa: E402

HF = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/hidden_files/")
GEM_STATE = os.path.join(HF, "gem_state.json")
GEM_EARN = os.path.join(HF, "gem_earnings_state.json")
GEM_HIST = os.path.join(HF, "gem_history.json")
ROOM_PATH = os.path.join(HERE, "watch_room.json")
ZONES_PATH = os.path.join(HERE, "zones.json")
PRICES_PATH = os.path.join(HERE, "prices.json")
LIVE = "https://kevinsea9-dev.github.io/bang-market-live/"
PT = ZoneInfo("America/Los_Angeles")

GEM_CSS = """<style id="gem-css">
/* GEM-CSS 02/12 - treasure vault section (approved design) */
#sec-bauvat{background:linear-gradient(160deg,#0d1526 0%,#1a1408 55%,#241a06 100%);border:2px solid #f5c518;border-radius:14px;padding:12px 12px 14px;box-shadow:0 0 22px rgba(245,197,24,.28)}
#sec-bauvat h2{color:#ffe066;font-size:22px;text-shadow:0 0 14px rgba(255,201,60,.55);letter-spacing:.5px}
.gemblock{border:1.5px solid #f5c518 !important;background:linear-gradient(180deg,rgba(245,197,24,.10),rgba(245,197,24,.03)) !important;animation:gemGlow 3.2s ease-in-out infinite}
@keyframes gemGlow{0%,100%{box-shadow:0 0 6px rgba(245,197,24,.25)}50%{box-shadow:0 0 18px rgba(245,197,24,.55)}}
.gemcert{margin:6px 0 2px;font-size:14px;line-height:1.6}
.gembar{margin:8px 0 2px}
.gembar-track{position:relative;height:12px;border-radius:6px;background:#1a2233}
.gembar-seg{position:absolute;top:0;height:12px}
.gembar-dot{position:absolute;top:50%;width:16px;height:16px;border-radius:50%;background:#ffe066;border:2px solid #111;transform:translate(-50%,-50%);box-shadow:0 0 8px rgba(255,224,102,.9)}
.gembar-ghost{position:absolute;top:50%;width:13px;height:13px;border-radius:50%;background:transparent;border:2px solid #9aa7bd;transform:translate(-50%,-50%);opacity:.75}
.gembar-lbl{display:flex;justify-content:space-between;font-size:12.5px;color:#dbe6f7;margin-top:3px}
.gemdist{font-size:13px;color:#f5c542;font-weight:700;margin-top:2px}
.gemvehbar{margin-top:6px}
.gemvehwarn{font-size:13px;color:#fca5a5;margin-top:3px}
.gemreason{margin-top:6px;line-height:1.55}
.gemstatus{font-weight:700;font-size:14px;background:rgba(19,28,46,.85);border:1px solid #f5c518;border-radius:8px;padding:6px 10px;margin:6px 0 10px;color:#ffe9b0}
.gem-legend{font-size:12.5px;color:#9aa7bd;margin:2px 0 8px}
.gem-achieve{font-size:14px;line-height:1.55;background:rgba(245,197,24,.10);border:1px solid rgba(245,197,24,.5);border-radius:8px;padding:7px 10px;margin:6px 0 10px}
.gem-waitdiv{background:rgba(180,83,9,.28);color:#ffedd5;font-weight:900;padding:4px 9px;border-radius:6px;margin:12px 0 4px}
.waitblock{border:1.5px dashed #b45309 !important;background:rgba(180,83,9,.08) !important}
</style>"""

SECDEF_BAUVAT = ("💎 MỤC NÀY COI <b>KHO BÁU VẬT</b>: nơi gom mã tốt nhất "
                 "toàn bảng — mã đạt đủ cả 3 chuẩn 💎 (vùng duyệt + giá "
                 "trong vùng · dòng tiền lớn hôm nay · lý do xác minh cùng "
                 "ngày) hoặc đủ 4 điều kiện earnings mới được lên đây. Mã "
                 "thiếu đúng 1 điều kiện nằm ở dải ⏳ SẮP ĐẠT bên dưới.")
SECDEF_RADAR = ("🎯 MỤC NÀY COI <b>RADAR DÒNG TIỀN</b>: điểm rebound cao "
                "từ nến ngày (whale radar) + khối rổ semi/memory đóng cửa "
                "mỗi ngày. Chỉ quan sát — chế độ 🔴 chỉ canh, không phải "
                "tín hiệu vào lệnh.")
VEH_WARN = ("⚠️ Xe đòn bẩy: chỉ lướt 1–3 phiên, cắt cứng theo phiên, "
            "không giữ dài (mài mòn)")


def fmt_pct1(x):
    return f"{x:+.1f}".replace(".", ",").replace("+", "+").replace("-", "−") + "%"


def load_json(path, default):
    return _load_json(path, default)


def build_price_bar(px, entry, targets, cut, ghost=None, ghost_note=""):
    """Thanh vị trí giá: CẮT — VÙNG MUA — CHỐT. Tỉ lệ thật theo giá trị.
    Đoạn đỏ dưới vùng · vàng trong vùng · xanh trên vùng hướng chốt.
    ghost: giá lúc đạt 💎 (chấm ○ mờ); None = không vẽ."""
    try:
        lo, hi = float(entry[0]), float(entry[1])
        t1 = float(targets[0]) if targets else None
        t2 = float(targets[1]) if len(targets or []) >= 2 else t1
        cut_f = float(cut)
    except Exception:
        return "", ""
    if t2 is None or t2 <= cut_f:
        return "", ""
    span = t2 - cut_f
    if span <= 0:
        return "", ""

    def pos(v):
        return min(max((float(v) - cut_f) / span, 0.0), 1.0) * 100

    p_cut, p_lo, p_hi, p_t2 = pos(cut_f), pos(lo), pos(hi), pos(t2)
    segs = []
    if p_lo > p_cut:
        segs.append((p_cut, p_lo - p_cut, "#dc2626"))
    if p_hi > p_lo:
        segs.append((p_lo, p_hi - p_lo, "#eab308"))
    if p_t2 > p_hi:
        segs.append((p_hi, p_t2 - p_hi, "#16a34a"))
    seg_html = "".join(
        f'<div class="gembar-seg" style="left:{a:.1f}%;width:{w:.1f}%;'
        f'background:{c}"></div>' for a, w, c in segs)
    dots = ""
    px_pos = pos(px)
    # CHẤM ĐỔI MÀU theo trạng thái (chuẩn Tom 09/12 ~09:52 — đỏ dưới
    # cắt · cam dưới vùng · vàng trong vùng · xanh trên vùng; style
    # inline thắng mọi override CSS theo mục).
    _dbg, _dbd, _dgl = qr._dot_state_style(float(px), cut_f, lo, hi)
    _dot = (f'<div class="gembar-dot" style="left:{px_pos:.1f}%;'
            f'background:{_dbg};border-color:{_dbd};'
            f'box-shadow:0 0 10px 3px {_dgl}"></div>')
    if ghost is not None:
        g_pos = pos(ghost)
        if abs(g_pos - px_pos) <= 1.5:
            dots = _dot
            if not ghost_note:
                ghost_note = "vừa đạt 💎"
        else:
            dots = (f'<div class="gembar-ghost" style="left:{g_pos:.1f}%">'
                    f'</div>' + _dot)
    else:
        dots = _dot
    tgt_txt = (f"{qr._lt_money(t1)}→{qr._lt_money(t2)}" if t1 and t2 and t2 != t1
               else qr._lt_money(t1 or t2))
    bar = (f'<div class="gembar"><div class="gembar-track">{seg_html}'
           f'{dots}</div>'
           f'<div class="gembar-lbl"><span>Cắt {qr._lt_money(cut_f)}</span>'
           f'<span>Vùng {qr._lt_money(lo)}–{qr._lt_money(hi)}</span>'
           f'<span>Chốt {tgt_txt}</span></div></div>')
    dist = ""
    try:
        d_cut = (float(px) - cut_f) / cut_f * 100
        # Giá ngoài thang phải ghi RÕ (chuẩn 09/12 ~09:52): dưới cắt /
        # qua chốt 2 — không để chấm ghim mép im lặng.
        _head = (f'dưới cắt {fmt_pct1(-d_cut)}' if float(px) < cut_f
                 else f'cách cắt {fmt_pct1(d_cut)}')
        _tail = ""
        if t2 and float(px) > t2:
            _tail = f' · qua chốt 2 {fmt_pct1((float(px) - t2) / t2 * 100)}'
        if t1:
            d_t1 = (t1 - float(px)) / float(px) * 100
            if d_t1 >= 0:
                dist = (f'<div class="gemdist">{_head} · '
                        f'tới chốt 1 {fmt_pct1(d_t1)}{_tail}'
                        + (f' · {ghost_note}' if ghost_note else '')
                        + '</div>')
            else:
                dist = (f'<div class="gemdist">{_head} · '
                        f'đã qua chốt 1 {fmt_pct1(-d_t1)}{_tail}'
                        + (f' · {ghost_note}' if ghost_note else '')
                        + '</div>')
        else:
            dist = (f'<div class="gemdist">{_head}{_tail}'
                    + (f' · {ghost_note}' if ghost_note else '')
                    + '</div>')
    except Exception:
        dist = ""
    return bar, dist


def build_gem_block(t, entry, prices, zones, now, zone_state=None):
    """1 khối 💎 chính thức — khuôn thống nhất + thanh giá + chấm bóng ma
    + khối xe 2x đầy đủ + hàng chứng nhận. Trả '' nếu thiếu giá/vùng.
    Tin job chấm về ĐK1 (vùng duyệt + giá trong vùng): chỉ yêu cầu entry
    + giá trong vùng, KHÔNG dùng zone_is_live (ghi chú vùng hay nhắc
    'VÔ HIỆU' về vùng CŨ — SMH 02/12 — mà vẫn là vùng live)."""
    z = zones.get(t)
    if not z or not z.get("entry"):
        return ""
    px = prices.get(t)
    if not px or not px[0]:
        return ""
    px_f = float(px[0])
    elo, ehi = z["entry"]
    if not (elo <= px_f <= ehi):
        # 💎 chỉ giữ dấu khi còn trong vùng (luật bước 3 của job chấm).
        return ""
    if not zone_is_live(z):
        print(f"  ! GEM {t}: vùng live theo giá nhưng ghi chú còn dấu "
              f"VOID — vẫn dựng khối, job chấm kiểm lại", file=sys.stderr)
    hdr = qr._unified_header(t, prices, zones)
    if not hdr:
        return ""
    pills = qr._zone_pills(t, zones, px_f)
    # --- nhãn trên cùng: HIẾM / MỚI / nguồn (class specpick để
    # normalize_unified_blocks giữ nguyên ở đầu khối) ---
    labels = []
    both = entry.get("systems") and len(entry.get("systems", [])) >= 2
    flow_x = entry.get("flow_x")
    if both or (entry.get("source") == "earnings" and flow_x
                and float(flow_x) >= 2.5):
        labels.append("💎💎 HIẾM")
    if entry.get("first_seen") == now.strftime("%Y-%m-%d"):
        labels.append("✨ MỚI")
    src = entry.get("source_label") or {
        "grade": "💎 5 MỤC", "earnings": "💎 EARNINGS 4/4",
        "grade-long": "💎 GOM DÀI HẠN"}.get(entry.get("source"), "💎")
    if entry.get("long"):
        src = "💎 GOM DÀI HẠN"
    labels.append(src)
    top = (f'<div class="specpick">{" · ".join(labels)}</div>'
           if labels else "")
    # --- hàng chứng nhận: chỉ ghi điều kiện đã đạt, kèm số thật ---
    certs = ["✅ Vùng duyệt", "✅ Đang trong vùng"]
    flow_txt = entry.get("flow_txt")
    if flow_txt:
        certs.append(f"✅ Dòng tiền {flow_txt}")
    elif flow_x:
        certs.append(f"✅ Dòng tiền {float(flow_x):.1f}× TB20".replace(".", ","))
    reason = entry.get("reason") or ""
    if reason:
        certs.append(f"✅ {reason}")
    cert = f'<div class="gemcert">{" · ".join(certs)}</div>'
    # --- thanh vị trí giá (+ chấm bóng ma) ---
    ghost = entry.get("price_at_gem")
    try:
        ghost = float(ghost) if ghost is not None else None
    except Exception:
        ghost = None
    bar, dist = build_price_bar(px_f, z["entry"], z.get("targets"),
                                z.get("cut"), ghost=ghost)
    # --- dòng xe 2x đầy đủ (chuẩn) — CHỈ DẠNG CHỮ, không thanh riêng
    # cho xe (luật Tom 09/12 ~09:54: 1 khối = đúng 1 thanh chấm của mã
    # gốc; thanh mini của xe bị gỡ, giữ dòng cảnh báo xe). ---
    veh = qr._unified_veh(t, prices, zones)
    veh_extra = ""
    v = qr.COMP_MAP.get(t)
    if v and v in prices and prices[v][0]:
        veh_extra = (f'<div class="gemvehwarn">{VEH_WARN} · '
                     f'số dịch chỉ tham chiếu</div>')
    elif veh:
        # _unified_veh đã trả noveh "Không có xe 2x" — đủ, không thêm.
        veh_extra = ""
    reason_html = ""
    if reason:
        reason_html = (f'<div class="gemreason">💎 {reason} · '
                       f'Vùng mua {qr._lt_money(elo)}–{qr._lt_money(ehi)} · '
                       f'Chốt {qr._lt_money(z["targets"][0]) if z.get("targets") else "?"} · '
                       f'Cắt đóng &lt;{qr._lt_money(z["cut"]) if z.get("cut") else "?"}</div>')
    foot = f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật {now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</span>'
    return (f'<div class="alert gemblock gem-glow" data-ticker="{t}">'
            f'{top}{hdr}{pills}{veh}{veh_extra}{cert}{bar}{dist}'
            f'{reason_html}{foot}</div>')


def build_wait_block(t, entry, prices, zones, now, zone_state=None):
    """1 khối ⏳ SẮP ĐẠT — mã thiếu đúng 1 điều kiện ở mốc chấm gần nhất.
    Có vùng duyệt thì đủ giá + vùng/cắt + thanh giá; không vùng thì chỉ
    ghi rõ lý do thiếu. 'Có vùng' = zones.json có entry VÀ (ghi chú live
    HOẶC zone_state = IN) — zone_state là máy tính từ giá, không bị lừa
    bởi chữ 'VÔ HIỆU' nhắc vùng cũ trong ghi chú (SMH/NFLX/ALAB 02/12)."""
    # Nhóm nhiều mã (vd "CRM/SNOW/ZS/FIVE/AEO"): khối ghi chú chung.
    if "/" in t:
        note = entry.get("note") or entry.get("dk3_fail") or ""
        title = " · ".join(t.split("/"))
        return (f'<div class="alert waitblock"><b>⏳ {title}</b><br>{note}'
                f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật '
                f'{now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</span>'
                f'</div>')
    z = zones.get(t)
    st = (zone_state or {}).get(t) or {}
    live = bool(z and z.get("entry") and (
        zone_is_live(z) or st.get("state") == "IN"))
    px = prices.get(t)
    px_f = float(px[0]) if px and px[0] else None
    if live and px_f is not None:
        hdr = qr._unified_header(t, prices, zones)
        pills = qr._zone_pills(t, zones, px_f)
        bar, dist = build_price_bar(px_f, z["entry"], z.get("targets"),
                                    z.get("cut"))
    elif px_f is not None:
        hdr = (f'<div class="zchip zchip-n" data-achip="{t}">'
               f'<span class="ai36tk">{t}</span> · ⏳ SẮP ĐẠT 💎 · Giá '
               f'<b style="font-size:1.3em;font-weight:900">'
               f'{qr._lt_money(px_f)}</b>'
               f' · ⚪ Chưa có vùng duyệt</div>')
        pills, bar, dist = "", "", ""
    else:
        return ""
    veh = qr._unified_veh(t, prices, zones) if live else ""
    # Điều kiện thiếu — ghi rõ TẤT CẢ điều kiện thiếu, không đoán.
    parts, from_note = [], False
    if entry.get("dk3_fail"):
        parts.append(f"ĐK3: {entry['dk3_fail']}")
    if entry.get("dk2") and "dưới ngưỡng" in str(entry["dk2"]):
        parts.append(f"ĐK2: {entry['dk2']}")
    if entry.get("dk1") is False:
        parts.append("ĐK1: không vùng duyệt / giá ngoài vùng")
    if not parts and entry.get("note"):
        parts.append(entry["note"])
        from_note = True
    elif not parts and entry.get("dk2"):
        parts.append(f"Dòng tiền: {entry['dk2']}")
    miss_html = ""
    if parts:
        miss_html = (f'<div class="gemreason">⏳ '
                     + ("" if from_note else "Thiếu ")
                     + " · ".join(parts) + '</div>')
    foot = (f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật '
            f'{now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</span>')
    return (f'<div class="alert waitblock" data-ticker="{t}">'
            f'{hdr}{pills}{veh}{bar}{dist}{miss_html}{foot}</div>')


def build_room_block(m, prices, now):
    """1 khối ⏳ cho thành viên phòng chờ cũ (META/MSFT): vùng cũ vô hiệu,
    chỉ ghi mốc canh + điều kiện lên mâm."""
    t = m["ticker"]
    px = prices.get(t)
    px_f = float(px[0]) if px and px[0] else None
    px_txt = qr._lt_money(px_f) if px_f else "chưa có giá"
    z = load_json(ZONES_PATH, {}).get(t) or {}
    zold = ""
    if z.get("entry"):
        zold = (f"<br><span class=\"t\">Vùng cũ (vô hiệu, chỉ tham chiếu): "
                f"{qr._lt_money(z['entry'][0])}–{qr._lt_money(z['entry'][1])} · "
                f"Cắt cũ {qr._lt_money(z.get('cut', 0))}</span>")
    try:
        days = (now.date() - datetime.date.fromisoformat(m["since"])).days
        days_txt = f" · trong phòng chờ {days} ngày"
    except Exception:
        days_txt = ""
    return (
        f'<div class="alert waitblock" data-ticker="{t}">'
        f'<div class="zchip zchip-n" data-achip="{t}">'
        f'<span class="ai36tk">{t}</span> · ⏳ CHỜ DỰNG NỀN · Giá '
        f'<b style="font-size:1.3em;font-weight:900">{px_txt}</b></div>'
        f'<div style="margin-top:4px;line-height:1.55">'
        f'👀 <b>Vì sao canh:</b> {m["why"]}<br>'
        f'🎯 <b>Mốc quan sát:</b> {m["mark"]}<br>'
        f'✅ <b>Lên mâm khi:</b> {m["promote"]}{zold}<br>'
        f'<span class="t">Vào phòng chờ {m["since"]}{days_txt} · chỉ quan '
        f'sát, chưa đủ chuẩn lên mâm</span>'
        f'</div><br><span class="t blkfoot">Giá trực tiếp • cập nhật '
        f'{now.strftime("%H:%M")} PT {now.strftime("%d/%m")}</span></div>')


def build_section_inner(data, now):
    """Toàn bộ nội dung trong <!-- GEM-AUTO -->...<!-- /GEM-AUTO -->."""
    gems = data["gems"]          # {ticker: entry} đã gộp hệ 1 + hệ 2
    near = data["near_misses"]   # {ticker: entry} ở mốc chấm gần nhất
    room = data["room"]          # [member] phòng chờ cũ còn lại
    prices, zones = data["prices"], data["zones"]
    n_gem = len(gems)
    stamp = now.strftime("%H:%M PT %d/%m")
    check_pt = (data["gem_state"].get("checked_at_pt") or "")[:16].replace(
        "T", " ")
    if n_gem:
        status = (f"📊 Hôm nay {now.strftime('%d/%m')} — {n_gem} mã đủ "
                  f"chuẩn 💎 · cập nhật {stamp} · mốc chấm 06:07 · 09:42 · "
                  f"12:07 · sau earnings tối")
    else:
        status = (f"📊 Hôm nay {now.strftime('%d/%m')} chưa có mã nào đủ "
                  f"chuẩn 💎 — chuẩn giữ cứng; mã đạt ở các mốc chấm "
                  f"06:07 · 09:42 · 12:07 · sau earnings tối sẽ tự lên đây. "
                  f"(cập nhật {stamp})")
    parts = [f'<div class="gemstatus">{status}</div>']
    hist = load_json(GEM_HIST, {}).get("cases", [])
    if hist:
        c = hist[-1]
        try:
            dgem = datetime.date.fromisoformat(
                c["date_gem"]).strftime("%d/%m")
        except Exception:
            dgem = c.get("date_gem", "")
        zt = c.get("zone") or []
        zone_txt = (f"trong vùng {qr._lt_money(zt[0])}–{qr._lt_money(zt[1])}"
                    if len(zt) >= 2 else "")
        parts.append(
            f'<div class="gem-achieve">🏆 Báu vật gần nhất đã chứng minh: '
            f'{c["ticker"]} — 💎 {dgem} ở {c.get("price_at_gem_txt", "")} '
            f'({zone_txt}) → {c.get("outcome", "")}.</div>')
    blocks, any_bar = [], False
    for t, entry in gems.items():
        b = build_gem_block(t, entry, prices, zones, now,
                            data.get("zone_state"))
        if b:
            blocks.append(b)
            if "gembar" in b:
                any_bar = True
    if blocks:
        parts.append("".join(blocks))
    wait_blocks, wait_any_bar = [], False
    for t, entry in near.items():
        b = build_wait_block(t, entry, prices, zones, now,
                             data.get("zone_state"))
        if b:
            wait_blocks.append(b)
            if "gembar" in b:
                wait_any_bar = True
    for m in room:
        b = build_room_block(m, prices, now)
        if b:
            wait_blocks.append(b)
    if any_bar or wait_any_bar:
        parts.append(
            '<div class="gem-legend">● giá hiện tại · ○ giá lúc đạt 💎 — '
            'chấm sáng chạy phải hơn chấm mờ = giá lên từ lúc đạt chuẩn; '
            'trái hơn = đang yếu đi.</div>')
    ck = f" (theo mốc chấm {check_pt} PT)" if check_pt else ""
    parts.append(
        f'<div class="gem-waitdiv">⏳ SẮP ĐẠT 💎 — NGỌC THÔ CHƯA MÀI{ck}'
        f'</div>'
        f'<div style="font-size:13.5px;color:#dbe6f7;margin-bottom:6px">'
        f'Mã thiếu đúng 1 điều kiện ở mốc chấm gần nhất, hoặc đang chờ '
        f'dựng nền. Đủ chuẩn → tự lên kho báu.</div>')
    if wait_blocks:
        parts.append("".join(wait_blocks))
    else:
        parts.append('<div class="alert">Phòng chờ trống — mọi mã đang '
                     'canh đã tốt nghiệp lên mục chính hoặc bị loại.</div>')
    return "".join(parts), n_gem, len(wait_blocks)


def _sec_bounds(html, sid):
    m = re.search(r'<div class="sec" id="' + sid + r'"[^>]*>', html)
    if not m:
        return None
    s = m.start()
    nxt = html.find('<div class="sec"', s + 10)
    return (s, nxt if nxt != -1 else len(html))


def migrate_watch(html):
    """Một lần: sec-watch -> sec-radar (giữ REBOUND-AUTO + SEMI-WATCH ở
    vị trí cũ) + topnav 👀 Theo dõi -> 💎 BÁU VẬT + CSS selector.
    Trả (html, [ghi chú]). Idempotent: không có sec-watch thì thôi."""
    notes = []
    if 'id="sec-watch"' not in html:
        return html, notes
    b = _sec_bounds(html, "sec-watch")
    seg = html[b[0]:b[1]]
    # Tách 2 khối tự động còn sống trong sec-watch.
    reb = ""
    m = re.search(r"<!-- REBOUND-AUTO -->.*?<!-- /REBOUND-AUTO -->",
                  seg, flags=re.S)
    if m:
        reb = m.group(0)
    semi = ""
    m = re.search(r"<!-- SEMI-WATCH-START -->.*?<!-- SEMI-WATCH-END -->",
                  seg, flags=re.S)
    if m:
        semi = m.group(0)
    radar = (
        '<div class="sec" id="sec-radar">\n'
        '  <h2>🎯 RADAR — ĐIỂM REBOUND · RỔ SEMI/MEMORY</h2>'
        '<div class="alert secdef" style="border-left:5px solid #f59e0b;'
        'background:rgba(245,158,11,.09);font-size:14px;line-height:1.5">'
        + SECDEF_RADAR + '</div>'
        + (reb + "\n" if reb else "")
        + (semi + "\n" if semi else "")
        + '</div>\n\n')
    html = html[:b[0]] + radar + html[b[1]:]
    notes.append(f"sec-watch -> sec-radar (giữ REBOUND-AUTO: "
                 f"{'có' if reb else 'KHÔNG'}, SEMI-WATCH: "
                 f"{'có' if semi else 'KHÔNG'})")
    # CSS selector bảng vàng: #sec-watch -> #sec-radar.
    if "#sec-watch td:first-child b" in html:
        html = html.replace("#sec-watch td:first-child b",
                            "#sec-radar td:first-child b", 1)
        notes.append("CSS GOLD-BASE: #sec-watch -> #sec-radar")
    # Topnav: bỏ nút cũ, chèn 💎 BÁU VẬT ngay sau nút 📰 NEWS.
    old_nav = re.search(
        r'\s*<a href="muc\.html\?s=sec-watch" class="tnav">[^<]*</a>', html)
    if old_nav:
        html = html[:old_nav.start()] + html[old_nav.end():]
        notes.append("topnav: gỡ nút 👀 Theo dõi")
    # 4/12 (Tom báo): nút 💎 để anchor trong trang (#sec-bauvat) làm bảng
    # chính tự reload mỗi khi version đổi -> rớt neo, không đọc full được.
    # Đổi sang trang riêng muc.html như mọi mục khác.
    if 'href="#sec-bauvat"' in html:
        html = html.replace('href="#sec-bauvat"',
                            'href="muc.html?s=sec-bauvat"', 1)
        notes.append("topnav: 💎 BÁU VẬT anchor -> trang riêng muc")
    if 'href="muc.html?s=sec-bauvat"' not in html:
        m = re.search(r'(<a href="#" class="tnav" id="newsToggle".*?</a>)',
                      html, flags=re.S)
        if m:
            html = (html[:m.end()] +
                    '\n  <a href="muc.html?s=sec-bauvat" class="tnav">💎 BÁU VẬT</a>' +
                    html[m.end():])
            notes.append("topnav: thêm nút 💎 BÁU VẬT sau 📰 NEWS")
    return html, notes


def ensure_gem_css(html):
    if '<style id="gem-css">' in html:
        return html, False
    i = html.find("</head>")
    if i < 0:
        return html, False
    return html[:i] + GEM_CSS + "\n" + html[i:], True


def build_bauvat_section(html, inner):
    """Chèn mới sec-bauvat ngay sau dayPlan (trước sec-special), hoặc
    thay nội dung GEM-AUTO nếu đã có."""
    if 'id="sec-bauvat"' in html:
        m = re.search(r"<!-- GEM-AUTO -->.*?<!-- /GEM-AUTO -->", html,
                      flags=re.S)
        if m:
            return html[:m.start()] + f"<!-- GEM-AUTO -->{inner}<!-- /GEM-AUTO -->" + html[m.end():], "refresh"
        return html, "NO-MARKER"
    sec = (
        '<div class="sec" id="sec-bauvat">\n'
        '  <h2>💎 KHO BÁU VẬT</h2>'
        '<div class="alert secdef" style="border-left:5px solid #f59e0b;'
        'background:rgba(245,158,11,.09);font-size:14px;line-height:1.5">'
        + SECDEF_BAUVAT + '</div>'
        f'<!-- GEM-AUTO -->{inner}<!-- /GEM-AUTO -->\n'
        '</div>\n\n')
    anchor = '<div class="sec" id="sec-special">'
    i = html.find(anchor)
    if i < 0:
        return html, "NO-ANCHOR"
    return html[:i] + sec + html[i:], "insert"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--canon", default=None,
                    help="đường dẫn canon để ghi (mặc định: canon thật)")
    ap.add_argument("--dry-run", default=None,
                    help="chỉ dựng HTML ra file này, KHÔNG ghi bảng thật")
    ap.add_argument("--no-deploy", action="store_true")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    canon = args.canon or board_io.CANON
    now = datetime.datetime.now(PT)
    qr.load_zones(HERE)
    zones = dict(qr.ZONES)
    prices_raw = load_json(PRICES_PATH, {}).get("q", {})
    prices = {k: (float(v[0]), v[1] if len(v) > 1 else None)
              for k, v in prices_raw.items()
              if v and v[0] is not None}
    prices_ts = load_json(PRICES_PATH, {}).get("ts", "?")
    zone_state = load_json(os.path.join(HERE, "zone_state.json"), {})
    gem_state = load_json(GEM_STATE, {"gems": {}, "near_miss": {}, "near_misses": {}})
    gem_earn = load_json(GEM_EARN, {"gems": {}})
    room_doc = load_json(ROOM_PATH, {"members": []})
    excluded = set(load_json(ZONES_PATH, {}).get("_excluded", []))

    # Phòng chờ: tốt nghiệp / loại (logic duy nhất còn lại của watch_room).
    kept, changes = prune_members(room_doc.get("members", []), zones,
                                  excluded)
    if len(kept) != len(room_doc.get("members", [])):
        room_doc["members"] = kept
        tmp = ROOM_PATH + ".tmp-gem"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(room_doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ROOM_PATH)
    for c in changes:
        print("GEM ROOM " + c)

    # Gộp 💎 hệ 1 + hệ 2 (cùng mã thì hệ 2 bổ sung systems).
    gems = {}
    for t, e in (gem_state.get("gems") or {}).items():
        e = dict(e)
        e.setdefault("source", "grade")
        e.setdefault("systems", ["grade"])
        gems[t] = e
    for t, e in (gem_earn.get("gems") or {}).items():
        e = dict(e)
        e.setdefault("source", "earnings")
        if t in gems:
            gems[t].setdefault("systems", ["grade"]).append("earnings")
            gems[t]["source_label"] = "💎 EARNINGS 4/4"
            if e.get("flow_txt"):
                gems[t].setdefault("flow_txt", e["flow_txt"])
            if e.get("price_at_gem") is not None:
                gems[t].setdefault("price_at_gem", e["price_at_gem"])
        else:
            e.setdefault("systems", ["earnings"])
            gems[t] = e
    data = {"gems": gems,
            # 07/12 12:07: gem_state.json ghi "near_miss" (số ít, theo
            # chuẩn body bauvat-grade) nhưng script cũ đọc "near_misses"
            # -> dải SẮP ĐẠT luôn trống. Đọc cả hai, ưu tiên số nhiều.
            "near_misses": gem_state.get("near_misses") or gem_state.get("near_miss") or {},
            "room": kept, "prices": prices, "zones": zones,
            "zone_state": zone_state, "gem_state": gem_state}
    inner, n_gem, n_wait = build_section_inner(data, now)
    print(f"GEM build: {n_gem} 💎 chính thức · {len(data['near_misses'])} "
          f"near-miss · {len(kept)} phòng chờ · giá {prices_ts}")

    for attempt in range(3):
        html, ver = board_io.read_canon_guarded(canon)
        html, mig_notes = migrate_watch(html)
        for n in mig_notes:
            print("GEM MIGRATE " + n)
        html, css_added = ensure_gem_css(html)
        if css_added:
            print("GEM CSS: thêm <style id=\"gem-css\">")
        html, mode = build_bauvat_section(html, inner)
        if mode in ("NO-MARKER", "NO-ANCHOR"):
            print(f"GEM FAIL: {mode}", file=sys.stderr)
            return 2
        if args.dry_run:
            ok_v, why_v = board_io.validate_html(html)
            print(f"GEM DRY-RUN validate={'OK' if ok_v else 'FAIL ' + why_v}")
            with open(args.dry_run, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"GEM DRY-RUN wrote {args.dry_run} len={len(html)} "
                  f"div={html.count('<div')}/{html.count('</div>')}")
            return 0 if ok_v else 2
        ok, new_ver = board_io.write_canon(html, ver)
        if ok:
            break
        print(f"GEM write vòng {attempt + 1}: {new_ver}", file=sys.stderr)
        if attempt == 2:
            print("GEM FAIL: STALE/LOCK 3 vòng", file=sys.stderr)
            return 2
    print(f"GEM OK mode={mode} version={new_ver} gems={n_gem} "
          f"wait={n_wait}")

    if args.no_deploy:
        print("GEM SKIP deploy (--no-deploy)")
        return 0
    r = subprocess.run([sys.executable, os.path.join(HERE, "deploy.py")],
                       capture_output=True, text=True, timeout=300)
    out = (r.stdout or r.stderr or "").strip()
    print("GEM deploy rc=%d: %s" % (r.returncode,
                                    out.splitlines()[-1] if out else "?"))
    if args.no_verify:
        return 0
    # Verify live độc lập: cặp meta==version.json + nội dung.
    import time
    live_v = None
    for _ in range(12):
        try:
            with urllib.request.urlopen(
                    LIVE + "version.json?cb=" + str(int(now.timestamp())),
                    timeout=20) as resp:
                live_v = json.load(resp)["v"]
            break
        except Exception as e:
            print(f"GEM live poll version.json lỗi: {e}")
            time.sleep(15)
    if not live_v:
        print("GEM VERIFY FAIL: không đọc được live version.json",
              file=sys.stderr)
        return 1
    try:
        with urllib.request.urlopen(LIVE + "?v=" + live_v,
                                    timeout=60) as resp:
            live_h = resp.read().decode("utf-8", "ignore")
    except Exception as e:
        print(f"GEM VERIFY FAIL: không đọc được live index: {e}",
              file=sys.stderr)
        return 1
    meta = re.search(r'name="board-v" content="(\d+)"', live_h)
    pair_ok = bool(meta) and meta.group(1) == live_v == new_ver
    checks = {
        "sec-bauvat=1": live_h.count('id="sec-bauvat"') == 1,
        "sec-watch=0": 'id="sec-watch"' not in live_h,
        "topnav 💎": 'href="muc.html?s=sec-bauvat"' in live_h,
        "gem-css": '<style id="gem-css">' in live_h,
        "OKTA 🏆": "Báu vật gần nhất đã chứng minh" in live_h,
        "META ⏳": "META" in live_h and "CHỜ DỰNG NỀN" in live_h,
        "MSFT ⏳": "MSFT" in live_h and "Mốc quan sát" in live_h,
        "sec-radar=1": live_h.count('id="sec-radar"') == 1,
        "REBOUND-AUTO": "<!-- REBOUND-AUTO -->" in live_h,
        "div cân bằng": live_h.count("<div") == live_h.count("</div>"),
    }
    for k, v in checks.items():
        print(f"GEM LIVE {'OK ' if v else 'FAIL'} {k}")
    print(f"GEM live version={live_v} meta={meta.group(1) if meta else '?'} "
          f"pair={'OK' if pair_ok else 'MISMATCH'}")
    return 0 if (pair_ok and all(checks.values())) else 1


if __name__ == "__main__":
    sys.exit(main())
