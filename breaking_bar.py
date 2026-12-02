#!/usr/bin/env python3
"""🚨 ĐÈN ĐỎ TIN NÓNG — render thanh tín hiệu vào đầu bảng Live.

Nguồn sự thật: breaking_state.json (cùng thư mục) — SCHEMA MỚI (29/10):
  {"stories": [ {active, level (1=đỏ chớp / 2=cam), headline, detail,
                 source, ts_pt, ts_iso (ISO, để sắp xếp mới->cũ),
                 expires_pt (ISO có offset), marker_id}, ... ]}
Tối đa 5 story HIỂN THỊ đồng thời (top 5); story hạng 6+ KHÔNG mất —
xếp HÀNG CHỜ và tự lên thay khi story trên hết hạn/hạ (19:30 29/10).
Schema CŨ (đơn tin: {active, headline, ...}) vẫn đọc được — tự hiểu như
danh sách 1 phần tử và di trú sang schema mới khi lưu.

1 công tắc (state) -> 3 bề mặt cùng bật/tắt theo DANH SÁCH story còn
active + chưa hết hạn (hết hạn tính RIÊNG từng story):
  (1) Thanh trong .stickyhead, giữa 2 marker BREAKING-BAR-START/END:
      hiện story QUAN TRỌNG NHẤT (level 1 trước, cùng level lấy mới
      nhất) + dòng "+N tin nóng nữa ↓" (N = TỔNG đang sống − 1).
  (2) Banner phóng to trong #sec-news (BREAKING-NEWS-START/END):
      xếp chồng TOP 5 story, quan trọng nhất lên trên; story xếp hàng
      (hạng 6+) nằm trong 1 dòng gọn .bb-queue dưới các banner.
  (3) Huy hiệu <span id="newsHotBadge"> trong nút 📰 NEWS của .topnav:
      số = TỔNG SỐ story đang sống ("🔴 7"); 0 story -> rỗng (CSS ẩn).
Tập hiển thị (top 5) được TÍNH LẠI mỗi lượt render từ toàn bộ danh sách
đang sống — không có field trạng thái hiển thị riêng; story chỉ bị set
active=false khi HẾT HẠN hoặc bị BÁC BỎ, không bao giờ vì tràn hàng.
0 story -> render RỖNG cả 3 bề mặt. Story hết hạn tự bị đánh dấu
active=false trong state ở lượt chạy kế tiếp.
Idempotent: chạy lại với cùng state cho ra cùng nội dung cả 3 vùng.
Tự chữa: container/span/marker nào bị mất khỏi file (lượt ghi khác đè),
script tự chèn lại đúng vị trí (bar: sau .bn-row trước .topnav; banner:
sau <h2> của #sec-news; badge: sau span #newsCount trong nút NEWS).
CSS mở rộng (.bb-newsbanner/.bb-nb-*/.bb-hotbadge, đánh dấu /* bb-ext */
+ /* bb-multi */) được ensure_css() chèn 1 lần duy nhất vào <style>.

Sau khi render vào canonical + repo index.html: ghi qua
board_io.write_canon() — cổng ghi duy nhất (job single-writer 1/12;
flock + version guard, meta board-v == version.json là cặp nguyên tử)
rồi chạy deploy.py (api_first).
"""
import datetime
import html as htmlmod
import json
import os
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE, "breaking_state.json")
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/bang-market-live.html")
REPO_HTML = os.path.join(BASE, "index.html")
PT = ZoneInfo("America/Los_Angeles")

MAX_DISPLAY = 5  # trần HIỂN THỊ; đếm huy hiệu + hàng chờ = không giới hạn

START = "<!-- BREAKING-BAR-START -->"
END = "<!-- BREAKING-BAR-END -->"
REGION_RE = re.compile(
    r'<div id="breakingBar"(?: class="on")?>.*?' + END + r"</div>", re.S)
EMPTY_BLOCK = f'<div id="breakingBar">{START}{END}</div>'

NEWS_START = "<!-- BREAKING-NEWS-START -->"
NEWS_END = "<!-- BREAKING-NEWS-END -->"
NEWS_REGION_RE = re.compile(
    r'<div id="breakingNews"(?: class="on")?>.*?' + NEWS_END + r"</div>",
    re.S)
NEWS_EMPTY = f'<div id="breakingNews">{NEWS_START}{NEWS_END}</div>'

BADGE_RE = re.compile(
    r'<span id="newsHotBadge"(?: class="[^"]*")?>.*?</span>', re.S)
NEWSCOUNT_RE = re.compile(r'(<span id="newsCount" class="nbadge"></span>)')

CSS_MARK = "/* bb-ext */"
MULTI_MARK = "/* bb-multi */"
MULTI_CSS = (
    MULTI_MARK + "\n"
    "#breakingNews .bb-newsbanner{margin:0 0 6px}\n"
    "#breakingNews .bb-newsbanner:last-child{margin-bottom:0}\n"
)
QUEUE_MARK = "/* bb-queue */"
QUEUE_CSS = (
    QUEUE_MARK + "\n"
    ".bb-queue{font-size:12px;color:#fca5a5;opacity:.85;"
    "padding:2px 4px 0;line-height:1.4}\n"
)
# 18/11 (Tom báo thanh tin nóng che hết điện thoại): lưới an toàn KẸP
# DÒNG — thanh dính 1 dòng duy nhất (ellipsis), banner mục TIN LỚN
# tối đa 2 dòng. Kể cả headline trong state có phình lại (worker nối
# thêm diễn biến vào cùng story), layout cũng không bao giờ vỡ nữa.
CAP_MARK = "/* bb-cap */"
CAP_CSS = (
    CAP_MARK + "\n"
    "#breakingBar .bb-title{white-space:nowrap;overflow:hidden;"
    "text-overflow:ellipsis}\n"
    "#breakingNews .bb-nb-head{display:-webkit-box;-webkit-line-clamp:2;"
    "-webkit-box-orient:vertical;overflow:hidden}\n"
)
EXT_CSS = (
    CSS_MARK + "\n"
    "#breakingNews{display:none}\n"
    "#breakingNews.on{display:block;margin:2px 0 8px}\n"
    ".bb-newsbanner{border-radius:10px;padding:10px 12px;color:#fff}\n"
    ".bb-nl1{background:linear-gradient(90deg,#7f1d1d,#dc2626 55%,#991b1b);"
    "border:1px solid #ef4444;animation:bbPulse 1.6s ease-in-out infinite}\n"
    ".bb-nl2{background:linear-gradient(90deg,#7c2d12,#ea580c 55%,#9a3412);"
    "border:1px solid #f59e0b}\n"
    ".bb-nb-tag{display:inline-block;background:#fff;color:#b91c1c;"
    "font-size:12px;font-weight:900;border-radius:6px;padding:2px 8px;"
    "margin-right:8px;vertical-align:2px;letter-spacing:.3px}\n"
    ".bb-nl2 .bb-nb-tag{color:#c2410c}\n"
    ".bb-nb-head{font-size:17.5px;font-weight:800;line-height:1.35;"
    "color:#fff}\n"
    ".bb-hotbadge{display:inline-block;background:#dc2626;color:#fff;"
    "font-size:11px;font-weight:800;border-radius:10px;padding:1px 7px;"
    "margin-left:4px;animation:bbJump 1s ease-in-out infinite}\n"
    ".bb-hotbadge:empty{display:none}\n"
    "@keyframes bbJump{0%,100%{transform:scale(1) translateY(0);opacity:1}"
    "50%{transform:scale(1.35) translateY(-2px);opacity:.75}}\n"
    + MULTI_CSS
    + QUEUE_CSS
)

STORY_DEFAULTS = {"active": False, "level": 1, "headline": "", "detail": "",
                  "source": "", "ts_pt": "", "ts_iso": "",
                  "expires_pt": "", "marker_id": ""}


def now_pt():
    return datetime.datetime.now(PT)


def parse_iso(s):
    try:
        d = datetime.datetime.fromisoformat(str(s))
        if d.tzinfo is None:
            d = d.replace(tzinfo=PT)
        return d
    except Exception:
        return None


def norm_story(raw):
    st = dict(STORY_DEFAULTS)
    if isinstance(raw, dict):
        for k in STORY_DEFAULTS:
            if k in raw:
                st[k] = raw[k]
    try:
        st["level"] = 2 if int(st.get("level") or 1) == 2 else 1
    except Exception:
        st["level"] = 1
    st["active"] = bool(st.get("active"))
    return st


def load_state():
    """Đọc state -> luôn trả {"stories": [...]} (di trú schema cũ)."""
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if isinstance(raw.get("stories"), list):
                return {"stories": [norm_story(s) for s in raw["stories"]]}
            # Schema cũ (đơn tin): có field của 1 story ở cấp trên cùng
            if any(k in raw for k in ("headline", "marker_id", "active")):
                return {"stories": [norm_story(raw)]}
    except Exception as e:
        print(f"  ! breaking_state.json unreadable ({e}) -> treat as empty")
    return {"stories": []}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


def story_epoch(s):
    """Mốc thời gian để sắp xếp mới->cũ: ts_iso, fallback expires_pt."""
    for k in ("ts_iso", "expires_pt"):
        d = parse_iso(s.get(k))
        if d is not None:
            return d.timestamp()
    return 0.0


def story_sort_key(s):
    return (s.get("level", 1), -story_epoch(s))


def live_stories(st, now=None):
    """TOÀN BỘ story còn active + chưa hết hạn, đã sắp xếp (cấp 1
    trước, cùng cấp mới->cũ). KHÔNG cắt theo trần hiển thị — caller tự
    lấy top MAX_DISPLAY để trình bày; huy hiệu đếm toàn bộ danh sách này.

    Đồng thời đánh dấu active=False cho story vừa hết hạn (sửa tại chỗ
    trong st) và trả kèm cờ `changed` để caller lưu state. Đây là chỗ
    DUY NHẤT tự deactivate story (hết hạn); tràn hàng chờ KHÔNG bao giờ
    deactivate.
    """
    now = now or now_pt()
    changed = False
    live = []
    for s in st.get("stories", []):
        if not s.get("active"):
            continue
        exp = parse_iso(s.get("expires_pt"))
        if exp is not None and now > exp:
            s["active"] = False
            changed = True
            print(f"  ⏰ story expired ({s.get('marker_id')}) -> OFF")
            continue
        live.append(s)
    live.sort(key=story_sort_key)
    return live, changed


def esc(s):
    return htmlmod.escape(str(s or ""), quote=True)


def short_detail(s, limit=150):
    """Tóm tắt NGẮN cho thanh dính đầu bảng (Tom báo 29/10 21:42: detail
    đầy đủ dài >2.000 ký tự chiếm hết màn hình điện thoại, không vào được
    bảng). Thanh dính chỉ lấy phần tóm tắt GỐC — cắt tại mốc cập nhật
    'DIỄN BIẾN MỚI' đầu tiên — và chốt cứng ~150 ký tự. Chi tiết đầy đủ
    vẫn nguyên ở banner mục TIN LỚN."""
    s = str(s or "")
    for mark in (" · DIỄN BIẾN MỚI", " · Diễn biến mới", " · Cập nhật"):
        i = s.find(mark)
        if i != -1:
            s = s[:i]
    s = s.strip()
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0].rstrip(" ·,;—-")
    return cut + "…"


def latest_detail(s, limit=210):
    """Dòng DIỄN BIẾN MỚI NHẤT cho banner mục TIN LỚN (Tom báo 2/11 08:44:
    banner chỉ có headline nên diễn biến mới prepend vào detail không ai
    thấy — vd SAFU của BINANCE). Worker PREPEND segment mới lên đầu
    detail, các segment cách nhau bằng ' · liên quan:' + segment kế bắt
    đầu 'DIỄN BIẾN MỚI' → lấy segment đầu, cắt tại mốc sớm nhất, chốt
    ~210 ký tự."""
    s = str(s or "").strip()
    cut_at = len(s)
    for mark in (" · DIỄN BIẾN MỚI", " · Diễn biến mới", " · Cập nhật",
                 " · liên quan:"):
        i = s.find(mark)
        if i != -1:
            cut_at = min(cut_at, i)
    s = s[:cut_at].strip()
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0].rstrip(" ·,;—-")
    return cut + "…"


def render_block(live):
    """Khối <div id="breakingBar">: story quan trọng nhất, GỌN 1 DÒNG.
    `live` là TOÀN BỘ danh sách đang sống nên dòng "+N tin nóng nữa"
    đếm theo tổng (kể cả story đang xếp hàng chờ).
    18/11 (Tom báo: thanh tin nóng che hết điện thoại): headline của
    story FED-CPI-1011 dài 1.379 ký tự + source 3.245 ký tự, .bb-title
    KHÔNG giới hạn dòng nên thanh dính cao ~450px, chiếm ~85% màn hình
    điện thoại. Từ nay thanh dính CHỈ có headline rút gọn (~100 ký tự)
    + '+N tin nóng nữa ↓' trên 1 dòng duy nhất (CSS ellipsis làm lưới
    an toàn). Chi tiết đầy đủ + nguồn vẫn nguyên ở banner mục TIN LỚN.
    Nút ⭐ ĐẶC BIỆT gỡ khỏi thanh này (mục Đặc biệt đã ở đầu bảng)."""
    if not live:
        return EMPTY_BLOCK
    st = live[0]
    level = st.get("level", 1)
    tag = "🚨 TIN NÓNG" if level == 1 else "🟠 TIN LỚN"
    extra = ""
    if len(live) > 1:
        extra = f" · +{len(live) - 1} tin nóng nữa ↓"
    head = short_headline(f"{tag} · {st.get('headline')}", limit=100)
    full = f"{tag} · {st.get('headline')}"
    inner = (
        f'<a class="bb-bar bb-l{level}" href="muc.html?s=sec-news" '
        f'title="{esc(full)}">'
        f'<span class="bb-title">{esc(head)}{esc(extra)}</span>'
        f"</a>"
    )
    return f'<div id="breakingBar" class="on">{START}{inner}{END}</div>'


def apply_to(html_text, block):
    """Thay vùng bar trong 1 file HTML; tự chữa nếu container bị mất."""
    if REGION_RE.search(html_text):
        return REGION_RE.sub(lambda m: block, html_text, count=1), "replaced"
    # Self-heal: chèn lại sau dòng .bn-row (trước .topnav)
    m = re.search(r'<div class="bn-row">.*?</div>\n', html_text, re.S)
    if not m:
        return None, "BN-ROW NOT FOUND"
    return html_text[:m.end()] + block + "\n" + html_text[m.end():], "healed"


def short_headline(s, limit=60):
    """Rút gọn headline cho dòng hàng chờ."""
    s = str(s or "")
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def render_news_block(live):
    """Khối <div id="breakingNews">: top MAX_DISPLAY banner xếp chồng;
    story hạng MAX_DISPLAY+ (xếp hàng chờ) nằm trong 1 dòng gọn
    .bb-queue ở cuối, headline rút gọn cách nhau bằng " · "."""
    if not live:
        return NEWS_EMPTY
    parts = []
    for st in live[:MAX_DISPLAY]:
        level = st.get("level", 1)
        tag = "🔥 TIN NÓNG" if level == 1 else "🟠 TIN LỚN"
        sub = latest_detail(st.get("detail"))
        sub_html = (
            f'<span style="display:block;font-size:13px;opacity:.92;'
            f'margin-top:2px;line-height:1.45">{esc(sub)}</span>'
            if sub else ""
        )
        # 18/11: headline story cũng phình không giới hạn (FED-CPI-1011
        # 1.379 ký tự) -> banner mục TIN LỚN cao 15+ dòng/story. Chốt
        # ~160 ký tự + title đầy đủ khi nhấn giữ; CSS bb-cap kẹp 2 dòng.
        head = short_headline(st.get("headline"), limit=160)
        parts.append(
            f'<div class="bb-newsbanner bb-nl{level}">'
            f'<span class="bb-nb-tag">{tag}</span>'
            f'<span class="bb-nb-head" title="{esc(st.get("headline"))}">'
            f"{esc(head)}</span>"
            f"{sub_html}"
            f"</div>"
        )
    queued = live[MAX_DISPLAY:]
    if queued:
        heads = " · ".join(short_headline(s.get("headline"))
                            for s in queued)
        parts.append(
            f'<div class="bb-queue">＋ còn {len(queued)} tin đang chờ: '
            f"{esc(heads)}</div>"
        )
    inner = "".join(parts)
    return (f'<div id="breakingNews" class="on">{NEWS_START}{inner}'
            f"{NEWS_END}</div>")


def render_badge(live):
    """Span #newsHotBadge: số = TỔNG số story đang sống, kể cả story
    đang xếp hàng chờ chưa hiển thị (rỗng khi 0 -> CSS ẩn)."""
    if live:
        return (f'<span id="newsHotBadge" class="bb-hotbadge">'
                f'🔴 {len(live)}</span>')
    return '<span id="newsHotBadge" class="bb-hotbadge"></span>'


def apply_news(html_text, block):
    """Thay vùng banner trong #sec-news; tự chữa nếu container bị mất."""
    if NEWS_REGION_RE.search(html_text):
        return (NEWS_REGION_RE.sub(lambda m: block, html_text, count=1),
                "replaced")
    # Self-heal: chèn ngay sau <h2> đầu tiên của section #sec-news
    sec = html_text.find('id="sec-news"')
    if sec < 0:
        return None, "SEC-NEWS NOT FOUND"
    m = re.search(r"<h2>.*?</h2>\n", html_text[sec:], re.S)
    if not m:
        return None, "SEC-NEWS H2 NOT FOUND"
    pos = sec + m.end()
    return html_text[:pos] + block + "\n" + html_text[pos:], "healed"


def apply_badge(html_text, badge):
    """Thay span #newsHotBadge trong nút NEWS; tự chữa nếu span bị mất."""
    if BADGE_RE.search(html_text):
        return BADGE_RE.sub(lambda m: badge, html_text, count=1), "replaced"
    # Self-heal: chèn ngay sau span #newsCount (vẫn nằm trong nút NEWS)
    if NEWSCOUNT_RE.search(html_text):
        return (NEWSCOUNT_RE.sub(lambda m: m.group(1) + badge, html_text,
                                  count=1), "healed")
    return None, "NEWSCOUNT SPAN NOT FOUND"


def ensure_css(html_text):
    """Chèn CSS mở rộng (bb-ext + bb-multi + bb-queue) 1 lần vào <style>."""
    out = html_text
    if ".bb-newsbanner" not in out:
        anchor = ".bb-src{opacity:.85;font-size:11.5px}\n"
        if anchor in out:
            out = out.replace(anchor, anchor + EXT_CSS, 1)
        elif "@keyframes bbPulse" in out:
            out = out.replace("@keyframes bbPulse",
                              EXT_CSS + "@keyframes bbPulse", 1)
        else:
            return None, "CSS ANCHOR NOT FOUND"
    if MULTI_MARK not in out:
        # File đã có bb-ext từ bản cũ (chưa có bb-multi) -> chèn bổ sung
        anchor = ".bb-hotbadge:empty{display:none}\n"
        if anchor in out:
            out = out.replace(anchor, anchor + MULTI_CSS, 1)
        elif "@keyframes bbJump" in out:
            out = out.replace("@keyframes bbJump",
                              MULTI_CSS + "@keyframes bbJump", 1)
        else:
            return None, "MULTI CSS ANCHOR NOT FOUND"
    if QUEUE_MARK not in out:
        # File đã có bb-ext/bb-multi từ bản cũ -> chèn bổ sung bb-queue
        if "@keyframes bbJump" in out:
            out = out.replace("@keyframes bbJump",
                              QUEUE_CSS + "@keyframes bbJump", 1)
        elif "@keyframes bbPulse" in out:
            out = out.replace("@keyframes bbPulse",
                              QUEUE_CSS + "@keyframes bbPulse", 1)
        else:
            return None, "QUEUE CSS ANCHOR NOT FOUND"
    if CAP_MARK not in out:
        # Lưới kẹp dòng 18/11 (chống thanh tin nóng phình che điện thoại)
        if "@keyframes bbJump" in out:
            out = out.replace("@keyframes bbJump",
                              CAP_CSS + "@keyframes bbJump", 1)
        elif "@keyframes bbPulse" in out:
            out = out.replace("@keyframes bbPulse",
                              CAP_CSS + "@keyframes bbPulse", 1)
        else:
            return None, "CAP CSS ANCHOR NOT FOUND"
    return out, "ok"


def atomic_write(path, text):
    tmp = path + ".tmpbb"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def main():
    st = load_state()
    live, changed = live_stories(st)
    if changed:
        save_state(st)
        print("  ✓ state updated (expired stories switched off)")
    block = render_block(live)
    news_block = render_news_block(live)
    badge = render_badge(live)

    sys.path.insert(0, BASE)
    import board_io  # cổng ghi duy nhất, job single-writer 1/12

    results = {}
    new_html = {}
    base_version = None
    for path in (CANON, REPO_HTML):
        h = open(path, encoding="utf-8").read()
        if base_version is None:
            base_version = board_io.board_version(h)
        assert "BOARD_PIN" not in h, f"{path}: PIN gate còn sót (đã lệnh gỡ hẳn) — abort"
        out, how_css = ensure_css(h)
        if out is None:
            print(f"  ✗ {path}: {how_css} — KHÔNG ghi file này")
            return 3
        out, how = apply_to(out, block)
        if out is None:
            print(f"  ✗ {path}: {how} — KHÔNG ghi file này")
            return 3
        out, how_n = apply_news(out, news_block)
        if out is None:
            print(f"  ✗ {path}: {how_n} — KHÔNG ghi file này")
            return 3
        out, how_b = apply_badge(out, badge)
        if out is None:
            print(f"  ✗ {path}: {how_b} — KHÔNG ghi file này")
            return 3
        o = len(re.findall(r"<div[ >]", out))
        c = out.count("</div>")
        assert o == c, f"{path}: div imbalance {o} vs {c} — abort"
        new_html[path] = out
        results[path] = f"css={how_css},bar={how},news={how_n},badge={how_b}"

    # CANON và REPO_HTML đồng bộ (board_io luôn ghi cả 2 cùng nội dung)
    # nên 2 bản render chỉ khác meta version -> 1 lần ghi qua cổng duy
    # nhất, base_version = meta lúc đọc CANON lần đầu trong vòng lặp trên.
    _strip_meta = lambda t: re.sub(
        r'<meta name="board-v" content="[^"]*">',
        '<meta name="board-v" content="">', t, count=1)
    if _strip_meta(new_html[CANON]) != _strip_meta(new_html[REPO_HTML]):
        print("  ✗ breaking_bar: CANON và repo render khác nhau (ngoài meta) "
              "— KHÔNG tự chế thêm API, giữ nguyên code cũ, báo parent")
        return 4
    ok, v = board_io.write_canon(new_html[CANON], base_version)
    if not ok:
        print(f"  ✗ breaking_bar: cổng ghi từ chối: {v} — KHÔNG ghi")
        return 4
    top = live[0].get("marker_id") if live else "-"
    shown = min(len(live), MAX_DISPLAY)
    print(f"  ✓ rendered ({results[CANON]}/{results[REPO_HTML]}), "
          f"stories_live={len(live)} shown={shown} top={top} v={v}")

    # Deploy (api_first nằm trong deploy.py; retry 1 lần nếu fail)
    rc = None
    for attempt in (1, 2):
        r = subprocess.run([sys.executable, os.path.join(BASE, "deploy.py")],
                           cwd=BASE, capture_output=True, text=True,
                           timeout=420)
        rc = r.returncode
        tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
        print(f"  deploy attempt {attempt}: exit {rc} | " + " | ".join(tail))
        if rc == 0:
            break
        if attempt == 1:
            time.sleep(45)
    return 0 if rc == 0 else (rc or 2)


if __name__ == "__main__":
    sys.exit(main())
