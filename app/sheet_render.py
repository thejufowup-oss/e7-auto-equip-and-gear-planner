"""Draw the character sheet PNG from the planner's drawing steps, for browsers that block reading pictures
back from a page (canvas fingerprinting protection). The steps are the same 2D-canvas calls the planner made."""
import base64
import io
import math
import os
import re
import urllib.request

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
BARLOW = {w: os.path.join(HERE, 'fonts', f'BarlowSemiCondensed-{w}.ttf') for w in (500, 600, 700)}
# The planner draws the sheet in Segoe UI, Windows' own font: use it from the Windows fonts folder, and Barlow
# (shipped in app/fonts) only where Segoe UI isn't installed.
_WINFONTS = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts')
SEGOE = {500: 'segoeui.ttf', 600: 'seguisb.ttf', 700: 'segoeuib.ttf'}
FONTS = {w: (os.path.join(_WINFONTS, f) if os.path.exists(os.path.join(_WINFONTS, f)) else BARLOW[w]) for w, f in SEGOE.items()}
SS = 2                      # shapes are drawn twice as large, then shrunk, for smooth edges
_fonts, _images = {}, {}


def color(s):
    s = (s or '').strip()
    if s.startswith('#'):
        h = s[1:]
        if len(h) in (3, 4):
            h = ''.join(c * 2 for c in h)
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return r, g, b, a
    m = re.match(r'rgba?\(([^)]*)\)', s)
    if m:
        p = [float(v) for v in m.group(1).replace('/', ',').split(',') if v.strip()]
        return int(p[0]), int(p[1]), int(p[2]), (p[3] if len(p) > 3 else 1.0)
    if s == 'transparent':
        return 0, 0, 0, 0.0
    if s in ('white', '#fff'):
        return 255, 255, 255, 1.0
    return 0, 0, 0, 1.0


def font(spec):
    m = re.match(r'(\d+)\s+([\d.]+)px', spec or '')
    w, size = (int(m.group(1)), float(m.group(2))) if m else (500, 20.0)
    w = 700 if w >= 650 else 600 if w >= 550 else 500
    key = (w, round(size))
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(FONTS[w], round(size))
    return _fonts[key]


def load_image(src):
    if src in _images:
        return _images[src]
    im = None
    try:
        if src.startswith('data:'):
            raw = base64.b64decode(src.split(',', 1)[1])
        else:
            req = urllib.request.Request(src, headers={'User-Agent': 'Mozilla/5.0 (E7 Gear Planner)'})
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
        im = Image.open(io.BytesIO(raw)).convert('RGBA')
    except Exception:
        im = None
    _images[src] = im
    return im


class Paint:
    def __init__(self, w, h):
        self.W, self.H = w, h
        self.img = Image.new('RGBA', (w, h), (0, 0, 0, 255))
        self.st = {'fill': '#000', 'stroke': '#000', 'lw': 1.0, 'font': '500 20px', 'align': 'left', 'alpha': 1.0, 'clip': None}
        self.stack, self.path, self.grads = [], [], {}

    # ---- styles
    def layer(self, style, mask):
        """Paint `style` (colour or gradient) through `mask` (L image, full size), only where the mask is."""
        from PIL import ImageChops
        if self.st['clip'] is not None:
            mask = ImageChops.multiply(mask, self.st['clip'])
        box = mask.getbbox()
        if not box:
            return
        a = self.st['alpha']
        m = mask.crop(box)
        if isinstance(style, dict):
            lay = self.gradient(style).crop(box)
        else:
            r, g, b, ca = color(style)
            lay = Image.new('RGBA', m.size, (r, g, b, 255))
            a *= ca
        if a < 1:
            m = m.point(lambda v: int(v * a))
        lay.putalpha(ImageChops.multiply(lay.getchannel('A'), m))
        part = Image.alpha_composite(self.img.crop(box), lay)
        self.img.paste(part, box[:2])

    def gradient(self, g):
        import numpy as np
        stops = sorted(g['stops'], key=lambda s: s[0])
        ys, xs = np.mgrid[0:self.H, 0:self.W].astype(np.float32)
        if g['type'] == 'linear':
            x0, y0, x1, y1 = g['args']
            dx, dy = x1 - x0, y1 - y0
            t = ((xs - x0) * dx + (ys - y0) * dy) / max(1e-6, dx * dx + dy * dy)
        else:
            x0, y0, r0, x1, y1, r1 = g['args']
            t = (np.hypot(xs - x1, ys - y1) - r0) / max(1e-6, r1 - r0)
        t = np.clip(t, 0, 1)
        out = np.zeros((self.H, self.W, 4), np.float32)
        cols = [(p, color(c)) for p, c in stops]
        pos = np.array([p for p, _ in cols], np.float32)
        for ch in range(4):
            vals = np.array([c[ch] if ch < 3 else c[3] * 255 for _, c in cols], np.float32)
            out[..., ch] = np.interp(t, pos, vals)
        return Image.fromarray(out.astype(np.uint8), 'RGBA')

    def style_of(self, v):
        return self.grads.get(v['grad']) if isinstance(v, dict) and 'grad' in v else v

    # ---- shapes
    def shape_mask(self, stroke=False):
        pts = []
        for kind, *a in self.path:
            if kind == 'rrect':
                x, y, w, h, r = a; pts += [(x, y), (x + w, y + h)]
            elif kind == 'poly':
                pts += list(a[0])
            elif kind == 'circle':
                cx, cy, r = a; pts += [(cx - r, cy - r), (cx + r, cy + r)]
        full = Image.new('L', (self.W, self.H), 0)
        if not pts:
            return full
        pad = self.st['lw'] + 2
        x0 = max(0, int(min(p[0] for p in pts) - pad)); y0 = max(0, int(min(p[1] for p in pts) - pad))
        x1 = min(self.W, int(max(p[0] for p in pts) + pad + 1)); y1 = min(self.H, int(max(p[1] for p in pts) + pad + 1))
        if x1 <= x0 or y1 <= y0:
            return full
        big = Image.new('L', ((x1 - x0) * SS, (y1 - y0) * SS), 0)
        d = ImageDraw.Draw(big)
        lw = max(1, round(self.st['lw'] * SS))
        T = lambda x, y: ((x - x0) * SS, (y - y0) * SS)
        for kind, *a in self.path:
            if kind == 'rrect':
                x, y, w, h, r = a
                box = T(x, y) + T(x + w, y + h)
                if stroke:
                    d.rounded_rectangle(box, r * SS, outline=255, width=lw)
                else:
                    d.rounded_rectangle(box, r * SS, fill=255)
            elif kind == 'poly' and len(a[0]) > 2:
                q = [T(px, py) for px, py in a[0]]
                if stroke:
                    d.line(q + [q[0]], fill=255, width=lw)
                else:
                    d.polygon(q, fill=255)
            elif kind == 'circle':
                cx, cy, r = a
                box = T(cx - r, cy - r) + T(cx + r, cy + r)
                if stroke:
                    d.ellipse(box, outline=255, width=lw)
                else:
                    d.ellipse(box, fill=255)
        full.paste(big.resize((x1 - x0, y1 - y0), Image.LANCZOS), (x0, y0))
        return full

    # ---- the canvas calls
    def run(self, ops):
        for op in ops:
            name, args = op[0], op[1:]
            getattr(self, 'op_' + name, lambda *a: None)(*args)
        return self.img

    def op_set(self, prop, value):
        key = {'fillStyle': 'fill', 'strokeStyle': 'stroke', 'lineWidth': 'lw', 'font': 'font', 'textAlign': 'align', 'globalAlpha': 'alpha'}.get(prop)
        if key:
            self.st[key] = self.style_of(value) if key in ('fill', 'stroke') else value

    def op_grad(self, gid, kind, args):
        self.grads[gid] = {'type': kind, 'args': args, 'stops': []}

    def op_stop(self, gid, pos, col):
        self.grads[gid]['stops'].append((pos, col))

    def op_fillRect(self, x, y, w, h):
        m = Image.new('L', (self.W, self.H), 0)
        ImageDraw.Draw(m).rectangle((x, y, x + w - 1, y + h - 1), fill=255)
        self.layer(self.st['fill'], m)

    def op_beginPath(self):
        self.path = []

    def op_roundRect(self, x, y, w, h, r):
        self.path.append(('rrect', x, y, w, h, r if not isinstance(r, list) else r[0]))

    def op_arc(self, cx, cy, r, a0=0, a1=6.3):
        if a1 - a0 >= 6.2:
            self.path.append(('circle', cx, cy, r))

    def op_lineTo(self, x, y):
        if not self.path or self.path[-1][0] != 'poly' or self.path[-1][2]:
            self.path.append(['poly', [], False])
        self.path[-1][1].append((x, y))

    def op_moveTo(self, x, y):
        self.path.append(['poly', [(x, y)], False])

    def op_closePath(self):
        if self.path and self.path[-1][0] == 'poly':
            self.path[-1][2] = True

    def op_fill(self):
        self.path = [(p[0], p[1]) if p[0] == 'poly' else p for p in self.path]
        self.layer(self.st['fill'], self.shape_mask())

    def op_stroke(self):
        self.path = [(p[0], p[1]) if p[0] == 'poly' else p for p in self.path]
        self.layer(self.st['stroke'], self.shape_mask(stroke=True))

    def op_clip(self):
        self.path = [(p[0], p[1]) if p[0] == 'poly' else p for p in self.path]
        m = self.shape_mask()
        if self.st['clip'] is not None:
            from PIL import ImageChops
            m = ImageChops.multiply(m, self.st['clip'])
        self.st['clip'] = m

    def op_save(self):
        self.stack.append(dict(self.st))

    def op_restore(self):
        if self.stack:
            self.st = self.stack.pop()

    def op_fillText(self, text, x, y):
        m = Image.new('L', (self.W, self.H), 0)
        anchor = {'right': 'rs', 'center': 'ms', 'end': 'rs'}.get(self.st['align'], 'ls')
        ImageDraw.Draw(m).text((x, y), str(text), font=font(self.st['font']), fill=255, anchor=anchor)
        self.layer(self.st['fill'], m)

    def op_drawImage(self, src, dx, dy, dw=None, dh=None):
        from PIL import ImageChops
        im = load_image(src)
        if im is None:
            return
        dw, dh = dw or im.width, dh or im.height
        if dw < 1 or dh < 1:
            return
        im = im.resize((max(1, round(dw)), max(1, round(dh))), Image.LANCZOS)
        lay = Image.new('RGBA', (self.W, self.H), (0, 0, 0, 0))
        lay.paste(im, (round(dx), round(dy)))
        mask = lay.getchannel('A')
        if self.st['clip'] is not None:
            mask = ImageChops.multiply(mask, self.st['clip'])
        if self.st['alpha'] < 1:
            mask = mask.point(lambda v: int(v * self.st['alpha']))
        box = mask.getbbox()
        if not box:
            return
        part = lay.crop(box); part.putalpha(mask.crop(box))
        self.img.paste(Image.alpha_composite(self.img.crop(box), part), box[:2])


def render(body):
    w, h = int(body.get('w') or 1920), int(body.get('h') or 1080)
    if not (100 <= w <= 4000 and 100 <= h <= 4000):
        raise ValueError('bad size')
    img = Paint(w, h).run(body.get('ops') or [])
    buf = io.BytesIO()
    img.convert('RGB').save(buf, 'PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
