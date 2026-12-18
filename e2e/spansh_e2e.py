"""The planet-type lookup (`deposits_spansh`), tested without asking Spansh: the answer of the
real API for one system is handed in as a fake opener.

What it guards: Spansh names a body `bodyId`, and that is the number the journal writes into
`body.journal_id`. 2.0.72 fixed a version that looked at `id64` instead - the 17-digit system
address combined with the body number - so no row ever matched and no type was ever filled
(seen live 2026-12-17: "8 system(s) asked, 0 planet type(s) filled").
"""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

DB = os.path.join(tempfile.gettempdir(), 'spansh_e2e.db')
# DEPOSITS_DB is the name `deposits_orm` reads (deposits_config); without it the suite would
# point at the production database - the very mistake of 2026-12-17.
os.environ['DEPOSITS_DB'] = DB
os.environ['DEPOSITS_ALLOW_WIPE'] = '1'

fails = []
ok_count = 0


def check(no, cond, text):
    global ok_count
    if cond:
        ok_count += 1
        print(f'ok   {no} {text}')
    else:
        fails.append(no)
        print(f'FAIL {no} {text}')


# A real answer from https://spansh.co.uk/api/dump/9465973843377 (Amarak), shortened to the
# fields the lookup reads. bodyId 23 is 'Amarak B 1' - the row the test fills.
ANSWER = {
    'system': {
        'name': 'Amarak',
        'bodies': [
            {'bodyId': 1, 'id64': 36038262992807345, 'type': 'Star',
             'subType': 'M (Red dwarf) Star', 'name': 'Amarak'},
            {'bodyId': 19, 'id64': 72067060011771313, 'type': 'Planet',
             'subType': 'Icy body', 'name': 'Amarak A 2 a'},
            {'bodyId': 23, 'id64': 36038262992807441, 'type': 'Planet',
             'subType': 'Icy body', 'name': 'Amarak B 1', 'isLandable': True,
             'volcanismType': 'Major Water Geysers', 'gravity': 0.1,
             'distanceToArrival': 1234.5678,
             'signals': {'signals': {'$PlanetaryMiningLocation_Name;': 7,
                                     '$SAA_SignalType_Human;': 2}}},
            {'bodyId': 24, 'id64': 36038262992807897, 'type': 'Barycentre',
             'subType': None, 'name': 'Amarak Barycentre'},
        ],
    },
}


class FakeAnswer(io.BytesIO):
    """What `urlopen` returns: a context manager over the JSON text."""

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode('utf-8'))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def opener_for(payload):
    calls = []

    def opener(request, timeout=None):
        calls.append(getattr(request, 'full_url', ''))

        return FakeAnswer(payload)

    return opener, calls


def main():
    if os.path.isfile(DB):
        os.remove(DB)

    import deposits_orm
    import deposits_spansh

    deposits_orm.create_tables()

    # --- 1) a fresh database with one system and three bodies, no types yet
    with deposits_orm.SessionFactory() as session:
        system = deposits_orm.System(name='Amarak', address=9465973843377)
        session.add(system)
        session.flush()
        for name, journal_id in (('Amarak A 2 a', 19), ('Amarak B 1', 23), ('Amarak A 1 e', 14)):
            session.add(deposits_orm.Body(name=name, system_id=system.id, journal_id=journal_id))
        session.commit()

    # --- 2) fill() matches over bodyId, not id64
    with deposits_orm.SessionFactory() as session:
        filled = deposits_spansh.fill(session, 9465973843377, ANSWER['system']['bodies'])
        session.commit()
        check(1, filled == 2, f'fill() fills the two bodies Spansh names ({filled} of 2)')

        kinds = dict(session.execute(
            __import__('sqlalchemy').select(deposits_orm.Body.name, deposits_orm.Body.planet_class)
        ).all())
        check(2, kinds.get('Amarak B 1') == 'Icy' and kinds.get('Amarak A 2 a') == 'Icy',
              f'the type lands on the right rows ({kinds.get("Amarak B 1")}, '
              f'{kinds.get("Amarak A 2 a")})')
        check(3, kinds.get('Amarak A 1 e') is None,
              'a body Spansh does not list stays empty (no invented type)')

    # --- 3) the short form, including Spansh\'s "world" wording
    check(4, deposits_spansh.short('High metal content world') == 'HMC'
          and deposits_spansh.short('Rocky body') == 'Rocky'
          and deposits_spansh.short('Icy body') == 'Icy',
          'short() gives the table cell (HMC for both of Spansh\'s wordings)')

    # --- 4) wanted()/run_once(): one system asked, the marker written, nothing asked twice
    with deposits_orm.SessionFactory() as session:
        session.execute(__import__('sqlalchemy').delete(deposits_orm.Body))
        session.execute(__import__('sqlalchemy').delete(deposits_orm.System))
        session.commit()

        system = deposits_orm.System(name='Amarak', address=9465973843377)
        session.add(system)
        session.flush()
        session.add(deposits_orm.Body(name='Amarak B 1', system_id=system.id, journal_id=23))
        session.commit()

        wanted = [address for address, _ in deposits_spansh.wanted(session)]
        check(5, wanted == ['9465973843377'], f'wanted() names the system to ask ({wanted})')

        opener, calls = opener_for(ANSWER)
        asked, filled, problem = deposits_spansh.run_once(session, opener=opener)
        check(6, asked == 1 and filled == 1 and problem is None,
              f'run_once() asks once and fills the type ({asked}, {filled}, {problem})')
        check(7, calls and calls[0].startswith(deposits_spansh.API),
              f'the request goes to the dump API ({calls[0] if calls else "no call"})')

        again = [address for address, _ in deposits_spansh.wanted(session)]
        check(8, again == [], f'a system asked today is not asked again ({again})')

    # --- 5) an answer without bodies is a failure, not a silent nothing
    opener, _ = opener_for({'system': {}})
    with deposits_orm.SessionFactory() as session:
        bodies, problem = deposits_spansh.dump(9465973843377, opener=opener)
        check(9, bodies is None and problem == 'no bodies in the answer',
              f'an answer without bodies is reported ({problem})')

    # --- 6) a 502 from Spansh is a failure, and the pause is reported
    def failing(request, timeout=None):
        raise __import__('urllib.error').error.HTTPError(request.full_url, 502, 'Bad Gateway',
                                                         None, None)

    with deposits_orm.SessionFactory() as session:
        bodies, problem = deposits_spansh.dump(9465973843377, opener=failing)
        check(10, bodies is None and problem == 'HTTP 502',
              f'Spansh\'s error is reported, not swallowed ({problem})')

    # --- 7) 2.0.14: volcanism, ground, mining locations, gravity, distance
    with deposits_orm.SessionFactory() as session:
        session.execute(__import__('sqlalchemy').delete(deposits_orm.Body))
        session.execute(__import__('sqlalchemy').delete(deposits_orm.System))
        session.commit()

        system = deposits_orm.System(name='Amarak', address=9465973843377)
        session.add(system)
        session.flush()
        session.add(deposits_orm.Body(name='Amarak B 1', system_id=system.id, journal_id=23))
        session.add(deposits_orm.Body(name='Amarak A 2 a', system_id=system.id, journal_id=19))
        session.commit()

        deposits_spansh.fill(session, 9465973843377, ANSWER['system']['bodies'])
        session.commit()

        icy = session.scalar(__import__('sqlalchemy').select(deposits_orm.Body)
                             .where(deposits_orm.Body.journal_id == 23))
        check(11, icy.volcanism == 'Major Water Geysers'
              and icy.ground == 'icy',
              f'the volcanism and the ground land on the body ({icy.volcanism}, {icy.ground})')
        check(12, icy.locations == 7,
              f'the mining locations come from Spansh\'s signal count ({icy.locations})')
        check(13, icy.gravity == 0.981 and icy.distance == 1234.6,
              f'gravity in m/s2 and the distance in ls ({icy.gravity}, {icy.distance})')

        # a body Spansh lists without volcanism still gets a ground: the type decides
        plain = session.scalar(__import__('sqlalchemy').select(deposits_orm.Body)
                               .where(deposits_orm.Body.journal_id == 19))
        check(14, plain.ground == 'icy' and plain.locations is None and plain.gravity is None,
              f'a body without those fields keeps the ground from its type ({plain.ground})')

        # asked once: nothing from 2.0.14 is missing any more
        again = [address for address, _ in deposits_spansh.wanted(session)]
        check(15, again == [], f'nothing is asked for twice ({again})')

        # a body from before 2.0.14 (type only) is asked for again
        session.add(deposits_orm.Body(name='Amarak A 1 e', system_id=system.id, journal_id=14,
                                      planet_class='Rocky'))
        session.commit()
        session.execute(__import__('sqlalchemy').delete(deposits_orm.Setting)
                        .where(deposits_orm.Setting.name == deposits_spansh.KEY_DONE))
        session.commit()
        again = [address for address, _ in deposits_spansh.wanted(session)]
        check(16, again == ['9465973843377'],
              f'a body with a type from before 2.0.14 is asked for again ({again})')

    # --- 8) the ground rule itself (the plugin's rs_core/grounds.py)
    import deposits_grounds
    cases = [
        ('Rocky body', 'Major Rocky Magma', 'rock 80%+ [rocky magma]'),
        ('Rocky body', 'major rocky magma volcanism', 'rock 80%+ [rocky magma]'),
        ('Rocky body', 'Metallic Magma', 'rock 80%+ [metallic magma]'),
        ('Rocky body', 'Silicate Vapour Geysers', 'rock 80%+ [silicate vapour geysers]'),
        ('Rocky body', 'Minor Silicate Magma', 'rock 80%+ [silicate magma]'),
        ('Rocky body', 'Water Magma', 'rock 80%+ [other volcanism]'),
        ('Rocky body', None, 'rock 80%+ [none]'),
        ('Rocky body', 'No Volcanism', 'rock 80%+ [none]'),
        ('High metal content world', 'Major Rocky Magma', 'high-metal-content'),
        ('Metal-rich body', None, 'metal-rich'),
        ('Rocky Ice body', 'Minor Water Magma', 'rocky-ice'),
        ('Icy body', 'Major Water Geysers', 'icy'),
    ]
    wrong = [(kind, volcanism, deposits_grounds.classify(kind, volcanism), want)
             for kind, volcanism, want in cases
             if deposits_grounds.classify(kind, volcanism) != want]
    check(17, not wrong, f'the ground rule matches the plugin\'s ({wrong})')

    # --- 9) the sheet ships and answers
    sheet = deposits_grounds.sheet()
    check(18, sheet.loaded and not sheet.error,
          f'mining_sheet.json is there ({len(sheet.grounds)} grounds, {sheet.error})')
    magma = [row['material'] for row in sheet.best('rock 80%+ [metallic magma]', 3)]
    check(19, 'Sapphire' in magma or 'Alexandrite' in magma,
          f'the best materials of a ground come back ({magma})')
    check(20, sheet.price('Sapphire') > deposits_grounds.HIGH_VALUE_MIN
          and 'Copper' not in sheet.worth(('Sapphire', 'Copper')),
          'worth() drops what pays little')

    print()
    print(f'{ok_count}/{ok_count + len(fails)} - fails: {fails}')

    return 1 if fails else 0


if __name__ == '__main__':
    try:
        code = main()
    finally:
        # Windows keeps the sqlite file open until the engine is gone; the file is scratch and
        # in the temp folder, so a refusal to delete it is not worth failing over.
        try:
            import deposits_orm

            deposits_orm.engine.dispose()
        except Exception:
            pass

        try:
            if os.path.isfile(DB):
                os.remove(DB)
        except OSError:
            pass

    sys.exit(code)
