"""Updates the planner from its releases on GitHub.

How an update happens:
  1. check()     asks GitHub for the newest release. Only when the planner asks: the planner checks when it opens,
                 unless "Check for updates automatically" is turned off in Settings, and when you press Check now.
  2. stage()     downloads that release's zip and its SHA256SUMS.txt, refuses the zip unless its SHA-256 matches
                 (and matches the digest GitHub keeps for the file, when it lists one),
                 and unpacks it into a separate folder (in your app-data folder). Nothing in the planner changes yet.
  3. apply()     runs from "Start E7 planner.bat" while the helper is stopped. Each file that changed is copied in,
                 after the old one is saved in the "previous" folder. Your gear, scans, settings and own characters
                 are never touched.
  4. The new helper confirms the update once it starts. If it doesn't start, rollback() puts the old files back.

Downloads only come from this project's releases on GitHub, over HTTPS. Nothing is ever sent about you or your gear.
Run by hand:  updater.py --apply FOLDER | --rollback FOLDER | --rollback-if-unconfirmed FOLDER | --has-staged
"""
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = 'thejufowup-oss/e7-auto-equip-and-gear-planner'
LATEST_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
RELEASES_PAGE = f'https://github.com/{REPO}/releases'
# GitHub's own hosts. A download that leads anywhere else is stopped.
HOSTS = {'api.github.com', 'github.com', 'objects.githubusercontent.com', 'release-assets.githubusercontent.com'}
ZIP_NAME = re.compile(r'^E7-Gear-Planner-(\d+(?:\.\d+)*)\.zip$')
SUMS_NAME = 'SHA256SUMS.txt'
MAX_ZIP = 400 * 1024 * 1024            # the release zip is about 85 MB
MAX_UNPACKED = 1200 * 1024 * 1024
CHECK_EVERY = 6 * 3600                 # an automatic check uses the last answer for six hours

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)           # the folder with "Start E7 planner.bat"


def current_version():
    try:
        with open(os.path.join(HERE, 'VERSION'), encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return '0'


def vtuple(v):
    return tuple(int(x) for x in re.findall(r'\d+', str(v or ''))[:4]) or (0,)


def data_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), '.local', 'share')
    return os.path.join(base, 'E7 Gear Planner', 'update')


def _p(name):
    return os.path.join(data_dir(), name)


# Files that belong to you, not to the planner. An update never writes, replaces or removes these.
KEEP = ['app/inventory.json', 'app/icons.json', 'app/custom.json', 'app/planner_helper.json', 'app/search_debug.json',
        'app/cache/*', 'app/capture/*', 'app/crops/*', 'app/scans/*',
        'app/bridge/scan/*', 'app/bridge/scan_new/*', 'app/bridge/crops/*', 'app/bridge/cmd.json*', 'app/bridge/result.json',
        'app/bridge/progress.json', 'app/bridge/status.json', 'app/bridge/stop.flag', 'app/bridge/restart.flag',
        'app/bridge/shot.*', 'app/bridge/scan_hero.png', 'app/bridge/scan_slot_*.png', 'app/bridge/ocr_tmp.png',
        'app/bridge/search_debug.json', 'gear.txt', 'autosave.json', 'previous/*', '*/__pycache__/*', '*.pyc']


def kept(rel):
    rel = rel.replace('\\', '/')
    return any(fnmatch.fnmatch(rel, k) for k in KEEP)


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


# ---------- Downloads: GitHub only, HTTPS only ----------
class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url):
    u = urllib.parse.urlsplit(url)
    if u.scheme != 'https' or (u.hostname or '').lower() not in HOSTS:
        raise RuntimeError('The download pointed somewhere other than GitHub, so it was stopped.')


_OPENER = urllib.request.build_opener(_GitHubOnly)


def _open(url, accept):
    _check_url(url)
    req = urllib.request.Request(url, headers={'User-Agent': 'E7-Gear-Planner-updater', 'Accept': accept})
    return _OPENER.open(req, timeout=30)


def _get_text(url, limit=256 * 1024):
    with _open(url, 'application/vnd.github+json') as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError('GitHub sent more than expected.')
    return data.decode('utf-8', 'replace')


def _download(url, dest, size_hint, progress):
    tmp = dest + '.part'
    got = 0
    with _open(url, 'application/octet-stream') as r, open(tmp, 'wb') as f:
        total = int(r.headers.get('Content-Length') or size_hint or 0)
        while True:
            block = r.read(1 << 18)
            if not block:
                break
            got += len(block)
            if got > MAX_ZIP:
                raise RuntimeError('The download is far bigger than a planner release.')
            f.write(block)
            if progress:
                progress(got, total)
    os.replace(tmp, dest)
    return got


# ---------- 1. Check ----------
def check(force=False):
    """What GitHub has. {current, latest, available, notes, page, zip, sums} or {error}."""
    cur = current_version()
    cache = _read_json(_p('check.json'))
    if not force and cache and time.time() - cache.get('checked', 0) < CHECK_EVERY and cache.get('current') == cur:
        return cache
    try:
        rel = json.loads(_get_text(LATEST_URL))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {'current': cur, 'latest': None, 'available': False, 'checked': time.time(), 'error': 'No releases yet.'}
        return {'current': cur, 'error': f'GitHub answered {e.code}. Try again later.'}
    except Exception as e:
        return {'current': cur, 'error': 'Could not reach GitHub: ' + str(getattr(e, 'reason', e))[:160]}
    assets = {a.get('name'): a for a in rel.get('assets') or [] if isinstance(a, dict)}
    zips = [a for n, a in assets.items() if n and ZIP_NAME.match(n)]
    latest = str(rel.get('tag_name') or '').lstrip('vV')
    out = {'current': cur, 'latest': latest, 'checked': time.time(), 'page': rel.get('html_url') or RELEASES_PAGE,
           'notes': str(rel.get('body') or '')[:6000], 'available': False}
    if zips and SUMS_NAME in assets and vtuple(latest) > vtuple(cur) and not rel.get('draft') and not rel.get('prerelease'):
        z = zips[0]
        out.update(available=True, zip={'name': z['name'], 'url': z.get('browser_download_url'), 'size': z.get('size') or 0,
                                            'digest': str(z.get('digest') or '')},
                   sums=assets[SUMS_NAME].get('browser_download_url'))
    elif vtuple(latest) > vtuple(cur):
        out['error'] = f'Version {latest} is out, but its release has no checked download. Get it from the releases page.'
    _write_json(_p('check.json'), out)
    return out


# ---------- 2. Download, verify and unpack ----------
def stage(info, progress=None):
    """Downloads the release in info (from check()), checks its SHA-256 and unpacks it. Returns the staged version."""
    if not info.get('available'):
        raise RuntimeError('There is no update to install.')
    z = info['zip']
    os.makedirs(data_dir(), exist_ok=True)
    sums = _get_text(info['sums'], 64 * 1024)
    want = None
    for line in sums.splitlines():
        m = re.match(r'^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$', line)
        if m and m.group(2) == z['name']:
            want = m.group(1).lower()
    if not want:
        raise RuntimeError(f'{SUMS_NAME} in the release has no checksum for {z["name"]}, so it was not installed.')
    dest = _p('download.zip')
    _download(z['url'], dest, z.get('size'), progress)
    got = _sha256(dest)
    digest = (z.get('digest') or '').lower()          # GitHub's own record of the file, when it gives one
    if got != want or (digest.startswith('sha256:') and digest[7:] != got):
        os.remove(dest)
        raise RuntimeError('The download does not match its checksum, so it was not installed. Try again later.')
    staged = _p('staged')
    shutil.rmtree(staged, ignore_errors=True)
    with zipfile.ZipFile(dest) as zf:
        names = [i for i in zf.infolist() if not i.is_dir()]
        if sum(i.file_size for i in names) > MAX_UNPACKED:
            raise RuntimeError('The release unpacks to far more than a planner release.')
        tops = {i.filename.replace('\\', '/').split('/')[0] for i in names}
        if len(tops) != 1:
            raise RuntimeError('The release zip is not laid out as expected.')
        for i in names:
            rel = i.filename.replace('\\', '/').split('/', 1)[1] if '/' in i.filename.replace('\\', '/') else ''
            parts = rel.split('/')
            if not rel or rel.startswith('/') or ':' in rel or '..' in parts:
                raise RuntimeError('The release zip has a file outside the planner folder, so it was not installed.')
            target = os.path.join(staged, *parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(i) as src, open(target, 'wb') as out:
                shutil.copyfileobj(src, out)
    os.remove(dest)
    for need in ('Start E7 planner.bat', os.path.join('app', 'planner_helper.py'), os.path.join('app', 'updater.py'), os.path.join('app', 'VERSION')):
        if not os.path.exists(os.path.join(staged, need)):
            shutil.rmtree(staged, ignore_errors=True)
            raise RuntimeError('The release is missing planner files, so it was not installed.')
    with open(os.path.join(staged, 'app', 'VERSION'), encoding='utf-8') as f:
        version = f.read().strip()
    _write_json(_p('staged.json'), {'version': version, 'from': current_version()})
    return version


def has_staged():
    s = _read_json(_p('staged.json'))
    return bool(s) and os.path.isdir(_p('staged'))


# ---------- 3. Apply (helper stopped) ----------
def _bridge_running(root):
    try:
        return time.time() - os.path.getmtime(os.path.join(root, 'app', 'bridge', 'status.json')) < 6
    except OSError:
        return False


def _files(top):
    for d, _, fs in os.walk(top):
        for f in fs:
            full = os.path.join(d, f)
            yield os.path.relpath(full, top).replace('\\', '/'), full


def apply(root):
    """Copies the staged release over the planner in root. Returns the new version. Restores the old files on any error."""
    info = _read_json(_p('staged.json'))
    staged = _p('staged')
    if not info or not os.path.isdir(staged):
        raise RuntimeError('No update is waiting.')
    prev = os.path.join(root, 'previous')
    shutil.rmtree(prev, ignore_errors=True)
    os.makedirs(prev)
    record = {'from': current_version(), 'to': info['version'], 'replaced': [], 'added': [], 'deferred': []}
    bridge_up = _bridge_running(root)
    try:
        for rel, src in sorted(_files(staged)):
            if kept(rel):
                continue
            dest = os.path.join(root, *rel.split('/'))
            if os.path.exists(dest) and _sha256(dest) == _sha256(src):
                continue
            # A batch file can't be swapped while it runs. The bridge's own one waits for the next start.
            if rel == 'app/bridge/Start bridge.bat' and bridge_up:
                keep = os.path.join(data_dir(), 'deferred', 'Start bridge.bat')
                os.makedirs(os.path.dirname(keep), exist_ok=True)
                shutil.copyfile(src, keep)
                record['deferred'].append(rel)
                continue
            if os.path.exists(dest):
                back = os.path.join(prev, *rel.split('/'))
                os.makedirs(os.path.dirname(back), exist_ok=True)
                shutil.copy2(dest, back)
                record['replaced'].append(rel)
            else:
                record['added'].append(rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            _write_json(os.path.join(prev, 'update.json'), record)
            shutil.copyfile(src, dest)
    except Exception:
        _write_json(os.path.join(prev, 'update.json'), record)
        rollback(root)
        raise
    _write_json(os.path.join(prev, 'update.json'), record)
    _write_json(_p('pending.json'), {'version': info['version'], 'from': record['from'], 'root': root})
    shutil.rmtree(staged, ignore_errors=True)
    for f in ('staged.json', 'check.json'):
        try:
            os.remove(_p(f))
        except OSError:
            pass
    # The bridge loads its new file without closing its window: "reload" makes it exit, and Start bridge.bat starts it again.
    if bridge_up and any(r.startswith('app/bridge/') and r.endswith('.py') for r in record['replaced'] + record['added']):
        cmd = os.path.join(root, 'app', 'bridge', 'cmd.json')
        _write_json(cmd, {'id': int(time.time() * 1000), 'reload': True})
    return info['version']


def finish_deferred(root):
    """At the next start, before the bridge runs: put in the bridge's batch file that couldn't be swapped earlier."""
    keep = os.path.join(data_dir(), 'deferred', 'Start bridge.bat')
    if os.path.exists(keep) and not _bridge_running(root):
        shutil.copyfile(keep, os.path.join(root, 'app', 'bridge', 'Start bridge.bat'))
        os.remove(keep)


# ---------- 4. Confirm or roll back ----------
def confirm():
    """The new helper started and is listening: the update worked."""
    p = _read_json(_p('pending.json'))
    if p:
        os.remove(_p('pending.json'))
    return p


def rollback(root):
    """Puts back the files the last update replaced and removes the ones it added."""
    prev = os.path.join(root, 'previous')
    rec = _read_json(os.path.join(prev, 'update.json'))
    if not rec:
        return False
    for rel in rec.get('replaced', []):
        src = os.path.join(prev, *rel.split('/'))
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(root, *rel.split('/')))
    for rel in rec.get('added', []):
        try:
            os.remove(os.path.join(root, *rel.split('/')))
        except OSError:
            pass
    shutil.rmtree(os.path.join(data_dir(), 'deferred'), ignore_errors=True)
    try:
        os.remove(_p('pending.json'))
    except OSError:
        pass
    _write_json(_p('rolled-back.json'), {'from': rec.get('to'), 'to': rec.get('from'), 'at': time.time()})
    return True


def rolled_back():
    """Read once: the planner says so after it starts."""
    r = _read_json(_p('rolled-back.json'))
    if r:
        try:
            os.remove(_p('rolled-back.json'))
        except OSError:
            pass
    return r


def main(argv):
    if len(argv) >= 2 and argv[0] in ('--apply', '--rollback', '--rollback-if-unconfirmed'):
        root = os.path.abspath(argv[1])
        if not os.path.exists(os.path.join(root, 'Start E7 planner.bat')):
            print('That is not the planner folder.')
            return 2
        if argv[0] == '--apply':
            if not has_staged():
                return 1
            try:
                print(f'Updating the planner to version {apply(root)}...')
                return 0
            except Exception as e:
                print(f'The update could not be installed, so the planner stays as it was. ({e})')
                return 1
        if argv[0] == '--rollback-if-unconfirmed':
            if not _read_json(_p('pending.json')):
                return 1
            print('The updated planner did not start, so the previous version is being put back.')
        return 0 if rollback(root) else 1
    if argv[:1] == ['--has-staged']:
        return 0 if has_staged() else 1
    if len(argv) >= 2 and argv[0] == '--finish':
        finish_deferred(os.path.abspath(argv[1]))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
