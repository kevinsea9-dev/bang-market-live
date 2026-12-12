#!/usr/bin/env python3
"""board_io — CỔNG GHI DUY NHẤT cho Bảng Live (job single-writer 1/12/2026).

Vấn đề cũ: ~10 writer cùng read-modify-write 1 file HTML (canon +
repo index.html) bằng open(...,'w') trực tiếp — writer cầm bản cũ ghi đè
mất bản mới (mất mục, mất fix, khối mồ côi, giá già; zone_state.json mất
entry UAL/APP sáng 1/12).

Cơ chế mới — MỌI lần ghi bảng đi qua đây:
  (a) flock độc quyền /tmp/board-write.lock (chờ tối đa 120s, quá thì bỏ
      lượt, KHÔNG ghi);
  (b) version guard: writer đọc version (meta board-v) lúc bắt đầu, ghi
      kèm base_version; nếu version trên đĩa đã khác -> STALE, từ chối
      ghi để writer đọc lại bản mới nhất và áp lại (tối đa 3 lần — với
      quick_refresh, lượt cron 5 phút sau chạy lại từ bản mới);
  (c) ghi nguyên tử qua file tạm + os.replace, cả canon lẫn repo index.html;
  (d) kiểm strict UTF-8 + cân bằng div + CẤM cổng mật khẩu (BOARD_PIN /
      pinGate / pinInput / checkPin) TRƯỚC khi ghi — assert ở điểm ráp cuối.

Stamp version: tạo trong lock, ghi version.json cả 2 thư mục rồi mới ghi
HTML; nếu ghi HTML lỗi thì khôi phục version.json cũ (tránh lệch cặp
meta≠version.json gây reload-loop).
"""
import fcntl
import hashlib
import json
import os
import re
import time

LOCK_PATH = "/tmp/board-write.lock"
DEDUPE_LOG = os.path.expanduser("~/workspace/market-board/dedupe.log")
try:
    from board_dedupe import dedupe_sections
except Exception:
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from board_dedupe import dedupe_sections
    except Exception:
        dedupe_sections = None  # cổng khử trùng tắt -> fail-open
try:
    from board_final_gate import apply_final_gate
except Exception:
    try:
        import sys as _sys2
        _sys2.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from board_final_gate import apply_final_gate
    except Exception:
        apply_final_gate = None
FINAL_GATE_LOG = os.path.expanduser(
    "~/workspace/market-board/final_gate.log")
CANON = os.path.expanduser(
    "~/workspace/goals/watchlist-l-t-s-ng-h-ng-ng-y/files/"
    "bang-market-live.html")
CANON_DIR = os.path.dirname(CANON)
REPO_DIR = os.path.expanduser("~/workspace/market-board")
REPO_HTML = os.path.join(REPO_DIR, "index.html")
VERSION_RE = re.compile(r'<meta name="board-v" content="([^"]*)">')
GATE_STRINGS = ("BOARD_PIN", "pinGate", "pinInput", "checkPin")


class BoardIOError(Exception):
    pass


def board_version(html_text):
    """Meta board-v trong 1 chuỗi HTML; None nếu không có."""
    if not html_text:
        return None
    m = VERSION_RE.search(html_text)
    return m.group(1) if m else None


def disk_version(path=CANON):
    """Meta board-v của file trên đĩa; None nếu không đọc được."""
    try:
        with open(path, encoding="utf-8") as f:
            return board_version(f.read())
    except Exception:
        return None


def validate_html(h):
    """(ok, why): strict UTF-8 + cân bằng div + cấm cổng mật khẩu + có meta."""
    if not isinstance(h, str):
        return False, "html không phải str"
    try:
        h.encode("utf-8", "strict")
    except Exception as e:
        return False, f"UTF-8 lỗi: {e}"
    if h.count("<div") != h.count("</div>"):
        return False, (f"div mất cân bằng: mở {h.count('<div')} "
                       f"đóng {h.count('</div>')}")
    for s in GATE_STRINGS:
        if s in h:
            return False, f"cổng mật khẩu còn sót: {s}"
    # Marker có 2 dạng: ngắn <!-- PIN-GATE-OFF --> và dài do strip_pin_gate
    # sinh ra (chứa cả câu Tom duyệt) — cả 2 đều chứa chuỗi con này.
    if "PIN-GATE-OFF" not in h:
        return False, "thiếu marker PIN-GATE-OFF"
    if not VERSION_RE.search(h):
        return False, "thiếu meta board-v"
    return True, ""


def _new_version():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")


def _write_version_json(v):
    for d in (REPO_DIR, CANON_DIR):
        try:
            with open(os.path.join(d, "version.json"), "w") as f:
                json.dump({"v": v}, f)
        except Exception as e:
            print(f"  ! board_io version.json {d}: {e}", flush=True)


def _read_version_json(d):
    try:
        with open(os.path.join(d, "version.json")) as f:
            return json.load(f).get("v")
    except Exception:
        return None


def _atomic_write(path, text):
    tmp = path + ".tmp-boardio"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_canon_guarded(path=CANON):
    """(html, version) — đọc + version lúc đọc, làm base cho lần ghi sau."""
    with open(path, encoding="utf-8") as f:
        h = f.read()
    return h, board_version(h)


def _log_dedupe(rep, version):
    """1 dòng log mỗi lượt cổng xóa khối (truy vết) + lỗi fail-open."""
    try:
        import datetime
        ts = datetime.datetime.now(
            datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        by_rule = {}
        for r in rep.get("removed", []):
            by_rule[r["rule"]] = by_rule.get(r["rule"], 0) + 1
        line = (f"{ts} v={version} removed={len(rep.get('removed', []))} "
                f"rules={by_rule} elapsed={rep.get('elapsed_s')}s "
                f"invariant_ok={rep.get('invariant_ok')} "
                f"skipped={len(rep.get('skipped', []))}\n")
        with open(DEDUPE_LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def write_canon(html, base_version, timeout=120):
    """Ghi bảng qua cổng duy nhất. Trả (True, new_version) hoặc
    (False, lý do: STALE/LOCK/VALIDATE/WRITE-FAIL). KHÔNG ghi khi STALE.

    base_version: meta board-v lúc writer đọc canon. version trên đĩa
    phải còn bằng base_version thì mới ghi.
    """
    ok, why = validate_html(html)
    if not ok:
        return False, f"VALIDATE {why}"
    # CỔNG KHỬ TRÙNG (job board-dedupe-gate-0212): áp dedupe_sections()
    # lên HTML trước khi ghi — mọi writer đi qua đây đều được bảo vệ.
    # FAIL-OPEN: dedupe lỗi / vi phạm bất biến / hậu kiểm fail -> ghi
    # NGUYÊN BẢN không khử trùng, TUYỆT ĐỐI không chặn pipeline.
    # (Chỉ log/print SAU khi ghi thành công — lượt STALE/LOCK không ghi.)
    dedupe_rep = None
    if dedupe_sections is not None:
        try:
            html_d, rep = dedupe_sections(html)
            if rep.get("invariant_ok") is False:
                raise RuntimeError("dedupe invariant fail")
            ok2, why2 = validate_html(html_d)
            if not ok2:
                raise RuntimeError(f"post-dedupe validate fail: {why2}")
            html = html_d
            dedupe_rep = rep
        except Exception as e:
            print(f"  board_dedupe FAIL-OPEN (ghi nguyên bản): {e}",
                  flush=True)
            try:
                _log_dedupe({"removed": [], "elapsed_s": 0,
                             "invariant_ok": False,
                             "skipped": [{"section": None,
                                          "reason": f"FAIL-OPEN {e}",
                                          "snippet": ""}]},
                            base_version)
            except Exception:
                pass
    # CHỐT CUỐI (12/12/2026): mọi writer qua cổng này đều được đồng bộ
    # giá in/vùng in theo prices.json+zones.json, gỡ khối excluded,
    # bổ sung khối nhà cho mã trong vùng và dọn dayPlan cũ — ngay trước
    # stamp/ghi, sau mọi pass của writer. Fail-open có log rõ ràng để
    # một lỗi cổng không đóng băng toàn bộ bảng; healthcheck/audit sẽ
    # bắt phần còn lệch ở lượt kiểm kế tiếp.
    if apply_final_gate is not None:
        try:
            html_g, gate_rep = apply_final_gate(html)
            ok_g, why_g = validate_html(html_g)
            if not ok_g:
                raise RuntimeError(f"post-final-gate validate: {why_g}")
            if html_g != html:
                print(f"  board_final_gate: {gate_rep}", flush=True)
            html = html_g
        except Exception as e:
            print(f"  board_final_gate FAIL-OPEN (ghi nguyên bản): {e}",
                  flush=True)
            try:
                import datetime as _dt
                with open(FINAL_GATE_LOG, "a", encoding="utf-8") as _f:
                    _f.write(f"{_dt.datetime.now(_dt.timezone.utc)} "
                             f"FAIL-OPEN {e}\n")
            except Exception:
                pass
    deadline = time.time() + timeout
    try:
        lock_f = open(LOCK_PATH, "w")
    except Exception as e:
        return False, f"LOCK open fail: {e}"
    try:
        while True:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    return False, ("LOCK timeout: writer khác đang giữ "
                                   "cổng ghi, bỏ lượt")
                time.sleep(0.5)
        # (b) version guard — đọc lại version trên đĩa TRONG lock.
        cur = disk_version(CANON)
        if base_version is not None and cur is not None \
                and cur != base_version:
            return False, (f"STALE: canon đã đổi {base_version} -> {cur}, "
                           "đọc lại bản mới nhất rồi áp lại thay đổi")
        # Stamp version mới + ghi version.json TRƯỚC khi ghi HTML.
        old_v_repo = _read_version_json(REPO_DIR)
        old_v_canon = _read_version_json(CANON_DIR)
        v = _new_version()
        if VERSION_RE.search(html):
            html2 = VERSION_RE.sub(
                f'<meta name="board-v" content="{v}">', html, count=1)
        else:
            html2 = html.replace("</head>",
                                 f'<meta name="board-v" content="{v}">\n'
                                 "</head>", 1)
        _write_version_json(v)
        try:
            _atomic_write(CANON, html2)
            _atomic_write(REPO_HTML, html2)
        except Exception as e:
            # Khôi phục version.json cũ để không lệch cặp meta≠version.
            try:
                if old_v_repo:
                    with open(os.path.join(REPO_DIR, "version.json"),
                              "w") as f:
                        json.dump({"v": old_v_repo}, f)
                if old_v_canon:
                    with open(os.path.join(CANON_DIR, "version.json"),
                              "w") as f:
                        json.dump({"v": old_v_canon}, f)
            except Exception:
                pass
            return False, f"WRITE-FAIL: {e}"
        # Ghi thành công -> mới log/print lượt khử trùng (nếu có).
        if dedupe_rep and dedupe_rep.get("removed"):
            print(f"  board_dedupe: -{len(dedupe_rep['removed'])} khối "
                  f"trùng ({dedupe_rep.get('elapsed_s')}s)", flush=True)
        if dedupe_rep is not None:
            _log_dedupe(dedupe_rep, v)
        return True, v
    finally:
        try:
            fcntl.flock(lock_f, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            lock_f.close()
        except Exception:
            pass


def _fingerprint(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except Exception:
        return None


def read_json_guarded(path):
    """(data, fingerprint) — fingerprint = sha256 bytes lúc đọc."""
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    return data, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def write_json_guarded(path, data, fingerprint, timeout=120):
    """Ghi JSON (zone_state.json...) có version guard bằng sha256.
    Trả (True, '') hoặc (False, lý do STALE/LOCK/WRITE-FAIL)."""
    deadline = time.time() + timeout
    try:
        lock_f = open(LOCK_PATH, "w")
    except Exception as e:
        return False, f"LOCK open fail: {e}"
    try:
        while True:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    return False, (f"LOCK timeout {timeout}s: bỏ lượt ghi "
                                   f"{os.path.basename(path)}")
                time.sleep(0.5)
        cur = _fingerprint(path)
        if fingerprint is not None and cur is not None \
                and cur != fingerprint:
            return False, (f"STALE: {os.path.basename(path)} đã đổi "
                           "(sha khác lúc đọc), đọc lại rồi áp lại")
        tmp = path + ".tmp-boardio"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, path)
        return True, ""
    except Exception as e:
        return False, f"WRITE-FAIL: {e}"
    finally:
        try:
            fcntl.flock(lock_f, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            lock_f.close()
        except Exception:
            pass
