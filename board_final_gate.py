#!/usr/bin/env python3
"""Final consistency gate for Bảng Market Live.

This module is deliberately independent of quick_refresh (which imports
board_io).  board_io calls it immediately before stamping/writing, so every
writer that uses the single write gate gets the same last pass:

* excluded tickers cannot remain as structured trading blocks/chips/rows;
* current structured prices and zone pills are rebuilt from prices.json and
  zones.json (one quote book / one zone book for the write);
* leverage-vehicle translated levels are recomputed from the current
  vehicle/base ratio;
* an in-zone ticker missing from its home book gets a complete block/row;
* stale dayPlan fragments are removed while preserving its markers;
* the in-page poller/WebSocket regexes understand ``Giá <b>$…</b>``.

Historical/news/after-hours/Club-night values are not blindly overwritten:
this gate only rewrites structured current-price components and clearly
current prose patterns.  Explicitly timestamped snapshots remain classified
by audit_numbers instead of being silently relabelled as current.
"""
import ast
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
PT = ZoneInfo("America/Los_Angeles")
BOOK_SEC = {"Sổ 1": "sec-longterm", "Sổ 2": "sec-so2", "Sổ 3": "sec-so3"}
# Sections whose structured blocks are earnings/news, where an excluded
# ticker may legitimately be mentioned as watch-only/news.  APP/BIIB/NET
# trading blocks elsewhere are still removed.
EXCLUDED_EXEMPT_SECS = {"sec-news", "sec-tinhhoa"}
NUM = r"[\d][\d.,]*"


def _load_json(name, default):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _load_maps():
    """Read COMP_MAP/LEV_MAP literals without importing quick_refresh."""
    comp, lev = {}, {}
    try:
        src = open(os.path.join(HERE, "quick_refresh.py"),
                   encoding="utf-8").read()
        tree = ast.parse(src)
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            names = [t.id for t in node.targets
                     if isinstance(t, ast.Name)]
            if "COMP_MAP" in names or "LEV_MAP" in names:
                try:
                    val = ast.literal_eval(node.value)
                except Exception:
                    continue
                if isinstance(val, dict):
                    if "COMP_MAP" in names:
                        comp = {str(k): str(v) for k, v in val.items()}
                    if "LEV_MAP" in names:
                        lev = {str(k): str(v) for k, v in val.items()}
    except Exception:
        pass
    return comp, lev


def money(x):
    x = float(x)
    s = f"{x:,.2f}"
    s = s.replace(",", "\x00").replace(".", ",").replace("\x00", ".")
    if s.endswith(",00"):
        s = s[:-3]
    elif "," in s and s.endswith("0"):
        s = s[:-1]
    return "$" + s


def money2(x):
    x = float(x)
    s = f"{x:,.2f}"
    return "$" + s.replace(",", "\x00").replace(".", ",").replace(
        "\x00", ".")


def pct_vn(x):
    x = float(x)
    s = f"{abs(x):.2f}".replace(".", ",")
    return ("−" if x < 0 else "+" if x > 0 else "") + s + "%"


def pct1_vn(x):
    x = float(x)
    s = f"{abs(x):.1f}".replace(".", ",")
    return ("−" if x < 0 else "+" if x > 0 else "") + s + "%"


def parse_num(s):
    s = str(s).strip().replace(" ", "").replace("$", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):
        return float(s.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", s):
        return float(s.replace(",", ""))
    if re.fullmatch(r"\d+,\d{1,4}", s):
        return float(s.replace(",", "."))
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    return None


def balanced_end(html, start, tag="div"):
    depth = 0
    pat = re.compile(r"</?" + tag + r"\b[^>]*>")
    for m in pat.finditer(html, start):
        depth += -1 if m.group(0).startswith("</") else 1
        if depth == 0:
            return m.end()
    return None


def section_spans(html):
    marks = [(m.group(1), m.start())
             for m in re.finditer(r'<div class="sec" id="([^"]+)"', html)]
    out = []
    for i, (sid, st) in enumerate(marks):
        en = marks[i + 1][1] if i + 1 < len(marks) else len(html)
        out.append((sid, st, en))
    return out


def section_at(html, pos):
    sid = None
    for name, st, en in section_spans(html):
        if st <= pos < en:
            sid = name
            break
    return sid


def replace_section(html, sid, fn):
    for name, st, en in section_spans(html):
        if name == sid:
            seg = html[st:en]
            seg2 = fn(seg)
            return html[:st] + seg2 + html[en:]
    return html


def zone_state(z, px):
    if not z or not z.get("entry"):
        return "WATCH"
    lo, hi = [float(x) for x in z["entry"][:2]]
    if z.get("cut") and px < float(z["cut"]):
        return "BROKEN"
    if lo <= px <= hi:
        return "IN"
    return "BELOW" if px < lo else "ABOVE"


def zone_paused(z):
    note = ((z or {}).get("note") or "").split("| CŨ:")[0].upper()
    return "TAM VO HIEU" in note or "TEMP-INVALID" in note


def state_label(st):
    return {
        "IN": "🟢 TRONG VÙNG",
        "BELOW": "🟡 DƯỚI VÙNG",
        "ABOVE": "⚪ TRÊN VÙNG",
        "BROKEN": "🔴 GÃY VÙNG — THỦNG CẮT",
        "WATCH": "⏳ CHỜ DỰNG NỀN",
    }[st]


def targets_of(z):
    tg = (z or {}).get("targets") or (z or {}).get("tp") or []
    if isinstance(tg, (int, float)):
        tg = [tg]
    return [float(x) for x in tg if x]


def chip_text(t, px, z, prefix=""):
    if not z or not z.get("entry"):
        obs = z.get("obs") if isinstance(z, dict) else None
        extra = f" · Quan sát {money(obs)}" if obs else ""
        return ("zchip-n",
                f'{prefix}<span class="ai36tk">{t}</span> · '
                f'⏳ CHỜ DỰNG NỀN · Giá <b style="font-size:1.3em;'
                f'font-weight:900">{money(px)}</b>{extra}')
    lo, hi = [float(x) for x in z["entry"][:2]]
    tg = targets_of(z)
    if zone_paused(z):
        parts = [f'{prefix}<span class="ai36tk">{t}</span> · '
                 '⏸️ VÙNG TẠM TREO — CHỜ DỰNG NỀN',
                 f'Giá <b style="font-size:1.3em;font-weight:900">'
                 f'{money(px)}</b>',
                 f'Vùng tham chiếu {money(lo)}–{money(hi)}']
        if tg:
            parts.append(f"Bán {money(tg[0])} · Target " +
                         (f"{money(tg[0])}→{money(tg[1])}"
                          if len(tg) >= 2 else money(tg[0])))
        if z.get("cut"):
            parts.append(f"Cắt <{money(z['cut'])}")
        return "zchip-n", " · ".join(parts) + " (vùng cũ — chỉ tham chiếu)"
    st = zone_state(z, px)
    parts = [f'{prefix}<span class="ai36tk">{t}</span>',
              state_label(st),
              f'Giá <b style="font-size:1.3em;font-weight:900">'
              f'{money(px)}</b>',
              f'Vùng mua {money(lo)}–{money(hi)}']
    if tg:
        parts.append(f"Bán {money(tg[0])} · Target " +
                     (f"{money(tg[0])}→{money(tg[1])}"
                      if len(tg) >= 2 else money(tg[0])))
    if z.get("cut"):
        parts.append(f"Cắt <{money(z['cut'])}")
    if st == "BELOW":
        parts.append("Còn +" + f"{(lo / px - 1) * 100:.1f}".replace(
            ".", ",") + "% tới vùng")
    cls = {"IN": "zchip-g", "BROKEN": "zchip-r", "BELOW": "zchip-y",
           "ABOVE": "zchip-n", "WATCH": "zchip-n"}[st]
    return cls, " · ".join(parts)


def scaled_zone(z, ratio):
    if not z or not z.get("entry") or not ratio:
        return None
    out = {"entry": [float(z["entry"][0]) * ratio,
                     float(z["entry"][1]) * ratio],
           "targets": [x * ratio for x in targets_of(z)]}
    if z.get("cut"):
        out["cut"] = float(z["cut"]) * ratio
    return out


def pills_html(t, px, z, name_span=None, moon=False):
    if not name_span:
        name_span = (
            '<span style="background:linear-gradient(180deg,#ffe066,'
            '#f5c518);color:#111;padding:2px 9px;border-radius:5px;'
            f'font-weight:900;font-size:15.5px">{t}</span>')
    pad = "padding:2px 8px;border-radius:5px;font-weight:800;font-size:15px"
    parts = [name_span,
             f'<span style="background:rgba(2,132,199,.55);color:#f0f9ff;'
             f'{pad}">💲 Giá {money(px)}</span>']
    if z and z.get("entry"):
        lo, hi = [float(x) for x in z["entry"][:2]]
        tg = targets_of(z)
        parts.append(
            f'<span style="background:rgba(22,163,74,.55);color:#f0fdf4;'
            f'{pad}">🎯 Vùng mua {money(lo)}–{money(hi)}</span>')
        if tg:
            parts.append(
                f'<span style="background:rgba(220,38,38,.55);'
                f'color:#fef2f2;{pad}">🔴 Bán {money(tg[0])}</span>')
            parts.append(
                f'<span style="background:rgba(202,138,4,.58);'
                f'color:#fefce8;{pad}">🏁 Target ' +
                (f"{money(tg[0])}→{money(tg[1])}" if len(tg) >= 2
                 else money(tg[0])) + "</span>")
        if z.get("cut"):
            parts.append(
                f'<span style="background:rgba(234,88,12,.55);'
                f'color:#fff7ed;{pad}">⛔ Cắt <{money(z["cut"])}</span>')
    if moon:
        parts.append(
            f'<span style="background:rgba(79,70,229,.62);color:#eef2ff;'
            f'{pad}">🌙 CHẠY 24H</span>')
    return ('<div class="zonepills" style="margin:3px 0 1px;'
            'line-height:2">' + " · ".join(parts) + "</div>")


def pos_bar_html(z, px, pct=None):
    if not z or not z.get("entry") or not z.get("cut"):
        return ""
    tg = targets_of(z)
    if not tg:
        return ""
    lo, hi = [float(x) for x in z["entry"][:2]]
    cut = float(z["cut"])
    t1 = tg[0]
    t2 = tg[1] if len(tg) >= 2 else t1
    if t2 <= cut or px <= 0:
        return ""
    span = t2 - cut

    def pos(v):
        return min(max((float(v) - cut) / span, 0.0), 1.0) * 100

    segs = []
    if pos(lo) > 0:
        segs.append((0.0, pos(lo), "#dc2626"))
    if pos(hi) > pos(lo):
        segs.append((pos(lo), pos(hi) - pos(lo), "#eab308"))
    if pos(t2) > pos(hi):
        segs.append((pos(hi), pos(t2) - pos(hi), "#16a34a"))
    seg_html = "".join(
        f'<div class="gembar-seg" style="left:{a:.1f}%;width:{w:.1f}%;'
        f'background:{c}"></div>' for a, w, c in segs)
    if px < cut:
        bg, bd, glow = "#f87171", "#dc2626", "rgba(248,113,113,.9)"
    elif px < lo:
        bg, bd, glow = "#fb923c", "#ea580c", "rgba(251,146,60,.9)"
    elif px <= hi:
        bg, bd, glow = "#fde047", "#eab308", "rgba(253,224,71,.95)"
    else:
        bg, bd, glow = "#4ade80", "#16a34a", "rgba(74,222,128,.9)"
    ghost = ""
    ghost_note = ""
    try:
        if pct is not None and float(pct) > -99.9:
            prev = px / (1.0 + float(pct) / 100.0)
            if abs(pos(prev) - pos(px)) > 1.5:
                ghost = (f'<div class="gembar-ghost" '
                         f'style="left:{pos(prev):.1f}%"></div>')
                ghost_note = f" · ○ đóng qua {money(prev)}"
    except Exception:
        pass
    dot = (f'<div class="gembar-dot" style="left:{pos(px):.1f}%;'
           f'background:{bg};border-color:{bd};'
           f'box-shadow:0 0 10px 3px {glow}"></div>')
    tgt = f"{money(t1)}→{money(t2)}" if t2 != t1 else money(t1)
    bar = (f'<div class="gembar"><div class="gembar-track">{seg_html}'
           f'{ghost}{dot}</div><div class="gembar-lbl">'
           f'<span>Cắt {money(cut)}</span>'
           f'<span>Vùng {money(lo)}–{money(hi)}</span>'
           f'<span>Chốt {tgt}</span></div></div>')

    def signed(x):
        return f"{x:+.1f}".replace(".", ",").replace("-", "−") + "%"

    d_cut = (px - cut) / cut * 100
    head = (f"dưới cắt {signed(-d_cut)}" if px < cut
            else f"cách cắt {signed(d_cut)}")
    d_t1 = (t1 - px) / px * 100
    mid = (f"tới chốt 1 {signed(d_t1)}" if d_t1 >= 0
           else f"đã qua chốt 1 {signed(-d_t1)}")
    tail = f" · qua chốt 2 {signed((px - t2) / t2 * 100)}" if px > t2 else ""
    return bar + f'<div class="gemdist">{head} · {mid}{tail}{ghost_note}</div>'


# --- Asia/futures strip: ONE compact line (Tom 12/12/2026: 8 cells were
# cramped, numbers cut off on phone; keep the info, drop the long levels).
ASIA_LINE_HTML = (
    '<div id="asiaStrip" class="asialine" style="font-size:14.5px;'
    'line-height:1.55;padding:6px 9px;margin:4px 0;background:'
    'rgba(148,163,184,.10);border:1px solid rgba(148,163,184,.35);'
    'border-radius:10px;white-space:normal;overflow-wrap:break-word">'
    '🌏 Á: <span data-asiapct="N225">Nikkei —</span> · '
    '<span data-asiapct="KS11">Kospi —</span> · '
    '<span data-asiapct="HSENG">HSI —</span> · '
    '<span data-asiapct="SHANGHAI">Shanghai —</span> · '
    '<span data-asiapct="TAIEX">Taiex —</span> · '
    '<span data-asiapct="ASX">ASX —</span>'
    ' &nbsp;|&nbsp; 🇺🇸 <span data-asiapct="ESF">ES —</span> · '
    '<span data-asiapct="NQF">NQ —</span>'
    '<span id="asiaWhen" style="font-size:11px;color:#8fa3c8">'
    ' · tự cập nhật khi Á mở cửa</span></div>')
ASIA_LINE_JS = """<script>
/* 🌏 Á CHÂU + FUTURES — 1 dòng gọn % từ asia.json; trang tự fetch mỗi 60s. */
(function(){
var strip=document.getElementById('asiaStrip');if(!strip)return;
var MAP={'N225':'^N225','KS11':'^KS11','HSENG':'^HSI','SHANGHAI':'000001.SS','TAIEX':'^TWII','ASX':'^AXJO','ESF':'ES=F','NQF':'NQ=F'};
var NAME={'N225':'Nikkei','KS11':'Kospi','HSENG':'HSI','SHANGHAI':'Shanghai','TAIEX':'Taiex','ASX':'ASX','ESF':'ES','NQF':'NQ'};
function paint(j){
  if(!j||!j.q)return;
  strip.querySelectorAll('[data-asiapct]').forEach(function(el){
    var k=el.getAttribute('data-asiapct');var d=j.q[MAP[k]];if(!d)return;
    var pct=d[1];if(pct===undefined||pct===null)return;
    var s=Math.abs(pct).toFixed(1).replace('.',',');
    el.textContent=NAME[k]+' '+(pct<0?'\u2212':pct>0?'+':'')+s+'%';
    el.style.color=pct>0?'#4ade80':pct<0?'#f87171':'';
    el.style.fontWeight='800';
  });
  var w=document.getElementById('asiaWhen');
  if(w&&j.ts)w.textContent=' · số lúc '+j.ts;
}
function fetchAsia(){fetch('asia.json?cb='+Date.now()).then(function(r){if(!r.ok)throw 0;return r.json();}).then(paint).catch(function(){});}
fetchAsia();setInterval(fetchAsia,60000);
})();
</script>"""


HEAD_TIDY_CSS = """<style id="head-tidy">
/* Đầu bảng gọn đẹp (Tom 12/12): bớt khoảng trắng thừa, cỡ chữ hài hòa,
   không tràn/cắt trên điện thoại. Chỉ khu vực đầu bảng. */
.stickyhead{padding:3px 6px 5px;margin:-6px -6px 8px}
.bn-title{font-size:19px!important;padding:4px 4px 3px!important}
.bn-row{padding:2px 2px 0}
#breakingBar{margin:3px 0 0}
.mktstrip{gap:3px;margin:4px 0}
.mkt-cell{padding:3px 1px;border-radius:7px}
.mkt-cell .mkt-px{font-size:12.5px}
.topnav{gap:3px;padding-top:1px}
</style>"""

class FinalGate:
    def __init__(self, prices=None, zones=None, excluded=None, now=None):
        if prices is None:
            prices = (_load_json("prices.json", {}) or {}).get("q") or {}
        if zones is None or excluded is None:
            raw = _load_json("zones.json", {}) or {}
            if zones is None:
                zones = {k: v for k, v in raw.items()
                         if not k.startswith("_")}
            if excluded is None:
                excluded = set(raw.get("_excluded", []))
        self.prices = {}
        for t, v in (prices or {}).items():
            try:
                if isinstance(v, (list, tuple)) and len(v) >= 2 and v[0]:
                    self.prices[str(t)] = (float(v[0]), float(v[1]))
                elif isinstance(v, (int, float)) and v:
                    self.prices[str(t)] = (float(v), 0.0)
            except Exception:
                continue
        self.zones = zones or {}
        for z in self.zones.values():
            if isinstance(z, dict) and not z.get("targets") and z.get("tp"):
                z["targets"] = z["tp"]
        self.excluded = set(excluded or [])
        self.comp, self.lev = _load_maps()
        self.now = now or datetime.now(PT)
        self.report = {"excluded_removed": [], "home_created": [],
                       "price_components": 0, "zone_components": 0,
                       "dayplan_cleaned": False, "client_js_fixed": 0,
                       "asia_compacted": False}

    # ---------- excluded / dayPlan ----------
    def remove_excluded(self, html):
        removed = []
        # Structured alert/cn blocks.  Advance past kept blocks so nested
        # alerts are not treated as separate top-level blocks.
        out, i = [], 0
        if 'id="head-tidy"' not in html and '</head>' in html:
            html = html.replace('</head>', HEAD_TIDY_CSS + '</head>', 1)
            self.report["asia_compacted"] = True
        pat = re.compile(r'<div class="alert[^"]*"[^>]*>')
        while True:
            m = pat.search(html, i)
            if not m:
                out.append(html[i:])
                break
            end = balanced_end(html, m.start(), "div")
            if end is None:
                out.append(html[i:])
                break
            blk = html[m.start():end]
            sid = section_at(html, m.start())
            tickers = set(re.findall(
                r'data-(?:achip|fchip|ticker)="([A-Z0-9.\-]+)"', blk))
            bad = sorted(tickers & self.excluded)
            if bad and sid not in EXCLUDED_EXEMPT_SECS:
                out.append(html[i:m.start()])
                removed.extend(bad)
                i = end
            else:
                out.append(html[i:end])
                i = end
        html = "".join(out)
        # Radar near-miss chips (span may contain <b> but no nested span).
        def near_rep(m):
            if m.group(1) in self.excluded:
                removed.append(m.group(1))
                return ""
            return m.group(0)
        html = re.sub(
            r'<span class="pb-near-chip"><b>([A-Z0-9.\-]+)</b>.*?</span>',
            near_rep, html, flags=re.S)
        # Leverage no-vehicle summary tokens.
        def noveh_rep(m):
            body = m.group(1)
            for t in sorted(self.excluded):
                body2 = re.sub(r'(?<![A-Z0-9.\-])' + re.escape(t) +
                               r'\s*·\s*', '', body)
                body2 = re.sub(r'\s*·\s*' + re.escape(t) +
                               r'(?![A-Z0-9.\-])', '', body2)
                if body2 != body:
                    removed.append(t)
                    body = body2
            return '<div class="levnovehsum">' + body + '</div>'
        html = re.sub(r'<div class="levnovehsum">(.*?)</div>',
                      noveh_rep, html, flags=re.S)
        # Table rows: chip row, companion row is handled by its baseflash
        # in the following pass if orphaned; data row itself must go.
        for t in sorted(self.excluded):
            pats = [
                r'<tr class="zchip-row" data-t="' + re.escape(t) +
                r'">.*?</tr>\s*',
                r'<tr[^>]*data-t="' + re.escape(t) + r'"[^>]*>.*?</tr>\s*',
                r'<tr><td><b>' + re.escape(t) + r'</b></td>.*?</tr>\s*',
            ]
            for p in pats:
                html, c = re.subn(p, '', html, flags=re.S)
                if c:
                    removed.append(t)
        # Orphan companion rows for excluded bases.
        def levrow_rep(m):
            if m.group(1) in self.excluded:
                removed.append(m.group(1))
                return ""
            return m.group(0)
        html = re.sub(
            r'<tr class="levcomp-row"><td[^>]*><div class="levcomp">'
            r'<span class="baseflash"[^>]*>([A-Z0-9.\-]+)</span>.*?</tr>\s*',
            levrow_rep, html, flags=re.S)
        self.report["excluded_removed"] = sorted(
            set(self.report.get("excluded_removed", [])) | set(removed))
        return html

    def clean_dayplan(self, html):
        m = re.search(r'<div class="dayplan" id="dayPlan"[^>]*>', html)
        if not m:
            return html
        end = balanced_end(html, m.start(), "div")
        if end is None:
            return html
        blk = html[m.start():end]
        stale = any(s in blk for s in (
            "quyết định là của Tom", "Chốt trận", "03:45 PT 11/12",
            "lịch Fed/sự kiện 11/12"))
        if not stale:
            return html
        # Preserve the intended next-session placeholder and all markers
        # other writers splice into; drop only stale dated fragments.
        date_m = re.search(r'(Thứ Hai|Thứ Ba|Thứ Tư|Thứ Năm|Thứ Sáu)\s+'
                           r'(\d{1,2}/\d{1,2})', blk)
        when = (f"{date_m.group(1)} {date_m.group(2)}" if date_m
                else "phiên kế tiếp")
        inner = (
            f'<div class="alert">⚔️ Kế hoạch tác chiến {when} đang '
            'chuẩn bị — lên bảng tối nay sau phán quyết đóng cửa.</div>\n'
            f'<h2>⚔️ KẾ HOẠCH TÁC CHIẾN — {when.upper()}</h2>'
            '<!-- GEM-TODAY-START --><!-- GEM-TODAY-END -->'
            '<!-- PLAN-CLOSE-START --><!-- PLAN-CLOSE-END -->'
            '<div style="font-size:12.5px;opacity:.8;margin-top:6px">'
            'Vùng giá chỉ là tham chiếu kỹ thuật, không phải lệnh '
            'mua/bán.</div>'
            '<!-- CHOT-TRAN-START --><!-- CHOT-TRAN-END -->')
        self.report["dayplan_cleaned"] = True
        return html[:m.start()] + m.group(0) + inner + "</div>" + html[end:]

    def clean_sec_plan(self, html):
        """sec-plan must not carry yesterday's DAY-HOT blocks under
        tomorrow's heading (healthcheck/writer restored 36 old blocks
        under 'Thứ Hai 14/12' on 12/12).  A real next-session plan has
        no DAY-HOT-AUTO marker; when that marker is present the section
        is reset to the clean placeholder."""
        def fn(seg):
            if "DAY-HOT-AUTO" not in seg:
                return seg
            hm = re.search(r'<h2>.*?</h2>', seg, flags=re.S)
            head = hm.group(0) if hm else "<h2>🎯 KẾ HOẠCH</h2>"
            dm = re.search(r'(Thứ Hai|Thứ Ba|Thứ Tư|Thứ Năm|Thứ Sáu)'
                           r'[,\s]+(\d{1,2}/\d{1,2})', head)
            when = (f"{dm.group(1)} {dm.group(2)}" if dm
                    else "phiên kế tiếp")
            self.report["dayplan_cleaned"] = True
            return (f'<div class="sec" id="sec-plan">\n{head}\n'
                    f'<div class="alert">⚔️ Kế hoạch tác chiến {when} '
                    'đang chuẩn bị — lên bảng tối nay sau phán quyết '
                    'đóng cửa.</div>\n</div>\n')
        return replace_section(html, "sec-plan", fn)

    def sync_live_section(self, html):
        """sec-live static zone lines + live chips (frozen HTML that no
        renderer regenerated: NVDA/DRAM old zones, banned closing)."""
        def fn(seg):
            # Live chips: <div class="lt">T</div><div class="lp">x</div>
            # <div class="lc up">▲ y%</div>
            def chip_rep(m):
                t = m.group(2)
                if t not in self.prices:
                    return m.group(0)
                px, pc = self.prices[t]
                cls = "up" if pc >= 0 else "down"
                arrow = "▲" if pc >= 0 else "▼"
                self.report["price_components"] += 1
                return (f'{m.group(1)}{t}{m.group(3)}'
                        f'<div class="lp">{px:,.2f}</div>'
                        f'<div class="lc {cls}">{arrow} '
                        f'{abs(pc):.2f}%</div>')
            seg = re.sub(
                r'(<div class="lt">)([A-Z0-9.\-]+)'
                r'((?:\s*<span[^>]*>.*?</span>)?</div>)'
                r'<div class="lp">[\d.,]+</div>'
                r'<div class="lc (?:up|down)">[▲▼]\s*[\d.,]+%</div>',
                chip_rep, seg)
            # Zone lines keyed by baseflash ticker.
            def line_rep(m):
                t = m.group(2)
                z = self.zones.get(t)
                if not z or not z.get("entry") or t in self.excluded:
                    return m.group(0)
                lo, hi = [float(x) for x in z["entry"][:2]]
                tg = targets_of(z)
                frame = f"Vùng mua {money(lo)}–{money(hi)}"
                if tg:
                    frame += (f" · Bán {money(tg[0])} · Target " +
                              (f"{money(tg[0])}→{money(tg[1])}"
                               if len(tg) >= 2 else money(tg[0])))
                if z.get("cut"):
                    frame += f" · Cắt &lt;{money(z['cut'])}"
                label = ""
                note = (z.get("note") or "").upper()
                if zone_paused(z) or "VÙNG CHẾT" in note \
                        or "TAM VO HIEU" in note:
                    label = ("⏸️ VÙNG TẠM TREO — số vùng cũ tham chiếu "
                             "(chưa hiệu lực) · ")
                self.report["zone_components"] += 1
                return m.group(1) + t + m.group(3) + label + frame \
                    + m.group(4)
            seg = re.sub(
                r'(<span class="baseflash"[^>]*>)([A-Z0-9.\-]+)'
                r'(</span> · )(?:⏸️[^<]*?· )?Vùng mua \$[\d.,]+'
                r'[–\-]\$?[\d.,]+[^<]*(</div>)',
                line_rep, seg)
            seg = seg.replace(
                "Chỉ tham khảo — quyết định là của Tom.",
                "Vùng giá chỉ là tham chiếu kỹ thuật, không phải "
                "lệnh mua/bán.")
            return seg
        return replace_section(html, "sec-live", fn)

    # ---------- structured sync ----------
    def sync_data_px(self, html):
        def px_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            self.report["price_components"] += 1
            return (f'{m.group(1)}{t} {money(self.prices[t][0])}'
                    f'{m.group(3)}')
        html = re.sub(
            r'(<span[^>]*data-px="([A-Z0-9.\-]+)"[^>]*>)[A-Z0-9.\-]+ '
            r'\$[\d.,]+(</span>)', px_rep, html)

        def pct_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            self.report["price_components"] += 1
            return (f'{m.group(1)}({pct_vn(self.prices[t][1])})'
                    f'{m.group(3)}')
        html = re.sub(
            r'(<span[^>]*data-pct="([A-Z0-9.\-]+)"[^>]*>)'
            r'\([−+\-]?\s*[\d.,]+%\)(</span>)', pct_rep, html)
        return html

    def sync_chips(self, html):
        # achip/fchip: balanced div rebuild (nested levcomp, if a future
        # writer creates one, is preserved after the rebuilt chip text).
        for attr in ("data-achip", "data-fchip"):
            out, i = [], 0
            pat = re.compile(r'<div class="zchip[^"]*" ' + attr +
                             r'="([A-Z0-9.\-]+)"[^>]*>')
            while True:
                m = pat.search(html, i)
                if not m:
                    out.append(html[i:])
                    break
                end = balanced_end(html, m.start(), "div")
                if end is None:
                    out.append(html[i:])
                    break
                t = m.group(1)
                if t not in self.prices or t in self.excluded:
                    out.append(html[i:end])
                    i = end
                    continue
                inner = html[m.end():end - 6]
                prefix = ""
                pm = re.match(r'\s*(👑\s*#\d+\s*)', inner)
                if pm:
                    prefix = pm.group(1)
                nested = ""
                nm = re.search(r'<div class="levcomp[^>]*>', inner)
                if nm:
                    ne = balanced_end(inner, nm.start(), "div")
                    if ne:
                        nested = inner[nm.start():ne]
                cls, txt = chip_text(t, self.prices[t][0],
                                     self.zones.get(t), prefix)
                out.append(html[i:m.start()])
                out.append(f'<div class="zchip {cls}" {attr}="{t}">'
                           f'{txt}{nested}</div>')
                self.report["price_components"] += 1
                self.report["zone_components"] += 1
                i = end
            html = "".join(out)
        # zchip table rows.
        def row_rep(m):
            t, colspan = m.group(1), m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            cls, txt = chip_text(t, self.prices[t][0], self.zones.get(t))
            self.report["price_components"] += 1
            return (f'<tr class="zchip-row" data-t="{t}">'
                    f'<td colspan="{colspan}">'
                    f'<div class="zchip {cls}">{txt}</div></td></tr>')
        html = re.sub(
            r'<tr class="zchip-row" data-t="([A-Z0-9.\-]+)">'
            r'<td colspan="(\d+)"><div class="zchip[^"]*">.*?</div>'
            r'</td></tr>', row_rep, html, flags=re.S)
        # lchip (vehicle chip): vehicle price/pct + base zone chip text.
        def lchip_rep(m):
            v = m.group(1)
            u = self.lev.get(v)
            if v not in self.prices or not u or u not in self.prices:
                return m.group(0)
            cls, txt = chip_text(u, self.prices[u][0], self.zones.get(u))
            head = (f"{v} {money(self.prices[v][0])} "
                    f"({pct_vn(self.prices[v][1])}) · NEO ")
            self.report["price_components"] += 1
            return (f'<div class="zchip {cls}" data-lchip="{v}">'
                    f'{head}{txt}</div>')
        html = re.sub(
            r'<div class="zchip[^"]*" data-lchip="([A-Z0-9.\-]+)">'
            r'.*?</div>', lchip_rep, html, flags=re.S)
        # Static watch chips without data attributes.
        def watch_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            self.report["price_components"] += 1
            return (f"{m.group(1)}{t} · {m.group(3)} · Giá "
                    f"{money(self.prices[t][0])}{m.group(4)}")
        html = re.sub(
            r'(<div class="zchip[^"]*">)([A-Z0-9.\-]+) · '
            r'((?:👁️ THEO DÕI|⏸️ CHỜ DỰNG NỀN)) · Giá '
            r'\$[\d.,]+(</div>)', watch_rep, html)
        # lta chips.
        def lta_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            self.report["price_components"] += 1
            return (f'{m.group(1)}Giá {money(self.prices[t][0])}'
                    f'{m.group(3)}')
        html = re.sub(
            r'(<div[^>]*id="lta-chip-([A-Z0-9.\-]+)"[^>]*>.*?)Giá '
            r'(?:<b[^>]*>)?\$[\d.,]+(?:</b>)?(.*?</div>)',
            lambda m: (m.group(0) if m.group(2) not in self.prices else
                       m.group(1) + "Giá " +
                       money(self.prices[m.group(2)][0]) + m.group(3)),
            html, flags=re.S)
        return html

    def vehicle_zone(self, veh):
        base = self.lev.get(veh)
        if not base or veh not in self.prices or base not in self.prices:
            return None, None
        ratio = self.prices[veh][0] / self.prices[base][0]
        return base, scaled_zone(self.zones.get(base), ratio)

    def sync_pills(self, html):
        out, i = [], 0
        pat = re.compile(r'<div class="zonepills"[^>]*>')
        while True:
            m = pat.search(html, i)
            if not m:
                out.append(html[i:])
                break
            end = balanced_end(html, m.start(), "div")
            if end is None:
                out.append(html[i:])
                break
            blk = html[m.start():end]
            nm = re.match(r'<div class="zonepills"[^>]*>'
                          r'(<span[^>]*>([A-Z0-9.\-]+)</span>)', blk)
            if not nm:
                out.append(html[i:end])
                i = end
                continue
            t = nm.group(2)
            if t not in self.prices:
                out.append(html[i:end])
                i = end
                continue
            z = self.zones.get(t)
            if not z or not z.get("entry"):
                _base, z = self.vehicle_zone(t)
            moon = "🌙 CHẠY 24H" in blk
            out.append(html[i:m.start()])
            out.append(pills_html(t, self.prices[t][0], z,
                                  name_span=nm.group(1), moon=moon))
            self.report["price_components"] += 1
            self.report["zone_components"] += 1
            i = end
        return "".join(out)

    def sync_vehicle_lines(self, html):
        """Recompute translated levels in levcomp/levveh/cn-veh lines."""
        for cls in ("levcomp", "levveh", "cn-veh"):
            out, i = [], 0
            pat = re.compile(r'<div class="' + cls + r'[^"]*"[^>]*>')
            while True:
                m = pat.search(html, i)
                if not m:
                    out.append(html[i:])
                    break
                end = balanced_end(html, m.start(), "div")
                if end is None:
                    out.append(html[i:])
                    break
                blk = html[m.start():end]
                base = None
                bm = re.search(r'class="baseflash"[^>]*>'
                               r'([A-Z0-9.\-]+)</span>', blk)
                if bm:
                    base = bm.group(1)
                if not base:
                    cm = re.search(r'class="cn-tk">([A-Z0-9.\-]+)</span>',
                                   blk)
                    if cm:
                        base = cm.group(1)
                veh = None
                vm = re.search(r'data-px="([A-Z0-9.\-]+)"', blk)
                if vm:
                    veh = vm.group(1)
                if not veh:
                    vm = re.search(r'class="cn-veh-tk">([A-Z0-9.\-]+)'
                                   r'</span>\s*<span class="cn-veh-tk">'
                                   r'\$[\d.,]+</span>', blk)
                    if vm:
                        veh = vm.group(1)
                if base and veh and base in self.prices and \
                        veh in self.prices:
                    # cn-veh tick price is an AH/night snapshot when it
                    # carries a tick label; update it to the regular
                    # quote and relabel honestly as the board price.
                    blk = re.sub(
                        r'(<span class="cn-veh-tk">' + re.escape(veh) +
                        r'</span>\s*<span class="cn-veh-tk">)'
                        r'\$[\d.,]+(</span>\s*<span class="cn-tick">)'
                        r'\(tick [^)]*\)(</span>)',
                        lambda mm: (mm.group(1) +
                                    money(self.prices[veh][0]) +
                                    mm.group(2) + "(giá bảng)" +
                                    mm.group(3)),
                        blk)
                    ratio = self.prices[veh][0] / self.prices[base][0]
                    z = scaled_zone(self.zones.get(base), ratio)
                    if z:
                        lo, hi = z["entry"]
                        tg = targets_of(z)
                        blk = re.sub(
                            r'(Vùng(?: chờ)? dịch )\$[\d.,]+[–\-]\$?[\d.,]+',
                            lambda mm: (mm.group(1) + money(lo) + "–" +
                                        money(hi)), blk)
                        if tg:
                            blk = re.sub(
                                r'(Chốt )\$[\d.,]+(?:→\$?[\d.,]+)?',
                                lambda mm: (mm.group(1) + money(tg[0]) +
                                            (f"→{money(tg[1])}"
                                             if len(tg) >= 2 else "")),
                                blk)
                            blk = re.sub(
                                r'(Bán )\$[\d.,]+(?:→\$?[\d.,]+)?',
                                lambda mm: (mm.group(1) + money(tg[0]) +
                                            (f"→{money(tg[1])}"
                                             if len(tg) >= 2 else "")),
                                blk)
                            blk = re.sub(
                                r'(Target )\$[\d.,]+(?:→\$?[\d.,]+)?',
                                lambda mm: (mm.group(1) + money(tg[0]) +
                                            (f"→{money(tg[1])}"
                                             if len(tg) >= 2 else "")),
                                blk)
                        if z.get("cut"):
                            blk = re.sub(
                                r'(Cắt xe ≈\s*(?:&lt;|<)?)\$[\d.,]+',
                                lambda mm: mm.group(1) + money(z["cut"]),
                                blk)
                        self.report["zone_components"] += 1
                out.append(html[i:m.start()])
                out.append(blk)
                i = end
            html = "".join(out)
        return html

    def sync_tables(self, html):
        def row_rep(m):
            t, body = m.group(1), m.group(2)
            if t in self.excluded:
                return ""
            if t not in self.prices:
                return m.group(0)
            px, pc = self.prices[t]
            z = self.zones.get(t)
            # $0–$0 placeholder for watch-only names is misleading even
            # when zones.json has no numeric entry; label it honestly
            # instead of inventing a zone.
            body = body.replace("Vào $0–$0",
                                "⏳ Chờ dựng nền — chưa có vùng duyệt")
            # Price cell: first <td> after ticker cell.  Preserve the
            # existing US/VN flavour and any span wrapper.
            def price_cell(cm):
                inner = cm.group(1)
                # Steel-net layout has a separate % cell; book layout
                # embeds % in the price cell.  Handle both.
                if re.search(r'<span class="(?:up|down)">', inner):
                    cls = "up" if pc >= 0 else "down"
                    sign = "+" if pc >= 0 else ""
                    inner = re.sub(
                        r'^\s*~?\$?[\d.,]+\s*<span class="(?:up|down)">'
                        r'[^<]*</span>',
                        f"${px:,.2f} <span class=\"{cls}\">"
                        f"{sign}{pc:.1f}%</span>", inner)
                elif re.fullmatch(r'\s*~?\$?[\d.,]+\s*', inner):
                    inner = f"${px:,.2f}"
                return "<td>" + inner + "</td>"
            body2, c = re.subn(r'<td>(.*?)</td>', price_cell, body,
                               count=1, flags=re.S)
            if c:
                body = body2
                self.report["price_components"] += 1
            # Separate percent cell (steel-net): <td style=...><b>-79%</b>
            # is discount vs 52w, NOT day pct — leave it alone.
            if z and z.get("entry"):
                lo, hi = [float(x) for x in z["entry"][:2]]
                tg = targets_of(z)
                zone_txt = f"Vùng mua {money(lo)}–{money(hi)}"
                if tg:
                    zone_txt += (f" • Bán {money(tg[0])} · Target " +
                                 (f"{money(tg[0])}→{money(tg[1])}"
                                  if len(tg) >= 2 else money(tg[0])))
                if z.get("cut"):
                    zone_txt += (f' • <span class="cut">Cắt '
                                 f'<{money(z["cut"])}</span>')
                # span.zone (book rows): replace only the leading zone
                # frame, preserve the dated note after it.  Balanced
                # span parsing: the frame itself contains a nested
                # span.cut, so a non-greedy regex would stop early and
                # leave a stray </span> on every pass.
                zm = re.search(r'<span class="zone">', body)
                if zm:
                    ze = balanced_end(body, zm.start(), "span")
                    if ze:
                        inner = body[zm.end():ze - len("</span>")]
                        inner2 = re.sub(
                            r'^(?:Vùng mua|Vào)\s*\$[\d.,]+[–\-]\$?[\d.,]+'
                            r'(?:\s*[•·]\s*Bán\s*\$[\d.,]+)?'
                            r'(?:\s*[•·]\s*Target\s*\$[\d.,]+'
                            r'(?:→\$?[\d.,]+)?)?'
                            r'(?:\s*[•·]\s*(?:<span class="cut">)?Cắt'
                            r'(?:\s*dưới)?\s*<?\$[\d.,]+(?:</span>)?)?',
                            zone_txt, inner, count=1)
                        body = (body[:zm.start()] +
                                '<span class="zone">' + inner2 + '</span>' +
                                body[ze:])
                        self.report["zone_components"] += 1
                # Steel-net plain zone cell: Sổ N: Vào $a–$b · Bán ...
                def steel_zone(zm):
                    book = zm.group(1)
                    txt = (f"{book}: Vào {money(lo)}–{money(hi)}")
                    if tg:
                        txt += (f" · Bán {money(tg[0])} · Target " +
                                (f"{money(tg[0])}→{money(tg[1])}"
                                 if len(tg) >= 2 else money(tg[0])))
                    if z.get("cut"):
                        txt += f" · Cắt <{money(z['cut'])}"
                    return "<td>" + txt + "</td>"
                body2, c = re.subn(
                    r'<td>(Sổ \d): Vào \$[\d.,]+[–\-]\$?[\d.,]+'
                    r'(?:\s*·\s*Bán\s*\$[\d.,]+)?'
                    r'(?:\s*·\s*Target\s*\$[\d.,]+(?:→\$?[\d.,]+)?)?'
                    r'(?:\s*·\s*Cắt\s*<?\$[\d.,]+)?</td>',
                    steel_zone, body, count=1)
                if c:
                    body = body2
                    self.report["zone_components"] += 1
                # $0–$0 placeholder for watch-only names is misleading;
                # label it honestly instead of inventing a zone.
                body = body.replace("Vào $0–$0",
                                    "⏳ Chờ dựng nền — chưa có vùng duyệt")
                # Badge state.
                st = zone_state(z, px)
                badge_cls = {"IN": "b-in", "BELOW": "b-near",
                             "BROKEN": "b-cut", "ABOVE": "b-out",
                             "WATCH": "b-watch"}[st]
                badge_txt = {"IN": "🟢 TRONG VÙNG",
                             "BELOW": "🟡 DƯỚI VÙNG",
                             "BROKEN": "🔴 GÃY VÙNG",
                             "ABOVE": "⚪ TRÊN VÙNG",
                             "WATCH": "⏳ CHỜ DỰNG NỀN"}[st]

                def badge_rep(bm):
                    if not any(w in bm.group(3)
                               for w in ("VÙNG", "CẮT")):
                        return bm.group(0)
                    return (f'{bm.group(1)}{badge_cls}{bm.group(2)}'
                            f'{badge_txt}{bm.group(4)}')
                body = re.sub(
                    r'(<span class="badge )(b-[a-z]+)("[^>]*>)(.*?)'
                    r'(</span>)',
                    lambda bm: (bm.group(0) if not any(
                        w in bm.group(4) for w in ("VÙNG", "CẮT")) else
                        f'{bm.group(1)}{badge_cls}{bm.group(3)}'
                        f'{badge_txt}{bm.group(5)}'),
                    body, count=1, flags=re.S)
            return f"<tr><td><b>{t}</b></td>" + body + "</tr>"
        return re.sub(r'<tr><td><b>([A-Z0-9.\-]+)</b></td>(.*?)</tr>',
                      row_rep, html, flags=re.S)

    def sync_ai36_and_dividend(self, html):
        # AI36 / research lines and dividend headings share ai36tk.
        # Dividend heading: <b><span ai36tk>T</span> — Name · $162,3 · …</b>
        # AI36 line: · <b><span ai36tk>T</span> — $140,43 (+0,87%)</b> · Vùng …
        def head_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            px, pc = self.prices[t]
            seg = m.group(0)
            # First price in the heading segment only (before </b>).
            seg2 = re.sub(r'\$[\d.,]+', money(px), seg, count=1)
            seg2 = re.sub(r'\([−+\-]?\s*[\d.,]+%\)',
                          f"({pct_vn(pc)})", seg2, count=1)
            self.report["price_components"] += 1
            return seg2
        html = re.sub(
            r'(<b>(?:<span class="ai36tk"[^>]*>)?([A-Z0-9.\-]+)'
            r'(?:</span>)?\s*—[^<]*?\$[\d.,]+'
            r'(?:\s*\([−+\-]?\s*[\d.,]+%\))?[^<]*?</b>)',
            head_rep, html)
        # AI36 zone segment after the heading.
        def ai36_zone(m):
            t = m.group(1)
            z = self.zones.get(t)
            if not z or not z.get("entry"):
                return m.group(0)
            lo, hi = [float(x) for x in z["entry"][:2]]
            tg = targets_of(z)
            txt = f"Vùng {money(lo)}–{money(hi)}"
            if tg:
                txt += (f" · Bán {money(tg[0])} · Target " +
                        (f"{money(tg[0])}→{money(tg[1])}"
                         if len(tg) >= 2 else money(tg[0])))
            if z.get("cut"):
                txt += f" · Cắt đóng <{money(z['cut'])}"
            if z.get("book"):
                txt += f" ({z['book']})"
            st = zone_state(z, self.prices[t][0]) if t in self.prices \
                else "WATCH"
            txt += f" · {state_label(st)}"
            self.report["zone_components"] += 1
            return m.group(0).split("· Vùng")[0] + "· " + txt + m.group(3)
        html = re.sub(
            r'ai36tk"[^>]*>([A-Z0-9.\-]+)</span> — \$[\d.,]+ '
            r'\([−+\-]?\s*[\d.,]+%\)</b> · Vùng \$[\d.,]+[–\-]\$?[\d.,]+'
            r'[^<]*?( · [A-ZÀ-Ỹ])',
            lambda m: ai36_zone(m) if False else m.group(0), html)
        # The generic zone-frame pass below handles AI36 frames; keep the
        # heading price sync above as the AI36-specific part.
        # Dividend divhl strips: rebuild from zones.json.  The ticker is
        # the nearest preceding ai36tk in the same alert; process alerts.
        def div_alert(full):
            tm = re.search(r'ai36tk">([A-Z0-9.\-]+)<', full)
            if not tm:
                return full
            t = tm.group(1)
            z = self.zones.get(t)
            # Monthly-plan heading sync runs even without a zones.json
            # entry (VXUS/BND are MA200-anchored, no entry: 14/12 VXUS
            # kept $77,80 vs feed $77,42).
            if t in self.prices:
                _px, _pc = self.prices[t]
                full, _hc = re.subn(
                    r'(ai36tk">' + re.escape(t) +
                    r'</span> <b[^>]*>[^<]+</b>'
                    r' — )\$[\d.,]+ \([−+\-]?[\d.,]+% hôm nay[^)]*\)',
                    lambda mm: (mm.group(1) + money(_px) + " ("
                                + pct_vn(_pc) + " hôm nay)"),
                    full, count=1)
                if _hc:
                    self.report["price_components"] += 1
            if not z or not z.get("entry") or t not in self.prices:
                return full
            lo, hi = [float(x) for x in z["entry"][:2]]
            tg = targets_of(z)
            strip = f"Vùng mua {money(lo)}–{money(hi)}"
            if tg:
                strip += (f" · Bán {money(tg[0])}→{money(tg[1])}"
                          if len(tg) >= 2 else f" · Bán {money(tg[0])}")
            if z.get("cut"):
                strip += f" · Cắt đóng <{money(z['cut'])}"
            if z.get("book"):
                strip += f" ({z['book']})"
            full2, c = re.subn(
                r'(<span class="divhl"><b>).*?(</b></span>)',
                lambda mm: mm.group(1) + strip + mm.group(2),
                full, count=1, flags=re.S)
            if c:
                self.report["zone_components"] += 1
                full = full2
            # Yield pill / LTCO yield from stated DPS.
            px = self.prices[t][0]
            dm = re.search(r'Cổ tức \$([\d.,]+)/năm', full)
            if dm:
                dps = parse_num(dm.group(1))
                if dps:
                    y = dps / px * 100
                    full = re.sub(
                        r'(Cổ tức \$[\d.,]+/năm · lợi tức )[\d.,]+%',
                        lambda mm: mm.group(1) +
                        f"{y:.2f}".replace(".", ",") + "%", full, count=1)
                    full = re.sub(
                        r'(<div class="yldpill">🏦 Lợi suất theo giá '
                        r'hiện tại: )[\d.,]+%(</div>)',
                        lambda mm: mm.group(1) +
                        f"{y:.2f}".replace(".", ",") + "%" + mm.group(2),
                        full, count=1)
            return full
        html = self._map_alerts(html, "sec-dividend", div_alert)
        return html

    def _map_alerts(self, html, sid, fn):
        def seg_fn(seg):
            out, i = [], 0
            pat = re.compile(r'<div class="alert[^"]*"[^>]*>')
            while True:
                m = pat.search(seg, i)
                if not m:
                    out.append(seg[i:])
                    break
                end = balanced_end(seg, m.start(), "div")
                if end is None:
                    out.append(seg[i:])
                    break
                out.append(seg[i:m.start()])
                out.append(fn(seg[m.start():end]))
                i = end
            return "".join(out)
        return replace_section(html, sid, seg_fn)

    def sync_zone_frames(self, html):
        """Generic current zone frames in prose/alerts.

        Only frames that name the ticker immediately before the frame or
        are inside an alert whose achip identifies the ticker.  Historical
        dated notes (``07/12: đóng …``) are left alone because the frame
        must start with Vùng/Vào and contain Bán/Target/Cắt.
        """
        # Alert-scoped frames.
        def alert_fn(full):
            tm = re.search(r'data-(?:achip|ticker)="([A-Z0-9.\-]+)"', full)
            if not tm:
                tm = re.search(r'class="cn-tk">([A-Z0-9.\-]+)</span>', full)
            if not tm:
                return full
            t = tm.group(1)
            z = self.zones.get(t)
            if not z or not z.get("entry"):
                return full
            lo, hi = [float(x) for x in z["entry"][:2]]
            tg = targets_of(z)
            frame = f"Vùng mua {money(lo)}–{money(hi)}"
            if tg:
                frame += (f" · Bán {money(tg[0])} · Target " +
                          (f"{money(tg[0])}→{money(tg[1])}"
                           if len(tg) >= 2 else money(tg[0])))
            if z.get("cut"):
                frame += f" · Cắt <{money(z['cut'])}"
            # cn-hdr-l2 / gemnote / prose frame (not pills/chips, already
            # rebuilt; those contain the same text but replacing the
            # first prose occurrence is harmless/idempotent).
            pat = re.compile(
                r'(?:Vùng mua|Vùng|Vào)\s*\$[\d.,]+[–\-]\$?[\d.,]+'
                r'(?:\s*[•·]\s*Bán\s*\$[\d.,]+)?'
                r'(?:\s*[•·]\s*Target\s*\$[\d.,]+(?:→\$?[\d.,]+)?)?'
                r'(?:\s*[•·]\s*(?:<span class="cut">)?Cắt'
                r'(?:\s*đóng)?\s*(?:&lt;|<)?\$[\d.,]+(?:</span>)?)?')
            # Skip occurrences inside zchip/zonepills by masking them.
            masks = []
            masked = full
            for cls in ("zchip", "zonepills", "levcomp", "levveh",
                        "cn-veh", "cn-pills", "gembar", "gemdist",
                        "pb-road", "cn-bar", "cn-dist"):
                spans = []
                # Exact class token only: ``gembar`` must not match the
                # nested ``gembar-track``/``gembar-seg`` divs, otherwise
                # overlapping mask spans corrupt the placeholder splice.
                for mm in re.finditer(r'<div class="' + cls +
                                      r'(?: [^"]*)?"[^>]*>', masked):
                    e = balanced_end(masked, mm.start(), "div")
                    if e:
                        spans.append((mm.start(), e))
                # Drop spans nested inside an earlier span of this class.
                spans = [(s0, s1) for s0, s1 in spans
                          if not any(a <= s0 and s1 <= b and (a, b) !=
                                     (s0, s1) for a, b in spans)]
                for s0, s1 in reversed(spans):
                    masks.append(masked[s0:s1])
                    masked = (masked[:s0] + f"\x01{len(masks)-1}\x02" +
                              masked[s1:])
            masked2, c = pat.subn(frame, masked)
            if c:
                self.report["zone_components"] += c
            # Reverse order: a later mask may contain an earlier
            # placeholder (nested components), so unwrap outside-in.
            for idx in range(len(masks) - 1, -1, -1):
                masked2 = masked2.replace(f"\x01{idx}\x02", masks[idx])
            return masked2
        for sid, _st, _en in section_spans(html):
            if sid in ("sec-news", "sec-crypto", "sec-chinam"):
                continue
            html = self._map_alerts(html, sid, alert_fn)
        return html

    def sync_bars(self, html):
        """Rebuild gembar+gemdist in alerts/levhot rows with known ticker."""
        def rebuild(full, t):
            z = self.zones.get(t)
            if not z or not z.get("entry") or t not in self.prices:
                # Vehicle bar in leverage pair: scaled zone.
                _base, z = self.vehicle_zone(t)
                if not z:
                    return full
            bar = pos_bar_html(z, self.prices[t][0], self.prices[t][1])
            if not bar:
                return full
            # Remove existing gembar then gemdist (balanced).
            for cls in ("gembar", "gemdist"):
                while True:
                    mm = re.search(r'<div class="' + cls + r'"[^>]*>', full)
                    if not mm:
                        break
                    e = balanced_end(full, mm.start(), "div")
                    if e is None:
                        break
                    full = full[:mm.start()] + full[e:]
            # Insert before gemvol / blkfoot / closing alert div.
            anchor = None
            for pat in (r'<div class="gemvol">', r'<span class="t blkfoot">',
                        r'<span class="t">Giá trực tiếp'):
                mm = re.search(pat, full)
                if mm:
                    anchor = mm.start()
                    break
            if anchor is None:
                anchor = len(full) - len("</div>") if full.endswith(
                    "</div>") else len(full)
            return full[:anchor] + bar + full[anchor:]

        def alert_fn(full):
            tm = re.search(r'data-(?:achip|ticker)="([A-Z0-9.\-]+)"', full)
            if not tm:
                # Dividend / ltalloc alert: ai36tk or <b>T</b> heading.
                tm = re.search(r'ai36tk">([A-Z0-9.\-]+)<', full)
            if not tm:
                return full
            if 'class="gembar"' not in full:
                return full
            return rebuild(full, tm.group(1))
        for sid, _st, _en in section_spans(html):
            if sid in ("sec-news", "sec-crypto", "sec-club", "sec-boom", "sec-loto"):
                continue
            html = self._map_alerts(html, sid, alert_fn)
        # Leverage pair vehicle bars live inside levveh, keyed by the
        # vehicle pill ticker; levhot rows keyed by first name chip.
        def levhot_fn(seg):
            out, i = [], 0
            pat = re.compile(r'<div class="levhot-row">')
            while True:
                m = pat.search(seg, i)
                if not m:
                    out.append(seg[i:])
                    break
                end = balanced_end(seg, m.start(), "div")
                if end is None:
                    out.append(seg[i:])
                    break
                blk = seg[m.start():end]
                tm = re.search(r'font-size:15\.5px">([A-Z0-9.\-]+)</span>',
                               blk)
                if tm and 'class="gembar"' in blk:
                    blk = rebuild(blk, tm.group(1))
                out.append(seg[i:m.start()])
                out.append(blk)
                i = end
            return "".join(out)
        html = replace_section(html, "sec-leverage", levhot_fn)
        return html

    def sync_cn_blocks(self, html):
        """Boom/Club cn blocks: base price, zone line, day/close pills.

        Club night/AH price (🌙 Giá đêm + tick) is preserved; the regular
        close/day fields are synced.  Boom header price is current.
        """
        out, i = [], 0
        pat = re.compile(r'<div class="alert[^"]*" data-ticker="'
                         r'([A-Z0-9.\-]+)"[^>]*>')
        while True:
            m = pat.search(html, i)
            if not m:
                out.append(html[i:])
                break
            end = balanced_end(html, m.start(), "div")
            if end is None:
                out.append(html[i:])
                break
            t = m.group(1)
            blk = html[m.start():end]
            sid = section_at(html, m.start())
            if t in self.prices and t not in self.excluded:
                px, pc = self.prices[t]
                z = self.zones.get(t)
                if sid in ("sec-boom", "sec-loto"):
                    blk = re.sub(
                        r'(<span class="cn-tk">' + re.escape(t) +
                        r'</span>[^<]*· Giá <b>)\$[\d.,]+(</b>)',
                        lambda mm: mm.group(1) + money(px) + mm.group(2),
                        blk, count=1)
                    blk = re.sub(
                        r'(<span class="cn-pct cn-(?:up|dn)">)'
                        r'[−+\-]?\s*[\d.,]+%(</span>)',
                        lambda mm: mm.group(1) + pct1_vn(pc) + mm.group(2),
                        blk, count=1)
                    if sid == "sec-loto":
                        # 🎰 pill card under the cn header kept build-day
                        # price (15/12: ANT pill $121,64 vs close $129,22,
                        # KMTS $27,20 vs $24,54 in-zone). Sync it too.
                        blk = re.sub(
                            r'(💲 Giá )\$[\d.,]+(</span>)',
                            lambda mm: mm.group(1) + money(px) +
                            mm.group(2), blk, count=1)
                        # Vehicle line "ANTO $26,42 (+9,6% đóng 11/12)"
                        # fossilised at build day; follow the quote book.
                        def _veh_rep(mm):
                            vt = mm.group(1)
                            if vt not in self.prices:
                                return mm.group(0)
                            vpx, vpc = self.prices[vt]
                            return (f"{vt} {money(vpx)} "
                                    f"({pct1_vn(vpc)} đóng "
                                    f"{self.now.strftime('%d/%m')})")
                        blk = re.sub(
                            r'\b([A-Z]{2,6}) \$[\d.,]+ '
                            r'\([+−\-][\d.,]+% đóng \d{1,2}/\d{1,2}\)',
                            _veh_rep, blk)
                    # LOTO state label follows the synced price (14/12:
                    # PRAX closed $363,10 inside $355–370 but label kept
                    # "TRÊN VÙNG MUA" from build day; cook labels likewise).
                    if sid == "sec-loto" and z and z.get("entry"):
                        _lo, _hi = [float(x) for x in z["entry"][:2]]
                        _cut = float(z["cut"]) if z.get("cut") else None
                        if _cut is not None and px < _cut:
                            _state = "🔴 DƯỚI CẮT"
                        elif _lo <= px <= _hi:
                            _state = "🟢 TRONG VÙNG MUA"
                        elif px < _lo:
                            _state = "🔵 DƯỚI VÙNG MUA"
                        else:
                            _state = "⚪ TRÊN VÙNG MUA — chờ chỉnh về"
                        blk = re.sub(
                            r'(</span> · )(?:🟢 TRONG VÙNG MUA|'
                            r'🔵 DƯỚI VÙNG MUA|🔴 DƯỚI CẮT|'
                            r'⚪ TRÊN VÙNG MUA — chờ chỉnh về)',
                            lambda mm: mm.group(1) + _state,
                            blk, count=1)
                if sid == "sec-club":
                    # Day/close fields only; night price untouched.
                    blk = re.sub(r'(Đóng )\$[\d.,]+',
                                 lambda mm: mm.group(1) + money(px), blk)
                    blk = re.sub(r'(💲 Ngày )\$[\d.,]+',
                                 lambda mm: mm.group(1) + money(px), blk)
                    blk = re.sub(r'(💲 Đóng )\$[\d.,]+',
                                 lambda mm: mm.group(1) + money(px), blk)
                if z and z.get("entry"):
                    lo, hi = [float(x) for x in z["entry"][:2]]
                    tg = targets_of(z)
                    line = f"Vùng mua {money(lo)}–{money(hi)}"
                    if tg:
                        line += (f" · Bán {money(tg[0])} · Target " +
                                 (f"{money(tg[0])}→{money(tg[1])}"
                                  if len(tg) >= 2 else money(tg[0])))
                    if z.get("cut"):
                        line += f" · Cắt &lt;{money(z['cut'])}"
                    if z.get("book"):
                        line += f" · {z['book']}"
                    blk = re.sub(
                        r'(<div class="cn-hdr-l2">)(?:Đóng \$[\d.,]+ · )?'
                        r'Vùng mua \$[\d.,]+[–\-]\$?[\d.,]+[^<]*(</div>)',
                        lambda mm: (mm.group(1) +
                                    (f"Đóng {money(px)} · "
                                     if sid == "sec-club" else "") +
                                    line + mm.group(2)),
                        blk, count=1)
                    # cn pills zone/sell/target/cut (Club).
                    blk = re.sub(
                        r'(<span class="cn-pill cn-pill-zone">🎯 Vùng mua )'
                        r'\$[\d.,]+[–\-]\$?[\d.,]+(</span>)',
                        lambda mm: (mm.group(1) + money(lo) + "–" +
                                    money(hi) + mm.group(2)), blk)
                    if tg:
                        blk = re.sub(
                            r'(<span class="cn-pill cn-pill-sell">🔴 Bán )'
                            r'\$[\d.,]+(</span>)',
                            lambda mm: mm.group(1) + money(tg[0]) +
                            mm.group(2), blk)
                        blk = re.sub(
                            r'(<span class="cn-pill cn-pill-tgt">🏁 Target )'
                            r'\$[\d.,]+(?:→\$?[\d.,]+)?(</span>)',
                            lambda mm: (mm.group(1) + money(tg[0]) +
                                        (f"→{money(tg[1])}"
                                         if len(tg) >= 2 else "") +
                                        mm.group(2)), blk)
                    if z.get("cut"):
                        blk = re.sub(
                            r'(<span class="cn-pill cn-pill-cut">⛔ Cắt '
                            r'(?:&lt;|<))\$[\d.,]+(</span>)',
                            lambda mm: mm.group(1) + money(z["cut"]) +
                            mm.group(2), blk)
                    self.report["zone_components"] += 1
                self.report["price_components"] += 1
            out.append(html[i:m.start()])
            out.append(blk)
            i = end
        return "".join(out)

    def sync_prose_current(self, html):
        """Clearly-current prose price patterns.

        * ``<b>T</b> · Sổ N · STATE · $X (±% hôm nay, HH:MM PT)``
        * ``Giá hiện tại $X (±% hôm nay) · cập nhật HH:MM PT`` in an
          earnings alert (ticker from tk/achip)
        * shark-rank lines ``N. T $X (±%) · …`` and featured shark
          ``<span>T</span> <b>$X</b> (±%)`` — these are presented as the
          current accumulation board, so price/pct follow the quote book;
          signal trigger/cut levels are NOT zone levels and stay.
        * leverage hot row head ``T $X (±%) · XE: V $Y (±%)``
        * dash prices ``<b>T</b> — $X (±%)`` (ltalloc/lt9/etf)
        Premarket/AH/tick-labelled snapshots are not matched here.
        """
        now_s = self.now.strftime("%H:%M PT")

        def prose_rep(m):
            t = m.group(1)
            if t not in self.prices:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return (f"<b>{t}</b>{m.group(2)}{money(px)} "
                    f"({pct1_vn(pc)} hôm nay, {now_s})")
        html = re.sub(
            r'<b>([A-Z0-9.\-]+)</b>( · Sổ \d · [^<·]+ · )'
            r'\$[\d.,]+ \([−+\-]?\s*[\d.,]+% hôm nay, \d{1,2}:\d{2} PT\)',
            prose_rep, html)
        # Prose head still carrying yesterday's premarket snapshot next
        # to the current chip (HOOD swing / CIFR topfocus 12/12):
        # refresh to the quote book instead of leaving a second,
        # conflicting visible price.
        def premarket_rep(m):
            t = m.group(1)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return (f"<b>{t}</b>{m.group(2)}{money(px)} "
                    f"({pct1_vn(pc)} hôm nay, {now_s})")
        html = re.sub(
            r'<b>([A-Z0-9.\-]+)</b>( · [^<·]+ · )'
            r'\$[\d.,]+ \([−+\-]?\s*[\d.,]+% premarket[^)]*\)',
            premarket_rep, html)
        html = re.sub(
            r'(?<![A-Z0-9.\-])([A-Z0-9.\-]+)( · )'
            r'\$[\d.,]+ \([−+\-]?\s*[\d.,]+% premarket[^)]*\)',
            lambda m: (m.group(0) if m.group(1) not in self.prices
                       or m.group(1) in self.excluded else
                       f"{m.group(1)}{m.group(2)}"
                       f"{money(self.prices[m.group(1)][0])} "
                       f"({pct1_vn(self.prices[m.group(1)][1])} "
                       f"hôm nay, {now_s})"),
            html)

        def rank_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return f"{m.group(1)}{t} ${px:,.2f} ({pc:+.1f}%)"
        html = re.sub(
            r'(\d+\.\s*)([A-Z0-9.\-]+) \$[\d.,]+ '
            r'\([−+\-]?\s*[\d.,]+%\)', rank_rep, html)
        # Shark-rank rendered form: ``16. <b>UAL</b> $103.74 (+2.7%)``.
        def srk_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return f"{m.group(1)}<b>{t}</b> ${px:,.2f} ({pc:+.1f}%)"
        html = re.sub(
            r'(\d+\.\s*)<b>([A-Z0-9.\-]+)</b> \$[\d.,]+ '
            r'\([−+\-]?\s*[\d.,]+%\)', srk_rep, html)
        # Swing/special prose head: ``<b>UAL</b> · Giá $107.60``.
        def bold_gia_rep(m):
            t = m.group(1)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            self.report["price_components"] += 1
            return f"<b>{t}</b> · Giá {money(self.prices[t][0])}"
        html = re.sub(
            r'<b>([A-Z0-9.\-]+)</b> · Giá \$[\d.,]+', bold_gia_rep, html)

        def feat_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return (f'{m.group(1)}{t}</span> '
                    f'<b style="font-size:1.15em">${px:,.2f}</b> '
                    f'({pc:+.1f}%)')
        html = re.sub(
            r'(<span style="background:linear-gradient\(180deg,#ffe066,'
            r'#f5c518\);color:#111;font-weight:900;padding:1px 8px;'
            r'border-radius:5px;font-size:1\.12em">)([A-Z0-9.\-]+)</span> '
            r'<b style="font-size:1\.15em">\$[\d.,]+</b> '
            r'\([−+\-]?\s*[\d.,]+%\)', feat_rep, html)

        def dash_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return (f"{m.group(1)}{money2(px)} ({pct_vn(pc)})")
        html = re.sub(
            r'(<b>([A-Z0-9.\-]+)</b>\s*—\s*)\$[\d.,]+ '
            r'\([−+\-]?\s*[\d.,]+%\)', dash_rep, html)
        # Leverage no-zone zchip head (15/12: SHOP $165,97 snapshot
        # 06:27 vs close $168,52 — no data-achip, never synced).
        def lev_noveh_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            self.report["price_components"] += 1
            return m.group(1) + money(self.prices[t][0])
        html = re.sub(
            r'(<div class="zchip zchip-n">([A-Z0-9.\-]+)'
            r'<span class="levsrc">[^<]*</span> · [^<]+· Giá )\$[\d.,]+',
            lev_noveh_rep, html)
        # Boom/club vehicle "(giá bảng)" line (15/12: CSCL $57,36 vs
        # close $56,12, PANG/SPCH/RKLX/RTXG likewise).
        def cn_veh_rep(m):
            t = m.group(2)
            if t not in self.prices or t in self.excluded:
                return m.group(0)
            self.report["price_components"] += 1
            return m.group(1) + money(self.prices[t][0]) + m.group(3)
        html = re.sub(
            r'(<span class="cn-veh-tk">([A-Z0-9.\-]+)</span> '
            r'<span class="cn-veh-tk">)\$[\d.,]+'
            r'(</span> <span class="cn-tick">\(giá bảng\))',
            cn_veh_rep, html)
        # ai36tk dash head state label (15/12: VTV $212,48 in zone
        # $205–$215 labelled TRÊN VÙNG; FWMMX likewise, AVMC below cut
        # labelled DƯỚI VÙNG). Price syncs elsewhere; label must follow.
        def dash_state_rep(m):
            t = m.group(2)
            z = self.zones.get(t)
            if t not in self.prices or not z or not z.get("entry"):
                return m.group(0)
            px = self.prices[t][0]
            lo, hi = [float(x) for x in z["entry"][:2]]
            cut = float(z["cut"]) if z.get("cut") else None
            tg = targets_of(z)
            if cut is not None and px < cut:
                label = f"🔴 GÃY CẮT — dưới cắt {money(cut)}"
            elif lo <= px <= hi:
                label = "🟢 TRONG VÙNG — trong vùng gom"
            elif px < lo:
                label = (f"🔵 DƯỚI VÙNG — dưới vùng gom "
                         f"{money(lo)}–{money(hi)}")
            else:
                label = "🟡 TRÊN VÙNG — trên vùng gom"
                if tg:
                    label += f", chưa tới bán {money(tg[0])}"
            self.report["price_components"] += 1
            return m.group(1) + label
        html = re.sub(
            r'(<span class="ai36tk">([A-Z0-9.\-]+)</span> — '
            r'\$[\d.,]+ · [^<·]+· )'
            r'(?:🟢|🟡|🔵|🔴|⚪) (?:TRÊN VÙNG|TRONG VÙNG|DƯỚI VÙNG|'
            r'GÃY CẮT) — [^<]+',
            dash_state_rep, html)
        # ltalloc heading with contribution div between name and price:
        # <b>SGOV</b><div class="ltaplan">💰 Góp tháng: $50</div> — $100,49 (+0,02%)
        def ltaplan_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return f"{m.group(1)}{money2(px)} ({pct_vn(pc)})"
        html = re.sub(
            r'(<b>([A-Z0-9.\-]+)</b>(?:<div class="ltaplan">.*?</div>)?'
            r'\s*—\s*)\$[\d.,]+ \([−+\-]?\s*[\d.,]+%\)',
            ltaplan_rep, html, flags=re.S)
        # Leverage hot row head + vehicle prices (name chips, no data-px).
        def hot_rep(m):
            t = m.group(2)
            if t not in self.prices:
                return m.group(0)
            px, pc = self.prices[t]
            self.report["price_components"] += 1
            return f"{m.group(1)}{money(px)} ({pct_vn(pc)})"
        html = re.sub(
            r'(font-size:15\.5px">([A-Z0-9.\-]+)</span> )'
            r'\$[\d.,]+ \([−+\-]?\s*[\d.,]+%\)', hot_rep, html)
        # Earnings Giá hiện tại, alert-scoped.
        def earn_fn(full):
            tm = (re.search(r'data-achip="([A-Z0-9.\-]+)"', full) or
                  re.search(r"<span class='tk'>([A-Z0-9.\-]+)</span>", full) or
                  re.search(r'<span class="tk">([A-Z0-9.\-]+)</span>', full))
            if not tm or tm.group(1) not in self.prices:
                return full
            px, pc = self.prices[tm.group(1)]
            full2, c = re.subn(
                r'(Giá hiện tại )\$[\d.,]+(</b>)? '
                r'\([−+\-]?\s*[\d.,]+% hôm nay\) · cập nhật '
                r'\d{1,2}:\d{2} PT(?: \d{1,2}/\d{1,2})?',
                lambda mm: (mm.group(1) + f"${px:,.2f}" +
                            (mm.group(2) or "") +
                            f" ({pc:+.1f}% hôm nay) · cập nhật {now_s}"),
                full)
            if c:
                self.report["price_components"] += c
            return full2
        html = self._map_alerts(html, "sec-tinhhoa", earn_fn)
        return html

    def sync_client_js(self, html):
        # Poller + WebSocket: Giá <b>$…</b> and Giá $… both.
        old1 = r"replace(/(Giá )\\$[\\d.,]+/,function(m,g){return g+fmtP(d[0]);})"
        new1 = (r"replace(/(Giá )(?:<b[^>]*>)?\\$[\\d.,]+(<\/b>)?/,"
                r"function(m,g,c){return g+(c?'<b style=\"font-size:1.3em;"
                r"font-weight:900\">':'')+fmtP(d[0])+(c?'</b>':'');})")
        c = html.count(old1)
        if c:
            html = html.replace(old1, new1)
            self.report["client_js_fixed"] += c
        old2 = r"replace(/(Giá )\$[\d.,]+/,function(m,g){return g+fmtP(d.price);})"
        new2 = (r"replace(/(Giá )(?:<b[^>]*>)?\$[\d.,]+(<\/b>)?/,"
                r"function(m,g,c){return g+(c?'<b style=\"font-size:1.3em;"
                r"font-weight:900\">':'')+fmtP(d.price)+(c?'</b>':'');})")
        c = html.count(old2)
        if c:
            html = html.replace(old2, new2)
            self.report["client_js_fixed"] += c
        return html

    # ---------- home completeness ----------
    def ensure_home(self, html):
        for t, z in sorted(self.zones.items()):
            if t in self.excluded or not isinstance(z, dict):
                continue
            if not z.get("entry") or t not in self.prices:
                continue
            px, pc = self.prices[t]
            if zone_state(z, px) != "IN" or zone_paused(z):
                continue
            sid = BOOK_SEC.get(z.get("book", ""))
            if not sid:
                continue
            seg = None
            for name, st, en in section_spans(html):
                if name == sid:
                    seg = html[st:en]
                    break
            if seg is None:
                continue
            if re.search(r'data-(?:achip|ticker)="' + re.escape(t) + r'"'
                         r'|<b>' + re.escape(t) + r'</b>'
                         r'|ai36tk"[^>]*>(?:👑 )?' + re.escape(t) + r'<',
                         seg):
                continue
            cls, txt = chip_text(t, px, z)
            veh = self.comp.get(t)
            veh_html = ""
            if veh and veh in self.prices:
                vpx, vpc = self.prices[veh]
                ratio = vpx / px if px else 0
                vz = scaled_zone(z, ratio)
                vz_txt = ""
                if vz:
                    tg = targets_of(vz)
                    vz_txt = (f' · Vùng dịch {money(vz["entry"][0])}–'
                              f'{money(vz["entry"][1])}')
                    if tg:
                        vz_txt += (f' · Chốt {money(tg[0])}' +
                                   (f'→{money(tg[1])}'
                                    if len(tg) >= 2 else ''))
                    if vz.get("cut"):
                        vz_txt += f' · Cắt xe ≈ <{money(vz["cut"])}'
                veh_html = (
                    f'<div class="levcomp"><span class="baseflash" '
                    f'style="background:linear-gradient(180deg,#ffe066,'
                    f'#f5c518);color:#111;font-weight:900;padding:1px 7px;'
                    f'border-radius:5px">{t}</span> ↳ XE X2 · SỔ 3 CHỈ '
                    f'DAYTRADE: <span style="background:#7dd3fc;'
                    f'color:#131313;font-weight:900;padding:1px 7px;'
                    f'border-radius:5px"><span data-px="{veh}" '
                    f'style="font-size:1.22em">{veh} {money(vpx)}</span>'
                    f'</span> <span data-pct="{veh}">({pct_vn(vpc)})'
                    f'</span>{vz_txt}</div>')
            else:
                veh_html = '<div class="noveh">↳ Không có xe 2x</div>'
            block = (
                f'<div class="alert gemblock"><div class="zchip {cls}" '
                f'data-achip="{t}">{txt}</div>'
                + pills_html(t, px, z) + veh_html
                + pos_bar_html(z, px, pc)
                + f'<div class="gemnote">{z.get("book", "")} · '
                  f'🟢 TRONG VÙNG · {money(px)} ({pct_vn(pc)} hôm nay) · '
                  'khối tự tạo bởi chốt cuối vì mã trong vùng mà mục nhà '
                  'thiếu khối.</div>'
                + f'<br><span class="t blkfoot">Giá trực tiếp • cập nhật '
                  f'{self.now.strftime("%H:%M PT %d/%m")}</span></div>')

            def insert(seg2, block=block):
                # After secdef/secsummary if present, else after </h2>.
                anchors = [seg2.find('class="secsummary"'),
                           seg2.find('class="alert secdef"')]
                pos = None
                for a in anchors:
                    if a >= 0:
                        e = balanced_end(seg2, seg2.rfind('<div', 0, a),
                                         "div")
                        if e:
                            pos = e
                if pos is None:
                    j = seg2.find("</h2>")
                    pos = j + 5 if j >= 0 else len(seg2)
                return seg2[:pos] + block + seg2[pos:]
            html = replace_section(html, sid, insert)
            self.report["home_created"].append(t)
        return html

    def remove_asia_strip(self, html):
        """Remove the Asia/futures strip entirely (Tom 12/12: hide it,
        even the compact line). Idempotent; strips the 8-cell form, the
        compact 🌏 Á line, the trailing asiaWhen div and the painter JS.
        asia_watch may keep running in the background; nothing renders."""
        while 'id="asiaStrip"' in html:
            idx = html.find('id="asiaStrip"')
            start = html.rfind('<div', 0, idx)
            end = balanced_end(html, start, "div") if start >= 0 else None
            if not end:
                break
            tail = html[end:end + 400]
            m = re.match(r'\s*<div id="asiaWhen"[^>]*>.*?</div>',
                         tail, flags=re.S)
            if m:
                end += m.end()
            html = html[:start] + html[end:]
            self.report["asia_removed"] = True
        pat = re.compile(
            r'<script>\s*/\* 🌏 Á CHÂU \+ FUTURES.*?'
            r'setInterval\(fetchAsia,60000\);\s*\}\)\(\);\s*</script>',
            re.S)
        html, n = pat.subn("", html)
        if n:
            self.report["asia_removed"] = True
        # Leftover CSS rule for the removed strip.
        html = html.replace("#asiaStrip.asialine{margin:0 0 4px!important}\n", "")
        return html

    # Back-compat alias: older callers/tests used the compact name.
    compact_asia_strip = remove_asia_strip

    def apply(self, html):
        html = self.remove_excluded(html)
        html = self.clean_dayplan(html)
        html = self.clean_sec_plan(html)
        html = self.sync_live_section(html)
        html = self.ensure_home(html)
        html = self.sync_data_px(html)
        html = self.sync_chips(html)
        html = self.sync_pills(html)
        html = self.sync_vehicle_lines(html)
        html = self.sync_tables(html)
        html = self.sync_ai36_and_dividend(html)
        html = self.sync_cn_blocks(html)
        html = self.sync_zone_frames(html)
        html = self.sync_bars(html)
        html = self.sync_prose_current(html)
        html = self.remove_asia_strip(html)
        html = self.sync_client_js(html)
        # A second excluded sweep in case a sync pass rebuilt a block
        # from a surviving fragment.
        html = self.remove_excluded(html)
        # 📖 CHỈ NAM (Tom 12/12): bài chia sẻ marker-owned, gắn lại
        # nguyên vẹn ở chốt cuối + nút nav sau LOTO. Fail-open.
        try:
            from chinam_build import ensure_chinam
            html = ensure_chinam(html)
            self.report["chinam"] = True
        except Exception:
            pass
        # 🎰 LOTO + 🚀 ĐANG NẤU (Tom 12/12): mục bị writer khác xóa
        # mất hoặc mất nhóm ĐANG NẤU thì dựng lại ở chốt cuối. Fail-open.
        try:
            from loto_build import ensure_loto
            html = ensure_loto(html)
            self.report["loto"] = True
        except Exception:
            pass
        return html, self.report


def apply_final_gate(html, prices=None, zones=None, excluded=None,
                     now=None):
    return FinalGate(prices, zones, excluded, now).apply(html)


if __name__ == "__main__":
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE,
                                                             "index.html")
    html = open(src, encoding="utf-8").read()
    out, rep = apply_final_gate(html)
    print(json.dumps(rep, ensure_ascii=False))
    print(f"divs {out.count('<div')}/{out.count('</div>')} "
          f"len {len(html)}->{len(out)}")
