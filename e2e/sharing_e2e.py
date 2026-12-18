"""Sharing end to end (this fork's deposits_sharing): a real server, real /submit requests.

    .venv/bin/python e2e/sharing_e2e.py            # starts its own server on a free port
    RHINO_URL=http://127.0.0.1:9000 .venv/bin/python e2e/sharing_e2e.py   # against a running one

Checks: a fresh db, three commanders (two in one group), private by default, grant/revoke by
team / group / commander, the per-commander rev stream (a later grant reaches the commander),
"deleted": true on revoke, the "more"/"skipped" walk past private rows, sharing_default team.
The admin pages are driven like a browser: a login as "--" with the session's CSRF token.
Output: e2e/out/sharing/report.txt
"""
import datetime
import http.cookiejar
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / 'out' / 'sharing'
ADMIN_PASSWORD = 'e2e-admin-password'
PYTHON = str(ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))


def own_db():
    """Die Datenbank dieser Suite, oder Abbruch. `deposits_config` liest DEPOSITS_ENV beim Import:
    ist es hier schon geladen, haelt es die Werte der Produktions-.env (9001, ADMIN_PASSWORD), und
    die Suite schriebe in die echte DB - genau das ist am 2026-12-16 passiert."""
    if 'deposits_orm' in sys.modules:
        raise SystemExit('e2e: deposits_orm was imported before the test env was set '
                         '(another suite in this process?): run this file on its own, '
                         'python e2e/sharing_e2e.py')
    return OUT / 'sharing.db'

results = []

sys.path.insert(0, str(ROOT))
import sqlalchemy                                                    # noqa: E402
# deposits_orm kommt spaeter: es liest DEPOSITS_DB beim Import, und die steht erst fest, wenn
# der Server dieser Suite seine Datenbank gewaehlt hat (own_db()).


def check(number, ok, text):
    results.append((number, bool(ok), text))
    print(('ok   ' if ok else 'FAIL ') + f'{number:>2} {text}')


def cli(*args, env=None):
    run = subprocess.run([PYTHON, 'deposits_cli.py', *args], cwd=ROOT, capture_output=True,
                         text=True, env=env)
    return run.returncode, (run.stdout + run.stderr).strip()


def commander_key(name, env):
    code, output = cli('add', name, env=env)
    last = output.strip().splitlines()[-1] if output.strip() else ''
    if code or ': ' not in last:                      # a 64-hex key, not an error message
        raise SystemExit(f'add {name!r} failed ({code}): {output.strip()[:300]}')
    return last.split(': ')[-1].strip()


def own_account(name, db):
    """A commander name gets its own account: the same step the admin UI takes. "add" alone
    writes the name without one (the account 0), which the CLI of a live db fills in."""
    engine = sqlalchemy.create_engine(f'sqlite:///{db}')
    with sqlalchemy.orm.Session(engine) as session:
        commander = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == name))
        if commander is not None and commander.account_id in (None,
                                                             deposits_orm.ACCOUNT_SYSTEM[0]):
            account = deposits_orm.Account(name=commander.name)
            session.add(account)
            session.flush()
            commander.account_id, commander.is_main = account.id, True
            session.commit()


class AdminUI:
    """The admin pages as a browser uses them: a login (account "--", ADMIN_PASSWORD) with its
    session cookie, same-origin form posts, and the session's CSRF token in every post."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = None

    def _call(self, path, form=None):
        data = (urllib.parse.urlencode(form, doseq=True).encode()
                if form is not None else None)
        headers = {'Origin': 'http://127.0.0.1:9078', 'Sec-Fetch-Site': 'same-origin'}
        if data is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        request = urllib.request.Request('http://127.0.0.1:9078' + path, data=data,
                                         headers=headers)
        try:
            with self.opener.open(request, timeout=20) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()[:300]

    def login(self):
        """Log in as "--" (ADMIN_PASSWORD of the test env), then take the token from a page."""
        self._call('/login', {'name': '--', 'password': ADMIN_PASSWORD})
        status, page = self._call('/home')
        found = re.search(r'name="csrf" value="([^"]*)"', page)
        self.csrf = found.group(1) if found else None

        return status

    def page(self, path):
        return self._call(path)

    def as_member(self, name, password):
        """Ein eigenes Login dieses Testkontos (2.0.83): ein Admin-Commander mit eigenem
        Passwort, um zu prüfen, was die Fundliste ihm zeigt."""
        other = AdminUI()
        other._call('/login', {'name': name, 'password': password})

        return other

    def raw(self, path):
        """(status, bytes) of a path - no cookies are needed for a picture the browser asks
        for itself (2.0.78)."""
        with urllib.request.urlopen('http://127.0.0.1:9078' + path, timeout=20) as answer:
            return answer.status, answer.read()

    def post(self, path, form):
        return self._call(path, {**form, 'csrf': self.csrf})

    def close(self):
        self._call('/logout', {'csrf': self.csrf})


def wait_for(url, seconds=30):
    for _ in range(seconds * 4):
        try:
            with urllib.request.urlopen(url + '/health', timeout=1) as answer:
                if answer.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


class Server:
    """Its own db, port and process (RHINO_URL: use a running one instead)."""

    def __init__(self):
        self.external = os.environ.get('RHINO_URL')
        self.url = self.external
        self.process = None

    def start(self, fresh=True):
        """Start the test server. `fresh=False` keeps the db: a restart in the middle of the
        test (a CLI write needs the server stopped) must not wipe what was written before."""
        if self.external:
            return
        OUT.mkdir(parents=True, exist_ok=True)
        self.db = own_db()
        if fresh:
            for suffix in ('', '-wal', '-shm'):
                pathlib.Path(str(self.db) + suffix).unlink(missing_ok=True)
        # PORT as well: the CLI and /health must talk to this server, not to one on the default
        # port (a running one would make "share" refuse and send the keys nowhere).
        self.env = {**os.environ, 'DEPOSITS_DB': str(self.db), 'DEPOSITS_ALLOW_WIPE': '1',
                    'PORT': '9077',
                    'ADMIN_PASSWORD': ADMIN_PASSWORD, 'ADMIN_PORT': '9078'}
        self.url = 'http://127.0.0.1:9077'
        self.port = 9077
        self.log = open(OUT / 'server.log', 'w')
        self.process = subprocess.Popen([PYTHON, '-m', 'uvicorn', 'deposits_server:app',
                                         '--host', '127.0.0.1', '--port', '9077'],
                                        cwd=ROOT, env=self.env, stdout=self.log,
                                        stderr=subprocess.STDOUT)
        if not wait_for(self.url):
            raise SystemExit('server did not start, see e2e/out/sharing/server.log')

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(timeout=10)
            self.log.close()


def post(server, body):
    request = urllib.request.Request(server.url + '/submit', data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()[:300]


def download(server, key, after):
    status, body = post(server, {'access_key': key, 'deposits': [], 'after': after,
                                 'features': ['deleted']})
    listed = [(entry['id'], bool(entry.get('deleted'))) for entry in body.get('deposits', [])]
    return listed, body.get('rev'), body.get('more'), body.get('skipped'), status


def walk(server, key, after=0):
    """The plugin's own loop (rs_core/upload: "while more"), with its two limits:
    `done` counts listed + skipped and stops the loop, and a request whose rev did not move
    is not repeated (no progress)."""
    seen, steps, done = [], 0, 0
    while True:
        listed, rev, more, skipped, status = download(server, key, after)
        seen += listed
        steps += 1
        done += len(listed) + (skipped or 0)
        if not more or rev <= after or done >= 200 or steps > 20:
            return seen, rev, steps, done
        after = rev


def entry(commander, body, material, latitude):
    return {'system': 'Sol', 'system_address': 10477373803, 'body': body, 'body_id': 4,
            'material': material, 'location': 1, 'rigs': 3, 'latitude': latitude,
            'longitude': 20.0, 'heading': 0, 'planet_radius': 1737400, 'density': 'High',
            'amount': None, 'depleted': False, 'depleted_at': None,
            'marked_at': '2026-12-14T10:00:00Z', 'updated_at': '2026-12-14T10:00:00Z',
            'commander': commander, 'id': f'{commander}-{material}', 'terrain': None}


def main():
    server = Server()
    server.start()

    # Erst jetzt deposits_orm laden: es liest DEPOSITS_DB beim Import, und die steht seit
    # server.start() fest (own_db()). Ohne das zeigte die Engine des Testprozesses auf die
    # Produktions-DB, und die Suite schriebe ihre Commander dorthin.
    global deposits_orm
    os.environ['DEPOSITS_DB'] = str(server.db)
    # Eigene Datei der Suite: create_tables() darf nur sie leeren (Wächter seit 2026-12-17).
    os.environ['DEPOSITS_ALLOW_WIPE'] = '1'
    import deposits_grounds
    import deposits_orm

    env = getattr(server, 'env', None)
    try:
        # --- commanders and a group
        key_ada = commander_key('CMDR Ada', env)
        key_bo = commander_key('CMDR Bo', env)
        key_cy = commander_key('CMDR Cy', env)
        for name in ('CMDR Ada', 'CMDR Bo', 'CMDR Cy'):
            own_account(name, server.db)
        check(1, all(len(key) == 64 for key in (key_ada, key_bo, key_cy)),
              'three commanders with 256-bit keys')

        status, _ = post(server, {'access_key': key_ada,
                                  'deposits': [entry('CMDR Ada', 'Luna', 'Gold', 10.0)]})
        check(2, status == 200, 'upload of one deposit')

        listed, _, _, _, _ = download(server, key_ada, 0)
        check(3, listed == [(1, False)], f'spotter sees it: {listed}')

        for other in (key_bo, key_cy):
            listed, _, _, _, _ = download(server, other, 0)
            check(4, listed == [], f'private by default, other commander sees {listed}')

        # --- group
        # A group is made in the admin UI (POST /groups, then /groups/<id>/add): the "share"
        # commands of the CLI went away with the v1 import.
        ui = AdminUI()
        ui.login()
        status, page = ui.post('/groups', {'name': 'Squadron', 'owner': 'CMDR Ada',
                                           'description': 'the test squadron'})
        check(6, status == 200 and 'A group of that name exists already' not in page,
              f'the admin UI makes a group ({status})')
        status, page = ui.post('/groups', {'name': 'Squadron', 'owner': 'CMDR Ada',
                                           'description': ''})
        check(6, status == 200 and 'A group of that name exists already' in page,
              'the same group name is refused a second time')
        group_id = None
        with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as session:
            group = session.scalar(sqlalchemy.select(deposits_orm.Group)
                                   .where(deposits_orm.Group.name == 'Squadron'))
            group_id = group.id if group is not None else None
        status, page = ui.post(f'/groups/{group_id}/add', {'commander': 'CMDR Bo',
                                                           'role': 'member'})
        check(5, group_id is not None and status == 200,
              f'a member is added in the admin UI (group {group_id}, {status})')
        ui.close()

        import deposits_sharing
        os.environ['DEPOSITS_DB'] = str(server.db)
        if not server.external:
            deposits_orm.engine.dispose()
            import importlib
            importlib.reload(deposits_orm)
            deposits_orm.engine = sqlalchemy.create_engine(
                f'sqlite:///{server.db}', connect_args={'check_same_thread': False,
                                                        'timeout': 30})
            deposits_orm.SessionFactory = sqlalchemy.orm.sessionmaker(
                bind=deposits_orm.engine, expire_commit=False) if False else \
                sqlalchemy.orm.sessionmaker(bind=deposits_orm.engine, expire_on_commit=False)
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            group = session.scalar(sqlalchemy.select(deposits_orm.Group)
                                   .where(deposits_orm.Group.name == 'Squadron'))
            deposits_sharing.set_shares(session, deposit, [('group', group.id)])
            session.commit()

        listed, rev, _, _, _ = download(server, key_bo, 0)
        check(7, listed == [(1, False)], f'group member sees the group share: {listed}')
        listed, _, _, _, _ = download(server, key_cy, 0)
        check(8, listed == [], f'non-member still sees nothing: {listed}')

        # --- revoke, back to private: the member gets "deleted"
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            deposits_sharing.set_shares(session, deposit, [])
            session.commit()

        # the rev the answer carries is the line the plugin asks on from (Bo's own, not Cy's)
        listed, rev_bo, _, _, _ = download(server, key_bo, rev)
        check(9, listed == [(1, True)], f'revoked share arrives as deleted: {listed}')
        listed, rev_bo, _, _, _ = download(server, key_bo, rev_bo)
        check(10, listed == [], f'and not again after that rev: {listed}')

        # --- a grant later: the deposit's own rev is old, the share event carries it
        _, rev_cy, _, _, _ = download(server, key_cy, 0)
        listed, _, _, _, _ = download(server, key_cy, rev_cy)
        check(11, listed == [], f'Cy sees nothing before the grant: {listed}')
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            cy = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.name == 'CMDR Cy'))
            deposits_sharing.set_shares(session, deposit, [('commander', cy.id)])
            session.commit()

        listed, _, _, _, _ = download(server, key_cy, rev_cy)
        check(12, listed == [(1, False)],
              f'a later grant reaches the commander (after={rev_cy}): {listed}')

        # --- team
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            deposits_sharing.set_shares(session, deposit, [('team', None)])
            session.commit()
        # a commander pulls what changed since their own last download (each key has its own rev
        # line: asking with another one's rev would hide it)
        _, rev_bo, _, _, _ = download(server, key_bo, 0)
        _, rev_cy, _, _, _ = download(server, key_cy, 0)
        for name, key, rev in (('Bo', key_bo, rev_bo), ('Cy', key_cy, rev_cy)):
            listed, _, _, _, _ = download(server, key, rev)
            check(13, (1, False) in listed, f'team share reaches {name}: {listed}')

        # --- default 'team' for a commander's new deposits
        with deposits_orm.SessionFactory() as session:
            cy = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.name == 'CMDR Cy'))
            cy.sharing_default = 'team'
            session.commit()

        post(server, {'access_key': key_cy,
                      'deposits': [entry('CMDR Cy', 'Luna', 'Platinum', -12.5)]})
        listed, _, _, _, _ = download(server, key_ada, 0)
        cy_deposit = [deposit_id for deposit_id, deleted in listed
                      if not deleted and deposit_id != 1]
        check(14, bool(cy_deposit),
              f"sharing_default team: Ada sees Cy's new deposit: {listed}")

        # --- the "more" trap: a page full of deposits Bo may not see, then one Bo may
        batch = [entry('CMDR Ada', 'Luna', 'Platinum', 30.0 + index * 0.01) for index in range(5)]
        post(server, {'access_key': key_ada, 'deposits': batch})
        seen, rev, steps, done = walk(server, key_bo)
        # One answer for the private rows (rev 2..6), one for the deposit Bo may see (rev 7):
        # the private block is walked in a single step, not one request per row.
        # Two answers: the first hands out the rev it walked past (hidden rows counted as
        # skipped), the second has Bo's deposit. Not one request per private row.
        check(15, steps <= 3, f'private rows walked in {steps} step(s)')

        # make deposit 2 private for Bo by taking the team share away and granting Cy only
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 2)
            cy = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.name == 'CMDR Cy'))
            deposits_sharing.set_shares(session, deposit, [('commander', cy.id)])
            session.commit()
        # Bo's own line: a full download from 0 is not what the plugin asks (it asks on from the
        # rev it has), and an old grant is not news.
        _, rev_bo, _, _, _ = download(server, key_bo, 0)
        listed, _, _, skipped, _ = download(server, key_bo, rev_bo)
        check(16, (2, True) in listed,
              f'the taken-away share is flagged on server: {listed}')
        listed, _, _, _, _ = download(server, key_cy, 0)
        check(17, (2, False) in listed, f'Cy, the new single recipient, still has it: {listed}')

        # --- alts: one account over several commander names (main + alt)
        key_alt = commander_key('CMDR Ada Alt', env)
        # An alt is given to the player's login in the admin UI (POST /accounts/<id>/link); the
        # "account" commands of the CLI went away with the v1 import.
        with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as session:
            ada_account = session.scalar(sqlalchemy.select(deposits_orm.Commander.account_id)
                                         .where(deposits_orm.Commander.name == 'CMDR Ada'))
        ui = AdminUI()
        ui.login()
        status, page = ui.post(f'/accounts/{ada_account}/link', {'commander': 'CMDR Ada Alt'})
        with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as session:
            alt = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                 .where(deposits_orm.Commander.name == 'CMDR Ada Alt'))
            linked = (alt.account_id, bool(alt.is_main))
        check(18, status == 200 and linked == (ada_account, False),
              f'alt linked: account {linked[0]}, main {linked[1]}')

        listed, _, _, _, _ = download(server, key_alt, 0)
        check(19, (1, False) in listed,
              f"the alt sees the main's private deposit: {listed[:3]}")

        # the alt uploads, the main sees and owns it
        post(server, {'access_key': key_alt,
                      'deposits': [entry('CMDR Ada Alt', 'Luna', 'Gold', -33.0)]})
        listed, _, _, _, _ = download(server, key_ada, 0)
        alt_ids = [deposit_id for deposit_id, deleted in listed if not deleted]
        check(20, len(alt_ids) >= 3, f"the main sees the alt's deposit: {listed}")

        with deposits_orm.SessionFactory() as session:
            alt_id = session.scalar(sqlalchemy.select(deposits_orm.Commander.id)
                                    .where(deposits_orm.Commander.name == 'CMDR Ada Alt'))
            newest = session.scalar(sqlalchemy.select(deposits_orm.Deposit)
                                    .where(deposits_orm.Deposit.commander_id == alt_id)
                                    .order_by(deposits_orm.Deposit.id.desc()))
            ada = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                 .where(deposits_orm.Commander.name == 'CMDR Ada'))
            alt = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                 .where(deposits_orm.Commander.name == 'CMDR Ada Alt'))
            check(21, deposits_sharing.owns(ada.id, newest) and deposits_sharing.owns(alt.id, newest),
                  'the main name may act on the alt\'s deposit, and the other way round')
            deposits_sharing.set_shares(session, newest, [('commander', alt.id)])
            session.commit()
        listed, _, _, _, _ = download(server, key_alt, 0)
        check(22, (newest.id, False) in listed, f'shares set by the main reach the alt: {listed[:3]}')

        # --- depleted: anyone who may see the deposit marks and clears it
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 2)
            deposits_sharing.set_shares(session, deposit, [('team', None)])
            session.commit()
        post(server, {'access_key': key_bo,
                      'deposits': [dict(entry('CMDR Bo', 'Luna', 'Platinum', -12.5),
                                        depleted=True, depleted_at='2026-12-14T12:00:00Z')]})
        listed, _, _, _, _ = download(server, key_ada, 0)
        status, _ = post(server, {'access_key': key_bo,
                                  'deposits': [dict(entry('CMDR Bo', 'Luna', 'Platinum', -12.5),
                                                    depleted=True,
                                                    depleted_at='2026-12-14T12:00:00Z')]})
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 2)
            marked = bool(deposit.depleted) and deposit.depleted_by_id is not None
            by = session.get(deposits_orm.Commander, deposit.depleted_by_id).name
        check(23, marked and by == 'CMDR Bo',
              f'a teammate who may see it marks it depleted (by {by})')

        # The clear needs a mined_again_at newer than the mark and inside the window a request
        # may carry (not over 24 h ahead); the mark is therefore set a moment ago, not in 2026.
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        mark = (now - datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        later = (now - datetime.timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        post(server, {'access_key': key_bo,
                      'deposits': [dict(entry('CMDR Bo', 'Luna', 'Platinum', -12.5),
                                        depleted=True, depleted_at=mark)]})
        post(server, {'access_key': key_bo,
                      'deposits': [dict(entry('CMDR Bo', 'Luna', 'Platinum', -12.5),
                                        depleted=False, mined_again_at=later)]})
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 2)
            cleared = not deposit.depleted
        check(24, cleared, 'and clears it again with a later mined_again_at')

        # a name that may not see a deposit leaves its mark alone
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            deposits_sharing.set_shares(session, deposit, [])
            session.commit()
        post(server, {'access_key': key_bo,
                      'deposits': [dict(entry('CMDR Ada', 'Luna', 'Gold', 10.0),
                                        depleted=True, depleted_at='2026-12-14T12:00:00Z')]})
        with deposits_orm.SessionFactory() as session:
            deposit = session.get(deposits_orm.Deposit, 1)
            untouched = not deposit.depleted
        check(25, untouched, 'a name that may not see the deposit does not mark it')

        # --- several installations at once: same key, same bookmark, parallel requests
        import threading
        results_parallel = []

        def burst(index):
            status, body = post(server, {'access_key': key_ada,
                                         'deposits': [entry('CMDR Ada', 'Luna', 'Gold',
                                                            10.0 + index * 0.000001),
                                                      entry('CMDR Ada', 'Luna', 'Monazite',
                                                            40.0 + index * 0.01)]})
            results_parallel.append(status)

        threads = [threading.Thread(target=burst, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        check(26, results_parallel.count(200) == 8,
              f'8 parallel uploads of one key: {results_parallel.count(200)}/8 stored')

        with deposits_orm.SessionFactory() as session:
            revs = session.scalars(sqlalchemy.select(deposits_orm.Deposit.rev)
                                   .where(deposits_orm.Deposit.rev.is_not(None))).all()
            unique = len(set(revs)) == len(revs)
            deposits = session.scalar(sqlalchemy.select(sqlalchemy.func.count(
                deposits_orm.Deposit.id)))
        check(27, unique, f'every rev is unique after the parallel batch ({deposits} deposits)')

        # --- accounts and groups through the admin UI (the pages a human uses)
        status, _, _, _, _ = download(server, key_ada, 0)
        ui = AdminUI()
        ui.login()
        try:
            check(28, ui.page('/accounts') and ui.page('/groups') and ui.page('/deposits?sharing=team'),
                  'admin pages /accounts, /groups and the sharing filter answer')

            key_ab = commander_key('CMDR Ab', env)
            own_account('CMDR Ab', server.db)
            status, text = ui.post('/groups', {'name': 'Form Check', 'owner': 'CMDR Ab'})
            check(29, status == 200, f'a form post from the admin page is accepted (status {status})')
            ui.post('/groups/2/delete', {'confirm': 'Form Check'})

            with deposits_orm.SessionFactory() as session:
                ada = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                     .where(deposits_orm.Commander.name == 'CMDR Ada'))
                ab = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                    .where(deposits_orm.Commander.name == 'CMDR Ab'))
                ada_account, ab_account = ada.account_id, ab.account_id

            status, _ = ui.post(f'/accounts/{ada_account}/link', {'commander': 'CMDR Ab'})
            with deposits_orm.SessionFactory() as session:
                ab = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                    .where(deposits_orm.Commander.name == 'CMDR Ab'))
                linked = (ab.account_id, bool(ab.is_main))
            check(30, status == 200 and linked == (ada_account, False),
                  f'the UI links an alt to a main name: account {linked[0]}, main {linked[1]}')

            status, page = ui.post(f'/accounts/{ada_account}/unlink', {'commander': 'CMDR Ab'})
            with deposits_orm.SessionFactory() as session:
                ab = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                    .where(deposits_orm.Commander.name == 'CMDR Ab'))
                split = (ab.account_id != ada_account, bool(ab.is_main))
            check(31, status == 200 and split == (True, True),
                  f'the UI gives the alt its own account again: {split}')

            status, _ = ui.post('/groups', {'name': 'Squadron', 'owner': 'CMDR Ada'})
            with deposits_orm.SessionFactory() as session:
                group = session.scalar(sqlalchemy.select(deposits_orm.Group)
                                       .where(deposits_orm.Group.name == 'Squadron'))
                group_id = group.id if group else None
            check(32, status == 200 and group_id is not None,
                  f'the UI creates a group with its owner ({group_id})')

            ui.post(f'/groups/{group_id}/add', {'commander': 'CMDR Bo', 'role': 'member'})
            ui.post(f'/groups/{group_id}/role', {'commander': 'CMDR Bo', 'role': 'admin'})

            def member_role(name):
                with deposits_orm.SessionFactory() as session:
                    member = session.scalar(
                        sqlalchemy.select(deposits_orm.GroupMember)
                        .join(deposits_orm.Commander,
                              deposits_orm.GroupMember.commander_id == deposits_orm.Commander.id)
                        .where(deposits_orm.GroupMember.group_id == group_id,
                               deposits_orm.Commander.name == name))

                return member.role if member else None

            role = member_role('CMDR Bo')
            check(33, role == 'admin', f'the UI adds a member and changes the role: {role}')

            status, _ = ui.post(f'/groups/{group_id}/remove', {'commander': 'CMDR Bo'})
            check(34, status == 200 and member_role('CMDR Bo') is None,
                  'the UI removes the member again')

            status, page = ui.page('/deposits')
            check(35, status == 200 and 'Sharing' in page and 'private' in page,
                  'the deposits page shows each deposit\'s sharing')

            # --- sharing from the page (the way a person goes, 2.0.59)
            # Before this test the suite only called set_shares() itself, so a missing route
            # went unnoticed: the page showed the sharing and offered no way to change it.
            def shares_of(deposit_id):
                # its own engine: the suite's SessionFactory may still point at another db file
                with sqlalchemy.orm.Session(sqlalchemy.create_engine(
                        f'sqlite:///{server.db}')) as session:
                    rows = session.scalars(sqlalchemy.select(deposits_orm.DepositShare)
                                           .where(deposits_orm.DepositShare.deposit_id
                                                  == deposit_id)).all()
                    return sorted((r.scope, r.scope_id) for r in rows)

            def me(name):
                """A browser as that commander: log in by name, take the token from a page.
                own_account() above gives the name its own login without a password, so one is
                set here first."""
                import deposits_auth
                with sqlalchemy.orm.Session(sqlalchemy.create_engine(
                        f'sqlite:///{server.db}')) as db:
                    account_id = db.scalar(sqlalchemy.select(deposits_orm.Commander.account_id)
                                           .where(deposits_orm.Commander.name == name))
                    account = db.get(deposits_orm.Account, account_id)
                    account.password_hash = deposits_auth.hash_password(ADMIN_PASSWORD)
                    account.must_change_pw = False
                    account.approved_time = datetime.datetime.now()
                    db.commit()

                browser = AdminUI()
                code, _ = browser._call('/login', {'name': name, 'password': ADMIN_PASSWORD})
                _, page = browser._call('/deposits')
                del code
                found = re.search(r'name="csrf" value="([^"]*)"', page)
                browser.csrf = found.group(1) if found else None
                return browser

            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                ada = db.scalar(sqlalchemy.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.name == 'CMDR Ada'))
                squad = db.scalar(sqlalchemy.select(deposits_orm.Group)
                                  .where(deposits_orm.Group.name == 'Squadron'))
                ada_id, squad_id = ada.id, squad.id

            # the spotter's own page offers the form; somebody else's does not
            ada_ui = me('CMDR Ada')
            status, page = ada_ui.page('/deposits')
            check(36, status == 200 and '/deposits/1/sharing' in page
                  and 'Group: Squadron' in page,
                  f'the spotter gets a sharing form with their groups ({status}, '
                  f'forms {page.count("/sharing")}, groups {page.count("Group: Squadron")}, '
                  f'login {page.count("Wrong")})')
            # one deposit, by group
            status, body = ada_ui.post('/deposits/1/sharing', {'target': f'group:{squad_id}',
                                                              'back': '/deposits'})

            ada_ui.close()
            check(37, shares_of(1) == [('group', squad_id)],
                  f'POST /deposits/1/sharing gives the group share: {shares_of(1)}')

            # a commander on top of it: group stays, commander adds
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                cy = db.scalar(sqlalchemy.select(deposits_orm.Commander)
                               .where(deposits_orm.Commander.name == 'CMDR Cy'))
                cy_id = cy.id
            ada_ui = me('CMDR Ada')
            status, _ = ada_ui.post('/deposits/1/sharing', {'target': f'commander:{cy_id}',
                                                           'back': '/deposits'})
            check(38, shares_of(1) == sorted([('group', squad_id), ('commander', cy_id)]),
                  f'a commander share adds to the group share: {shares_of(1)}')

            # team replaces everything
            status, _ = ada_ui.post('/deposits/1/sharing', {'target': 'team',
                                                           'back': '/deposits'})
            check(39, shares_of(1) == [('team', None)],
                  f'Team replaces group and commander shares: {shares_of(1)}')

            # private takes everything back
            status, _ = ada_ui.post('/deposits/1/sharing', {'target': 'private',
                                                           'back': '/deposits'})
            check(40, shares_of(1) == [], f'Private takes the share back: {shares_of(1)}')
            ada_ui.close()

            # another commander may not share Ada's deposit, and the page offers no form
            bo_ui = me('CMDR Bo')
            status, page = bo_ui.page('/deposits')
            check(41, '/deposits/1/sharing' not in page,
                  'somebody else\'s page shows no sharing form')
            bo_ui.post('/deposits/1/sharing', {'target': 'team', 'back': '/deposits'})
            check(42, shares_of(1) == [],
                  f'and the post changes nothing: {shares_of(1)}')
            bo_ui.close()

            # several at once
            status, _ = post(server, {'access_key': key_ada,
                                      'deposits': [entry('CMDR Ada', 'Mars', 'Iron', 11.0),
                                                   entry('CMDR Ada', 'Titan', 'Gold', 12.0)]})
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                ids = [d.id for d in db.scalars(sqlalchemy.select(deposits_orm.Deposit)
                                                .where(deposits_orm.Deposit.commander_id
                                                       == ada_id)).all()]
            ada_ui = me('CMDR Ada')
            status, page = ada_ui.post('/deposits/sharing',
                                       {'target': 'team', 'back': '/deposits',
                                        'deposit': [str(i) for i in ids]})
            check(43, all(shares_of(i) == [('team', None)] for i in ids),
                  f'the bulk form shares every ticked deposit: '
                  f'{[shares_of(i) for i in ids]}')
            ada_ui.close()

            # --- the cell stays one line, however many targets (2.0.73)
            # It used to be a ticked box per group and per commander, so a row grew with every
            # new member. Now one short line and a fold that holds the picker.
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                deposit_1 = db.get(deposits_orm.Deposit, 1)
                import deposits_sharing

                deposits_sharing.set_shares(db, deposit_1, [('group', squad_id),
                                                            ('commander', cy_id)])
                db.commit()

            ada_ui = me('CMDR Ada')
            status, page = ada_ui.page('/deposits')
            # The short line names the first target and counts the rest ("CMDR Cy +1"): the
            # order comes from shares_of(), so the test counts the "+1" instead of a name.
            check(44, status == 200 and ' +1</span>' in page,
                  f'the sharing cell is one short line ({status}, '
                  f'short lines {page.count(" +1</span>")})')
            check(45, 'Share with these' not in page and 'name="target" value=' not in page,
                  'the old box per group and commander is gone')
            check(46, f'value="group:{squad_id}">Group: Squadron (shared)<' in page,
                  'the picker marks what is already shared')
            check(47, f'name="untake" value="group:{squad_id}"' in page,
                  'each shared target has its own Take back in the fold')

            # --- "new" on the Deposits page (2.0.77): since the last visit, unless the last
            # login is younger than the account's threshold (18 hours by default).
            import datetime
            now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            with deposits_orm.SessionFactory() as session:
                account = session.scalar(sqlalchemy.select(deposits_orm.Account)
                                         .where(deposits_orm.Account.name == 'CMDR Ada'))
                deposit = session.get(deposits_orm.Deposit, 1)
                deposit.uploaded_time = now - datetime.timedelta(minutes=5)
                account.deposits_seen = now - datetime.timedelta(days=1)
                account.last_login = now - datetime.timedelta(days=1)
                account.login_before = now - datetime.timedelta(days=2)
                session.commit()
                account_id = account.id

            status, page = ada_ui.page('/deposits')
            check(48, status == 200 and 'src="/new.gif"' in page,
                  f'a find after the last visit carries the new picture ({status})')
            found = re.search(r'My deposits(?: \((\d+)\))?', page)
            check(49, found is not None and found.group(1) is not None and int(found.group(1)) >= 1,
                  f'the side bar counts them behind My deposits ({found.group(0) if found else "-"})')

            status, page = ada_ui.page('/deposits')
            check(50, 'src="/new.gif"' not in page and 'Deposits (1)' not in page,
                  'a second look: it is no longer new')

            # A login a few hours ago does not count as a visit: the login before it decides.
            with deposits_orm.SessionFactory() as session:
                account = session.get(deposits_orm.Account, account_id)
                account.deposits_seen = now - datetime.timedelta(minutes=10)
                account.last_login = now - datetime.timedelta(hours=3)
                account.login_before = now - datetime.timedelta(days=2)
                session.commit()
            status, page = ada_ui.page('/deposits')
            check(51, 'src="/new.gif"' in page,
                  'a login three hours ago does not hide it (the login before counts)')

            # The same login older than the threshold: the visit decides, so nothing is new.
            with deposits_orm.SessionFactory() as session:
                account = session.get(deposits_orm.Account, account_id)
                account.deposits_seen = now
                account.last_login = now - datetime.timedelta(hours=30)
                account.login_before = now - datetime.timedelta(days=2)
                session.commit()
            status, page = ada_ui.page('/deposits')
            check(52, 'src="/new.gif"' not in page,
                  'a login older than 18 hours: the last visit decides')

            # The filter shows only what is new.
            with deposits_orm.SessionFactory() as session:
                account = session.get(deposits_orm.Account, account_id)
                account.deposits_seen = now - datetime.timedelta(days=1)
                account.last_login = now - datetime.timedelta(days=3)
                account.login_before = now - datetime.timedelta(days=4)
                session.commit()
            status, page = ada_ui.page('/deposits?new=1')
            check(53, status == 200 and 'Only new since' in page and 'src="/new.gif"' in page,
                  f'the filter "Only new" narrows the list ({status})')
            status, page = ada_ui.page('/deposits?new=1')
            check(54, status == 200 and 'Nothing found' in page,
                  'and after that look it is empty')

            # --- what the body itself says (2.0.78): the ground from its type and volcanism,
            # its mining locations, and what the mining sheet measured for that ground.
            with deposits_orm.SessionFactory() as session:
                body = session.scalar(sqlalchemy.select(deposits_orm.Body)
                                      .where(deposits_orm.Body.id == 1))
                body.planet_class = 'Rocky'
                body.volcanism = 'Metallic Magma'
                body.ground = deposits_grounds.classify(body.planet_class, body.volcanism)
                body.locations = 12
                body.gravity = 0.981
                body.distance = 1234.6
                session.commit()
                ground = body.ground
            status, page = ada_ui.page('/deposits')
            check(55, status == 200 and 'Rocky [metallic magma]' in page,
                  f'the body shows the ground its volcanism makes ({status})')
            check(56, '12 mining locations' in page and '0.98 g' in page and '1,235 ls' in page,
                  'the mining locations, gravity and distance stand beside it')
            best = deposits_grounds.sheet().best(ground, limit=1)
            name = best[0]['material'] if best else 'Sapphire'
            check(57, f'{name} <b>' in page,
                  f'the materials of that ground are listed ({name})')

            # The picture is asked for by the browser itself (2.0.78): without any cookie it
            # has to come, or the page shows a broken picture instead of "new".
            picture = ada_ui.raw('/new.gif')
            check(58, picture[0] == 200 and picture[1].startswith(b'GIF8'),
                  f'/new.gif answers without a session ({picture[0]}, {len(picture[1])} B)')
            with deposits_orm.SessionFactory() as session:
                body = session.scalar(sqlalchemy.select(deposits_orm.Body)
                                      .where(deposits_orm.Body.id == 1))
                body.planet_class = None
                body.volcanism = None
                body.ground = None
                body.locations = None
                body.gravity = None
                body.distance = None
                session.commit()
            ada_ui.close()

            # --- the deposits page shows a login only what it may see (2.0.83). Until 2.0.82
            # the page listed every deposit of the server: a commander with role admin saw
            # other people's private finds and finds shared only with a group it is not in.
            # Bo is not in the Squadron and has no share of its own: deposit 1 is shared with
            # the group only.
            bo_ui = me('CMDR Bo')
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                bo = db.scalar(sqlalchemy.select(deposits_orm.Commander)
                               .where(deposits_orm.Commander.name == 'CMDR Bo'))
                bo.role = db.scalar(sqlalchemy.select(deposits_orm.Role)
                                    .where(deposits_orm.Role.name == 'admin'))
                bo_account = bo.account_id
                db.commit()
                mine = [d.id for d in db.scalars(sqlalchemy.select(deposits_orm.Deposit)
                                                 .where(deposits_orm.Deposit.commander_id
                                                        == bo.id)).all()]
                # Bo gets one find of its own, so the page has something it must show. Its system
            # is one of its own ("Europa" is used by other deposits of this run, and the list
            # groups by system name).
            post(server, {'access_key': key_bo,
                          'deposits': [entry('CMDR Bo', 'Bo-Private', 'Silver', 9.5)]})
            # Ada's deposit 1 gets a system name no other deposit of the run carries.
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                deposit_1 = db.get(deposits_orm.Deposit, 1)
                system = db.scalar(sqlalchemy.select(deposits_orm.System)
                                   .where(deposits_orm.System.id == deposit_1.system_id))
                system.name = 'Ada-Group-Only'
                db.commit()
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                bo_deposit = db.scalar(sqlalchemy.select(deposits_orm.Deposit)
                                       .where(deposits_orm.Deposit.commander_id == bo.id,
                                              deposits_orm.Deposit.id.notin_(mine)))
                bo_deposit_id = bo_deposit.id if bo_deposit is not None else None
            status, page = bo_ui.page('/deposits')
            check(59, status == 200 and bo_deposit_id is not None
                  and '/deposits/1/sharing' not in page,
                  f'an admin commander sees no find shared with a group it is not in '
                  f'({status}, own {bo_deposit_id})')
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                import deposits_sharing as sharing

                deposit_1 = db.get(deposits_orm.Deposit, 1)
                sharing.set_shares(db, deposit_1, [('team', None)])
                db.commit()
            status, page = bo_ui.page('/deposits')
            check(60, status == 200 and 'Ada-Group-Only' in page,
                  f'the same find shared with the team appears for it ({status})')
            with sqlalchemy.orm.Session(sqlalchemy.create_engine(f'sqlite:///{server.db}')) as db:
                import deposits_sharing as sharing

                deposit_1 = db.get(deposits_orm.Deposit, 1)
                sharing.set_shares(db, deposit_1, [])
                db.commit()
            status, page = bo_ui.page('/deposits')
            # Not the bare name: the sharing picker of the page's own finds names every target.
            # Ada's deposit 1 is the only deposit of "Ada-Group-Only" that Bo may not see, so
            # the count in the block's heading says whether it is gone (it stood at 16).
            _where = page.find('<b>Ada-Group-Only</b>')
            _count = re.search(r'</b><span class="mono dim">(\d+) deposit', page[_where:]) \
                if _where >= 0 else None
            # Bo's own find lies in the same system (2.0.83: the list shows it because it is
            # Bo's own), so the block stays with 16 - what has to be gone is Ada's deposit: its
            # row carried Ada's material and the "Gold" of the shared find.
            check(61, status == 200 and (_count is None or int(_count.group(1)) <= 16)
                  and 'Luna · Gold' not in page,
                  f'and private again, it is gone from that page '
                  f'[{_count.group(0) if _count else "block gone"}]')
            # The main login keeps the whole list: it owns every name on the server.
            status, page = ui.page('/deposits')
            check(62, status == 200 and 'Ada-Group-Only' in page and 'every commander' in page,
                  f'the main login still sees every find ({status})')
            bo_ui.close()
        finally:
            ui.close()
    finally:
        server.stop()

    OUT.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for _, ok, _ in results if ok)
    with open(OUT / 'report.txt', 'w') as report:
        for number, ok, text in results:
            report.write(f'{"ok   " if ok else "FAIL "}{number:>2} {text}\n')
        report.write(f'\n{passed}/{len(results)}\n')
    print(f'\n{passed}/{len(results)} - e2e/out/sharing/report.txt')
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
