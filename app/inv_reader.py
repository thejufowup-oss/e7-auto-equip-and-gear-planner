"""Reads Epic Seven's inventory screens saved by the bridge (bridge/scan) into gear data for the planner.

Gear: each card shows the main stat, four substats, set, level, enhance and the wearer's portrait. The numbers are read
with the same digit templates as the bridge; icons, sets, levels, enhance badges and portraits are matched against
templates in inv_templates.json (learned from known gear, plus the hero face icons).
Coordinates below are for a page scaled to 1549 px wide; any 16:9 window size is scaled to that first.
"""
import json, os, re
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
W0 = 1549
P, X0, CP = 156, 178, 206.67               # card row pitch, first card x, column pitch
LIST_TOP, LIST_BOTTOM = 175, 871
LINES = (21, 49, 75, 100, 125)             # stat lines inside a card
SLOTS = ['Weapon', 'Helmet', 'Armor', 'Necklace', 'Ring', 'Boots']
ICON_TYPES = {'Attack': ('Attack', 'AttackPercent'), 'Health': ('Health', 'HealthPercent'),
              'Defense': ('Defense', 'DefensePercent'), 'Speed': ('Speed', None),
              'Crit': (None, 'CriticalHitChancePercent'), 'CritDmg': (None, 'CriticalHitDamagePercent'),
              'Eff': (None, 'EffectivenessPercent'), 'Res': (None, 'EffectResistancePercent')}
TYPE_ICON = {t: k for k, v in ICON_TYPES.items() for t in v if t}

_digits = None
def digit_templates():
    global _digits
    if _digits is None:
        for p in (os.path.join(HERE, 'digit_templates.json'), os.path.join(HERE, 'bridge', 'digit_templates.json')):
            if os.path.exists(p):
                _digits = json.load(open(p)); break
    return _digits

_art_digits = None
def art_digit_templates():
    """The list digits plus the artifact details' own 9 and 6: that heavier typeface gives them straight tails.
    Used for artifact details only, so gear numbers are read exactly as before."""
    global _art_digits
    if _art_digits is None:
        extra = os.path.join(HERE, 'art_digits.json')
        _art_digits = list(digit_templates() or []) + (json.load(open(extra)) if os.path.exists(extra) else [])
    return _art_digits

def glyph_label(g, art=False):
    a = g.width / g.height
    d = list(g.resize((10, 14), Image.BILINEAR).getdata())
    lo, span = min(d), max(1, max(d) - min(d))
    v = [(x - lo) / span for x in d]
    best, label = None, '?'
    for lab, tv, ta in (art_digit_templates() if art else digit_templates()):
        dist = sum((x - y) ** 2 for x, y in zip(v, tv)) + 4 * (a - ta) ** 2
        if best is None or dist < best:
            best, label = dist, lab
    return label

# ---------- numbers ----------
def _glyphs(c, thr):
    a = np.asarray(c.convert('RGB')).astype(int)
    lum = a[:, :, 0] * 3 + a[:, :, 1] * 6 + a[:, :, 2]
    m = (lum >= thr) & (a.max(2) - a.min(2) <= 45)          # text is neutral grey/white; background glow is coloured
    cols = m.any(0)
    out, x, W = [], 0, len(cols)
    while x < W:
        if cols[x]:
            s = x
            while x < W and cols[x]: x += 1
            ys = np.where(m[:, s:x].any(1))[0]
            out.append((s, x, int(ys[0]), int(ys[-1]) + 1))
        x += 1
    return out

def _clusters(gl, gap=3):
    """Join pieces of one symbol (the % sign); whole digits stay separate."""
    out = []
    tall = max((b - a for _, _, a, b in gl), default=1)
    top = min((a for _, _, a, _ in gl), default=0)
    small = lambda g: (g[1] - g[0]) < .3 * tall or (g[3] - g[2]) < .7 * tall
    low = lambda g: (g[3] - g[2]) < .55 * tall and g[2] - top > .3 * tall        # a comma: keep it separate
    for g in gl:
        if out and g[0] - out[-1][1] <= gap and (small(g) or small(out[-1])) and not low(g) and not low(out[-1]):
            s, e, a, b = out[-1]; out[-1] = (s, max(e, g[1]), min(a, g[2]), max(b, g[3]))
        else:
            out.append(tuple(g))
    return out

def read_value(im, box, scale=1.9, art=False):
    """One stat value, read two ways: {'plain': digits if there's no % sign, 'pct': digits if the end is a % sign,
    'faint': whether the end looks like a % (wide, thin strokes)}. The stat icon then decides which applies."""
    full = getattr(im, 'full', None)
    if full is not None:                                  # same box on the sharper full-size screenshot
        f = full.width / im.width
        c = full.crop(tuple(round(v * f) for v in box))
        c = c.resize((round(c.width * scale / f), round(c.height * scale / f)), Image.LANCZOS)
    else:
        c = im.crop(box)
        c = c.resize((round(c.width * scale), round(c.height * scale)), Image.BILINEAR)
    a = np.asarray(c.convert('RGB')).astype(int)
    lum = a[:, :, 0] * 3 + a[:, :, 1] * 6 + a[:, :, 2]
    grey = a.max(2) - a.min(2) <= 45
    bg = float(np.median(lum))
    hi = max(1100, bg + 500)
    strong, weak = (lum >= hi) & grey, (lum >= max(600, bg + 280)) & grey
    gl = _clusters(_glyphs(c, hi))
    empty = {'plain': '', 'pct': '', 'faint': False}
    if not gl: return empty
    tall = max(b - a2 for _, _, a2, b in gl)
    top_all = min(a2 for _, _, a2, _ in gl)
    # keep only glyphs of the first word (stop at a gap wider than the text height)
    word = [gl[0]]
    for g in gl[1:]:
        if g[0] - word[-1][1] > .8 * tall: break
        word.append(g)
    def is_sep(g):
        return (g[3] - g[2]) < .55 * tall and g[2] - top_all > .3 * tall      # comma / dot low on the line
    def is_digit(g):
        h, w = g[3] - g[2], g[1] - g[0]
        return h >= .8 * tall and .2 * tall <= w <= .76 * tall
    def faint(g):
        return strong[:, g[0]:g[1]].sum() / max(1, weak[:, g[0]:g[1]].sum()) < .36
    def labels(gs):
        return ''.join(glyph_label(c.crop((g[0], g[2], g[1], g[3])).convert('L'), art) for g in gs)
    body = [g for g in word if not is_sep(g)]
    # plain reading: every digit-shaped glyph
    plain = []
    for g in body:
        if not is_digit(g): break
        plain.append(g)
    plain_txt = labels(plain)
    if '%' in plain_txt: plain_txt = plain_txt[:plain_txt.index('%')]
    # % reading: the % sign takes the last ~1.05 text heights of ink
    right = max(g[1] for g in word)
    pct = [g for g in plain if g[1] <= right - .8 * tall]
    pct_txt = labels(pct)
    if '%' in pct_txt: pct_txt = pct_txt[:pct_txt.index('%')]
    tail = [g for g in word if g[1] > right - 1.0 * tall]
    looks = any(faint(g) or not is_digit(g) for g in tail) or (len(body) > len(plain))
    # A % sign drawn fainter than the digits (larger windows, scaled down) is missing from the strong ink:
    # if fainter ink follows the last digit closely, that's the %, and every digit-shaped glyph is a digit.
    if plain and plain[-1][1] >= right - 1 and len(plain_txt) <= 2:        # percentages have at most two digits
        end = plain[-1][1]
        after = [g for g in _clusters(_glyphs(c, max(600, int(bg) + 280)))
                 if g[0] > end and g[0] - end < .8 * tall and (g[1] - g[0]) >= .3 * tall]
        if after:
            pct_txt = plain_txt
            looks = True
    return {'plain': plain_txt, 'pct': pct_txt, 'faint': looks}

# ---------- pictures ----------
def vec_gray(img, n=16):
    a = np.asarray(img.convert('L').resize((n, n), Image.BILINEAR)).astype(float).ravel()
    a -= a.mean(); return a / (np.linalg.norm(a) + 1e-6)

def vec_rgb(img, n=16):
    a = np.asarray(img.convert('RGB').resize((n, n), Image.BILINEAR)).astype(float).reshape(-1, 3)
    a -= a.mean(0); a = a.ravel(); return a / (np.linalg.norm(a) + 1e-6)

N_FACE = 28
_yy, _xx = np.mgrid[0:N_FACE, 0:N_FACE]
FACE_MASK = ((_xx - (N_FACE - 1) / 2) ** 2 + (_yy - (N_FACE - 1) / 2) ** 2) <= (N_FACE * .42) ** 2
def vec_face(img):
    a = np.asarray(img.convert('RGB').resize((N_FACE, N_FACE), Image.BILINEAR)).astype(float)[FACE_MASK]
    a = (a - a.mean(0)).ravel(); return a / (np.linalg.norm(a) + 1e-6)

def card_parts(im, x0, t):
    """Crops of one card (page at 1549 wide)."""
    x0 = round(x0)
    return {
        'icons': [im.crop((x0 + 113, t + y - 11, x0 + 137, t + y + 11)) for y in LINES],
        'set': im.crop((x0 + 73, t + 69, x0 + 105, t + 101)),
        'face': im.crop((x0 + 5, t + 69, x0 + 35, t + 99)),
        'level': im.crop((x0 + 3, t + 3, x0 + 35, t + 25)),
        'enh': im.crop((x0 + 60, t + 0, x0 + 106, t + 24)),
        'frame': im.crop((x0 + 2, t + 26, x0 + 102, t + 64)),
    }

PCT_BY_ICON = {'Speed': False, 'Crit': True, 'CritDmg': True, 'Eff': True, 'Res': True}
# Plausible ranges for the stats shown either flat or as %: (flat, percent), for the main line and for substats.
RANGES = {'main': {'Attack': ((90, 600), (5, 70)), 'Health': ((400, 3200), (5, 70)), 'Defense': ((50, 350), (5, 70))},
          'sub': {'Attack': ((20, 260), (2, 47)), 'Health': ((100, 1300), (2, 47)), 'Defense': ((20, 140), (2, 47))}}

def resolve(r, icon, line):
    """Pick the reading of one value that fits its stat icon."""
    if icon in PCT_BY_ICON:
        return (r['pct'] + '%') if PCT_BY_ICON[icon] and r['pct'] else r['plain']
    rng = RANGES['main' if line == 0 else 'sub'].get(icon)
    if not rng:
        return r['plain'] + ('%' if r['faint'] else '')
    inr = lambda txt, lim: txt.isdigit() and lim[0] <= int(txt) <= lim[1]
    flat_ok, pct_ok = inr(r['plain'], rng[0]), inr(r['pct'], rng[1])
    if flat_ok and not pct_ok: return r['plain']
    if pct_ok and not flat_ok: return r['pct'] + '%'
    if inr(r['plain'], rng[1]) and not flat_ok and r['faint']: return r['plain'] + '%'    # % sign read cleanly
    if flat_ok and pct_ok: return (r['pct'] + '%') if r['faint'] else r['plain']
    if inr(r['plain'], rng[1]): return r['plain'] + '%'
    return r['plain']

def card_values(im, x0, t, icons=None):
    """Values as strings ('12%', '2835'). icons: the classified stat icon of each line."""
    x0 = round(x0)
    out = []
    for i, y in enumerate(LINES):
        r = read_value(im, (x0 + 138, t + y - 12, x0 + 201, t + y + 12))
        if icons:
            out.append(resolve(r, icons[i], i))
        else:
            out.append(r['plain'] + ('%' if r['faint'] and r['pct'] else ''))
    return out

# ---------- page layout ----------
def standard(path):
    """The page at the reader's working width (1549). Numbers are read from the full-size screenshot instead
    when it is larger (see read_value): shrinking makes thin digits look faint and blurs the % sign."""
    full = Image.open(path).convert('RGB')
    im = full
    if full.width != W0:
        im = full.resize((W0, round(full.height * W0 / full.width)), Image.BILINEAR)
    im.full = full if full.width > W0 else None
    return im

TEXT_COLS = np.concatenate([np.arange(round(X0 + c * CP) + 116, round(X0 + c * CP) + 198) for c in range(4)])
_TEMPLATES = [None]
ROW_BY_TEXT = [False]                      # set when the templates hold a reference for the stat-text columns

def row_tops(im, ref):
    # Rows are found from the columns of stat text only. Item art can still be blank white when a screen is
    # saved (the game hasn't drawn it), and that used to throw the rows off and turn every card into nonsense.
    a = np.asarray(im.convert('L')).astype(float)
    p = a[:, TEXT_COLS].mean(1) if ROW_BY_TEXT[0] else a[:, 170:1005].mean(1)
    best = None
    for phi in range(P):
        segs = [p[y:y + P] for y in range(LIST_TOP + phi, min(len(p), LIST_BOTTOM) - P, P)]
        if not segs: continue
        sc = np.mean([np.corrcoef(s, ref)[0, 1] for s in segs])
        if best is None or sc > best[0]: best = (sc, LIST_TOP + phi)
    t = best[1]
    if ROW_BY_TEXT[0] and _TEMPLATES[0] is not None:
        # The text gives the rows to within a pixel or two; the stat icons then settle it exactly (a card read one
        # pixel high takes a Defense icon for Effect Resistance).
        T = _TEMPLATES[0]
        def fit(tt):
            sc = [T.best('icon', vec_gray(img))[1] for row in (tt, tt + P) if row + 140 <= im.height
                  for c in range(4) for img in card_parts(im, X0 + c * CP, row)['icons']]
            return float(np.mean(sc)) if sc else 0.0
        t = max(range(t - 2, t + 3), key=fit)
    while t - P >= LIST_TOP - 8: t -= P
    tops = []
    while t + 140 <= min(im.height, LIST_BOTTOM):
        if t >= LIST_TOP - 8: tops.append(t)
        t += P
    return tops

def pages(scan_dir, slot):
    d = os.path.join(scan_dir, 'gear')
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith(slot + '_') and f.endswith('.png'))

def card_signature(vals, parts):
    return tuple(vals) + (round(float(np.asarray(parts['set'].convert('L')).mean()), 0),)

def raw_cards(scan_dir, slot, ref):
    """Cards of one gear tab in list order, with overlapping rows between screens removed."""
    rows = []
    for path in pages(scan_dir, slot):
        im = standard(path)
        page_rows = []
        for t in row_tops(im, ref):
            row = []
            for c in range(4):
                x0 = X0 + c * CP
                vals = card_values(im, x0, t)
                if not vals[0]:
                    row.append(None); continue
                parts = card_parts(im, x0, t)
                row.append({'values': vals, 'parts': parts, 'sig': card_signature(vals, parts), 'page': os.path.basename(path), 't': t, 'c': c})
            page_rows.append(row)
        # drop rows already seen at the end of the previous screen
        sig = lambda r: tuple(x['sig'] if x else None for x in r)
        k = 0
        for n in range(min(len(rows), len(page_rows)), 0, -1):
            if [sig(r) for r in rows[-n:]] == [sig(r) for r in page_rows[:n]]:
                k = n; break
        rows.extend(page_rows[k:])
    return [card for r in rows for card in r if card]

def _read_colored(c, mask_fn, min_h=.6):
    """Digits drawn in a colour picked out by mask_fn (yellow levels, white badge numbers)."""
    c = c.resize((c.width * 3, c.height * 3), Image.BILINEAR)
    a = np.asarray(c.convert('RGB')).astype(int)
    m = mask_fn(a)
    cols = m.any(0); out, x = [], 0
    while x < len(cols):
        if cols[x]:
            s0 = x
            while x < len(cols) and cols[x]: x += 1
            ys = np.where(m[:, s0:x].any(1))[0]
            out.append((s0, x, int(ys[0]), int(ys[-1]) + 1))
        x += 1
    if not out: return ''
    tall = max(b - a2 for _, _, a2, b in out)
    txt = ''
    for s0, e, a2, b in out:
        if b - a2 < min_h * tall or e - s0 < 3: continue
        g = Image.fromarray((m[a2:b, s0:e] * 255).astype('uint8'))
        txt += glyph_label(g)
    return txt

def read_level(img):
    yellow = lambda a: (a[:, :, 0] > 170) & (a[:, :, 1] > 130) & (a[:, :, 2] < 120) & (a[:, :, 0] - a[:, :, 2] > 90)
    return _read_colored(img, yellow)

def read_enhance(img):
    """'+15' badge: white digits on a red badge (orange below +15). No badge means +0."""
    a = np.asarray(img.convert('RGB')).astype(int)
    red = ((a[:, :, 0] > 150) & (a[:, :, 1] < 70) & (a[:, :, 2] < 70)).mean()
    orange = ((a[:, :, 0] > 200) & (a[:, :, 1] > 90) & (a[:, :, 1] < 175) & (a[:, :, 2] < 70)).mean()   # below +15 the badge is orange
    if red < .08 and orange < .08: return 0
    def white(a):
        m = a.min(2) > 207                           # strict enough that the + and the 1 stay apart
        # Item art that hasn't been drawn yet is a white block under the badge: drop white that reaches the
        # left or bottom edge of the crop, which the badge's own digits never do.
        h, w = m.shape
        seen = np.zeros_like(m)
        stack = [(y, 0) for y in range(h) if m[y, 0]] + [(h - 1, x) for x in range(w) if m[h - 1, x]]
        while stack:
            y, x = stack.pop()
            if seen[y, x]: continue
            seen[y, x] = True
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < h and 0 <= xx < w and m[yy, xx] and not seen[yy, xx]: stack.append((yy, xx))
        return m & ~seen
    txt = _read_colored(img, white, .7)
    digits = re.sub(r'[^0-9]', '', txt)
    if len(digits) > 2: digits = digits[-2:]                # the '+' can read as a digit
    return int(digits) if digits else None

def vec_yellow(img, n=12):
    a = np.asarray(img.convert('RGB').resize((n, n + 3), Image.BILINEAR)).astype(int)
    y = ((a[:, :, 0] > 160) & (a[:, :, 1] > 120) & (a[:, :, 2] < 130)).astype(float).ravel()
    y -= y.mean(); return y / (np.linalg.norm(y) + 1e-6)

def face_icon_vec(icon, trim=.2):
    """A hero face icon (transparent corners) as a portrait template: trimmed to match the card's zoom."""
    im = icon.convert('RGBA')
    bg = Image.new('RGBA', im.size, (20, 25, 40, 255)); bg.alpha_composite(im)
    w = im.width; k = int(w * trim)
    return vec_face(bg.convert('RGB').crop((k, k, w - k, w - k)))

# ---------- templates ----------
import base64
def pack_vecs(labels, M):
    M = np.asarray(M, dtype=float)
    M = M / (np.linalg.norm(M, axis=1, keepdims=True) + 1e-9)
    scale = np.abs(M).max(1, keepdims=True) + 1e-9
    q = np.clip(np.round(M / scale * 127), -127, 127).astype(np.int8)
    return {'labels': list(labels), 'dim': int(M.shape[1]), 'data': base64.b64encode(q.tobytes()).decode()}

def unpack_vecs(d):
    q = np.frombuffer(base64.b64decode(d['data']), dtype=np.int8).astype(float).reshape(len(d['labels']), d['dim'])
    return d['labels'], q / (np.linalg.norm(q, axis=1, keepdims=True) + 1e-9)

class Templates:
    def __init__(self, path=None):
        T = json.load(open(path or os.path.join(HERE, 'inv_templates.json')))
        ROW_BY_TEXT[0] = bool(T.get('rowref_text'))
        _TEMPLATES[0] = self
        self.rowref = np.array(T['rowref_text'] if ROW_BY_TEXT[0] else T['rowref'])
        self.k = {k: unpack_vecs(T[k]) for k in ('icon', 'set', 'level2', 'levelfull', 'rank', 'faces')}
        self.level_by_digit = T['level_by_digit']
        self.face_filter = None
    def faces_ranked(self, vecs, allowed=None):
        """Best score per hero over several slightly shifted crops, highest first."""
        labels, M = self.k['faces']
        sc = (M @ np.array(vecs).T).max(1)
        best = {}
        for l, v in zip(labels, sc):
            if allowed is not None and l not in allowed: continue
            if v > best.get(l, -9): best[l] = float(v)
        return sorted(best.items(), key=lambda kv: -kv[1])
    def best(self, kind, v, allowed=None):
        labels, M = self.k[kind]
        sc = M @ v
        if allowed is not None:
            idx = [i for i, l in enumerate(labels) if l in allowed]
            if not idx: return None, -1.0
            i = max(idx, key=lambda j: sc[j])
        else:
            i = int(sc.argmax())
        return labels[i], float(sc[i])

# ---------- gear ----------
def parse_num(txt):
    d = re.sub(r'[^0-9]', '', txt)
    return int(d) if d else None

def stat_type(icon, txt):
    flat, pct = ICON_TYPES[icon]
    has_pct = txt.endswith('%')
    return (pct if has_pct else flat) or pct or flat

def read_card(T, im, x0, t, faces_allowed=None):
    parts = card_parts(im, x0, t)
    icons = [T.best('icon', vec_gray(img))[0] for img in parts['icons']]
    values = card_values(im, x0, t, icons)
    if not values[0]:
        return None
    flags = []
    stats = []
    for ic, txt in zip(icons, values):
        n = parse_num(txt)
        if n is None:
            flags.append('unread value'); continue
        stats.append({'type': stat_type(ic, txt), 'value': n})
    set_name, set_score = T.best('set', vec_rgb(parts['set']))
    if set_score < .75: flags.append('set unsure')
    x0r = round(x0)
    d2, _ = T.best('level2', vec_yellow(im.crop((x0r + 20, t + 4, x0r + 37, t + 25))))
    level = int(T.level_by_digit.get(d2) or 0)          # the second digit is never hidden by the lock icon
    enh = read_enhance(parts['enh'])
    if enh is None: enh = 15; flags.append('enhance unsure')
    rank, _ = T.best('rank', vec_rgb(parts['frame'], 8))
    owner, oscore, cands = None, 0.0, []
    if has_portrait(im, x0r, t):
        cands = T.faces_ranked([vec_face(im.crop((x0r + 5 + dx, t + 69 + dy, x0r + 35 + dx, t + 99 + dy)))
                                for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)], faces_allowed)
        if cands and cands[0][1] >= .55: owner, oscore = cands[0]
        else:
            cands = []                                  # a ring with no face in it: the portrait hadn't loaded
            flags.append('owner unread')
    return {'values': values, 'icons': icons, 'main': stats[0] if stats else None, 'substats': stats[1:],
            'set': set_name, 'level': level, 'enhance': enh, 'rank': rank, 'owner': owner, 'ownerScore': round(oscore, 3),
            'ownerCands': [(n, round(sc, 3)) for n, sc in cands[:4]],
            'flags': flags}

def has_portrait(im, x0, t):
    """A worn piece shows the hero in a thin gold ring; unworn pieces show item art there."""
    a = np.asarray(im.crop((x0 - 4, t + 60, x0 + 46, t + 110)).convert('RGB')).astype(int)
    cy, cx = 24, 24
    hits = n = 0
    for ang in np.linspace(0, 2 * np.pi, 72, endpoint=False):
        best = False
        for r in (21, 22, 23):
            y, x = int(round(cy + r * np.sin(ang))), int(round(cx + r * np.cos(ang)))
            if 0 <= y < a.shape[0] and 0 <= x < a.shape[1]:
                p = a[y, x]
                if p[0] > 110 and p[1] > 85 and p[2] < 140 and p[0] - p[2] > 40: best = True
        hits += best; n += 1
    return hits / n > .45

def read_gear(scan_dir, T=None, roster=None, progress=None, first_rows=None):
    """All gear cards in the scan, per slot in list order, duplicates between screens removed.
    first_rows: only that many rows from the top of the first screen (New Gear Scan)."""
    T = T or Templates()
    allowed = set(roster) if roster else None
    out = []
    for slot in SLOTS:
        rows = []
        for path in pages(scan_dir, slot)[:1 if first_rows else None]:
            im = standard(path)
            page_rows = []
            tops = row_tops(im, T.rowref)
            for t in (tops[:first_rows] if first_rows else tops):
                row = []
                for c in range(4):
                    card = read_card(T, im, X0 + c * CP, t, allowed)
                    if card:
                        card['gear'] = slot
                        card['sig'] = (tuple(card['values']), card['set'], card['owner'], card['level'], card['enhance'])
                    row.append(card)
                page_rows.append(row)
            # Screens overlap: the rows at the top of this one repeat the last rows read. A card that couldn't be
            # read on one screen (the highlighted card is drawn differently) counts as matching, and is filled in
            # from the screen where it could.
            # Cards are compared by their five numbers, level and enhancement: a portrait that had not loaded on one
            # screen, or a set icon under the highlight, must not make a repeated row look like a new one.
            # One number may differ: the glow of the highlighted card can spoil a digit on the card beside it.
            exact = lambda x, y: x is not None and y is not None and x['sig'][0] == y['sig'][0] and x['sig'][3:] == y['sig'][3:]
            near = lambda x, y: x is None or y is None or exact(x, y) or sum(a != b for a, b in zip(x['sig'][0], y['sig'][0])) <= 1
            same_row = lambda r1, r2: all(near(x, y) for x, y in zip(r1, r2)) and sum(exact(x, y) for x, y in zip(r1, r2)) >= 2
            k = 0
            for n in range(min(len(rows), len(page_rows)), 0, -1):
                if all(same_row(r1, r2) for r1, r2 in zip(rows[-n:], page_rows[:n])):
                    k = n; break
            better = lambda old, new: new is not None and (old is None or len(new['flags']) < len(old['flags'])
                                                           or (old['owner'] is None and new['owner'] is not None and 'owner unread' in old['flags']))
            for r1, r2 in zip(rows[-k:] if k else [], page_rows[:k]):
                for i in range(len(r1)):
                    if better(r1[i], r2[i]):               # keep the cleaner of the two readings of the same card
                        r1[i] = r2[i]
            rows.extend(page_rows[k:])
            if progress: progress(slot, os.path.basename(path))
        out.extend(card for r in rows for card in r if card)
    return out

# ---------- equipment storage ----------
# The Equipment Storage screen (Inventory, bottom-left button) shows stored pieces on the left, three to a row, drawn
# like the inventory's cards but a little larger. The screenshot is brought to the size where a card is the size the
# reader knows (a 2350-wide screenshot becomes 1482 wide), and the same card reader is used.
ST_SCALE = 1482 / 2350
ST_X0, ST_CP, ST_P = 165, 220.3, 157.47     # first card x, column pitch, row pitch at that size
ST_TOP = 196                                # cards above this line are under the sort buttons
ST_COLS = 3

def storage_page(src):
    """A storage screenshot (path or image) at the reader's size, with the full-size picture kept for the numbers."""
    full = (Image.open(src) if isinstance(src, str) else src).convert('RGB')
    w = round(full.width * ST_SCALE)
    im = full.resize((w, round(full.height * w / full.width)), Image.BILINEAR)
    im.full = full
    return im

def _icon_fit(T, im, x0, t):
    return float(np.mean([T.best('icon', vec_gray(img))[1] for img in card_parts(im, x0, t)['icons']]))

def storage_row_tops(T, im):
    """Tops of the full rows of cards on a storage screen. The list scrolls freely, so the rows are found by
    where the stat icons fit best."""
    best = (0.0, None)
    span = int(ST_P) + 1
    for t0 in range(ST_TOP, ST_TOP + span):
        fits = []
        t = float(t0)
        while t + 140 <= im.height:
            fits += [_icon_fit(T, im, ST_X0 + c * ST_CP, round(t)) for c in range(ST_COLS)]
            t += ST_P
        good = [f for f in fits if f > .8]
        score = sum(good)
        if score > best[0]:
            best = (score, t0)
    if best[1] is None:
        return []
    tops, t = [], float(best[1])
    while t + 140 <= im.height:
        tops.append(round(t)); t += ST_P
    return tops

def read_storage_card(T, im, x0, t):
    """One stored piece, or None for an empty place. Stored gear is never worn, so there is no owner."""
    if _icon_fit(T, im, x0, t) < .6:
        return None
    parts = card_parts(im, x0, t)
    icons = [T.best('icon', vec_gray(img))[0] for img in parts['icons']]
    values = card_values(im, x0, t, icons)
    if not values[0]:
        return None
    while len(values) > 2 and not values[-1]:
        values, icons = values[:-1], icons[:-1]       # a piece below +12 can have fewer than four substats: the last lines are empty
    flags, stats = [], []
    for ic, txt in zip(icons, values):
        n = parse_num(txt)
        if n is None:
            flags.append('unread value'); continue
        stats.append({'type': stat_type(ic, txt), 'value': n})
    x0r = round(x0)
    set_name, set_score = T.best('set', vec_rgb(im.crop((x0r + 72, t + 69, x0r + 104, t + 101))))
    if set_score < .75: flags.append('set unsure')
    lv, lv_score = T.best('levelfull', vec_gray(parts['level']))
    if lv_score >= .35:                      # a piece without the lock scores lower, but still reads right
        level = int(lv)
    else:
        d2, _ = T.best('level2', vec_yellow(im.crop((x0r + 19, t + 3, x0r + 36, t + 24))))
        level = int(T.level_by_digit.get(d2) or 0)
    enh = read_enhance(parts['enh'])
    if enh is None: enh = 15; flags.append('enhance unsure')
    rank, _ = T.best('rank', vec_rgb(parts['frame'], 8))
    f = (im.full.width / im.width) if getattr(im, 'full', None) is not None else 1
    return {'values': values, 'icons': icons, 'main': stats[0] if stats else None, 'substats': stats[1:],
            'set': set_name, 'level': level, 'enhance': enh, 'rank': rank, 'owner': None, 'ownerScore': 0, 'ownerCands': [],
            'flags': flags, 'storage': True,
            'at': (round((x0r + 52) * f), round((t + 55) * f))}     # the middle of its picture on the screenshot

def read_storage_screen(T, src):
    """Every full card on one storage screenshot: rows of [card or None] * 3."""
    im = storage_page(src)
    return [[read_storage_card(T, im, ST_X0 + c * ST_CP, t) for c in range(ST_COLS)] for t in storage_row_tops(T, im)]

def read_storage(scan_dir, T=None, progress=None):
    """All stored pieces in the scan, per slot, with the rows two screens share counted once."""
    T = T or Templates()
    d = os.path.join(scan_dir, 'storage')
    out = []
    for slot in SLOTS:
        files = sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith(slot + '_') and f.endswith('.png')) if os.path.isdir(d) else []
        rows = []
        for path in files:
            page_rows = [r for r in read_storage_screen(T, path) if any(r)]
            for r in page_rows:
                for card in r:
                    if card:
                        card['gear'] = slot
                        card['sig'] = (tuple(card['values']), card['enhance'])     # the five numbers and the badge: the steadiest parts
            sig = lambda r: tuple(c['sig'] if c else None for c in r)
            k = 0
            for n in range(min(len(rows), len(page_rows)), 0, -1):
                if [sig(r) for r in rows[-n:]] == [sig(r) for r in page_rows[:n]]:
                    k = n; break
            rows.extend(page_rows[k:])
            if progress: progress(slot, os.path.basename(path))
        out.extend(card for r in rows for card in r if card)
    for card in out:
        card.pop('at', None)
    return out

# ---------- artifacts ----------
def read_artifact_detail(dd):
    """The Inventory's artifact detail panel, 455 px wide: (Attack, Health, +level), None for what can't be read."""
    a = read_value(dd, (282, 246, 345, 276), art=True)['plain']
    h = read_value(dd, (282, 305, 345, 335), art=True)['plain']
    badge = dd.crop((28, 4, 98, 30))                                    # wide enough for both digits of "+30"
    ba = np.asarray(badge).astype(int)
    red = ((ba[:, :, 0] > 150) & (ba[:, :, 1] < 80) & (ba[:, :, 2] < 80)).mean()
    txt = _read_colored(badge, lambda a: a.min(2) > 207, .7) if red >= .08 else ''   # no red badge: +0
    dig = re.sub(r'[^0-9]', '', txt)[-2:]
    level = int(dig) if dig else 0
    if level > 30:                                                      # artifacts stop at +30: a misread
        level = int(dig[-1]) if len(dig) == 2 and dig[0] not in '123' else None
    return (int(a) if a.isdigit() else None, int(h) if h.isdigit() else None, level)

ART_COL_X = [223 + 118.8 * i for i in range(7)]      # card centres at 1549 wide
def read_artifacts(scan_dir, T=None, roster=None, progress=None):
    """Artifact records in list order: OCR'd name text, Attack, Health, +level and the wearer (portrait on the card)."""
    T = T or Templates()
    allowed = set(roster) if roster else None
    info = json.load(open(os.path.join(scan_dir, 'scan.json')))
    recs = info.get('artifacts', [])
    cw = (info.get('client') or [W0])[0]
    s = W0 / cw
    grids = {}
    out = []
    for r in recs:
        det_path = os.path.join(scan_dir, 'artifact', r['image'])
        rec = {'name': r.get('name'), 'atk': r.get('atk'), 'hp': r.get('hp'), 'enhance': None, 'owner': None, 'ownerScore': 0.0}
        if os.path.exists(det_path):
            d = Image.open(det_path).convert('RGB')
            f = d.width / 455
            box = lambda b: tuple(round(v * f) for v in b)
            dd = d.resize((455, round(d.height / f)), Image.BILINEAR) if abs(f - 1) > .02 else d
            a, h, rec['enhance'] = read_artifact_detail(dd)
            if a is not None: rec['atk'] = a
            if h is not None: rec['hp'] = h
            if rec['atk'] != r.get('atk') or rec['hp'] != r.get('hp'):
                rec['atkAlt'], rec['hpAlt'] = r.get('atk'), r.get('hp')        # the bridge's own reading, when it differs
        g = grids.get(r['page'])
        if g is None:
            gp = os.path.join(scan_dir, 'artifact', f"grid_{r['page']:03d}.png")
            g = grids[r['page']] = standard(gp) if os.path.exists(gp) else None
        if g is not None:
            cx, cy = round(ART_COL_X[r['col']] - 35), round(r['y'] * s + 24)
            cands = T.faces_ranked([vec_face(g.crop((cx - 12 + dx, cy - 12 + dy, cx + 12 + dx, cy + 12 + dy)))
                                    for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)], allowed)
            # Worn means the portrait's ring is on the card. Without that test, artwork alone could pass for a face
            # (a gold band where the portrait would sit matched one character at 0.79).
            worn = art_has_portrait(g, cx, cy)
            if cands:
                rec['ownerScore'] = round(cands[0][1], 3)
            if worn and cands and cands[0][1] >= ART_FACE_MIN:
                rec['owner'] = cands[0][0]
            elif worn:
                rec['flags'] = ['owner unread']               # someone wears it, but the face wasn't recognised
        rec['key'] = (rec['name'], rec['atk'], rec['hp'], rec['enhance'], rec['owner'])
        rec['page'], rec['row'], rec['col'] = r['page'], r['row'], r['col']
        out.append(rec)
        if progress: progress(len(out), len(recs))
    # drop rows read twice (same seven artifacts as the row before)
    rows = []
    for rec in out:
        if rows and rows[-1][0]['page'] == rec['page'] and rows[-1][0]['row'] == rec['row']: rows[-1].append(rec)
        else: rows.append([rec])
    kept = []
    for row in rows:
        if kept and [x['key'] for x in kept[-1]] == [x['key'] for x in row]: continue
        kept.append(row)
    arts = [x for row in kept for x in row]
    # A character wears one artifact: when two claim the same face, the clearer match keeps it.
    best = {}
    for x in arts:
        if x['owner'] and x['ownerScore'] > best.get(x['owner'], (0, None))[0]:
            best[x['owner']] = (x['ownerScore'], x)
    for x in arts:
        if x['owner'] and best[x['owner']][1] is not x:
            x['owner'] = None
    return arts

ART_FACE_MIN = .62                           # with the ring found first, a face only has to beat the other characters

def art_has_portrait(g, cx, cy):
    """The wearer's portrait on an artifact card sits in a thin brown-gold ring, half over the card's edge. The ring
    is nearly unbroken on a worn card (0.75 and up of the circle) and absent otherwise (under 0.3)."""
    a = np.asarray(g.convert('RGB')).astype(int)
    ang = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    best = 0.0
    for dx in range(-2, 3):
        for dy in range(-2, 3):
            for r in (18, 19, 20):
                ys = np.clip(np.round(cy + dy + r * np.sin(ang)).astype(int), 0, a.shape[0] - 1)
                xs = np.clip(np.round(cx + dx + r * np.cos(ang)).astype(int), 0, a.shape[1] - 1)
                p = a[ys, xs]
                warm = p[:, 0] - p[:, 2]
                ring = (p[:, 0] > 95) & (p[:, 0] < 200) & (warm > 25) & (warm < 90) & (p[:, 0] >= p[:, 1]) & (p[:, 1] >= p[:, 2])
                best = max(best, float(ring.mean()))
    return best >= .5

# ---------- exclusive equipment ----------
# The EE list (All tab), at 1549 wide: seven cards a row. Each card has the EE art in a purple frame, the
# wearer's round portrait at its lower left (none when unworn) and the stat (icon, then the value) under it.
EE_COL_X = [227 + 118.8 * i for i in range(7)]      # measured on the bridge's own captures (2379 wide)
EE_FACE = (-24.7, 33.4, 12.6)                 # portrait centre from the card's art centre, half size of the crop
EE_VALUE = (-4, 60, 87)                     # value box: left, top, bottom from the art centre
EE_ICON = (-23, 62, -6, 85)                 # stat icon box
EE_FACE_MIN = 0.80                           # worn cards match at 0.85 and up; a card nobody wears can reach 0.75 by chance
EE_RANGE = {'att_rate': (7, 14), 'max_hp_rate': (7, 14), 'def_rate': (7, 14), 'speed': (5, 10), 'cri': (6, 12),
            'acc': (8, 16), 'res': (8, 16)}


EE_PITCH = 165.3        # card rows are evenly spaced; reference px


def ee_rows(im):
    """Art centres (y) of the card rows fully on screen. The rows sit on a fixed pitch, so the purple card frames
    only have to give where the pattern starts: every row is then found, whatever art is on the cards."""
    a = np.asarray(im.convert('RGB')).astype(int)[:, 165:1010]
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    purple = ((r > 80) & (b > 130) & (g < 80) & (b > r)).sum(1).astype(float)
    if len(purple) < LIST_BOTTOM or purple[LIST_TOP:LIST_BOTTOM].max() < 40:
        return []
    smooth = np.convolve(purple, np.ones(61) / 61, 'same')
    best = None
    for phase in np.arange(0, EE_PITCH, .5):
        ys = np.arange(LIST_TOP + phase, LIST_BOTTOM - 1, EE_PITCH)
        score = float(np.mean([smooth[int(round(y))] for y in ys]))
        if best is None or score > best[0]:
            best = (score, ys)
    peak = max(float(smooth[int(round(y))]) for y in best[1])
    # The frames give the rows to within a few pixels (the art on the cards pulls them about). The white number
    # under every card is sharper: slide the whole pattern up or down a little to sit exactly on those.
    white = np.convolve((a.min(2) > 205).sum(1).astype(float), np.ones(9) / 9, 'same')
    mid = (EE_VALUE[1] + EE_VALUE[2]) / 2
    def on_numbers(shift):
        ys = [int(round(y + 5.5 + shift + mid)) for y in best[1]]
        return sum(white[y] for y in ys if 0 <= y < len(white))
    shift = max(np.arange(-16, 16.5, .5), key=lambda d: (on_numbers(d), -abs(d)))
    rows = []
    for y in best[1]:
        c = float(y) + 5.5 + float(shift)                   # frame centre -> art centre
        if c - 60 > LIST_TOP + 2 and c + EE_VALUE[2] < LIST_BOTTOM and smooth[int(round(y))] > .3 * peak:
            rows.append(c)
    return rows


def ee_value(im, x, y):
    """The number under a card, read a few ways; the most common reading wins."""
    from collections import Counter
    votes = Counter()
    for dy in (0, 2, 4):
        for right in (50, 56, 62, 68):
            v = read_value(im, (round(x + EE_VALUE[0]), round(y + EE_VALUE[1] - 2 + dy), round(x + right * .967), round(y + EE_VALUE[2] - 2 + dy)))
            # a % only when the end of the number looks like one: a plain "10" (Speed) must not become "1%"
            s = (v['pct'], True) if v['pct'] and v['faint'] else (v['plain'], False)
            if s[0].isdigit() and 5 <= int(s[0]) <= 16:
                votes[s] += 1
    if not votes:
        return None, False
    (txt, pct), _ = max(votes.items(), key=lambda kv: (kv[1], len(kv[0][0])))
    return int(txt), pct


def ee_icon_vec(im, x, y):
    c = im.crop((round(x + EE_ICON[0]), round(y + EE_ICON[1]), round(x + EE_ICON[2]), round(y + EE_ICON[3]))).convert('L').resize((12, 12), Image.BILINEAR)
    v = np.asarray(c).astype(float).ravel()
    v -= v.mean()
    return v / (np.linalg.norm(v) or 1)


def thumb(im, box, size=56):
    import base64, io
    c = im.crop(tuple(round(v) for v in box)).resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    c.save(buf, 'WEBP', quality=82)
    return 'data:image/webp;base64,' + base64.b64encode(buf.getvalue()).decode()


def read_ees(scan_dir, T=None, roster=None, ee_types=None, progress=None):
    """The worn exclusive equipment: [{owner, ownerScore, value, pct, type, icon}], one per wearer.
    ee_types (hero -> stat type, where known) checks the owner and teaches the stat icons, so heroes whose
    EE type the planner doesn't know get one from the icon."""
    T = T or Templates()
    ee_types = ee_types or {}
    allowed = set(roster) if roster else None
    pages = sorted(f for f in os.listdir(os.path.join(scan_dir, 'ee')) if f.startswith('page_') and f.endswith('.png'))
    found = {}
    for i, f in enumerate(pages):
        im = standard(os.path.join(scan_dir, 'ee', f))
        for y in ee_rows(im):
            for x in EE_COL_X:
                fx, fy, h = x + EE_FACE[0], y + EE_FACE[1], EE_FACE[2]
                cands = T.faces_ranked([vec_face(im.crop((round(fx - h + dx), round(fy - h + dy), round(fx + h + dx), round(fy + h + dy))))
                                        for dx in (-3, -1, 0, 1, 3) for dy in (-3, -1, 0, 1, 3)], allowed)
                if not cands or cands[0][1] < EE_FACE_MIN:
                    continue
                owner, score = cands[0][0], float(cands[0][1])
                value, pct = ee_value(im, x, y)
                rec = {'owner': owner, 'ownerScore': round(score, 3), 'value': value, 'pct': pct,
                       'type': ee_types.get(owner), 'iconVec': ee_icon_vec(im, x, y),
                       'icon': thumb(im, (x - 37, y - 39, x + 37, y + 35))}
                old = found.get(owner)
                if not old or (old['value'] is None and value is not None) or (score > old['ownerScore'] + .05 and value is not None):
                    found[owner] = rec
        if progress: progress(i + 1, len(pages))
    recs = list(found.values())
    # stat type for heroes the planner doesn't know: the nearest stat icon among the known ones
    known = [(r['iconVec'], r['type']) for r in recs if r['type']]
    for r in recs:
        if not r['type'] and known:
            best = max(known, key=lambda k: float(np.dot(k[0], r['iconVec'])))
            if float(np.dot(best[0], r['iconVec'])) > .8:
                r['type'], r['typeGuessed'] = best[1], True
        lo_hi = EE_RANGE.get(r['type'])
        if r['value'] is not None and lo_hi and not lo_hi[0] <= r['value'] <= lo_hi[1]:
            r['valueOff'] = True
    for r in recs:
        r.pop('iconVec', None)
    return sorted(recs, key=lambda r: r['owner'])


ART_ICON_BOX = (6, 4, 72, 70)               # the round artifact icon at the top left of the detail picture (455 wide)


def artifact_icons(scan_dir, arts):
    """name -> small picture of the artifact, from the detail pictures the artifact scan saved."""
    info = json.load(open(os.path.join(scan_dir, 'scan.json')))
    out = {}
    for r in info.get('artifacts', []):
        name = r.get('name')
        p = os.path.join(scan_dir, 'artifact', r.get('image') or '')
        if not name or name in out or not os.path.isfile(p):
            continue
        try:
            d = Image.open(p).convert('RGB')
            f = d.width / 455
            out[name] = thumb(d, tuple(v * f for v in ART_ICON_BOX), 48)
        except Exception:
            continue
    return out
