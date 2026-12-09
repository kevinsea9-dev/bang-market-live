#!/usr/bin/env python3
"""Mục 🪙 CRYPTO — COIN NÓNG HÔM NAY (Tom lệnh 31/10/2026).

Nguồn: CoinGecko public API (giá realtime, cùng ngày — đúng luật số
liệu của bảng). Chạy mỗi 30 phút, crypto giao dịch 24/7 kể cả cuối tuần.
Khuôn tín hiệu GIỐNG HỆT các mục khác: banner chip 1 dòng + 1 dòng số
liệu + tín hiệu chớp chỉ khi biến động mạnh (bay ≥+15% / xả ≤−8%).
Lỗi fetch -> GIỮ NGUYÊN bảng cũ, tuyệt đối không ghi đè/xóa trắng.
"""
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")
REPO_HTML = os.path.join(HERE, "index.html")
UA = {"User-Agent": "Mozilla/5.0 (bang-market-live crypto updater)"}
STABLES = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USD1", "PYUSD",
           "BUSD", "GUSD", "USDD", "FRAX", "LUSD", "XAUT", "PAXG"}


def fetch(url, tries=2):
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3)
    raise RuntimeError(f"fetch fail {url}: {last}")


def fmt_price(p):
    if p >= 1000:
        return f"${p:,.2f}"
    if p >= 1:
        return f"${p:,.3f}"
    if p >= 0.01:
        return f"${p:,.4f}"
    if p >= 0.0001:
        return f"${p:,.6f}"
    # coin siêu nhỏ (SHIB/PEPE): giữ đủ chữ số có nghĩa, bỏ 0 thừa ở đuôi
    s = f"{p:.10f}".rstrip("0")
    return f"${s}"


def fmt_big(x):
    if x >= 1e12:
        return f"${x/1e12:,.2f}T"
    if x >= 1e9:
        return f"${x/1e9:,.1f}B"
    if x >= 1e6:
        return f"${x/1e6:,.0f}M"
    return f"${x:,.0f}"


def fmt_pct(x):
    if x is None:
        return "—"
    return f"{'+' if x >= 0 else ''}{x:,.1f}%"


def signal(chg):
    """(nhãn, class chip) — chớp chỉ ở 2 trạng thái hành động mạnh."""
    if chg is None:
        return "⚪ CHƯA RÕ ĐÀ", "zchip-n"
    if chg >= 15:
        return "🔥 BAY MẠNH", "zchip-g"
    if chg >= 5:
        return "🟢 ĐÀ TĂNG", "zchip-g"
    if chg <= -8:
        return "🔴 XẢ MẠNH", "zchip-r"
    if chg <= -5:
        return "🟡 ĐÀ YẾU", "zchip-y"
    return "⚪ ĐI NGANG", "zchip-n"


ZONE_IDS = ("bitcoin", "ethereum", "dogecoin", "shiba-inu", "pepe", "ripple")
_ohlc_cache = {}


def _cg_ohlc(cid, days):
    key = (cid, days)
    if key not in _ohlc_cache:
        _ohlc_cache[key] = fetch(
            f"https://api.coingecko.com/api/v3/coins/{cid}/ohlc"
            f"?vs_currency=usd&days={days}")
    return _ohlc_cache[key]


def _swing_cluster(rows, price, below, win, tol):
    """Cụm swing chạm nhiều nhất ở phía dưới (gom) / trên (bán) giá hiện tại.
    Trả về (lo, hi, nhãn cơ sở) hoặc None."""
    vals = [r[3] if below else r[2] for r in rows]
    pts_all = []
    for i in range(win, len(vals) - win):
        w = vals[i - win:i + win + 1]
        if below and vals[i] == min(w):
            pts_all.append(vals[i])
        if not below and vals[i] == max(w):
            pts_all.append(vals[i])
    if below:
        pts = sorted(p for p in pts_all if p < price * 0.997)
    else:
        pts = sorted(p for p in pts_all if p > price * 1.003)
    best = None
    for p in pts:
        grp = [q for q in pts if abs(q / p - 1) <= tol]
        if best is None or len(grp) > len(best):
            best = grp
    if not best:
        return None
    c = sum(best) / len(best)
    return (c * 0.99, c * 1.01, f"kệ chạm {len(best)} lần")


def _zone_pair(cid, price):
    """(sup, res) — cặp kệ gom/bán cho coin neo, None nếu không tính
    được. Tách ra từ coin_zones (5/11) để coin_block gắn mốc gom/bán
    NGAY TRONG khung đầu khối theo mẫu thống nhất toàn bảng."""
    if not price:
        return None
    try:
        rows90 = _cg_ohlc(cid, 90)
    except Exception:  # noqa: BLE001
        return None
    if not rows90:
        return None
    sup = _swing_cluster(rows90, price, True, 2, 0.025)
    res = _swing_cluster(rows90, price, False, 2, 0.025)
    if not sup or not res:
        try:
            rows365 = _cg_ohlc(cid, 365)
        except Exception:  # noqa: BLE001
            rows365 = None
        if rows365:
            if not sup:
                sup = _swing_cluster(rows365, price, True, 3, 0.035)
            if not res:
                res = _swing_cluster(rows365, price, False, 3, 0.035)
            if not sup:
                lo = min(r[3] for r in rows365)
                sup = (lo * 0.99, lo * 1.01, "đáy 1 năm — kệ yếu")
            if not res:
                hi = max(r[2] for r in rows365)
                res = (hi * 0.99, hi * 1.01, "đỉnh 1 năm — kệ yếu")
    if not sup and not res:
        return None
    return (sup, res)


def _zone_line(sup, res, price):
    """Dòng 🎯 chi tiết vùng gom/bán (kệ chạm mấy lần + trạng thái)."""
    parts = []
    if sup:
        parts.append(f"🟢 Vùng gom {fmt_price(sup[0])}–{fmt_price(sup[1])}"
                     f" ({sup[2]})")
    if res:
        parts.append(f"🔴 Vùng bán {fmt_price(res[0])}–{fmt_price(res[1])}"
                     f" ({res[2]})")
        parts.append(f"🎯 Target {fmt_price(res[1])}")
    if sup:
        parts.append(f"⚠️ Cắt <{fmt_price(sup[0])} (thủng kệ gom)")
    state = ""
    if sup and sup[0] <= price <= sup[1]:
        state = " · ⭐ GIÁ ĐANG TRONG VÙNG GOM"
    elif res and res[0] <= price <= res[1]:
        state = " · ⭐ GIÁ ĐANG TRONG VÙNG BÁN"
    elif sup and price > sup[1]:
        state = f" · Cách vùng gom −{(1 - sup[1] / price) * 100:.1f}%"
    elif sup and price < sup[0]:
        state = " · ⚠️ Giá đã thủng kệ gom — chờ dựng nền"
    elif res and price < res[0]:
        state = f" · Cách vùng bán +{(res[0] / price - 1) * 100:.1f}%"
    elif res and price > res[1]:
        state = " · Giá đã vượt kệ bán"
    return ('🎯 ' + ' · '.join(parts) + state
            + ' <span style="color:#8fa3c8">(mốc tham chiếu từ kệ nến'
              ' 90 ngày – 1 năm)</span>')


def _bar_html(pair, price, prev=None):
    """KHUÔN HIỆN ĐẠI (09/12): thanh vị trí giá + dòng khoảng cách —
    CÙNG class/thang với _pos_bar_html của quick_refresh (thang
    cắt→chốt 2; đoạn đỏ cắt→vùng · vàng vùng · xanh vùng→chốt), chỉ
    khác hàm format giá (coin nhỏ cần nhiều số lẻ — dùng fmt_price
    của mục này). Cắt = mép dưới kệ gom (như dòng 🎯 đã khai).
    Chuẩn 09/12 ~09:52: chấm ĐỔI MÀU theo trạng thái + chấm mờ ○ giá
    24h trước (prev, suy từ % 24h của CoinGecko — mốc "đóng qua"
    tương đương cho crypto 24/7) + gemdist luôn ghi rõ dưới cắt /
    qua chốt 2 khi giá ngoài thang."""
    try:
        sup, res = pair
        if not sup or not res or not price:
            return ""
        lo, hi = float(sup[0]), float(sup[1])
        t1, t2 = float(res[0]), float(res[1])
        cut_f = lo
        px_f = float(price)
    except Exception:  # noqa: BLE001
        return ""
    if t2 <= cut_f or px_f <= 0:
        return ""
    span = t2 - cut_f

    def pos(v):
        return min(max((float(v) - cut_f) / span, 0.0), 1.0) * 100

    p_lo, p_hi, p_t2 = pos(lo), pos(hi), pos(t2)
    segs = []
    if p_lo > 0:
        segs.append((0.0, p_lo, "#dc2626"))
    if p_hi > p_lo:
        segs.append((p_lo, p_hi - p_lo, "#eab308"))
    if p_t2 > p_hi:
        segs.append((p_hi, p_t2 - p_hi, "#16a34a"))
    seg_html = "".join(
        f'<div class="gembar-seg" style="left:{a:.1f}%;width:{w:.1f}%;'
        f'background:{c}"></div>' for a, w, c in segs)
    _pxp = pos(px_f)
    ghost_html = ""
    ghost_note = ""
    try:
        if prev is not None and float(prev) > 0:
            _gp = pos(float(prev))
            if abs(_gp - _pxp) > 1.5:
                ghost_html = (f'<div class="gembar-ghost" '
                              f'style="left:{_gp:.1f}%"></div>')
                ghost_note = f' · ○ 24h trước {fmt_price(float(prev))}'
    except Exception:  # noqa: BLE001
        ghost_html, ghost_note = "", ""
    if px_f < cut_f:
        _bg, _bd, _gl = "#f87171", "#dc2626", "rgba(248,113,113,.9)"
    elif px_f < lo:
        _bg, _bd, _gl = "#fb923c", "#ea580c", "rgba(251,146,60,.9)"
    elif px_f <= hi:
        _bg, _bd, _gl = "#fde047", "#eab308", "rgba(253,224,71,.95)"
    else:
        _bg, _bd, _gl = "#4ade80", "#16a34a", "rgba(74,222,128,.9)"
    dot = (f'<div class="gembar-dot" style="left:{_pxp:.1f}%;'
           f'background:{_bg};border-color:{_bd};'
           f'box-shadow:0 0 10px 3px {_gl}"></div>')
    dot = ghost_html + dot
    bar = (f'<div class="gembar"><div class="gembar-track">{seg_html}'
           f'{dot}</div>'
           f'<div class="gembar-lbl"><span>Cắt {fmt_price(cut_f)}</span>'
           f'<span>Vùng {fmt_price(lo)}–{fmt_price(hi)}</span>'
           f'<span>Chốt {fmt_price(t1)}→{fmt_price(t2)}</span></div>'
           f'</div>')
    try:
        d_cut = (px_f - cut_f) / cut_f * 100
        d_t1 = (t1 - px_f) / px_f * 100

        def _s(x):
            return f"{x:+.1f}".replace(".", ",") + "%"
        _head = (f'dưới cắt {_s(-d_cut)}' if px_f < cut_f
                 else f'cách cắt {_s(d_cut)}')
        _tail = (f' · qua chốt 2 {_s((px_f - t2) / t2 * 100)}'
                 if px_f > t2 else "")
        if d_t1 >= 0:
            dist = (f'<div class="gemdist">{_head} · '
                    f'tới chốt 1 {_s(d_t1)}{_tail}{ghost_note}</div>')
        else:
            dist = (f'<div class="gemdist">{_head} · '
                    f'đã qua chốt 1 {_s(-d_t1)}{_tail}{ghost_note}</div>')
    except Exception:  # noqa: BLE001
        dist = ""
    if not dist:
        dist = (f'<div class="gemdist">giá {fmt_price(px_f)}'
                f'{ghost_note}</div>')
    return bar + dist


def coin_zones(cid, price):
    """Vùng gom / vùng bán cho coin neo — 3 tầng, LUÔN đủ 2 đầu (Tom 1/11:
    ETH/DOGE thiếu vùng gom nhìn như hệ thống chưa chạy):
    T1 kệ nến 90 ngày (4h) · T2 nới cửa sổ 1 năm (nến ngày) ·
    T3 neo kệ cực trị 1 năm (đáy/đỉnh năm — kệ yếu, ghi rõ).
    Vùng là MỐC THAM CHIẾU như cổ phiếu — không phải tín hiệu mua bán."""
    pair = _zone_pair(cid, price)
    if not pair:
        return ""
    return _zone_line(pair[0], pair[1], price)


def coin_block(c, tag=""):
    sym = c["symbol"].upper()
    chg = c.get("price_change_percentage_24h")
    chg7 = c.get("price_change_percentage_7d_in_currency")
    label, cls = signal(chg)
    ath_d = c.get("ath_change_percentage")
    # 5/11 mẫu thống nhất: coin có kệ -> mốc gom/bán nằm NGAY TRONG
    # khung đầu khối (dòng 🎯 chi tiết vẫn giữ dưới). Giá/% trong khung
    # vẫn qua span data-cgprice/data-cgchg cho JS live cập nhật.
    # HIGHLIGHT ĐỦ BỘ (Tom 11/11): trước đây chỉ 6 coin neo (ZONE_IDS)
    # có kệ gom/bán, 12 coin còn lại chỉ giá+% — nay tính kệ cho MỌI
    # coin trong mục (fetch lỗi thì _zone_pair trả None, khối vẫn ra
    # giá như cũ). Dải đủ 4 nhãn: Vùng gom · Bán · Target · Cắt, với
    # Cắt = thủng mép dưới kệ gom (gãy kệ tích lũy).
    pair = _zone_pair(c["id"], c["current_price"])
    chip_extra = ""
    if pair:
        sup, res = pair
        if sup:
            chip_extra += (f" · Vùng gom {fmt_price(sup[0])}–"
                           f"{fmt_price(sup[1])}")
        if res:
            chip_extra += (f" · Bán {fmt_price(res[0])} · Target "
                           f"{fmt_price(res[1])}")
        if sup:
            chip_extra += f" · Cắt <{fmt_price(sup[0])}"
    lines = [
        f'<div class="zchip {cls}"><span class="ai36tk">{sym}</span>'
        f' · {label} · '
        f'<span data-cgprice="{c["id"]}">{fmt_price(c["current_price"])}</span>'
        f' · <span data-cgchg="{c["id"]}">{fmt_pct(chg)}</span> (24h)'
        f'{chip_extra}</div>',
        f'<b>{c["name"]}</b> · Hạng #{c.get("market_cap_rank", "—")} · '
        f'Vốn hóa {fmt_big(c.get("market_cap") or 0)} · '
        f'Vol 24h {fmt_big(c.get("total_volume") or 0)} · '
        f'7 ngày {fmt_pct(chg7)} · Cách đỉnh ATH {fmt_pct(ath_d)}',
    ]
    if pair:
        lines.append(_zone_line(pair[0], pair[1], c["current_price"]))
        _prev = None
        try:
            if chg is not None and float(chg) > -99.9:
                _prev = c["current_price"] / (1.0 + float(chg) / 100.0)
        except Exception:  # noqa: BLE001
            _prev = None
        _bar = _bar_html(pair, c["current_price"], prev=_prev)
        if _bar:
            lines.append(_bar)
    if tag:
        lines.append(tag)
    stamp = datetime.now(ZoneInfo("America/Los_Angeles")).strftime(
        "%H:%M PT %d/%m")
    lines.append(f'<span class="t">Giá trực tiếp • cập nhật {stamp}</span>')
    # KHUÔN HIỆN ĐẠI (09/12): khung vàng .gemblock như toàn bảng.
    return '<div class="alert gemblock">' + '<br>'.join(lines) + '</div>'


def build_section():
    g = fetch("https://api.coingecko.com/api/v3/global")["data"]
    mkts = fetch("https://api.coingecko.com/api/v3/coins/markets"
                 "?vs_currency=usd&order=market_cap_desc&per_page=250"
                 "&page=1&sparkline=false"
                 "&price_change_percentage=24h,7d")
    try:
        trend = fetch("https://api.coingecko.com/api/v3/search/trending")
        trend_ids = [it["item"]["id"] for it in trend.get("coins", [])]
    except Exception:  # noqa: BLE001
        trend_ids = []
    by_id = {c["id"]: c for c in mkts}
    used = set()

    def take(c):
        used.add(c["id"])
        return c

    blocks = []
    # Neo thị trường: BTC + ETH luôn đứng đầu.
    for cid in ("bitcoin", "ethereum"):
        if cid in by_id:
            blocks.append(coin_block(take(by_id[cid]), "📌 Neo thị trường — cả rổ coin nhìn theo 2 mã này."))
    # Nhóm Tom chỉ định theo dõi cố định (31/10): DOGE, SHIB, PEPE, XRP.
    for cid in ("dogecoin", "shiba-inu", "pepe", "ripple"):
        if cid in by_id and cid not in used:
            blocks.append(coin_block(take(by_id[cid]), "⭐ Nhóm anh Tom theo dõi — hiện cố định mỗi lượt."))
    # Bay mạnh nhất (lọc coin rác: vốn hóa + volume tối thiểu).
    def hot_pool(pred):
        out = []
        for c in mkts:
            if c["id"] in used or c["symbol"].upper() in STABLES:
                continue
            chg = c.get("price_change_percentage_24h")
            if chg is None or not pred(chg):
                continue
            if (c.get("market_cap") or 0) < 100e6:
                continue
            if (c.get("total_volume") or 0) < 3e6:
                continue
            out.append(c)
        return out

    gainers = sorted(hot_pool(lambda x: x >= 5),
                     key=lambda c: -c["price_change_percentage_24h"])[:5]
    for c in gainers:
        blocks.append(coin_block(take(c), "🔥 Đang nóng: tăng mạnh nhất 24h trong top 250 vốn hóa."))
    losers = sorted(hot_pool(lambda x: x <= -8),
                    key=lambda c: c["price_change_percentage_24h"])[:3]
    for c in losers:
        blocks.append(coin_block(take(c), "⚠️ Đang bị xả mạnh — coin nóng rớt nhanh cũng nhanh, cẩn thận đu đỉnh."))
    # 👀 SẮP BUNG? — đang nén: đà 7 ngày đang xây + hôm nay bắt đầu nhúc
    # nhích + tiền vào mạnh so với vốn hóa. Nhóm CANH, chưa phải đã bung.
    coil = []
    for c in mkts:
        if c["id"] in used or c["symbol"].upper() in STABLES:
            continue
        c7 = c.get("price_change_percentage_7d_in_currency")
        c24 = c.get("price_change_percentage_24h")
        vol = c.get("total_volume") or 0
        mc = c.get("market_cap") or 0
        if c7 is None or c24 is None or mc <= 0:
            continue
        if 8 <= c7 <= 45 and 2 <= c24 <= 10 and vol >= 10e6 \
                and vol / mc >= 0.04:
            coil.append(c)
    coil.sort(key=lambda c: -(c["total_volume"] / c["market_cap"]))
    for c in coil[:3]:
        blocks.append(coin_block(
            take(c),
            "👀 ĐANG NÉN — CANH BUNG: đà tuần đang xây, hôm nay bắt đầu "
            "nhúc nhích, tiền vào mạnh so với vốn hóa. Chưa bung thật — "
            "bung hụt thì quay đầu nhanh."))
    if not coil:
        blocks.append(
            '<div class="alert">👀 ĐANG NÉN — CANH BUNG: hiện chưa có '
            'coin nào đạt chuẩn nén (đà 7 ngày đang xây + hôm nay nhúc '
            'nhích + tiền vào mạnh so với vốn hóa). Thị trường đang đỏ '
            'thì nhóm này trống là bình thường — có coin đạt chuẩn là '
            'hiện ngay.</div>')
    # Trending (người ta đang tìm nhiều nhất) chưa có mặt ở trên.
    n_tr = 0
    for tid in trend_ids:
        if n_tr >= 3:
            break
        c = by_id.get(tid)
        if c and c["id"] not in used and c["symbol"].upper() not in STABLES:
            blocks.append(coin_block(take(c), "👀 Đang được tìm kiếm nhiều nhất trên CoinGecko."))
            n_tr += 1

    tot = g.get("total_market_cap", {}).get("usd", 0)
    tot_chg = g.get("market_cap_change_percentage_24h_usd")
    dom = g.get("market_cap_percentage", {}).get("btc", 0)
    summary = (f'<div class="secsummary">🌍 TOÀN THỊ TRƯỜNG: '
               f'Vốn hóa {fmt_big(tot)} ({fmt_pct(tot_chg)} 24h) · '
               f'BTC chiếm {dom:,.1f}% · {len(blocks)} coin trong mục</div>')
    note = ('<div class="note">Giá TỰ CHẠY REALTIME ngay trên trang '
            '(CoinGecko, mỗi 30 giây) · crypto giao dịch 24/7 · vùng '
            'gom/bán vẽ từ kệ nến 90 ngày – 1 năm (thiếu kệ thì tự nới '
            'cửa sổ để luôn đủ 2 đầu), làm mới mỗi 30 phút. Vùng là '
            'MỐC THAM CHIẾU — quyết định mua bán là của người xem; coin '
            'bay mạnh thì rớt cũng mạnh.</div>')
    inner = ('<h2>🪙 CRYPTO — COIN NÓNG HÔM NAY '
             '<span id="cgLiveWhen" style="font-size:12px;color:#4ade80;'
             'font-weight:400">· 🟢 LIVE</span></h2>' + note + summary
             + ''.join(blocks))
    return '<!-- CRYPTO-AUTO -->' + inner + '<!-- /CRYPTO-AUTO -->'


def main():
    try:
        section = build_section()
    except Exception as e:  # noqa: BLE001
        print(f"CRYPTO FAIL (giữ nguyên bảng): {e}", file=sys.stderr)
        return 1
    sys.path.insert(0, HERE)
    import board_io  # cổng ghi duy nhất, job single-writer 1/12
    transformed = {}
    base_version = None
    for path in (CANON, REPO_HTML):
        h = open(path, encoding="utf-8").read()
        if base_version is None:
            base_version = board_io.board_version(h)
        if "BOARD_PIN" in h:
            print(f"CRYPTO FAIL: {path} còn sót PIN gate (đã lệnh gỡ hẳn)", file=sys.stderr)
            return 2
        if 'id="sec-crypto"' in h:
            h = re.sub(r'<!-- CRYPTO-AUTO -->.*?<!-- /CRYPTO-AUTO -->',
                       lambda _: section, h, count=1, flags=re.S)
        else:
            sec_html = ('<div class="sec" id="sec-crypto">' + section
                        + '</div>\n')
            anchor = '<div class="sec" id="sec-live">'
            if anchor not in h:
                print("CRYPTO FAIL: không thấy neo sec-live", file=sys.stderr)
                return 2
            h = h.replace(anchor, sec_html + anchor, 1)
            # Link trên thanh menu (chỉ thêm 1 lần).
            nav_anchor = '<a href="muc.html?s=sec-hot" class="tnav hot">🔥 HOT</a>'
            if 'muc.html?s=sec-crypto' not in h and nav_anchor in h:
                h = h.replace(nav_anchor, nav_anchor
                              + '<a href="muc.html?s=sec-crypto" '
                              'class="tnav">🪙 CRYPTO</a>', 1)
        transformed[path] = h
    # Code cũ: lượt cuối ghi đè cả 2 file bằng bản REPO đã stamp — giữ
    # nguyên ngữ nghĩa đó (bản REPO làm payload), nhưng qua cổng duy nhất.
    # Hai bản transform phải giống nhau (trừ meta), khác thì KHÔNG ghi.
    _strip_meta = lambda t: re.sub(
        r'<meta name="board-v" content="[^"]*">',
        '<meta name="board-v" content="">', t, count=1)
    if _strip_meta(transformed[CANON]) != _strip_meta(transformed[REPO_HTML]):
        print("CRYPTO FAIL: CANON và repo render khác nhau (ngoài meta) — "
              "KHÔNG ghi", file=sys.stderr)
        return 2
    ok, v = board_io.write_canon(transformed[REPO_HTML], base_version)
    if not ok:
        print(f"CRYPTO FAIL write: {v} — KHÔNG ghi", file=sys.stderr)
        return 2
    # Deploy cặp live (deploy.py tự api-first + verify).
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(HERE, "deploy.py")],
                       capture_output=True, text=True, timeout=300)
    print(r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[:200])
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "yahoo_live.py")],
                       capture_output=True, text=True, timeout=300)
    except Exception:
        pass
    print(f"CRYPTO OK version={v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
