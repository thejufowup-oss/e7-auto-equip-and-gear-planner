"""E7 Gear Planner helper.

Runs on your PC next to "E7 Gear Planner.html" and lets the planner scan your gear from the game:
  1. Starts Fribbels' own scanner script (data/py/scanner.py in the Fribbels install), which records
     Epic Seven's network traffic while you log in. Needs Python and Npcap, same as Fribbels' importer.
  2. When you finish the scan, sends the recording to Fribbels' decoding service, exactly as the
     Fribbels app does, and converts the reply into gear.txt (same format as Fribbels' export).
  3. Saves gear.txt into Documents\\FribbelsOptimizerSaves (the old one is kept as gear.previous.txt).

The planner talks to this helper on http://127.0.0.1:8765. Only this computer can connect.
Start it with "Start E7 planner.bat". Close the window to stop it.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fribbels_convert import convert  # noqa: E402

VERSION = 3
PORT = 8765
HERE = os.path.dirname(os.path.abspath(__file__))
PLANNER = os.path.join(HERE, 'E7 Gear Planner.html')
CONFIG = os.path.join(HERE, 'planner_helper.json')
BRIDGE = os.path.join(HERE, 'bridge')     # e7_bridge.py runs here (as administrator) and does the clicking


def documents_folder():
    if os.name == 'nt':
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:   # CSIDL_PERSONAL, follows OneDrive moves
                return buf.value
        except Exception:
            pass
    return os.path.join(os.path.expanduser('~'), 'Documents')


def load_config():
    try:
        with open(CONFIG, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def find_scanner(cfg):
    candidates = [cfg.get('scanner')] if cfg.get('scanner') else []
    for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)'),
                 os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs')):
        if root:
            candidates.append(os.path.join(root, 'FribbelsE7Optimizer', 'data', 'py', 'scanner.py'))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


CFG = load_config()
DECODER = CFG.get('decoder') or 'https://krivpfvxi0.execute-api.us-west-2.amazonaws.com/dev/getItems'   # Fribbels' service (scanner.js)
SCANNER = find_scanner(CFG)
SAVES = CFG.get('saves') or os.path.join(documents_folder(), 'FribbelsOptimizerSaves')


def log(msg):
    print(time.strftime('%H:%M:%S ') + msg, flush=True)


class Scan:
    """One scan at a time: idle -> scanning -> reading -> done | error."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state, self.message, self.proc, self.out, self.err = 'idle', '', None, [], []
        self.started = None
        self.summary = None
        self.result = None

    def info(self):
        return {'state': self.state, 'message': self.message, 'summary': self.summary,
                'seconds': round(time.time() - self.started) if self.started and self.state == 'scanning' else None}

    def start(self):
        with self.lock:
            if self.state in ('scanning', 'reading'):
                return False, 'A scan is already running.'
            if not SCANNER:
                return False, ('Fribbels\' scanner was not found. Install the Fribbels optimizer, or put its path in '
                               'planner_helper.json as {"scanner": "...\\\\data\\\\py\\\\scanner.py"}.')
            self.out, self.err, self.summary, self.result = [], [], None, None
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
            flags = 0x08000000 if os.name == 'nt' else 0     # CREATE_NO_WINDOW
            try:
                self.proc = subprocess.Popen([sys.executable, '-u', SCANNER], cwd=os.path.dirname(SCANNER), env=env,
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             text=True, encoding='utf-8', errors='replace', creationflags=flags)
            except OSError as e:
                return False, f'Could not start the scanner: {e}'
            threading.Thread(target=self._pump, args=(self.proc.stdout, self.out), daemon=True).start()
            threading.Thread(target=self._pump, args=(self.proc.stderr, self.err), daemon=True).start()
            self.state, self.message, self.started = 'scanning', 'Recording. Open Epic Seven and log in to the lobby.', time.time()
            log('Scan started. Waiting for the game to log in.')
            return True, ''

    @staticmethod
    def _pump(stream, sink):
        for line in iter(stream.readline, ''):
            sink.append(line)

    def stop(self):
        with self.lock:
            if self.state != 'scanning':
                return False, 'No scan is running.'
            if self.proc.poll() is not None:
                self._fail('The scanner stopped by itself. ' + self._stderr_hint())
                return False, self.message
            self.state, self.message = 'reading', 'Reading your gear. This can take up to a minute.'
        threading.Thread(target=self._finish, daemon=True).start()
        return True, ''

    def cancel(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
            self.state, self.message = 'idle', 'Scan cancelled.'
            log('Scan cancelled.')
        return True, ''

    def _stderr_hint(self):
        text = ''.join(self.err)
        if 'Npcap' in text or 'winpcap' in text.lower() or 'No libpcap' in text:
            return 'Npcap does not seem to be installed. Install it from npcap.com (the same requirement as Fribbels\' importer).'
        if 'Permission' in text or 'Operation not permitted' in text:
            return 'Npcap is limited to administrators. Right-click "Start E7 planner.bat" and choose Run as administrator.'
        tail = [l.strip() for l in self.err if l.strip() and 'Failed to execute' not in l and 'No IPv4 address' not in l][-3:]
        return ('Scanner said: ' + ' | '.join(tail)) if tail else ''

    def _fail(self, msg):
        self.state, self.message = 'error', msg.strip()
        log('Scan failed: ' + self.message)

    def _finish(self):
        try:
            for _ in range(3):
                self.proc.stdin.write('END\n')
            self.proc.stdin.flush()
            deadline = time.time() + 90
            while time.time() < deadline and not any('DONE' in l for l in self.out):
                if self.proc.poll() is not None and not any('DONE' in l for l in self.out):
                    time.sleep(0.5)
                    if not any('DONE' in l for l in self.out):
                        return self._fail('The scanner stopped before finishing. ' + self._stderr_hint())
                time.sleep(0.2)
            if not any('DONE' in l for l in self.out):
                self.proc.kill()
                return self._fail('The scanner did not finish within 90 seconds. Try again.')
            chunks = [''.join(c.split()) for c in ''.join(self.out).split('&')]
            data = [c for c in chunks if c and 'DONE' not in c]
            log(f'Captured {len(data)} blocks ({sum(map(len, data)) // 2 // 1024} KB). Sending to Fribbels\' decoder.')
            if not data:
                return self._fail('Nothing was captured. Start the scan with Epic Seven closed, then log in to the lobby '
                                  'before finishing. If it still finds nothing, check that Npcap is installed and turn off any VPN.')
            body = json.dumps({'data': data}).encode()
            req = urllib.request.Request(DECODER, data=body, headers={'Content-Type': 'application/json'}, method='POST')
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    response = json.loads(r.read().decode('utf-8'))
            except urllib.error.URLError as e:
                return self._fail(f'Could not reach Fribbels\' decoding service: {getattr(e, "reason", e)}. Check your internet connection.')
            if response.get('status') != 'SUCCESS':
                return self._fail('Fribbels\' service received the recording but could not read gear from it. Scan again from a closed game.')
            gear = convert(response)
            if not gear['items']:
                return self._fail('The recording had no gear in it. Close the game fully, start the scan, then log in again.')
            path = self._save(gear)
            self.result = gear
            self.summary = {'items': len(gear['items']), 'heroes': len(gear['heroes']), 'saved': path, 'time': int(time.time() * 1000),
                            'level0': sum(1 for i in gear['items'] if not i.get('level'))}
            self.state, self.message = 'done', f'Found {len(gear["items"])} pieces of gear and {len(gear["heroes"])} characters.'
            log(self.message + f' Saved to {path}')
        except Exception as e:     # keep the helper alive whatever happens
            self._fail(f'Unexpected problem while reading the scan: {e!r}')

    @staticmethod
    def _save(gear):
        text = json.dumps(gear, separators=(',', ':'))
        os.makedirs(os.path.join(HERE, 'scans'), exist_ok=True)
        with open(os.path.join(HERE, 'scans', time.strftime('gear %Y-%m-%d %H%M.txt')), 'w', encoding='utf-8') as f:
            f.write(text)
        try:
            os.makedirs(SAVES, exist_ok=True)
            target = os.path.join(SAVES, 'gear.txt')
            if os.path.exists(target):
                shutil.copy2(target, os.path.join(SAVES, 'gear.previous.txt'))
            tmp = target + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(text)
            os.replace(tmp, target)
            return target
        except OSError as e:
            log(f'Could not write to the Fribbels folder ({e}); the scan is in the scans folder instead.')
            return os.path.join(HERE, 'scans')


def _read(name):
    try:
        with open(os.path.join(BRIDGE, name), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# The set badge on each gear tile of the hero page (top-left of each tile, page scaled to 1549 wide).
# The game lets a piece's set be changed, so the scan reads the set instead of trusting the gear file.
HERO_TILES = {'Weapon': (493, 338), 'Helmet': (493, 464), 'Armor': (493, 590),
              'Necklace': (1049, 338), 'Ring': (1049, 464), 'Boots': (1049, 590)}
_SETS_READ = {}


def hero_sets(page):
    """{slot: set name} read from the badges on the hero page the bridge saved (None if it can't)."""
    path = os.path.join(BRIDGE, page)
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key in _SETS_READ:
        return _SETS_READ[key]
    out = None
    try:
        import inv_reader
        from PIL import Image
        im = Image.open(path).convert('RGB')
        im = im.resize((1549, round(im.height * 1549 / im.width)), Image.BILINEAR)
        T = inv_reader.Templates()
        out = {}
        for slot, (x0, t) in HERO_TILES.items():
            best = (None, -1)
            for dx in (-3, -1, 1, 3):
                for dy in (-3, -1, 1, 3):
                    crop = im.crop((x0 + dx + 73, t + dy + 69, x0 + dx + 105, t + dy + 101))
                    name, score = T.best('set', inv_reader.vec_rgb(crop))
                    if score > best[1]:
                        best = (name, score)
            if best[0] and best[1] >= .62:
                out[slot] = {'set': best[0], 'score': round(best[1], 3)}
    except Exception:
        out = None
    _SETS_READ.clear()
    _SETS_READ[key] = out
    return out


# The game marks a substat changed with a gem by a small circle of arrows right after its name in the piece's popup.
# The bridge saves each popup a character scan opens; this finds the mark on the four substat lines.
GEM_LINES = (131, 181, 231, 282)            # middle of each substat line in the popup, 792 px wide
_GEMS_READ = {}


def gem_marks(image):
    """[bool, bool, bool, bool] for the four substat lines of a saved slot popup, or None if it can't be read."""
    path = os.path.join(BRIDGE, image)
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key in _GEMS_READ:
        return _GEMS_READ[key]
    out = None
    try:
        import numpy as np
        from PIL import Image
        im = Image.open(path).convert('RGB')
        im = im.resize((792, round(im.height * 792 / im.width)), Image.BILINEAR)
        a = np.asarray(im).astype(int)[:, :490]                  # the names side of the panel
        lum = (a[:, :, 0] * 3 + a[:, :, 1] * 6 + a[:, :, 2]) / 10
        mask = (lum > np.median(lum) + 35) & (a.max(2) - a.min(2) < 40)
        out = []
        for mid in GEM_LINES:
            y0, y1 = max(0, mid - 22), min(a.shape[0], mid + 22)
            band, cols = mask[y0:y1], mask[y0:y1].any(0)
            runs, x = [], 0
            while x < len(cols):
                if cols[x]:
                    s0 = x
                    while x < len(cols) and cols[x]:
                        x += 1
                    if runs and s0 - runs[-1][1] <= 2:
                        runs[-1][1] = x
                    else:
                        runs.append([s0, x])
                x += 1
            if len(runs) < 2:
                out.append(False)
                continue
            (p0, p1), (q0, q1) = runs[-2], runs[-1]
            ys = np.where(band[:, q0:q1].any(1))[0]
            h, w = ys[-1] - ys[0] + 1, q1 - q0
            icon_lum, text_lum = lum[y0:y1, q0:q1][band[:, q0:q1]].mean(), lum[y0:y1][band].mean()
            # the mark: about as wide as it is tall, set a little apart from the word, and greyer than the letters
            out.append(bool(q0 - p1 >= 5 and .7 * h <= w <= 1.15 * h and h >= 20 and icon_lum < .9 * text_lum))
    except Exception:
        out = None
    if len(_GEMS_READ) > 20:
        _GEMS_READ.clear()
    _GEMS_READ[key] = out
    return out


def replace_retry(src, dst, tries=12):
    """os.replace, tried again for a moment: Windows refuses it while the bridge has the file open to read it."""
    for n in range(tries):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if n == tries - 1:
                raise
            time.sleep(.08)


def bridge_status():
    beat = _read('status.json') or {}
    alive = bool(beat) and time.time() * 1000 - beat.get('time', 0) < 6000
    progress = _read('progress.json') or {}
    scan = progress.get('scan') if isinstance(progress.get('scan'), dict) else None
    if scan and scan.get('page') and progress.get('done'):
        scan['sets'] = hero_sets(scan['page'])
    if scan and progress.get('done'):
        for sl in scan.get('slots') or []:
            if isinstance(sl, dict) and sl.get('image'):
                sl['mods'] = gem_marks(sl['image'])
    mine = progress if progress and EQUIP['id'] and progress.get('id') == EQUIP['id'] else None
    if mine is None and EQUIP['id']:
        res = _read('result.json') or {}              # refused before it began (the game minimized, say): no progress is written
        if res.get('id') == EQUIP['id'] and res.get('ok') is False:
            mine = {'id': res['id'], 'done': True, 'ok': False, 'error': res.get('error') or 'The bridge could not start the job.', 'slots': []}
    return {'bridge': alive, 'game': bool(beat.get('game')) if alive else False, 'busy': bool(beat.get('busy')) if alive else False,
            'bridgeVersion': beat.get('version'), 'progress': mine}


# ---------- In-app inventory scan: the bridge saves the inventory screens, inv_reader.py reads them ----------
ICON_FILE = os.path.join(HERE, 'icons.json')              # artifact and EE pictures read from the game
INV_FILE = os.path.join(HERE, 'inventory.json')       # the latest inventory scan, in the same format as gear.txt


class InvScan:
    def __init__(self):
        self.state, self.message, self.summary, self.result, self.id, self.roster = 'off', '', None, None, None, None
        self.read_progress = ''
        self.lock = threading.Lock()

    def info(self):
        st = bridge_status()
        prog = _read('progress.json') or {}
        capture = prog.get('step') if prog.get('id') == self.id else None
        if self.state == 'capturing' and prog.get('id') == self.id and prog.get('done'):
            if prog.get('ok') is False:
                self.state, self.message = 'error', prog.get('error') or 'The capture stopped.'
            else:
                self.start_reading()
        elif self.state == 'capturing' and prog.get('id') != self.id:
            res = _read('result.json') or {}          # refused before it began (the game minimized, say): no progress is written
            if res.get('id') == self.id and res.get('ok') is False:
                self.state, self.message = 'error', res.get('error') or 'The capture did not start.'
        mine = prog if prog.get('id') == self.id else {}
        return {'state': self.state, 'message': self.message, 'capture': capture, 'reading': self.read_progress,
                'blank': mine.get('blank', 0), 'screens': mine.get('screens', 0),
                'hasCapture': os.path.exists(os.path.join(BRIDGE, 'scan', 'scan.json')),
                'summary': self.summary, 'bridge': st['bridge'], 'game': st['game']}

    def start(self, body):
        try:
            req = _obj(body)
        except ValueError:
            req = {}
        if self.state in ('capturing', 'reading'):
            return False, 'An inventory scan is already running.'
        try:
            import numpy, PIL  # noqa: F401  the reader needs both
        except ImportError:
            return False, 'The inventory reader needs numpy and Pillow: run "py -3 -m pip install numpy pillow" once.'
        st = bridge_status()
        if not st['bridge']:
            return False, 'The bridge is not running. Double-click "Start E7 planner.bat".'
        if not st['game']:
            return False, 'The bridge cannot see Epic Seven. Start the game first.'
        if st['busy']:
            return False, 'The bridge is busy with another run.'
        what = [w for w in req.get('what', ['gear', 'artifact']) if w in ('gear', 'artifact', 'ee', 'storage')] or ['gear', 'artifact']
        self.roster = req.get('roster') or None
        self.ee_types = req.get('eeTypes') or {}
        self.newest = bool(req.get('newest'))                 # New Gear Scan: top rows of each tab, newest first
        self.reread_what = None
        if self.newest:
            what = ['gear']
        ident = int(time.time() * 1000)
        self.id = EQUIP['id'] = ident
        cmd = {'id': ident, 'invscan': {'what': what, 'focus': False, 'newest': self.newest, 'rows': 2}}
        tmp = os.path.join(BRIDGE, 'cmd.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cmd, f)
        replace_retry(tmp, os.path.join(BRIDGE, 'cmd.json'))
        self.state, self.message, self.summary, self.result = 'capturing', '', None, None
        log('Inventory scan sent to the bridge.')
        return True, ''

    def reread(self, body):
        """Read the screens from the last capture again (no clicking in the game)."""
        try:
            req = _obj(body)
        except ValueError:
            req = {}
        if self.state in ('capturing', 'reading'):
            return False, 'An inventory scan is already running.'
        if not os.path.exists(os.path.join(BRIDGE, 'scan', 'scan.json')):
            return False, 'There is no finished capture to read yet.'
        self.roster = req.get('roster') or None
        self.ee_types = req.get('eeTypes') or {}
        self.newest = False
        self.reread_what = [w for w in (req.get('what') or []) if w in ('gear', 'artifact', 'ee', 'storage')] or None
        self.state, self.message, self.summary, self.result = 'capturing', '', None, None
        self.start_reading()
        return True, ''

    def start_reading(self):
        with self.lock:
            if self.state != 'capturing':
                return
            self.state = 'reading'
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            sys.path.insert(0, HERE)
            import importlib
            import inv_reader
            importlib.reload(inv_reader)
            newest = getattr(self, 'newest', False)
            scan_dir = os.path.join(BRIDGE, 'scan_new' if newest else 'scan')
            T = inv_reader.Templates(os.path.join(HERE, 'inv_templates.json'))
            try:                         # portraits of characters you added yourself, so their gear is recognised
                import custom_data
                custom_data.add_faces(T)
            except Exception as error:
                log(f'Could not add your own characters\' portraits: {error}')
            info = json.load(open(os.path.join(scan_dir, 'scan.json'), encoding='utf-8'))
            what = info.get('what') or []
            asked = getattr(self, 'reread_what', None)
            if asked:                    # reading saved screens again: any part still on disk, not only the last run's
                have = info.get('have') or what
                what = [w for w in asked if w in have] or what
            prev, prev_time = previous_gear()
            roster = self.roster or sorted({h['name'] for h in (prev or {}).get('heroes', []) if h.get('name')}) or None
            cards = []
            if 'gear' in what:
                self.read_progress = 'Reading gear'
                cards = inv_reader.read_gear(scan_dir, T, roster, lambda slot, page: setattr(self, 'read_progress', f'Reading {slot.lower().rstrip("s")}s ({page})'),
                                             first_rows=int(info.get('rows') or 2) if newest else None)
            stored = []
            if 'storage' in what and not newest:
                self.read_progress = 'Reading the equipment storage'
                stored = inv_reader.read_storage(scan_dir, T, lambda slot, page: setattr(self, 'read_progress', f'Reading stored {slot.lower().rstrip("s")}s ({page})'))
            unread = [c for c in cards if 'unread value' in (c.get('flags') or [])]
            unread += [c for c in stored if 'unread value' in (c.get('flags') or [])]
            if len(unread) > max(2, (len(cards) + len(stored)) // 5):
                # so many broken cards means the screens themselves were off (a message in the way, a list still moving)
                raise RuntimeError(f'{len(unread)} of the {len(cards)} pieces on the saved screens could not be read, so nothing was changed. '
                                   'Check the game shows the gear list normally, then scan again.')
            arts = []
            if 'artifact' in what:
                arts = inv_reader.read_artifacts(scan_dir, T, roster, lambda n, total: setattr(self, 'read_progress', f'Reading artifacts ({n} of {total})'))
                try:
                    save_icons('artifacts', inv_reader.artifact_icons(scan_dir, arts))
                except Exception as error:
                    log(f'Could not keep the artifact pictures: {error}')
            ees = []
            if 'ee' in what:
                ees = inv_reader.read_ees(scan_dir, T, roster, getattr(self, 'ee_types', {}),
                                          lambda n, total: setattr(self, 'read_progress', f'Reading exclusive equipment ({n} of {total})'))
                save_icons('ees', {e['owner']: e.pop('icon') for e in ees if e.get('icon')})
            was_stored = [it for it in (prev or {}).get('items') or [] if it.get('storage')]
            if 'gear' not in what and not newest:
                gear = {'items': list((prev or {}).get('items') or []), 'heroes': list((prev or {}).get('heroes') or [])}
                summary = {'items': len(gear['items']), 'heroes': len(gear['heroes']), 'gearKept': True}
                if 'storage' in what:            # the storage alone: the rest of your gear stays as it is
                    got, s2 = merge_inventory(stored, {'items': was_stored, 'heroes': gear['heroes']})
                    for it in got['items']:
                        it['id'] = it['id'] if not str(it['id']).startswith('inv-') else f"st-{str(it['id'])[4:]}-{int(time.time())}"
                    gear['items'] = [it for it in gear['items'] if not it.get('storage')] + got['items']
                    summary.update(items=len(gear['items']), new=s2['new'], matched=s2['matched'], flagged=s2['flagged'])
                gear['artifacts'] = list((prev or {}).get('artifacts') or [])
                if 'artifact' in what:
                    gear['artifacts'] = [{k: a[k] for k in ('name', 'atk', 'hp', 'enhance', 'owner', 'ownerScore')} | {'worn': bool(a.get('owner') or a.get('flags'))} for a in arts]
            elif newest:
                gear, summary = merge_new(cards, prev)
                gear['artifacts'] = list((prev or {}).get('artifacts') or [])
            else:
                gear, summary = merge_inventory(cards + stored, prev)
                for it in gear['items']:
                    if it.get('storage') and str(it['id']).startswith('inv-'):
                        it['id'] = f"st-{str(it['id'])[4:]}-{int(time.time())}"      # ids are numbered per read: keep stored ones apart and unique
                if 'storage' not in what:        # the storage wasn't read this time: what was in it is still there
                    used = {str(it.get('id')) for it in gear['items']}
                    gear['items'] += [it for it in was_stored if str(it.get('id')) not in used]
                    summary['items'] = len(gear['items'])
                gear['artifacts'] = [{k: a[k] for k in ('name', 'atk', 'hp', 'enhance', 'owner', 'ownerScore')} | {'worn': bool(a.get('owner') or a.get('flags'))} for a in arts]
                if 'artifact' not in what:
                    gear['artifacts'] = list((prev or {}).get('artifacts') or [])
            gear['ees'] = ees if 'ee' in what else list((prev or {}).get('ees') or [])
            gear['source'] = 'inventory-scan'
            summary.update(stored=sum(1 for it in gear['items'] if it.get('storage')), storageRead='storage' in what and not newest,
                           storedCount=info.get('stored'))
            summary.update(artifacts=len(arts), artifactsWorn=sum(1 for a in arts if a['owner'] or a.get('flags')),
                           artifactsUnknown=sum(1 for a in arts if not a['owner'] and a.get('flags')),
                           blank=int(info.get('blank') or 0), screens=int(info.get('screens') or 0), ees=len(ees),
                           what=what, time=int(time.time() * 1000), newest=newest)
            if cards or stored or 'gear' not in what:
                with open(INV_FILE + '.tmp', 'w', encoding='utf-8') as f:
                    json.dump(gear, f)
                os.replace(INV_FILE + '.tmp', INV_FILE)
            self.result, self.summary, self.state = gear, summary, 'done'
            log(f'Inventory read: {summary}')
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.state, self.message = 'error', f'Reading the screens failed: {e}'


def character_art(code, full=False):
    """A character's picture as a data URL. full: the full illustration from e7codex.com, downloaded by the
    helper (kept in the cache folder) for browsers that won't load it themselves. Otherwise, or when that
    fails, the upper-body picture from Fribbels' image cache (when Fribbels is installed)."""
    import base64
    import re as _re
    if not _re.fullmatch(r'c\d{4}(_s\d\d)?(_\d)?', code or ''):
        return 400, {'error': 'bad code'}
    if full:
        cache = os.path.join(HERE, 'cache', f'pose_{code}.webp')
        try:
            if not os.path.isfile(cache):
                req = urllib.request.Request(f'https://e7codex.com/assets/{code}/pose.webp', headers={'User-Agent': 'Mozilla/5.0 (E7 Gear Planner)'})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = resp.read()
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                with open(cache, 'wb') as f:
                    f.write(raw)
            with open(cache, 'rb') as f:
                return 200, {'image': 'data:image/webp;base64,' + base64.b64encode(f.read()).decode(), 'kind': 'full'}
        except Exception:
            pass
    roots = [os.path.dirname(os.path.dirname(os.path.dirname(SCANNER)))] if SCANNER else []
    for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)'), os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs')):
        if root:
            roots.append(os.path.join(root, 'FribbelsE7Optimizer'))
    for root in roots:
        for suffix in ('_su.png', '_l.png'):
            path = os.path.join(root, 'data', 'cachedimages', code + suffix)
            if os.path.isfile(path):
                with open(path, 'rb') as f:
                    return 200, {'image': 'data:image/png;base64,' + base64.b64encode(f.read()).decode(), 'kind': 'bust'}
    return 200, {'image': None}         # no picture: the planner shows the portrait instead


def save_icons(kind, pics):
    """Keep pictures of artifacts (by name) and EEs (by wearer) for the planner's character list."""
    if not pics:
        return
    data, _ = read_json_file(ICON_FILE)
    data = data if isinstance(data, dict) else {}
    data.setdefault(kind, {}).update(pics)
    with open(ICON_FILE + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(ICON_FILE + '.tmp', ICON_FILE)


def previous_gear():
    """The newer of Fribbels' gear.txt and the last inventory scan: used to keep piece ids, gem marks and heroes."""
    best, best_t = None, 0
    for path in (os.path.join(SAVES, 'gear.txt'), INV_FILE):
        data, t = read_json_file(path)
        if data and t and t > best_t:
            best, best_t = data, t
    return best, best_t


def merge_inventory(cards, prev):
    """Cards read from the screen -> gear data (gear.txt layout). Pieces matching the previous data keep their id,
    gem marks and roll counts; owners come from the portraits, with the previous owner kept when two faces score alike."""
    prev = prev or {'items': [], 'heroes': []}
    heroes = [dict(h) for h in prev.get('heroes', []) if h.get('name')]
    by_name = {}
    for h in heroes:
        by_name.setdefault(h['name'], h)
    name_of = {str(h.get('id')): h['name'] for h in heroes}
    pct = lambda t: t.endswith('Percent')
    def key(gear, set_, main, subs):
        return (gear, set_, f"{main['value']}{'%' if pct(main['type']) else ''}") + tuple(f"{s['value']}{'%' if pct(s['type']) else ''}" for s in subs)
    pool, loose = {}, {}
    for it in prev.get('items', []):
        if not it.get('gear') or not it.get('main') or not isinstance(it.get('substats'), list):
            continue
        pool.setdefault(key(it['gear'], it.get('set'), it['main'], it['substats']), []).append(it)
        if incomplete(it):
            loose.setdefault(loose_key(it['gear'], it.get('set'), it['substats']), []).append(it)
    items, matched, new, moved, flagged, regems = [], 0, 0, 0, 0, 0
    for n, c in enumerate(cards):
        if not c.get('main'):
            flagged += 1
            continue
        k = key(c['gear'], c['set'], c['main'], c['substats'])
        old = pool.get(k, [])
        it = old.pop(0) if old else None
        gem_at = None
        if it is None:                                # held before without a main stat or level: the same piece
            twins = [t for t in loose.get(loose_key(c['gear'], c['set'], c['substats']), []) if any(t is x for lst in pool.values() for x in lst)]
            if twins:
                it = twins[0]
                for lst in pool.values():
                    if any(it is x for x in lst):
                        lst[:] = [x for x in lst if x is not it]
        keep_set = None
        if it is None and 'set unsure' in (c.get('flags') or []):   # the set icon read badly: the same numbers under another set
            for pk, lst in pool.items():
                if lst and pk[0] == k[0] and pk[2:] == k[2:]:
                    it = lst.pop(0); keep_set = it.get('set')
                    break
        if it is None:
            it, gem_at = regemmed(c, pool)
        prev_owner = name_of.get(str((it or {}).get('p') or (it or {}).get('ingameEquippedId') or ''))
        owner = c['owner']
        if prev_owner and owner and prev_owner != owner and prev_owner in dict(c.get('ownerCands', [])):
            if dict(c['ownerCands'])[prev_owner] >= c['ownerScore'] - .06:
                owner = prev_owner
        if 'owner unread' in (c.get('flags') or []):     # the portrait hadn't loaded: whoever wore it before still does
            owner = prev_owner
        if it is not None:
            matched += 1
            subs = it['substats']
            row = {'id': it.get('id'), 'rank': it.get('rank'), 'substats': [{'type': s['type'], 'value': s['value'], 'rolls': s.get('rolls', 1), 'modified': bool(s.get('modified'))} for s in subs]}
            if gem_at is not None:                       # changed with a gem since: the new stat, marked as modified
                new_sub = c['substats'][gem_at]
                row['substats'][gem_at] = {'type': new_sub['type'], 'value': new_sub['value'], 'rolls': row['substats'][gem_at]['rolls'], 'modified': True}
                regems += 1
        else:
            new += 1
            row = {'id': f'inv-{c["gear"].lower()}-{n}', 'rank': c.get('rank'),
                   'substats': [{'type': s['type'], 'value': s['value'], 'rolls': 1, 'modified': False} for s in c['substats']]}
        if (prev_owner or None) != (owner or None):
            moved += 1
        if owner and owner not in by_name:
            h = {'id': f'inv-{owner}', 'name': owner}
            heroes.append(h); by_name[owner] = h
        if keep_set:
            c = dict(c, set=keep_set, flags=[f for f in c.get('flags') or [] if f != 'set unsure'])
        if c.get('flags'):
            flagged += 1
        level = c['level']
        if it is not None and it.get('level') and not incomplete(it):
            level = it['level']                       # the same piece: its item level can't have changed, so a misread badge is ignored
        main = c['main']
        if it is not None and not incomplete(it) and (it.get('main') or {}).get('value') == main['value'] and it['main'].get('type'):
            main = dict(it['main'])                   # same piece, same number: the main stat it was known to have
        enhance = c['enhance']
        if it is not None and isinstance(it.get('enhance'), int) and isinstance(enhance, int):
            enhance = max(enhance, it['enhance'])     # the same piece: enhancement never goes down, so a low reading is a misread
        row.update(gear=c['gear'], set=c['set'], level=level, enhance=enhance, main=main,
                   p=by_name[owner]['id'] if owner else None, flags=c.get('flags') or [])
        if c.get('storage'):
            row['storage'] = True                 # kept in the Equipment Storage: the bridge takes it out before equipping it
        items.append(row)
    summary = {'items': len(items), 'matched': matched, 'new': new, 'ownerChanges': moved, 'flagged': flagged,
               'heroes': len(heroes), 'level0': 0, 'gems': regems}
    return {'items': items, 'heroes': heroes}, summary


def regemmed(c, pool):
    """A piece from the previous data that this card matches in everything but one substat, in the same place:
    that substat was changed with a gem. The game allows one modified substat per piece, so if the old piece already
    had one, it must be that one. Returns (old piece, substat index) or (None, None); ambiguous matches are left alone."""
    pct = lambda t: t.endswith('Percent')
    val = lambda s: f"{s['value']}{'%' if pct(s['type']) else ''}"
    want_main = val(c['main'])
    subs = c['substats']
    if len(subs) != 4:
        return None, None
    found = []
    for k, lst in pool.items():
        if not lst or k[0] != c['gear'] or k[1] != c['set'] or k[2] != want_main:
            continue
        for it in lst:
            old = it.get('substats') or []
            if len(old) != 4 or it.get('enhance') not in (None, c.get('enhance')):   # the item level isn't compared: it can read wrong while the art is blank
                continue
            diff = [i for i in range(4) if old[i]['type'] != subs[i]['type'] or val(old[i]) != val(subs[i])]
            if len(diff) != 1:
                continue
            i = diff[0]
            mod = [j for j in range(4) if old[j].get('modified')]
            if mod and mod[0] != i:
                continue
            if any(subs[i]['type'] == old[j]['type'] for j in range(4) if j != i) or subs[i]['type'] == c['main']['type']:
                continue
            found.append((k, it, i))
    if len(found) != 1:
        return None, None
    k, it, i = found[0]
    pool[k].remove(it)
    return it, i


def gear_key(gear, set_, main, subs):
    pct = lambda t: t.endswith('Percent')
    return (gear, set_, f"{main['value']}{'%' if pct(main['type']) else ''}") + tuple(f"{s['value']}{'%' if pct(s['type']) else ''}" for s in subs)


def loose_key(gear, set_, subs):
    """A piece by its slot, set and substats only: finds pieces the previous data holds without a main stat or
    level (Fribbels lists very new gear that way), so they are filled in instead of being added a second time."""
    pct = lambda t: t.endswith('Percent')
    return (gear, set_) + tuple(f"{s['type']}:{s['value']}{'%' if pct(s['type']) else ''}" for s in subs)


def incomplete(it):
    main = it.get('main') or {}
    return not main.get('value') or not it.get('level')


def merge_new(cards, prev):
    """New Gear Scan: keep all the gear you had and add the pieces read from the top of each tab that
    aren't in it yet. Nothing is removed."""
    prev = prev or {'items': [], 'heroes': []}
    heroes = [dict(h) for h in prev.get('heroes', []) if h.get('name')]
    by_name = {}
    for h in heroes:
        by_name.setdefault(h['name'], h)
    have, loose = {}, {}
    items = []
    for it in prev.get('items', []):
        items.append(it)
        if it.get('gear') and it.get('main') and isinstance(it.get('substats'), list):
            k = gear_key(it['gear'], it.get('set'), it['main'], it['substats'])
            have[k] = have.get(k, 0) + 1
            if incomplete(it):
                loose.setdefault(loose_key(it['gear'], it.get('set'), it['substats']), []).append(it)
    stamp, added, known, flagged, filled = int(time.time()), 0, 0, 0, 0
    for n, c in enumerate(cards):
        if not c.get('main'):
            flagged += 1
            continue
        k = gear_key(c['gear'], c['set'], c['main'], c['substats'])
        if have.get(k):
            have[k] -= 1; known += 1
            continue
        if 'unread value' in (c.get('flags') or []):   # a number is missing: not something to add as a new piece
            flagged += 1
            continue
        twins = loose.get(loose_key(c['gear'], c['set'], c['substats']))
        if twins:                                  # the same piece, held without its main stat or level: fill it in
            it = twins.pop(0)
            it['main'], it['level'], it['enhance'] = c['main'], c['level'], c['enhance']
            if not it.get('rank') and c.get('rank'):
                it['rank'] = c['rank']
            known += 1; filled += 1
            continue
        owner = c.get('owner')
        if owner and owner not in by_name:
            h = {'id': f'inv-{owner}', 'name': owner}
            heroes.append(h); by_name[owner] = h
        if c.get('flags'):
            flagged += 1
        items.append({'id': f'new-{stamp}-{n}', 'rank': c.get('rank'), 'gear': c['gear'], 'set': c['set'], 'level': c['level'],
                      'enhance': c['enhance'], 'main': c['main'], 'p': by_name[owner]['id'] if owner else None, 'flags': c.get('flags') or [],
                      'substats': [{'type': s['type'], 'value': s['value'], 'rolls': 1, 'modified': False} for s in c['substats']]})
        added += 1
    summary = {'items': len(items), 'checked': len(cards), 'new': added, 'matched': known, 'ownerChanges': 0,
               'flagged': flagged, 'heroes': len(heroes), 'level0': 0, 'filled': filled}
    return {'items': items, 'heroes': heroes}, summary


INV = InvScan()


EQUIP = {'id': None}


def start_equip(body, scan=False):
    try:
        plan = json.loads(body)
    except ValueError:
        return False, 'The plan could not be read.'
    if not isinstance(plan, dict) or not plan.get('hero'):
        return False, 'The plan has no character.'
    art = plan.get('artifact') if isinstance(plan.get('artifact'), dict) and (plan['artifact'].get('name') or plan['artifact'].get('unequip')) else None
    if not scan and not isinstance(plan.get('slots'), list):
        plan['slots'] = []
    if not scan and not plan['slots'] and not art:
        return False, 'The plan has no gear.'
    status = bridge_status()
    if not status['bridge']:
        return False, 'The bridge is not running. Double-click "Start E7 planner.bat".'
    if not status['game']:
        return False, 'The bridge cannot see Epic Seven. Start the game first.'
    if status['busy']:
        return False, 'The bridge is already busy with another run.'
    ident = int(time.time() * 1000)
    EQUIP['id'] = ident
    if scan:   # read what the hero wears in the game: gear, artifact and stats
        cmd = {'id': ident, 'scanhero': {k: plan[k] for k in ('hero', 'element', 'role', 'focus') if k in plan}}
    else:
        cmd = {'id': ident, 'equip': {k: plan[k] for k in ('hero', 'element', 'role', 'slots', 'unworn', 'focus', 'artifact') if k in plan},
               'dry': bool(plan.get('dry'))}
    try:
        tmp = os.path.join(BRIDGE, 'cmd.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cmd, f)
        replace_retry(tmp, os.path.join(BRIDGE, 'cmd.json'))
    except OSError as e:
        return False, f'Could not hand the plan to the bridge: {e}'
    if scan:
        log(f'Character scan sent to the bridge for {plan["hero"]}.')
    else:
        log(f'Equip run sent to the bridge for {plan["hero"]} ({len(plan["slots"])} pieces{", and the artifact" if art else ""}{", test run" if cmd["dry"] else ""}).')
    return True, ''


def stop_equip():
    try:
        with open(os.path.join(BRIDGE, 'stop.flag'), 'w') as f:
            f.write('stop')
        log('Stop requested.')
        return True, ''
    except OSError as e:
        return False, str(e)


SCAN = Scan()


# ---------- Updates from the project's GitHub releases (updater.py does the work) ----------
import updater  # noqa: E402


class Updates:
    """check: asks GitHub (only when the planner asks). install: downloads and checks the release, then the helper
    stops with code 75 so "Start E7 planner.bat" can copy it in while nothing is running, and starts it again."""
    RESTART_CODE = 75

    def __init__(self):
        self.state, self.message, self.info, self.got, self.total = 'idle', '', None, 0, 0
        self.lock = threading.Lock()
        self.just_updated = None            # {version, from} once, after an update
        self.rolled_back = updater.rolled_back()

    def status(self):
        i = self.info or {}
        return {'state': self.state, 'message': self.message, 'current': updater.current_version(),
                'latest': i.get('latest'), 'available': bool(i.get('available')), 'notes': i.get('notes', ''),
                'page': i.get('page') or updater.RELEASES_PAGE, 'error': i.get('error'), 'size': (i.get('zip') or {}).get('size', 0),
                'got': self.got, 'total': self.total, 'launcher': bool(os.environ.get('E7_LAUNCHER')),
                'justUpdated': self.just_updated, 'rolledBack': self.rolled_back}

    def check(self, force):
        if self.state in ('downloading', 'restarting'):
            return self.status()
        self.state, self.message = 'checking', ''
        self.info = updater.check(force)
        self.state = 'idle'
        if self.info.get('available'):
            log(f'Update available: version {self.info["latest"]} (this is {self.info["current"]}).')
        return self.status()

    def busy_reason(self):
        if SCAN.state == 'scanning':
            return 'A Fribbels scan is running. Finish it first.'
        if INV.state in ('capturing', 'reading'):
            return 'A gear scan is running. Let it finish first.'
        if bridge_status().get('busy'):
            return 'The bridge is busy in the game. Let it finish first.'
        return ''

    def install(self):
        with self.lock:
            if self.state in ('downloading', 'restarting'):
                return False, 'The update is already being installed.'
            if not (self.info or {}).get('available'):
                return False, 'Check for updates first.'
            why = self.busy_reason()
            if why:
                return False, why
            self.state, self.message, self.got, self.total = 'downloading', '', 0, (self.info.get('zip') or {}).get('size', 0)
        threading.Thread(target=self._install, daemon=True).start()
        return True, ''

    def _progress(self, got, total):
        self.got, self.total = got, total or self.total

    def _install(self):
        try:
            version = updater.stage(self.info, self._progress)
        except Exception as e:
            self.state, self.message = 'error', str(e)
            log('Update not installed: ' + str(e))
            return
        if not os.environ.get('E7_LAUNCHER'):
            # Started some other way: the files go in the next time "Start E7 planner.bat" runs.
            self.state, self.message = 'staged', f'Version {version} is ready. Close this helper and run "Start E7 planner.bat" to finish.'
            return
        self.state, self.message = 'restarting', f'Installing version {version}. The planner reloads in a moment.'
        log(f'Version {version} downloaded and checked. Restarting to install it...')
        threading.Timer(1.5, lambda: os._exit(self.RESTART_CODE)).start()


UPDATES = Updates()
LAST_CONTACT = [0.0]


# ---------- Settings file: everything the planner remembers, kept outside the browser ----------
# In the user's own app-data folder, so it survives browser clean-ups, new planner versions and moving the folder.
def settings_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), '.local', 'share')
    return os.path.join(base, 'E7 Gear Planner')


SETTINGS_FILE = os.path.join(settings_dir(), 'settings.json')
IMPORT_WANTED = [0.0]
# The last config: your gear plus every setting, as the planner last saved or loaded it. The planner starts from it.
CONFIG_FILE = os.path.join(settings_dir(), 'last-config.json')
PENDING_GEAR = [None]                      # gear the planner has open, written into the config when it closes
_SETTINGS_LOCK = threading.Lock()


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get('data'), dict):
            return d
    except (OSError, ValueError):
        pass
    return {'data': {}, 'time': 0, 'importedAt': None}


def save_settings(d):
    os.makedirs(settings_dir(), exist_ok=True)
    d['time'] = int(time.time() * 1000)
    tmp = SETTINGS_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, separators=(',', ':'))
    # a copy of the previous file, at most every 10 minutes, in case something goes wrong
    bak = SETTINGS_FILE.replace('.json', '.backup.json')
    try:
        if os.path.exists(SETTINGS_FILE) and (not os.path.exists(bak) or time.time() - os.path.getmtime(bak) > 600):
            shutil.copy2(SETTINGS_FILE, bak)
    except OSError:
        pass
    os.replace(tmp, SETTINGS_FILE)


def update_settings(changes, imported=False):
    """changes: {key: string value, or None to remove}. Only the planner's own keys (e7gp:...) are kept."""
    with _SETTINGS_LOCK:
        d = load_settings()
        for k, v in (changes or {}).items():
            if not isinstance(k, str) or not k.startswith('e7gp:'):
                continue
            if v is None:
                d['data'].pop(k, None)
            elif isinstance(v, str):
                d['data'][k] = v
        if imported:
            d['importedAt'] = int(time.time() * 1000)
        save_settings(d)
        return d


def load_config():
    try:
        with open(CONFIG_FILE, encoding='utf-8') as f:
            c = json.load(f)
        return c if isinstance(c, dict) and c.get('app') == 'e7-gear-planner-config' else None
    except (OSError, ValueError):
        return None


def save_config(c):
    os.makedirs(settings_dir(), exist_ok=True)
    tmp = CONFIG_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(c, f, separators=(',', ':'))
    os.replace(tmp, CONFIG_FILE)


def config_on_close():
    """Autosave: the config as it is when the planner closes: the gear it had open and the settings file."""
    with _SETTINGS_LOCK:
        d = load_settings()
    old = load_config() or {}
    g = PENDING_GEAR[0] or {}
    if not (g.get('gear') or g.get('autosave') or old.get('gear') or old.get('autosave')):
        return False
    c = {'app': 'e7-gear-planner-config', 'version': '3.4', 'saved': int(time.time() * 1000),
         'gear': g.get('gear', old.get('gear')), 'autosave': g.get('autosave', old.get('autosave')),
         'fileInfo': g.get('fileInfo', old.get('fileInfo')), 'storage': d['data']}
    save_config(c)
    return True


def planner_page():
    """The planner, with the settings written into it so they're there before its first line runs."""
    with open(PLANNER, encoding='utf-8') as f:
        html = f.read()
    time.sleep(.2)      # a page being reloaded sends its last changes as it closes: let them land before reading
    with _SETTINGS_LOCK:
        d = load_settings()
    blob = json.dumps({'data': d['data'], 'time': d['time'], 'importedAt': d.get('importedAt'), 'path': SETTINGS_FILE})
    tag = '<script>window.__E7_SETTINGS=' + blob.replace('</', '<\\/') + ';</script>'
    i = html.find('<head>')
    return html[:i + 6] + tag + html[i + 6:] if i >= 0 else tag + html


# ---------- The planner's own window ----------
def browser_for_window():
    """Microsoft Edge (part of Windows 10 and 11), else Chrome: both can show a page as its own app window."""
    roots = [os.environ.get(k) for k in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')]
    for rel in (r'Microsoft\Edge\Application\msedge.exe', r'Google\Chrome\Application\chrome.exe'):
        for root in roots:
            if root and os.path.exists(os.path.join(root, rel)):
                return os.path.join(root, rel)
    return shutil.which('msedge') or shutil.which('chrome')


def open_window():
    """Open the planner in its own window: no tabs or address bar, its own taskbar entry, and its own browser
    profile (kept with the settings) so it doesn't mix with your browsing and remembers its size and place."""
    url = f'http://127.0.0.1:{PORT}/'
    exe = browser_for_window()
    if exe:
        try:
            profile = os.path.join(settings_dir(), 'window')
            os.makedirs(profile, exist_ok=True)
            subprocess.Popen([exe, f'--app={url}', f'--user-data-dir={profile}', '--window-size=1600,940',
                              '--no-first-run', '--no-default-browser-check', '--disable-features=Translate'],
                             close_fds=True)
            return True
        except OSError:
            pass
    webbrowser.open(url)
    return False


def read_json_file(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f), int(os.path.getmtime(path) * 1000)
    except (OSError, ValueError):
        return None, None


def _obj(text):
    """The JSON object in a request body; anything else counts as an empty object."""
    try:
        value = json.loads(text or '{}')
    except (ValueError, RecursionError):
        raise ValueError('not JSON')
    return value if isinstance(value, dict) else {}


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                   # a dropped connection is not worth a traceback in the helper window


class Handler(BaseHTTPRequestHandler):
    server_version = 'E7PlannerHelper/%d' % VERSION

    def log_message(self, *args):
        pass

    def _clen(self):
        try:
            return max(0, int(self.headers.get('Content-Length') or 0))
        except ValueError:
            return 0

    def _guard(self, fn):
        """A request the helper can't make sense of gets a plain refusal; it never takes the helper down."""
        try:
            fn()
        except (BrokenPipeError, ConnectionError):
            pass                               # the page went away before the answer
        except Exception as error:
            try:
                self._send(400, {'ok': False, 'error': 'The helper could not use that request.', 'detail': str(error)[:200]})
            except Exception:
                pass

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def _origin_ok(self):
        # Only pages on this computer: the planner served from here, or opened as a file. The Host check stops a
        # website that points its own name at 127.0.0.1 from reaching the helper.
        import re
        host = (self.headers.get('Host') or '').lower()
        if host and not re.fullmatch(r'(localhost|127\.0\.0\.1)(:\d+)?', host):
            return False
        o = self.headers.get('Origin')
        return o is None or o == 'null' or o.startswith('file://') or bool(re.fullmatch(r'http://(localhost|127\.0\.0\.1)(:\d+)?', o.lower()))

    def _send(self, code, obj):
        body = json.dumps(obj, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', self.headers.get('Origin') or '*')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html):
        body = html.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204 if self._origin_ok() else 403)
        self.send_header('Access-Control-Allow-Origin', self.headers.get('Origin') or '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.end_headers()

    def _get(self):
        if not self._origin_ok():
            return self._send(403, {'error': 'Only the planner on this computer can use the helper.'})
        LAST_CONTACT[0] = time.time()
        if self.path in ('/', '/index.html') or self.path.startswith('/?'):
            return self._send_html(planner_page())
        if self.path.endswith('.html') and '/' not in self.path[1:]:     # the user guide and the other pages next to the planner
            import urllib.parse
            name = urllib.parse.unquote(self.path[1:])
            path = os.path.join(HERE, name)
            if os.path.dirname(os.path.abspath(path)) == HERE and os.path.exists(path):
                with open(path, encoding='utf-8') as f:
                    return self._send_html(f.read())
        if self.path == '/update/status':
            return self._send(200, UPDATES.status())
        if self.path == '/custom':                     # characters and artifacts you added yourself
            import custom_data
            return self._send(200, custom_data.load())
        if self.path == '/config':
            c = load_config()
            return self._send(200, {'config': c})
        if self.path == '/settings':
            with _SETTINGS_LOCK:
                d = load_settings()
            return self._send(200, {'data': d['data'], 'time': d['time'], 'importedAt': d.get('importedAt'), 'path': SETTINGS_FILE,
                                    'importWanted': time.time() - IMPORT_WANTED[0] < 300})
        if self.path == '/status':
            return self._send(200, {'app': 'e7-planner-helper', 'version': VERSION, 'appVersion': updater.current_version(), 'scanner': SCANNER, 'saves': SAVES,
                                    'scan': SCAN.info(), 'settings': SETTINGS_FILE})
        if self.path == '/scan':
            return self._send(200, SCAN.info())
        if self.path == '/data':
            gear, gt = read_json_file(os.path.join(SAVES, 'gear.txt'))
            inv, it_ = read_json_file(INV_FILE)
            if inv and it_ and (not gt or it_ > gt):
                gear, gt = inv, it_
            auto, at = read_json_file(os.path.join(SAVES, 'autosave.json'))
            return self._send(200, {'gear': gear, 'gearTime': gt, 'autosave': auto, 'autosaveTime': at})
        if self.path == '/equip/status':
            return self._send(200, bridge_status())
        if self.path == '/invscan/status':
            return self._send(200, INV.info())
        if self.path.startswith('/art?'):
            import urllib.parse
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(*character_art((q.get('code') or [''])[0], bool(q.get('full'))))
        if self.path == '/icons':
            data, _ = read_json_file(ICON_FILE)
            return self._send(200, data if isinstance(data, dict) else {})
        if self.path == '/invscan/result':
            return self._send(200 if INV.result else 404, {'gear': INV.result, 'summary': INV.summary})
        if self.path == '/scan/result':
            return self._send(200 if SCAN.result else 404, {'gear': SCAN.result, 'summary': SCAN.summary})
        self._send(404, {'error': 'unknown path'})

    def _post(self):
        if not self._origin_ok():
            return self._send(403, {'error': 'Only the planner on this computer can use the helper.'})
        LAST_CONTACT[0] = time.time()
        if self.path in ('/config', '/config/gear'):
            length = min(self._clen(), 200_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                req = _obj(body)
            except ValueError:
                return self._send(400, {'ok': False})
            if self.path == '/config':             # a config you saved or loaded becomes the last config
                c = req.get('config')
                if not isinstance(c, dict) or c.get('app') != 'e7-gear-planner-config':
                    return self._send(400, {'ok': False, 'error': 'not a planner config'})
                save_config(c)
            PENDING_GEAR[0] = {'gear': req.get('gear'), 'autosave': req.get('autosave'), 'fileInfo': req.get('fileInfo')} \
                if self.path == '/config/gear' else None
            return self._send(200, {'ok': True})
        if self.path in ('/settings', '/settings/import', '/settings/close'):
            length = min(self._clen(), 80_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                req = _obj(body)
            except ValueError:
                return self._send(400, {'ok': False})
            imported = self.path == '/settings/import'
            if imported:
                IMPORT_WANTED[0] = 0
            d = update_settings(req.get('data') if imported else req.get('set'), imported)
            if self.path == '/settings/close':     # the planner closed with Autosave config on
                config_on_close()
            return self._send(200, {'ok': True, 'time': d['time'], 'importedAt': d.get('importedAt'), 'keys': len(d['data'])})
        if self.path in ('/custom', '/custom/read'):
            length = min(self._clen(), 40_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            import custom_data
            try:
                req = _obj(body)
                if self.path == '/custom':
                    return self._send(200, dict(custom_data.save(req), ok=True))
                return self._send(200, dict(custom_data.read(req), ok=True))
            except Exception as error:
                return self._send(200, {'ok': False, 'error': str(error)})
        if self.path in ('/update/check', '/update/install'):
            length = min(self._clen(), 10000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                req = _obj(body) if body.strip() else {}
            except ValueError:
                req = {}
            if self.path == '/update/check':
                return self._send(200, dict(UPDATES.check(bool(req.get('force'))), ok=True))
            ok, msg = UPDATES.install()
            return self._send(200 if ok else 409, dict(UPDATES.status(), ok=ok, error=msg or None))
        if self.path == '/fribbels/export':          # the planner's gear in Fribbels' save format, next to its autosave
            length = min(self._clen(), 200_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                data = _obj(body)
            except ValueError:
                return self._send(400, {'ok': False, 'error': 'not JSON'})
            if not isinstance(data.get('items'), list) or not isinstance(data.get('heroes'), list):
                return self._send(400, {'ok': False, 'error': 'not Fribbels data'})
            try:
                os.makedirs(SAVES, exist_ok=True)
                target = os.path.join(SAVES, 'planner-export.json')      # never autosave.json: Fribbels writes that one
                tmp = target + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(data, f, separators=(',', ':'))
                os.replace(tmp, target)
            except OSError as error:
                return self._send(200, {'ok': False, 'error': str(error)})
            return self._send(200, {'ok': True, 'path': target})
        if self.path == '/inventory/unstore':        # pieces the gearer took out of the Equipment Storage
            length = min(self._clen(), 200000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                ids = {str(x) for x in (_obj(body).get('ids') or [])}
                d = read_json_file(INV_FILE)[0]
                if ids and isinstance(d, dict) and isinstance(d.get('items'), list):
                    n = 0
                    for it in d['items']:
                        if isinstance(it, dict) and it.get('storage') and str(it.get('id')) in ids:
                            del it['storage']; n += 1
                    if n:
                        with open(INV_FILE + '.tmp', 'w', encoding='utf-8') as f:
                            json.dump(d, f)
                        os.replace(INV_FILE + '.tmp', INV_FILE)
                return self._send(200, {'ok': True})
            except (ValueError, OSError):
                return self._send(400, {'ok': False})
        if self.path == '/window':
            return self._send(200, {'ok': open_window()})
        if self.path == '/open-import':          # the planner page in the default browser, to send its saved settings over
            IMPORT_WANTED[0] = time.time()        # the page in the browser sees this and sends what it has
            webbrowser.open('file:///' + PLANNER.replace('\\', '/'))
            return self._send(200, {'ok': True})
        if self.path == '/invscan':
            length = min(self._clen(), 200000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            ok, msg = INV.start(body)
            return self._send(200 if ok else 409, dict(INV.info(), ok=ok, error=msg or None))
        if self.path == '/icons':
            length = min(self._clen(), 2_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                req = _obj(body)
                if req.get('kind') in ('ees', 'artifacts') and req.get('name') and str(req.get('image', '')).startswith('data:image/'):
                    save_icons(req['kind'], {str(req['name'])[:80]: req['image']})
                    return self._send(200, {'ok': True})
            except ValueError:
                pass
            return self._send(400, {'ok': False})
        if self.path == '/sheet':
            length = min(self._clen(), 60_000_000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            try:
                import sheet_render
                return self._send(200, {'ok': True, 'image': sheet_render.render(_obj(body))})
            except Exception as error:
                return self._send(200, {'ok': False, 'error': str(error)})
        if self.path == '/invscan/read':
            length = min(self._clen(), 200000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            ok, msg = INV.reread(body)
            return self._send(200 if ok else 409, dict(INV.info(), ok=ok, error=msg or None))
        if self.path in ('/equip', '/equip/stop', '/scanhero'):
            length = min(self._clen(), 200000)
            body = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
            ok, msg = (start_equip(body) if self.path == '/equip' else start_equip(body, scan=True) if self.path == '/scanhero' else stop_equip())
            return self._send(200 if ok else 409, dict(bridge_status(), ok=ok, error=msg or None, id=EQUIP.get('id')))
        actions = {'/scan/start': SCAN.start, '/scan/stop': SCAN.stop, '/scan/cancel': SCAN.cancel}
        if self.path not in actions:
            return self._send(404, {'error': 'unknown path'})
        ok, msg = actions[self.path]()
        self._send(200 if ok else 409, dict(SCAN.info(), ok=ok, error=msg or None))


def main():
    if '--open-window' in sys.argv:      # the helper is already running: just open another planner window
        open_window()
        return
    try:
        server = QuietServer(('127.0.0.1', PORT), Handler)
    except OSError:
        print(f'Port {PORT} is busy: the helper is probably already running in another window.')
        return
    done = updater.confirm()                 # listening: an update that just went in worked
    if done:
        UPDATES.just_updated = {'version': done.get('version'), 'from': done.get('from')}
        log(f'Updated to version {done.get("version")}.')
    if UPDATES.rolled_back:
        log(f'The update to {UPDATES.rolled_back.get("from")} did not start, so version {UPDATES.rolled_back.get("to")} was put back.')
    print(f'E7 Gear Planner {updater.current_version()} (helper v{VERSION})')
    print('Fribbels scanner: ' + (SCANNER or 'NOT FOUND (scanning will not work until Fribbels is installed)'))
    print('Gear is saved to: ' + SAVES)
    print('Your planner settings are saved to: ' + SETTINGS_FILE)
    print('Leave this window open while you use the planner. Close it to stop the helper.\n', flush=True)

    def open_planner():      # open the planner unless one is already talking to us
        if '--window' in sys.argv:
            time.sleep(.3)
            open_window()
            return
        time.sleep(6)
        if LAST_CONTACT[0] == 0 and os.path.exists(PLANNER) and '--no-open' not in sys.argv:
            webbrowser.open('file:///' + PLANNER.replace('\\', '/'))
    threading.Thread(target=open_planner, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SCAN.cancel() if SCAN.state == 'scanning' else None


if __name__ == '__main__':
    main()
