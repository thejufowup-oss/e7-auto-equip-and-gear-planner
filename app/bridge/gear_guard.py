"""Keeps the bridge away from every button that could change a piece of gear.

The bridge only ever needs to pick pieces, press Change / Unequip / Equip, and move pieces out of
storage. It must never lock or unlock a piece, and never press sell, extract, store, reset, Modify,
Manage or the inventory expansion. Every click the bridge makes is checked here first:

* `refused(screen, x, y, word)` says why a click is refused, or returns None. Points are in a
  1175 x 661 frame (the game's client area scaled down). Each screen has its own forbidden areas.
* `lock_states(rgb_of)` samples the lock buttons of the open gear panels (pixels only). Comparing two
  samples (`unlocked_since`) catches a piece that was locked and is now unlocked while the same piece is
  still shown, so the bridge can stop at once if that ever happens.
* `dialog_refused(text, allow)` checks a confirmation dialog before Confirm / OK / Yes is pressed.
"""

FRAME_W, FRAME_H = 1175, 661

# Forbidden areas per screen, (x0, y0, x1, y1) in the 1175 x 661 frame. 'word' areas are buttons with a
# label: the word under the click decides (filter pop-ups cover some of them and are allowed).
# 'any' areas are icons and are always refused on that screen.
AREAS = {
    'inventory': [
        ('lock button', (1068, 146, 1118, 190), 'any'),
        ('share button', (1018, 146, 1068, 190), 'any'),
        ('icon under the lock', (1068, 192, 1118, 236), 'any'),
        ('sell / extract / store / reset icons', (796, 541, 1062, 596), 'any'),
        ('Unequip / Change / Modify buttons of the inventory', (786, 597, 1150, 648), 'any'),
        ('Manage button', (1032, 78, 1150, 120), 'any'),
        ('inventory size (expansion)', (904, 78, 1032, 120), 'any'),
        ('special tab icon', (680, 88, 768, 128), 'any'),
        ('sell icon of the artifact panel', (1060, 410, 1122, 464), 'any'),
    ],
    'storage': [
        ('Manage button', (516, 128, 644, 174), 'any'),
        ('storage size (expansion)', (388, 128, 516, 174), 'any'),
        ('inventory side of the storage (choosing there would store a piece)', (760, 172, 1175, 661), 'any'),
        ('inventory size (expansion)', (1030, 128, 1160, 172), 'any'),
    ],
    'equip': [
        ('lock of the equipped piece', (14, 80, 44, 112), 'any'),
        ('lock of the selected piece', (422, 80, 452, 112), 'any'),
        ('locks in the gear list', (834, 118, 874, 661), 'any'),
        ('modify icon', (348, 190, 394, 232), 'any'),
        ('Modify / Enhance button', (208, 512, 408, 588), 'word'),
        ('Modify / Enhance button', (608, 512, 812, 588), 'word'),
        ('padlock mark on the artifact card', (56, 88, 96, 124), 'any'),
        ('equipment count (expansion)', (1016, 78, 1160, 120), 'any'),
    ],
    'hero': [                       # the slot / artifact pop-up on the hero page
        ('lock button', (694, 58, 744, 102), 'any'),
        ('share button', (643, 58, 694, 102), 'any'),
        ('sell / extract / store / reset icons', (434, 458, 690, 505), 'any'),
        ('Modify / Enhance button', (628, 508, 742, 560), 'word'),
        ('padlock mark on the piece', (424, 60, 454, 94), 'any'),
        ('sell icon of the artifact pop-up', (688, 320, 744, 374), 'any'),
    ],
    'heropage': [                   # the hero page itself (checked only once the page is confirmed)
        ('Manage Equipment', (488, 545, 570, 622), 'any'),
        ('Equip All', (588, 545, 658, 622), 'any'),        # its label row is left out: "Tap to close" sits there
        ('Unequip All', (682, 545, 760, 648), 'any'),
        ('Hero Transmission', (972, 588, 1162, 642), 'any'),
        ('gear shortcut icon', (398, 552, 452, 602), 'any'),
        ('gear shortcut icon', (796, 552, 848, 602), 'any'),
        ('hero lock', (1136, 228, 1175, 600), 'any'),
        ('hero slots (expansion)', (1062, 68, 1160, 104), 'any'),
    ],
}

# Words that may be clicked inside a 'word' area (filter pop-ups that sit over the button).
SAFE_WORDS = {'attack', 'defense', 'health', 'speed', 'critical', 'destruction', 'hit', 'resist', 'lifesteal',
              'counter', 'unity', 'immunity', 'rage', 'penetration', 'revenge', 'injury', 'protection', 'torrent',
              'warfare', 'pursuit', 'reversal', 'riposte', 'chance', 'damage', 'dmg', 'effectiveness', 'resistance',
              'crit', 'all', 'reset', 'close', 'set', 'main', 'substat', 'substats', 'equipped', 'hide', 'apply'}
DANGER_WORDS = {'modify', 'modification', 'sell', 'extract', 'store', 'manage', 'enhance', 'reforge', 'craft',
                'convert', 'unlock', 'lock', 'salvage', 'discard', 'delete', 'expand', 'upgrade'}

# Confirmation dialogs: refused if any of these words appear.
DIALOG_DANGER = {'sell', 'sale', 'extract', 'extraction', 'salvage', 'unlock', 'unlocked', 'lock', 'reset', 'reforge',
                 'discard', 'delete', 'convert', 'conversion', 'enhance', 'enhancement', 'modify', 'modification',
                 'dismantle', 'destroy', 'expand', 'expansion', 'purchase', 'buy', 'skystone', 'skystones', 'store',
                 'manage', 'craft'}


def letters(text):
    return ''.join(c for c in text.lower() if c.isalpha())


def screen_of(title):
    """Which forbidden-area set applies, from the screen title (OCR text). 'unknown' when nothing was read:
    then every forbidden area of every screen counts."""
    t = letters(title)
    if not t:
        return 'unknown'
    if 'nvento' in t or 'invent' in t:              # "Inventory", also misread as "lnventory"
        return 'inventory'
    if 'torage' in t:
        return 'storage'
    if 'quip' in t and len(t) <= 7:
        return 'equip'
    return 'hero'


def hits(x, y):
    """The forbidden areas of any screen that contain (x, y); an empty list means the click needs no check."""
    return [(screen, name, kind) for screen, areas in AREAS.items()
            for name, (x0, y0, x1, y1), kind in areas if x0 <= x < x1 and y0 <= y < y1]


FILTER_LEFT = 360        # the Equip screen's filter window covers the buttons right of this while it is open


def refused(screen, x, y, words=None, filter_open=False):
    """Why a click at (x, y) on `screen` is refused, or None. `words`: the OCR words under the click
    (only needed for 'word' areas). `filter_open`: the Equip screen's filter window is open (its "Display Format"
    heading was read), so the Modify / Enhance buttons it covers can't be hit. On an 'unknown' screen every
    screen's areas apply."""
    areas = ([a for sc, lst in AREAS.items() if sc != 'heropage' for a in lst] if screen == 'unknown'
             else AREAS.get(screen, []))
    for name, (x0, y0, x1, y1), kind in areas:
        if not (x0 <= x < x1 and y0 <= y < y1):
            continue
        if kind == 'any':
            return name
        found = {letters(w) for w in (words or [])} - {''}
        danger = any(w.startswith(d) for w in found for d in DANGER_WORDS)
        safe = any(s in w for w in found for s in SAFE_WORDS if len(s) >= 4) or found & SAFE_WORDS
        if filter_open and screen == 'equip' and x >= FILTER_LEFT:
            safe = True                  # under the filter window (unless "Modify" itself was read)
        if danger or not safe:
            return name                  # a Modify / Enhance button, or nothing readable: never guess
    return None


def dialog_refused(text, allow=()):
    """A forbidden word in a confirmation dialog, or None. `allow`: words that the flow expects."""
    words = {letters(w) for w in text.split()}
    bad = (words & DIALOG_DANGER) - set(allow)
    return ', '.join(sorted(bad)) or None


# ---- lock watch ----------------------------------------------------------------------------------
# For each gear panel: the lock (a white button / white padlock while the piece is locked) and a part of
# the panel that shows which piece it is (the same piece has the same picture there).
LOCK_PANELS = {      # 'piece': the name and the stat lines (not the icon: its padlock mark changes with the lock)
    'inventory panel': {'lock': (1074, 152, 1112, 184), 'piece': [(880, 128, 1012, 205), (790, 290, 1145, 440)]},
    'hero pop-up': {'lock': (699, 64, 737, 96), 'piece': [(512, 68, 640, 148), (430, 212, 750, 370)]},
    'selected piece': {'lock': (428, 86, 446, 104), 'piece': [(455, 92, 650, 175), (430, 255, 810, 400)]},
    'equipped piece': {'lock': (20, 86, 38, 104), 'piece': [(48, 92, 242, 175), (25, 255, 400, 400)]},
}


def _stats(rgb):
    """(share of white pixels, mean brightness) of RGB bytes."""
    n = len(rgb) // 3
    if not n:
        return 0.0, 0.0
    white = sum(1 for i in range(0, n * 3, 3) if rgb[i] > 200 and rgb[i + 1] > 200 and rgb[i + 2] > 200)
    return white / n, sum(rgb) / (n * 3)


def _small(rgb):
    """A coarse copy of a region for comparing pictures: every 4th byte triple's brightness."""
    return bytes((rgb[i] + rgb[i + 1] + rgb[i + 2]) // 3 for i in range(0, len(rgb) - 2, 12))


def lock_states(rgb_of):
    """`rgb_of(box)`: RGB bytes of a 1175-frame box. Returns {panel: (locked?, picture)}; locked is True for
    a white lock, False for a dark one, None when it is neither (no panel there)."""
    out = {}
    for panel, spots in LOCK_PANELS.items():
        white, mean = _stats(rgb_of(spots['lock'], 1))
        locked = True if white > .25 else False if white < .04 else None
        out[panel] = (locked, b''.join(_small(rgb_of(box, 2)) for box in spots['piece']))
    return out


def same_picture(a, b, changed=50, share=.01):
    """The same piece: under 1% of the sampled pixels changed by more than `changed`. (A different piece, even
    one of the same name, changes 5% or more: its stat lines differ.)"""
    if not a or len(a) != len(b):
        return False
    return sum(1 for p, q in zip(a, b) if abs(p - q) > changed) < share * len(a)


def unlocked_since(before, after):
    """Panels whose piece was locked in `before` and is unlocked in `after` while the same piece is shown."""
    found = []
    for panel, (was, picture) in (before or {}).items():
        now, picture_now = after.get(panel, (None, b''))
        if was is True and now is False and same_picture(picture, picture_now):
            found.append(panel)
    return found
