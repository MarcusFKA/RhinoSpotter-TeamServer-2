"""The planet type of a body, asked from Spansh (DB 2.0.12).

RhinoSpotter reads the same dump for its own display (`rs_core/spansh.py`):
`https://spansh.co.uk/api/dump/<SystemAddress>` lists every body of the system with its
`subType` ("Rocky body", "Icy body", "High metal content body", ...), plus what else the plugin
shows (volcanism, gravity, distance to arrival, the mining signals). The plugin never sends the type (the upload format has no field for it).

Since 2.0.14 the team server keeps what a spotter needs beside the body's name: the type, the
volcanism, the ground it makes the body (`deposits_grounds.classify`), how many mining locations
it has, gravity and the distance to arrival. The plugin reads the same fields from the same dump
(`rs_core/spansh.py`).

When it is asked:
  - only for bodies that have a system address and a journal body id (without them the dump
    cannot be matched), and only for bodies whose type is still empty;
  - at most a few systems per run, in the background, so no upload ever waits for Spansh;
  - a system that was answered is remembered for GOOD_DAYS in the `setting` table - a planet's
    type does not change;
  - after a failed call nothing is asked for PAUSE_S, so a Spansh outage does not turn into a
    request loop. A failed system is asked again on a later run.

The switch on /discord (KEY_ON, default on) turns it off for an installation that would rather
not talk to a third-party site at all.

Details: docs/code.md#deposits_spansh
"""
import collections
import datetime
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import sqlalchemy as sa

import deposits_grounds
import deposits_orm

logger = logging.getLogger('deposits_server')

API = 'https://spansh.co.uk/api/dump/'
# EDSM has what Spansh lacks: the system's reserve level ("Low", "Common", "Major",
# "Depleted"). Asked by name (the address is not an EDSM key), one request per system, with
# the same pause and memory as the Spansh call (2.0.84).
EDSM = 'https://www.edsm.net/api-v1/system?systemName='
EDSM_TIMEOUT_S = 20
KEY_RESERVE_DONE = 'edsm_reserve_done'   # JSON {system name: 'YYYY-MM-DD'}
TIMEOUT_S = 20
GOOD_DAYS = 30
PAUSE_S = 3600
PER_RUN = 5
WAIT_S = 30
KEY_ON = 'spansh_planet_class'      # 'off' turns the lookup off; absent means on
KEY_DONE = 'spansh_done'            # JSON {system address: 'YYYY-MM-DD' of the last answer}

# The type as Spansh writes it, for the table cell: short enough not to push the name apart.
SHORT = collections.OrderedDict((
    ('high metal content body', 'HMC'),
    # Spansh says "world" for this one, the journal's own wording is "body" (seen 2026-12-17 on
    # Calor A 1: the cell read "High metal content world" and pushed the name apart)
    ('high metal content world', 'HMC'),
    ('metal rich body', 'Metal rich'),
    ('rocky ice body', 'Rocky ice'),
    ('rocky body', 'Rocky'),
    ('icy body', 'Icy'),
    ('earthlike body', 'Earthlike'),
    ('water giant', 'Water giant'),
    ('water world', 'Water world'),
    ('gas giant with water based life', 'GG water life'),
    ('gas giant with ammonia based life', 'GG ammonia life'),
    ('sudarsky class i gas giant', 'GG I'),
    ('sudarsky class ii gas giant', 'GG II'),
    ('sudarsky class iii gas giant', 'GG III'),
    ('sudarsky class iv gas giant', 'GG IV'),
    ('sudarsky class v gas giant', 'GG V'),
    ('helium rich gas giant', 'Helium giant'),
    ('helium gas giant', 'Helium giant'),
    ('ammonia world', 'Ammonia world'),
))


def on(session):
    """Whether the lookup runs at all (a stored 'off' turns it off; absent means on)."""
    row = session.get(deposits_orm.Setting, KEY_ON)

    return row is None or (row.value or 'on') != 'off'


def set_on(session, yes):
    """Turn the lookup on or off. What is already known stays in `body.planet_class`."""
    _set(session, KEY_ON, 'on' if yes else 'off')


def short(name):
    """Spansh's subType as the table shows it: 'Rocky body' -> 'Rocky'. An unknown type is
    shortened to its first words instead of being dropped."""
    text = (name or '').strip()
    if not text:
        return ''

    known = SHORT.get(text.lower())
    if known is not None:
        return known

    return text[:40]


# --- what is still to ask -------------------------------------------------

def _done(session):
    row = session.get(deposits_orm.Setting, KEY_DONE)
    try:
        return json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        return {}


def _set_done(session, done):
    _set(session, KEY_DONE, json.dumps(done, sort_keys=True))


def _set(session, name, value):
    row = session.get(deposits_orm.Setting, name)
    if row is None:
        session.add(deposits_orm.Setting(name=name, value=value))
    else:
        row.value = value


def wanted(session, now=None, limit=PER_RUN):
    """[(system address, [body ids])] to ask Spansh for: systems with bodies that still miss a
    type, at most `limit` systems. At most GOOD_DAYS: a system asked for is asked again when
    a NEW body turns up in it (2.0.84) - the memory `spansh_done` counts for the bodies that
    were there when it was asked, not for the whole system."""
    now = now or _now()
    done = _done(session)
    System, Body = deposits_orm.System, deposits_orm.Body

    # A body wants an answer when it has nothing from Spansh yet: no type, or a type from
    # before 2.0.14 and none of the newer fields. A body Spansh answered (type, ground) is
    # done - it is not asked for again, and the list below is what keeps a broken system from
    # asking Spansh for ever.
    rows = session.execute(
        sa.select(System.address, Body.journal_id)
        .join(Body, Body.system_id == System.id)
        .where(System.address.is_not(None), Body.journal_id.is_not(None),
               sa.or_(Body.planet_class.is_(None), Body.ground.is_(None)))).all()

    # An old date-only memory (until 2.0.83) counts for the bodies that already carry
    # something from Spansh, not for the empty ones (2.0.84): those came later and were never
    # asked. Calor on 2026-12-20: A 1, A 2 a and A 3 a had a type, A 3 and A 4 did not.
    answered = collections.defaultdict(set)
    for address, body_id, planet_class, ground in session.execute(
            sa.select(System.address, Body.journal_id, Body.planet_class, Body.ground)
            .join(Body, Body.system_id == System.id)
            .where(System.address.is_not(None), Body.journal_id.is_not(None))).all():
        if planet_class is not None or ground is not None:
            answered[str(address)].add(body_id)

    by_system = collections.OrderedDict()
    for address, body_id in rows:
        address = str(address)
        entry = done.get(address)
        if isinstance(entry, str):
            entry = {'day': entry, 'bodies': sorted(answered[address])}

        if _asked_before(entry, body_id, now):
            continue

        by_system.setdefault(address, set()).add(body_id)

    return [(address, sorted(ids)) for address, ids in list(by_system.items())[:limit]]


def _asked_before(entry, body_id, now):
    """Whether Spansh was already asked for this body within GOOD_DAYS.

    `spansh_done` maps a system address to the day it was asked (until 2.0.83 only that day, so
    every later body of the system waited the full GOOD_DAYS - the reason the planets that
    turned up in Calor on 2026-12-19 kept an empty type). Since 2.0.84 the entry is
    {'day': 'YYYY-MM-DD', 'bodies': [journal ids]} and a body that was not in that list is
    asked at once. The old form still reads: its day counts for every body, as before."""
    if isinstance(entry, dict):
        day = entry.get('day')
        bodies = entry.get('bodies') or []
    else:
        day, bodies = entry, None

    if not _recent(day, now):
        return False

    return bodies is None or body_id in bodies


def _recent(day, now):
    """Whether a system answered on `day` ('YYYY-MM-DD') is still good."""
    if not day:
        return False

    try:
        then = datetime.date.fromisoformat(day)
    except ValueError:
        return False

    return (now.date() - then).days < GOOD_DAYS


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


# --- asking Spansh --------------------------------------------------------

def dump(address, opener=urllib.request.urlopen):
    """The bodies of a system as Spansh lists them -> list of dicts, or (None, reason)."""
    url = f'{API}{urllib.parse.quote(str(address))}'
    request = urllib.request.Request(url, headers={
        'User-Agent': 'RhinoSpotter-TeamServer (team server, planet types)'})
    try:
        with opener(request, timeout=TIMEOUT_S) as answer:
            data = json.load(answer)
    except urllib.error.HTTPError as exc:
        return None, f'HTTP {exc.code}'
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, f'{type(exc).__name__}: {exc}'

    bodies = data.get('system', {}).get('bodies') if isinstance(data, dict) else None
    if not isinstance(bodies, list):
        return None, 'no bodies in the answer'

    return bodies, None


def _minutes(value):
    """Spansh's distance to arrival in ls -> rounded, or None."""
    return round(value, 1) if isinstance(value, (int, float)) else None


def _gravity(value):
    """Spansh's gravity in g -> m/s2, the unit the journal uses, or None."""
    return round(value * deposits_grounds.G, 3) if isinstance(value, (int, float)) else None


def _text(value, limit=60):
    """A Spansh text -> stripped and cut to the column's width, or None."""
    text = ' '.join(str(value or '').split())

    return text[:limit] or None


def fill(session, address, bodies, now=None):
    """Write what Spansh says about `address`'s bodies -> number of bodies written.

    The type goes in where it is still empty; volcanism, ground, mining locations, gravity
    and distance are written where nothing is stored yet. A body Spansh lists but the
    team server has no deposit for is not created here - it has no row to write to.
    """
    now = now or _now()
    System, Body = deposits_orm.System, deposits_orm.Body

    system = session.scalar(sa.select(System).where(System.address == _address(address)))
    if system is None:
        return 0

    found = {}
    for body in bodies:
        # Spansh names the body `bodyId` - the same number the journal puts into
        # `body.journal_id` (2.0.72; before this looked at `id64`, the 17-digit system address
        # and body number combined, which matched no row and filled nothing at all).
        body_id = body.get('bodyId')
        if not isinstance(body_id, int):
            body_id = body.get('id64')

        sub_type = body.get('subType') or body.get('type')
        if isinstance(body_id, int) and sub_type:
            found[body_id] = body

    if not found:
        return 0

    written = 0
    rows = session.scalars(sa.select(Body).where(Body.system_id == system.id,
                                                 Body.journal_id.in_(list(found)))).all()
    for row in rows:
        body = found[row.journal_id]
        before = (row.planet_class, row.ground)

        if row.planet_class is None:
            row.planet_class = short(body.get('subType') or body.get('type'))

        # A moon and its planet can carry the same subType; the volcanism is what tells
        # them apart, so the ground is computed from this body's own values.
        volcanism = _text(body.get('volcanismType'))
        if volcanism is not None and row.volcanism is None:
            row.volcanism = volcanism
        if row.ground is None:
            row.ground = deposits_grounds.classify(row.planet_class,
                                                   row.volcanism or volcanism)

        signals = (body.get('signals') or {}).get('signals') or {}
        count = signals.get(deposits_grounds.MINING_SIGNAL)
        if isinstance(count, int) and row.locations is None:
            row.locations = count

        if row.gravity is None:
            row.gravity = _gravity(body.get('gravity'))
        if row.distance is None:
            row.distance = _minutes(body.get('distanceToArrival'))

        if (row.planet_class, row.ground) != before:
            written += 1

    return written


def reserve_level(name, opener=urllib.request.urlopen):
    """The system's reserve level as EDSM has it -> (text, problem). (None, None) when EDSM
    knows the system but no reserve (many have none)."""
    url = f'{EDSM}{urllib.parse.quote(str(name))}&showInformation=1'
    request = urllib.request.Request(url, headers={
        'User-Agent': 'RhinoSpotter-TeamServer (team server, reserve level)'})
    try:
        with opener(request, timeout=EDSM_TIMEOUT_S) as answer:
            data = json.load(answer)
    except urllib.error.HTTPError as exc:
        return None, f'HTTP {exc.code}'
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, f'{type(exc).__name__}: {exc}'

    information = data.get('information') if isinstance(data, dict) else None
    if not isinstance(information, dict):
        return None, 'no system in the answer'

    reserve = _text(information.get('reserve'), limit=20)

    return reserve, None


def _reserve_done(session):
    row = session.get(deposits_orm.Setting, KEY_RESERVE_DONE)
    try:
        return json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        return {}


def _set_reserve_done(session, done):
    _set(session, KEY_RESERVE_DONE, json.dumps(done, sort_keys=True))


def reserves_wanted(session, now=None, limit=PER_RUN):
    """System names that EDSM has not been asked for within GOOD_DAYS and whose bodies still
    have no reserve. At most `limit` systems.

    The memory decides, not the empty column: EDSM has no reserve for many systems (Calor,
    VVO 19, the two Col 359 systems), so a system asked today is not asked again although its
    bodies stay empty. A system that gets a new body is asked again after GOOD_DAYS."""
    now = now or _now()
    done = _reserve_done(session)
    System, Body = deposits_orm.System, deposits_orm.Body

    rows = session.execute(
        sa.select(System.name)
        .join(Body, Body.system_id == System.id)
        .where(System.name.is_not(None), Body.reserve.is_(None))
        .distinct()).all()

    names = []
    for (name,) in rows:
        if not _recent(done.get(name), now):
            names.append(name)

    return names[:limit]


def fill_reserve(session, name, level):
    """Write EDSM's reserve level on every body of the system `name` -> number of rows written.
    The reserve is a property of the system, so all its bodies get the same text."""
    System, Body = deposits_orm.System, deposits_orm.Body
    rows = session.scalars(
        sa.select(Body).join(System, Body.system_id == System.id)
        .where(System.name == name, Body.reserve.is_(None))).all()
    for row in rows:
        row.reserve = level

    return len(rows)


def run_reserve(session, opener=urllib.request.urlopen, now=None):
    """Ask EDSM for the reserve level of the next few systems -> (asked, written, problem)."""
    asked = written = 0
    for name in reserves_wanted(session, now):
        level, problem = reserve_level(name, opener)
        if problem is not None:
            logger.warning(f'edsm reserve: {name!r} failed ({problem})')

            return asked, written, problem

        done = _reserve_done(session)
        done[name] = (now or _now()).date().isoformat()
        _set_reserve_done(session, done)

        if level is not None:
            written += fill_reserve(session, name, level)
        asked += 1
        session.commit()

    return asked, written, None


def seen_body_ids(bodies):
    """The journal body ids Spansh listed in an answer (bodyId, the number the journal writes
    into body.journal_id - the same match fill() makes)."""
    ids = set()
    for body in bodies or ():
        body_id = body.get('bodyId')
        if isinstance(body_id, int):
            ids.add(body_id)

    return sorted(ids)


def _journal_ids(session, address):
    """The journal ids the team server already knows for a system address."""
    rows = session.execute(
        sa.select(deposits_orm.Body.journal_id)
        .join(deposits_orm.System, deposits_orm.Body.system_id == deposits_orm.System.id)
        .where(deposits_orm.System.address == _address(address),
               deposits_orm.Body.journal_id.is_not(None))).all()

    return [row[0] for row in rows]


def _address(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def run_once(session, opener=urllib.request.urlopen, now=None):
    """Ask Spansh for the next few systems -> (systems asked, bodies filled, reason of the first
    failure). A failure stops the run: the next one is PAUSE_S later."""
    asked = filled = 0
    for address, _ in wanted(session, now):
        bodies, problem = dump(address, opener)
        if problem is not None:
            logger.warning(f'spansh: {address} failed ({problem}); next try in {PAUSE_S} s')

            return asked, filled, problem

        done = _done(session)
        done[str(address)] = {'day': (now or _now()).date().isoformat(),
                              'bodies': sorted(set(_journal_ids(session, address))
                                               | set(seen_body_ids(bodies)))}
        _set_done(session, done)

        filled += fill(session, address, bodies, now)
        asked += 1
        session.commit()

    return asked, filled, None


# --- the background thread ------------------------------------------------

_STARTED = threading.Event()
_STOP = threading.Event()


def start():
    """Start the thread once per process (from the lifespan); it looks again every WAIT_S."""
    if _STARTED.is_set():
        return None

    _STARTED.set()
    thread = threading.Thread(target=_loop, name='spansh', daemon=True)
    thread.start()

    return thread


def stop():
    _STOP.set()


def _loop():
    pause_until = 0
    while not _STOP.is_set():
        try:
            with deposits_orm.SessionFactory() as session:
                if not on(session):
                    pass
                elif time.monotonic() >= pause_until:
                    asked, filled, problem = run_once(session)
                    if asked:
                        logger.info(f'spansh: {asked} system(s) asked, {filled} planet type(s) '
                                    f'filled')
                    if problem is not None:
                        pause_until = time.monotonic() + PAUSE_S
                    else:
                        # the reserve level comes from EDSM (2.0.84); only when Spansh was
                        # reachable, so an outage does not double the wait
                        r_asked, r_written, r_problem = run_reserve(session)
                        if r_asked:
                            logger.info(f'edsm: {r_asked} system(s) asked, '
                                        f'{r_written} reserve level(s) written')
                        if r_problem is not None:
                            pause_until = time.monotonic() + PAUSE_S
        except Exception:
            # The thread must outlive a broken row or a locked db: it is a nicety, not a duty.
            logger.exception('spansh: lookup failed')
            pause_until = time.monotonic() + PAUSE_S

        _STOP.wait(WAIT_S)
