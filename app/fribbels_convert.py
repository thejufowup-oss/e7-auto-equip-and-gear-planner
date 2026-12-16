"""Fribbels' scanner.js conversion (raw items/units from its decoding service -> gear.txt), ported to Python."""
import math

STAT_BY_INGAME = {'att_rate': 'AttackPercent', 'max_hp_rate': 'HealthPercent', 'def_rate': 'DefensePercent', 'att': 'Attack',
                  'max_hp': 'Health', 'def': 'Defense', 'speed': 'Speed', 'res': 'EffectResistancePercent', 'cri': 'CriticalHitChancePercent',
                  'cri_dmg': 'CriticalHitDamagePercent', 'acc': 'EffectivenessPercent', 'coop': 'DualAttackChancePercent'}
RANKS = ['Unknown', 'Normal', 'Good', 'Rare', 'Heroic', 'Epic']
COUNT_BY_RANK = {'Normal': 5, 'Good': 6, 'Rare': 7, 'Heroic': 8, 'Epic': 9}
OFFSET_BY_RANK = {'Normal': 0, 'Good': 1, 'Rare': 2, 'Heroic': 3, 'Epic': 4}
GEAR_BY_TYPE = {'weapon': 'Weapon', 'helm': 'Helmet', 'armor': 'Armor', 'neck': 'Necklace', 'ring': 'Ring', 'boot': 'Boots'}
GEAR_BY_LETTER = {'w': 'Weapon', 'h': 'Helmet', 'a': 'Armor', 'n': 'Necklace', 'r': 'Ring', 'b': 'Boots'}
SETS = {'set_acc': 'HitSet', 'set_att': 'AttackSet', 'set_coop': 'UnitySet', 'set_counter': 'CounterSet', 'set_cri_dmg': 'DestructionSet',
        'set_cri': 'CriticalSet', 'set_def': 'DefenseSet', 'set_immune': 'ImmunitySet', 'set_max_hp': 'HealthSet', 'set_penetrate': 'PenetrationSet',
        'set_rage': 'RageSet', 'set_res': 'ResistSet', 'set_revenge': 'RevengeSet', 'set_scar': 'InjurySet', 'set_speed': 'SpeedSet',
        'set_vampire': 'LifestealSet', 'set_shield': 'ProtectionSet', 'set_torrent': 'TorrentSet', 'set_revenant': 'ReversalSet',
        'set_riposte': 'RiposteSet', 'set_chase': 'PursuitSet', 'set_opener': 'WarfareSet', 'set_weak': 'WeakeningSet', 'set_might': 'FervorSet'}


def round10ths(x):          # JavaScript Math.round(x * 10) / 10
    return math.floor(x * 10 + 0.5) / 10


def is_flat(t):
    return t in ('max_hp', 'speed', 'att', 'def')


def num(x):                 # keep whole numbers as ints, like JSON.stringify does
    return int(x) if isinstance(x, float) and x.is_integer() else x


def convert_item(it):
    if it.get('type'):
        it['gear'] = GEAR_BY_TYPE.get(it['type'])
    else:
        base = it['code'].split('_')[0]
        it['gear'] = GEAR_BY_LETTER.get(base[-1])
    it['rank'] = RANKS[it['g']] if isinstance(it.get('g'), int) and 0 <= it['g'] < len(RANKS) else None
    it['set'] = SETS.get(it.get('f'))
    if not it.get('name'):
        it['name'] = 'Unknown'
    if not it.get('level'):
        it['level'] = 0
    op = it.get('op') or []
    count = min(len(op) - 1, COUNT_BY_RANK.get(it['rank'], 0))
    it['enhance'] = max((count - OFFSET_BY_RANK.get(it['rank'], 0)) * 3, 0)
    main_type = op[0][0] if op else None
    mv = it.get('mainStatValue')
    main_value = (mv if is_flat(main_type) else round10ths(mv * 100)) if isinstance(mv, (int, float)) else 0
    it['main'] = {'type': STAT_BY_INGAME.get(main_type), 'value': num(main_value)}
    acc = {}
    for o in op[1:]:
        t, v = o[0], o[1]
        annotation = o[2] if len(o) > 2 else None
        typ = STAT_BY_INGAME.get(t)
        value = v if is_flat(t) else round10ths(v * 100)
        if typ in acc:
            acc[typ]['value'] += value
            if annotation == 'u':
                pass
            elif annotation == 'c':
                acc[typ]['modified'] = True
            else:
                acc[typ]['rolls'] += 1
        else:
            acc[typ] = {'value': value, 'rolls': 1}
    it['substats'] = [dict({'type': k, 'value': num(a['value']), 'rolls': a['rolls']}, **({'modified': True} if a.get('modified') else {}))
                      for k, a in acc.items()]
    it['ingameId'] = it.get('id')
    it['ingameEquippedId'] = 'undefined' if it.get('p') is None else str(it.get('p'))  # JS: "" + undefined
    return it


def convert(response, enhance_min=0):
    """Fribbels finishedReading(): pick equipment with a set, and the longest unit list."""
    items = [convert_item(x) for x in (response.get('data') or []) if x.get('f')]
    items = [x for x in items if x['enhance'] >= enhance_min]
    unit_lists = response.get('units') or []
    units = max(unit_lists, key=len) if unit_lists else []
    heroes = []
    for u in units:
        if not u.get('name'):
            continue
        if u.get('id'):
            u['stars'] = u.get('g')
            u['awaken'] = u.get('z')
        heroes.append(u)
    return {'items': items, 'heroes': heroes}
