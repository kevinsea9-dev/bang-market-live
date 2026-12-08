#!/usr/bin/env python3
"""Kiem tra cap goc/xe tren bang: moi dong companion (alert block + levcomp div)
phai khop COMP_MAP cua quick_refresh.py. Dung: pair_audit.py <file.html>
Exit 1 + in loi neu co cap sai / thieu dong xe o khoi co xe that."""
import re, ast, sys

def extract_map(src, name):
    m = re.search(name + r'\s*=\s*\{', src)
    i = m.end() - 1; depth = 0; j = i
    while True:
        c = src[j]
        if c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0: break
        j += 1
    return ast.literal_eval(src[i:j + 1])

src = open('/home/hatch/workspace/market-board/quick_refresh.py', encoding='utf-8', errors='ignore').read()
COMP = extract_map(src, 'COMP_MAP')
h = open(sys.argv[1], encoding='utf-8', errors='ignore').read()
sec_starts = [(m.start(), m.group(1)) for m in re.finditer(r'id="(sec-[a-z0-9]+)"', h)]
def section_of(pos):
    cur = 'pre'
    for s, name in sec_starts:
        if s <= pos: cur = name
        else: break
    return cur

errors, gaps = [], []
# pass 1: alert blocks (exact div-depth extents)
for m in re.finditer(r'<div class="alert"', h):
    start = m.start(); depth = 0; end = start + 30000
    for t in re.finditer(r'<div|</div>', h[start:start + 30000]):
        if t.group(0) == '<div': depth += 1
        else:
            depth -= 1
            if depth == 0: end = start + t.end(); break
    seg = h[start:end]
    # 08/12: 1 alert div co the chua NHIEU khoi (vd 🔹 DU BI gom SPCX+HOOD
    # chung 1 div) — ghep moi xe voi baseflash GAN NHAT truoc no, khong
    # phai bases[0] cho ca div (loi cu bao SPCX sai ROBN trong khi that ra
    # SPCX->SPCH va HOOD->ROBN deu dung).
    bases = [(m.start(), m.group(1)) for m in re.finditer(r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>', seg)]
    if not bases: continue
    base = bases[0][1]
    vehs = []
    for am in re.finditer(r'↳\s*XE\s*X[23]', seg):
        tail = seg[am.start():am.start() + 700]
        vm = re.search(r'background:#7dd3fc[^>]*>(?:<span[^>]*>)?\s*([A-Z0-9.]{2,6})', tail)
        if vm:
            own = base
            for _bp, _bb in bases:
                if _bp < am.start(): own = _bb
                else: break
            vehs.append((own, vm.group(1)))
    tm = re.search(r'từ ([A-Z]{2,6}) lúc', seg)
    if tm and tm.group(1) != base:
        errors.append((section_of(start), base, 'telltale:' + tm.group(1), COMP.get(base)))
    for _b, v in vehs:
        if COMP.get(_b) != v:
            errors.append((section_of(start), _b, v, COMP.get(_b)))
    if not vehs and base in COMP:
        gaps.append((section_of(start), base, COMP[base]))
# pass 2: levcomp divs anywhere
for m in re.finditer(r'<div class="levcomp">', h):
    seg = h[m.start():m.start() + 1600]
    bm = re.search(r'class="baseflash"[^>]*>([A-Z0-9.]{1,6})</span>', seg)
    vm = re.search(r'data-px="([A-Z0-9.]{2,6})"', seg)
    if bm and vm and COMP.get(bm.group(1)) != vm.group(1):
        errors.append((section_of(m.start()), bm.group(1), vm.group(1), COMP.get(bm.group(1))))
print(f'pair_audit: errors={len(errors)} gaps={len(gaps)}')
for e in errors: print('  ERROR:', e)
for g in gaps: print('  GAP:', g)
sys.exit(1 if errors else 0)
