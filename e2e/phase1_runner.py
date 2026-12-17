"""Runs e2e/phase1_e2e.py against its own server: a fresh db, upload on 9180, admin UI on 9181.

    .venv/Scripts/python.exe e2e/phase1_runner.py

Nothing of the running production server (9000/9001) is touched: the env file, the database and
the ports are this test's own. The server stops when the checks are done.
"""
import os
import pathlib
import subprocess
import sys
import threading
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / 'out' / 'phasetest'
OUT.mkdir(parents=True, exist_ok=True)


def own_db():
    """Die Datenbank dieser Suite, oder Abbruch. `deposits_config` liest DEPOSITS_ENV beim Import:
    ist es hier schon geladen, haelt es die Werte der Produktions-.env (9001, ADMIN_PASSWORD), und
    die Suite schriebe in die echte DB - genau das ist am 2026-12-16 passiert."""
    if 'deposits_config' in sys.modules:
        raise SystemExit('e2e: deposits_config was imported before the test env was set '
                         '(another suite in this process?): run this file on its own, '
                         'python e2e/phase1_runner.py')
    return OUT / 'p.db'


env_file = OUT / 'test.env'
env_file.write_text('ADMIN_PASSWORD=ein sehr langes Passwort\n'
                    'ADMIN_PORT=9181\n'
                    'ADMIN_HOST=127.0.0.1\n'
                    'REGISTRATION_MODE=invite\n'
                    'PORT=9180\nMAINTENANCE_MARKER=' + str(OUT) + '\n', encoding='utf-8')

_db = own_db()
for _suffix in ('', '-wal', '-shm'):
    pathlib.Path(str(_db) + _suffix).unlink(missing_ok=True)

os.environ['DEPOSITS_ENV'] = str(env_file)
os.environ['DEPOSITS_DB'] = str(_db)
# Diese Datei gehört der Suite; create_tables() darf nur sie leeren (Wächter in
# deposits_orm._protected_db seit dem Vorfall vom 2026-12-17).
os.environ['DEPOSITS_ALLOW_WIPE'] = '1'
os.environ['PW'] = 'ein sehr langes Passwort'
os.environ['REGISTRATION_MODE'] = 'invite'

sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import uvicorn                                                        # noqa: E402

import deposits_admin                                                 # noqa: E402
import deposits_server                                                # noqa: E402

config = uvicorn.Config(deposits_server.app, host='127.0.0.1', port=9180, log_level='warning')
server = uvicorn.Server(config)
threading.Thread(target=server.run, daemon=True).start()
deposits_admin.start()

# The upload server answers first; the admin UI runs in a daemon thread of its own and needs a
# moment to bind its port.
for _ in range(120):
    try:
        with urllib.request.urlopen('http://127.0.0.1:9180/health', timeout=1):
            break
    except Exception:
        time.sleep(0.25)

for _ in range(120):
    try:
        with urllib.request.urlopen('http://127.0.0.1:9181/login', timeout=1):
            break
    except Exception:
        time.sleep(0.25)
else:
    raise SystemExit('admin UI on 127.0.0.1:9181 did not come up')

try:
    result = subprocess.run([sys.executable, str(HERE / 'phase1_e2e.py')],
                            capture_output=True, text=True)
    print(result.stdout)
    if result.stderr.strip():
        print(result.stderr[-3000:])
    code = result.returncode
finally:
    server.should_exit = True

raise SystemExit(code)
