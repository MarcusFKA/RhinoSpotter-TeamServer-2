"""Runs e2e/discord_e2e.py against its own server and a fake Discord.

    .venv/Scripts/python.exe e2e/discord_runner.py

Own env file, own db (e2e/out/discordtest/d.db), upload on 9190, admin UI on 9191, the fake
Discord on 9192. DISCORD_API_BASE points the server at the fake, so nothing reaches discord.com
and nothing of the production server (9000/9001) is touched. The servers stop when the checks are
done.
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
OUT = HERE / 'out' / 'discordtest'
OUT.mkdir(parents=True, exist_ok=True)

FAKE_PORT = 9192


def own_db():
    """Die Datenbank dieser Suite, oder Abbruch. `deposits_config` liest DEPOSITS_ENV beim Import:
    ist es hier schon geladen, haelt es die Werte der Produktions-.env (9001, ADMIN_PASSWORD), und
    die Suite schriebe in die echte DB - genau das ist am 2026-12-16 passiert."""
    if 'deposits_config' in sys.modules:
        raise SystemExit('e2e: deposits_config was imported before the test env was set '
                         '(another suite in this process?): run this file on its own, '
                         'python e2e/discord_runner.py')
    return OUT / 'd.db'

env_file = OUT / 'test.env'
env_file.write_text('ADMIN_PASSWORD=ein sehr langes Passwort\n'
                    'ADMIN_PORT=9191\n'
                    'ADMIN_HOST=127.0.0.1\n'
                    'REGISTRATION_MODE=invite\n'
                    'PORT=9190\n', encoding='utf-8')

_db = own_db()
for _suffix in ('', '-wal', '-shm'):
    pathlib.Path(str(_db) + _suffix).unlink(missing_ok=True)

os.environ['DEPOSITS_ENV'] = str(env_file)
# The admin port and the password go in the environment too, not only in the file: an earlier
# import of deposits_config in this process (it reads DEPOSITS_ENV once, at import) would keep
# 9001 and the production password, and the admin UI would bind 9001 beside the running one.
os.environ['ADMIN_PORT'] = '9191'
os.environ['ADMIN_HOST'] = '127.0.0.1'
os.environ['ADMIN_PASSWORD'] = 'ein sehr langes Passwort'
os.environ['REGISTRATION_MODE'] = 'invite'
os.environ['DEPOSITS_DB'] = str(_db)
# Diese Datei gehört der Suite; create_tables() darf nur sie leeren (Wächter in
# deposits_orm._protected_db seit dem Vorfall vom 2026-12-17).
os.environ['DEPOSITS_ALLOW_WIPE'] = '1'
os.environ['PW'] = 'ein sehr langes Passwort'
# 'invite': the suite registers one account the normal way (invitation code + approval), the
# way a member had it before Discord. A closed server would refuse that code.
os.environ['REGISTRATION_MODE'] = 'invite'
os.environ['DISCORD_API_BASE'] = f'http://127.0.0.1:{FAKE_PORT}'

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
os.chdir(ROOT)

import uvicorn                                                        # noqa: E402

import http.server                                                    # noqa: E402
http.server.ThreadingHTTPServer.allow_reuse_address = True

import fake_discord                                                   # noqa: E402
import deposits_admin                                                 # noqa: E402
import deposits_server                                                # noqa: E402

# The admin UI lives on its own port and must answer on it: a server already listening there
# (an earlier run that did not end) would answer instead, and the test would read its answers.
import socket                                                          # noqa: E402
import subprocess                                                      # noqa: E402


def _listening(port):
    """True when something really listens on `port` (TIME_WAIT sockets do not count).

    The state is the third column, not the fourth: netstat of a German Windows says ABHÖREN where
    an English one says LISTENING, and the local address has no space in it. Checked against a
    socket of our own that listens."""
    # bytes, not text: a German Windows prints ABHÖREN in its own code page (the Ö is one byte);
    # text=True decoded it as UTF-8 and made "ABH?REN" of it, so a listener read as free.
    found = subprocess.run(['netstat', '-ano'], capture_output=True).stdout
    for line in found.decode('cp850', errors='replace').splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == 'TCP' and parts[1].endswith(f':{port}'):
            state = parts[3].upper()
            if state in ('LISTENING', 'ABHÖREN', 'ABHOEREN'):
                return True

    return False


fake = fake_discord.start(FAKE_PORT)
# A server of an earlier run that did not end is still listening and would answer the test in
# place of this one. Not before the fake has its port: that one binds 9192 itself.
for _port in (9190, 9191):
    if _listening(_port):
        raise SystemExit(f'port {_port} on 127.0.0.1 is taken: an earlier test server is still '
                         f'running (taskkill /IM uvicorn.exe /F)')

config = uvicorn.Config(deposits_server.app, host='127.0.0.1', port=9190, log_level='warning')
server = uvicorn.Server(config)
threading.Thread(target=server.run, daemon=True).start()

# The admin UI is started here, not through deposits_admin.start(): in this process the upload
# server's lifespan calls that one too, and the second uvicorn on 9191 died with 10048 while the
# first answered 9191 with the upload app. Both servers keep their own port this way.
for _ in range(120):
    try:
        with urllib.request.urlopen('http://127.0.0.1:9190/health', timeout=1):
            break
    except Exception:
        time.sleep(0.25)

# deposits_admin.start() is called right here, before the upload server's lifespan can call it
# (the lifespan calls it on its own, and a second uvicorn on 9191 then dies with 10048 while the
# first answers 9191 with the upload app). This call is what puts the admin UI on 9191.
import deposits_admin                                                # noqa: E402,F811
deposits_admin.start()

for _ in range(120):
    try:
        with urllib.request.urlopen('http://127.0.0.1:9190/health', timeout=1):
            break
    except Exception:
        time.sleep(0.25)

for _ in range(120):
    try:
        with urllib.request.urlopen('http://127.0.0.1:9191/login', timeout=1):
            break
    except Exception:
        time.sleep(0.25)
else:
    raise SystemExit('admin UI on 127.0.0.1:9191 did not come up')

try:
    result = subprocess.run([sys.executable, str(HERE / 'discord_e2e.py')],
                            capture_output=True, text=True)
    print(result.stdout)
    if result.stderr.strip():
        print(result.stderr[-3000:])
    code = result.returncode
finally:
    server.should_exit = True
    fake.shutdown()

raise SystemExit(code)
