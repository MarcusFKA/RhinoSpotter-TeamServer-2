"""Runs e2e/seen_e2e.py against its own server: a fresh db, upload and admin UI on free ports.

    .venv/Scripts/python.exe e2e/seen_runner.py

Nothing of the running production server (9000/9001) or its db is touched: the env file, the
database and the ports are this test's own (e2e/out/seen_e2e/). The server stops when the checks
are done. Same shape as e2e/requests_runner.py.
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
OUT = HERE / 'out' / 'seen_e2e'
OUT.mkdir(parents=True, exist_ok=True)

PASSWORD = 'ein sehr langes Passwort'


def own_db():
    if 'deposits_config' in sys.modules:
        raise SystemExit('e2e: deposits_config was imported before the test env was set '
                         '(another suite in this process?): run this file on its own, '
                         'python e2e/seen_runner.py')
    return OUT / 'seen.db'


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
                    f'REGISTRATION_MODE=off\n'
                    f'PORT={port}\n'
                    f'SEEN_PER_DAY=8\n', encoding='utf-8')

_db = own_db()
for _suffix in ('', '-wal', '-shm'):
    pathlib.Path(str(_db) + _suffix).unlink(missing_ok=True)

os.environ['DEPOSITS_ENV'] = str(env_file)
os.environ['DEPOSITS_DB'] = str(_db)
os.environ['DEPOSITS_ALLOW_WIPE'] = '1'

sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import uvicorn                                                        # noqa: E402

import deposits_admin                                                 # noqa: E402
import deposits_orm                                                   # noqa: E402
import deposits_server                                                # noqa: E402

if deposits_orm.DB_FILEPATH != str(OUT / 'seen.db'):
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
    result = subprocess.run([sys.executable, str(HERE / 'seen_e2e.py'), '--child'],
                            capture_output=True, text=True)
    print(result.stdout)
    if result.stderr.strip():
        print(result.stderr[-3000:])
    code = result.returncode
finally:
    server.should_exit = True

raise SystemExit(code)
