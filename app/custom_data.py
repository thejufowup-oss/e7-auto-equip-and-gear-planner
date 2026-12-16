"""Heroes and artifacts added by the user (for ones newer than the planner), and reading them from a game screenshot.

Everything runs on this PC: the screenshot comes from the bridge or from a file the user picks, and text is read
with the Windows OCR engine through bridge\\windows_ocr.ps1. Additions are kept in custom.json next to this file."""
import base64
import io
import json
import os
import re
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.join(HERE, 'bridge')
CUSTOM_FILE = os.path.join(HERE, 'custom.json')
OCR_SCRIPT = os.path.join(BRIDGE, 'windows_ocr.ps1')
CAPTURE = os.path.join(HERE, 'capture')

STATS = [('critical hit chance', 'cr'), ('critical hit damage', 'cd'), ('effect resistance', 'res'), ('effectiveness', 'eff'),
         ('attack', 'atk'), ('defense', 'def'), ('health', 'hp'), ('speed', 'spd')]
ELEMENTS = {'fire': 'fire', 'ice': 'ice', 'earth': 'wind', 'wind': 'wind', 'nature': 'wind', 'light': 'light', 'dark': 'dark',
            'aether': 'aether', 'ether': 'aether'}
CLASSES = {'warrior': 'warrior', 'knight': 'knight', 'thief': 'assassin', 'assassin': 'assassin', 'ranger': 'ranger',
           'mage': 'mage', 'soul weaver': 'manauser', 'soulweaver': 'manauser'}
UI_WORDS = {'stats', 'search', 'equip', 'unequip', 'manage', 'equipment', 'lv', 'max', 'all', 'hero', 'transmission', 'set',
            'effect', 'no', 'cancer', 'sagittarius', 'gemini', 'pisces', 'leo', 'virgo', 'libra', 'scorpio', 'aries', 'taurus',
            'capricorn', 'aquarius'}


# ---------- stored additions ----------
def load():
    try:
        with open(CUSTOM_FILE, encoding='utf-8') as f:
            data = json.load(f)
        return {'heroes': data.get('heroes') or {}, 'artifacts': data.get('artifacts') or {}}
    except (OSError, ValueError):
        return {'heroes': {}, 'artifacts': {}}


def save(data):
    heroes = {str(k)[:60]: v for k, v in (data.get('heroes') or {}).items() if isinstance(v, dict)}
    artifacts = {str(k)[:60]: v for k, v in (data.get('artifacts') or {}).items() if isinstance(v, list)}
    out = {'heroes': heroes, 'artifacts': artifacts}
    tmp = CUSTOM_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(out, f, separators=(',', ':'))
    os.replace(tmp, CUSTOM_FILE)
    return out


# ---------- screenshot from the game, through the bridge ----------
def capture_game(timeout=25):
    """Ask the bridge for a full-resolution picture of the game window. Returns the PNG path."""
    ident = int(time.time() * 1000)
    shot = os.path.join(BRIDGE, 'crops', 'newentry.png')
    before = os.path.getmtime(shot) if os.path.exists(shot) else 0
    cmd = {'id': ident, 'actions': [['crop', 0, 0, 2882, 1621, 'newentry'], ['stats']]}
    tmp = os.path.join(BRIDGE, 'cmd.json.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cmd, f)
    os.replace(tmp, os.path.join(BRIDGE, 'cmd.json'))
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(.4)
        try:
            with open(os.path.join(BRIDGE, 'result.json'), encoding='utf-8') as f:
                res = json.load(f)
        except (OSError, ValueError):
            continue
        if res.get('id') == ident:
            if not res.get('ok'):
                raise RuntimeError(res.get('error') or 'The bridge could not take the picture.')
            if os.path.exists(shot) and os.path.getmtime(shot) > before:
                # on a character's page the bridge also reads the stat column itself, digit by digit
                capture_game.stats = next((e['stats'] for e in res.get('log') or [] if isinstance(e, dict) and e.get('stats')), None)
                return shot
    raise RuntimeError('The bridge did not answer. Check that it is running and that Epic Seven is open.')


def save_upload(data_url):
    m = re.match(r'data:image/(png|jpe?g|webp|bmp);base64,(.+)$', data_url or '', re.S)
    if not m:
        raise RuntimeError('That file is not a PNG, JPEG, WebP or BMP picture.')
    raw = base64.b64decode(m.group(2))
    if len(raw) > 25_000_000:
        raise RuntimeError('That picture is too large.')
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(raw)).convert('RGB')
    except Exception:
        raise RuntimeError('That picture could not be opened. Use a PNG or JPEG screenshot.')
    os.makedirs(CAPTURE, exist_ok=True)
    path = os.path.join(CAPTURE, 'upload.png')
    im.save(path)
    return path


# ---------- reading text ----------
def _ocr_file(path):
    env = dict(os.environ, E7_MOUSE_OCR_FRAME=path)
    env.pop('E7_MOUSE_OCR_SERVE', None)
    out = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', OCR_SCRIPT],
                         capture_output=True, text=True, encoding='utf-8', env=env, timeout=60, creationflags=0x08000000)
    line = (out.stdout or '').strip().splitlines()
    reply = json.loads(line[-1]) if line else {'error': 'no answer from Windows OCR'}
    if 'error' in reply:
        raise RuntimeError('Text recognition: ' + reply['error'])
    words = reply.get('words') or []
    return [words] if isinstance(words, dict) else words


def read_words(path):
    """OCR a screenshot in two overlapping halves, each enlarged 2x (small game text reads much better that way).
    Returns [(text, x0, y0, x1, y1)] in the picture's own pixels."""
    from PIL import Image
    im = Image.open(path).convert('RGB')
    if im.width > 2000:                                  # very large screenshots: bring to a game-like size first
        k = 2000 / im.width
        im = im.resize((2000, round(im.height * k)), Image.LANCZOS)
    else:
        k = 1.0
    W, H = im.size
    zoom = max(1.0, min(2.0, 2500 / max(W * .6, H)))
    tiles = [(0, 0, int(W * .6), H), (int(W * .4), 0, W, H)]
    os.makedirs(CAPTURE, exist_ok=True)
    words = []
    for i, (x0, y0, x1, y1) in enumerate(tiles):
        tile = im.crop((x0, y0, x1, y1))
        tile = tile.resize((round(tile.width * zoom), round(tile.height * zoom)), Image.LANCZOS)
        p = os.path.join(CAPTURE, f'ocr{i}.png')
        tile.save(p)
        for w in _ocr_file(p):
            bx = w['box']
            words.append((w['text'], (x0 + bx[0] / zoom) / k, (y0 + bx[1] / zoom) / k, (x0 + bx[2] / zoom) / k, (y0 + bx[3] / zoom) / k))
    # the halves overlap: drop words read twice
    out = []
    for w in sorted(words, key=lambda w: (w[2], w[1])):
        if not any(o[0] == w[0] and abs(o[1] - w[1]) < 8 and abs(o[2] - w[2]) < 8 for o in out):
            out.append(w)
    return out, (round(W / k), round(H / k))


def _lines(words):
    """Group words into text lines: [(text, x0, y0, x1, y1, height, [words])]."""
    rows = []
    for w in sorted(words, key=lambda w: ((w[2] + w[4]) / 2, w[1])):
        mid, h = (w[2] + w[4]) / 2, w[4] - w[2]
        for r in rows:
            if abs(r['mid'] - mid) < max(6, h * .55) and -h < w[1] - r['x1'] < max(h * 2.5, 320):
                r['w'].append(w); r['x1'] = max(r['x1'], w[3]); break
        else:
            rows.append({'mid': mid, 'x1': w[3], 'w': [w]})
    out = []
    for r in rows:
        ws = sorted(r['w'], key=lambda w: w[1])
        out.append((' '.join(w[0] for w in ws), ws[0][1], min(w[2] for w in ws), ws[-1][3], max(w[4] for w in ws),
                    max(w[4] - w[2] for w in ws), ws))
    return out


NUM = re.compile(r'(\d[\d,.]*)\s*(%?)')


def _stat_hits(lines):
    hits = []
    for text, x0, y0, x1, y1, h, ws in lines:
        low = text.lower()
        for label, key in STATS:
            i = low.find(label)
            if i < 0:
                continue
            if key == 'eff' and 'effect resistance' in low:
                continue
            m = NUM.search(text[i + len(label):].replace(' ', ''))
            if not m:
                # label and value far apart (the Inventory's detail panel): the number alone on the same row, to the right
                mid = (y0 + y1) / 2
                side = [l for l in lines if l[1] > x1 and abs((l[2] + l[4]) / 2 - mid) < max(8, h * .6)
                        and re.fullmatch(r'\d[\d,.]*\s*%?', l[0].strip())]
                if side:
                    m = NUM.search(min(side, key=lambda l: l[1])[0].replace(' ', ''))
            if m:
                v = float(m.group(1).replace(',', '')) if m.group(1).replace(',', '').replace('.', '', 1).isdigit() else None
                if v is not None:
                    hits.append({'key': key, 'value': v, 'pct': bool(m.group(2)), 'x': x0, 'y': y0})
            break
    return hits


def parse_hero(words, size):
    W, H = size
    lines = _lines(words)
    hits = _stat_hits(lines)
    # The stat panel is a column of labels: keep the hits that line up with the most other stats.
    best = []
    for h in hits:
        col = [g for g in hits if abs(g['x'] - h['x']) < W * .012]
        if len({g['key'] for g in col}) > len({g['key'] for g in best}):
            best = col
    stats = {}
    for g in sorted(best, key=lambda g: g['y']):
        stats.setdefault(g['key'], g['value'])
    # Name: the tallest plain-word line in the top quarter of the screen.
    name = None
    cands = [l for l in lines if l[2] < H * .25 and re.fullmatch(r"[A-Za-z][A-Za-z '&.\-]{1,40}", l[0])
             and not set(l[0].lower().split()) & UI_WORDS]
    if cands:
        name = max(cands, key=lambda l: l[5])[0].strip()
    top = ' '.join(l[0].lower() for l in lines if l[2] < H * .35)
    element = next((v for k, v in ELEMENTS.items() if re.search(r'\b' + k + r'\b', top)), None)
    role = next((v for k, v in CLASSES.items() if re.search(r'\b' + k + r'\b', top)), None)
    return {'name': name, 'element': element, 'role': role,
            'base': [stats.get(d) for d in ('atk', 'hp', 'def', 'spd', 'cr', 'cd', 'eff', 'res')]}


def parse_artifact(words, size):
    W, H = size
    lines = _lines(words)
    hits = [h for h in _stat_hits(lines) if h['key'] in ('atk', 'hp')]
    pair = None
    for a in (h for h in hits if h['key'] == 'atk' and h['value'] <= 1000):
        for b in (h for h in hits if h['key'] == 'hp' and h['value'] <= 6000):
            if abs(a['x'] - b['x']) < W * .05 and 0 < b['y'] - a['y'] < H * .15:
                pair = (a, b); break
        if pair:
            break
    level = None
    for text, *_ in lines:
        m = re.search(r'\+(\d{1,2})\b', text)                    # art behind the badge can leave stray digits before the +
        if m and int(m.group(1)) <= 30:
            level = int(m.group(1)); break
    name = None
    if pair:
        above = [l for l in lines if l[4] < pair[0]['y'] and pair[0]['y'] - l[4] < H * .3 and abs(l[1] - pair[0]['x']) < W * .15
                 and re.fullmatch(r"[A-Za-z][A-Za-z '&.\-]{2,40}", l[0]) and not set(l[0].lower().split()) & UI_WORDS
                 and l[0].lower() not in ('epic', 'heroic', 'rare', 'good', 'normal', 'artifact')]
        if above:
            name = max(above, key=lambda l: (l[5], l[2]))[0].strip()
    return {'name': name, 'atk': pair[0]['value'] if pair else None, 'hp': pair[1]['value'] if pair else None, 'level': level}


EE_KEYS = {'atk': 'att_rate', 'hp': 'max_hp_rate', 'def': 'def_rate', 'spd': 'speed', 'cr': 'cri', 'eff': 'acc', 'res': 'res'}


def panel_name(words, size, zone=(1300, 282, 1500, 345)):
    """The item name in the Inventory's detail panel: the words beside the picture, above the level line."""
    k = size[0] / 1549
    if not any('inventory' in w[0].lower() and w[2] < 100 * k for w in words):
        return None
    skip = ('epic', 'heroic', 'rare', 'good', 'normal', 'artifact', 'exclusive', 'equipment')
    zx0, zy0, zx1, zy1 = zone
    zone = [w for w in words if zx0 * k < (w[1] + w[3]) / 2 < zx1 * k and zy0 * k < (w[2] + w[4]) / 2 < zy1 * k
            and w[0].lower().strip(' .,') not in skip and not re.search(r'\d|/', w[0])]
    zone.sort(key=lambda w: (round((w[2] + w[4]) / 2 / (18 * k)), w[1]))
    return ' '.join(w[0] for w in zone).strip() or None


def parse_ee(words, size):
    """An exclusive equipment's details: its one stat (the first stat line with a believable value), the name when
    the picture is the Inventory, and all the text, in which the planner looks for the character's name."""
    lines = _lines(words)
    hits = [h for h in _stat_hits(lines) if h['key'] in EE_KEYS and 1 <= h['value'] <= 30
            and (h['pct'] or h['key'] == 'spd')]
    hit = min(hits, key=lambda h: h['y']) if hits else None
    return {'name': panel_name(words, size, (1165, 255, 1420, 312)), 'type': EE_KEYS[hit['key']] if hit else None,
            'value': int(hit['value']) if hit else None, 'text': ' '.join(l[0] for l in lines)[:4000]}


def inventory_ee(path, words, size, ee):
    """The game's Inventory with an exclusive equipment selected: the stat's name from the text and its value
    digit by digit (general text recognition often misses the large bold number)."""
    import inv_reader
    k = size[0] / 1549
    if not any('inventory' in w[0].lower() and w[2] < 100 * k for w in words):
        return ee
    row = ' '.join(w[0] for w in sorted(words, key=lambda w: w[1])
                   if w[1] > 1040 * k and 385 * k < (w[2] + w[4]) / 2 < 440 * k).lower()
    key = next((key for label, key in STATS if label in row and key in EE_KEYS), None)
    v = inv_reader.read_value(inv_reader.standard(path), (1380, 392, 1495, 434))
    digits = v['pct'] if v['faint'] and v['pct'] else v['plain']
    if key and digits.isdigit() and 1 <= int(digits) <= 30:
        ee = dict(ee, type=EE_KEYS[key], value=int(digits))
    return ee


def inventory_artifact(path, words, size):
    """The game's Inventory with an artifact selected: its panel is read digit by digit, the way the inventory
    scan does it. None when the picture is another screen."""
    from PIL import Image
    import inv_reader
    W, H = size
    k = W / 1549
    if not any('inventory' in w[0].lower() and w[2] < 100 * k for w in words):
        return None
    im = Image.open(path).convert('RGB')
    f = im.width / 1549
    d = im.crop(tuple(round(v * f) for v in (1045, 180, 1500, 610)))
    d = d.resize((455, round(d.height * 455 / d.width)), Image.BILINEAR)
    atk, hp, level = inv_reader.read_artifact_detail(d)
    if atk is None and hp is None:
        return None
    return {'name': panel_name(words, size), 'atk': atk, 'hp': hp, 'level': level}


def preview(path, width=1280):
    from PIL import Image
    im = Image.open(path).convert('RGB')
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=86)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode(), im.size


def read(body):
    """body: {"source": "game"} or {"image": "data:image/...;base64,..."}. Returns what was read, for the user to check."""
    capture_game.stats = None
    path = capture_game() if body.get('source') == 'game' else save_upload(body.get('image'))
    words, size = read_words(path)
    img, psize = preview(path)
    hero = parse_hero(words, size)
    stats = capture_game.stats if body.get('source') == 'game' else None
    if isinstance(stats, dict):
        hero['base'] = [stats.get(d) for d in ('atk', 'hp', 'def', 'spd', 'cr', 'cd', 'eff', 'res')]
    artifact, ee = parse_artifact(words, size), parse_ee(words, size)
    try:                                   # the Inventory's own detail panel is read the way the inventory scan reads it
        artifact = inventory_artifact(path, words, size) or artifact
        if not ee.get('value'):
            ee = inventory_ee(path, words, size, ee)
    except Exception:
        pass
    return {'image': img, 'size': size, 'preview': psize, 'hero': hero, 'artifact': artifact, 'ee': ee,
            'lines': [l[0] for l in _lines(words)][:120]}


# ---------- portraits for the inventory reader ----------
def add_faces(templates):
    """Add the portraits of user-added heroes to the inventory reader's face templates."""
    import numpy as np
    from PIL import Image
    import inv_reader
    extra = []
    for name, h in load()['heroes'].items():
        m = re.match(r'data:image/[a-z]+;base64,(.+)$', h.get('icon') or '', re.S)
        if not m:
            continue
        try:
            icon = Image.open(io.BytesIO(base64.b64decode(m.group(1))))
            extra.append((name, inv_reader.face_icon_vec(icon)))
        except Exception:
            continue
    if not extra:
        return 0
    labels, M = templates.k['faces']
    templates.k['faces'] = (list(labels) + [n for n, _ in extra], np.vstack([M] + [v[None, :] for _, v in extra]))
    return len(extra)
