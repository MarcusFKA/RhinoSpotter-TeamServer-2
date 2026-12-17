"""Runs e2e/requests_e2e.py against its own server: a fresh db, upload and admin UI on free ports.

    .venv/Scripts/python.exe e2e/requests_runner.py

Nothing of the running production server (9000/9001) or its db is touched: the env file, the
database and the ports are this test's own (e2e/out/requests_e2e/). The server stops when the
checks are done. The env file and the db are written by this process before the server modules are
imported, so `deposits_config` reads this test's values, not .env.
"""
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / 'out' / 'requests_e2e'
OUT.mkdir(parents=True, exist_ok=True)

PASSWORD = 'ein sehr langes Passwort'


def own_db():
    """Die Datenbank dieser Suite, oder Abbruch. `deposits_config` liest DEPOSITS_ENV beim Import:
    ist es hier schon geladen, haelt es die Werte der Produktions-.env (9001, ADMIN_PASSWORD), und
    die Suite schriebe in die echte DB - genau das ist am 2026-12-16 passiert."""
    if 'deposits_config' in sys.modules:
        raise SystemExit('e2e: deposits_config was imported before the test env was set '
                         '(another suite in this process?): run this file on its own, '
                         'python e2e/requests_runner.py')
    return OUT / 'requests.db'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))

        return sock.getsockname()[1]


port, admin_port = free_port(), free_port()
while admin_port == port:
    admin_port = free_port()

env_file = OUT / 'test.env'
env_file.write_text(f'ADMIN_PASSWORD={PASSWORD}\n'
                    f'ADMIN_HOST=127.0.0.1\n'
                    f'ADMIN_PORT={admin_port}\n'
                    # This suite is the team server without a login layer (it plays the admin
                    # with "--"): the fork's accounts are not part of what it checks.
                    f'REGISTRATION_MODE=off\n'
                    f'PORT={port}\n', encoding='utf-8')

_db = own_db()
for _suffix in ('', '-wal', '-shm'):
    pathlib.Path(str(_db) + _suffix).unlink(missing_ok=True)

os.environ['DEPOSITS_ENV'] = str(env_file)
os.environ['DEPOSITS_DB'] = str(_db)
# Diese Datei gehört der Suite; create_tables() darf nur sie leeren (Wächter in
# deposits_orm._protected_db seit dem Vorfall vom 2026-12-17).
os.environ['DEPOSITS_ALLOW_WIPE'] = '1'

sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import uvicorn                                                        # noqa: E402

import deposits_admin                                                 # noqa: E402
import deposits_orm                                                   # noqa: E402
import deposits_server                                                # noqa: E402

# A fresh db: create_tables() drops every table, so it may only run on this test's own file.
if deposits_orm.DB_FILEPATH != str(OUT / 'requests.db'):
    raise SystemExit(f'refusing to run: the db is {deposits_orm.DB_FILEPATH}, not this test\'s own')
deposits_orm.create_if_empty()

config = uvicorn.Config(deposits_server.app, host='127.0.0.1', port=port, log_level='warning')
server = uvicorn.Server(config)
threading.Thread(target=server.run, daemon=True).start()
deposits_admin.start()

for url in (f'http://127.0.0.1:{port}/health', f'http://127.0.0.1:{admin_port}/login'):
    for _ in range(120):
        try:
            with urllib.request.urlopen(url, timeout=1):
                break
        except Exception:
            time.sleep(0.25)
    else:
        server.should_exit = True
        raise SystemExit(f'{url} did not come up')

try:
    result = subprocess.run([sys.executable, str(HERE / 'requests_e2e.py'), '--child'],
                            capture_output=True, text=True)
    print(result.stdout)
    if result.stderr.strip():
        print(result.stderr[-3000:])
    code = result.returncode
finally:
    server.should_exit = True

raise SystemExit(code)
