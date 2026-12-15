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
env_file = OUT / 'test.env'
env_file.write_text('ADMIN_PASSWORD=ein sehr langes Passwort\n'
                    'ADMIN_PORT=9191\n'
                    'ADMIN_HOST=127.0.0.1\n'
                    'REGISTRATION_MODE=invite\n'
                    'PORT=9190\n', encoding='utf-8')

if (OUT / 'd.db').exists():
    (OUT / 'd.db').unlink()

os.environ['DEPOSITS_ENV'] = str(env_file)
os.environ['DEPOSITS_DB'] = str(OUT / 'd.db')
os.environ['PW'] = 'ein sehr langes Passwort'
# 'invite': the suite registers one account the normal way (invitation code + approval), the
# way a member had it before Discord. A closed server would refuse that code.
os.environ['REGISTRATION_MODE'] = 'invite'
os.environ['DISCORD_API_BASE'] = f'http://127.0.0.1:{FAKE_PORT}'

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
os.chdir(ROOT)

import uvicorn                                                        # noqa: E402

# On Windows a bind fails with 10048 while a socket of an earlier run is still in TIME_WAIT on
# that port - the admin UI's own port right after a run that ended a moment ago. Uvicorn binds
# without SO_REUSEADDR; this replaces its bind with one that sets it first. A port something is
# really listening on still fails (that needs SO_REUSEPORT, which is not set here).
import asyncio                                                        # noqa: E402
import http.server                                                    # noqa: E402
import socket                                                         # noqa: E402


def _bind_socket(self):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((self.host, self.port))
    return sock


uvicorn.Config.bind_socket = _bind_socket
http.server.ThreadingHTTPServer.allow_reuse_address = True

import fake_discord                                                   # noqa: E402
import deposits_admin                                                 # noqa: E402
import deposits_server                                                # noqa: E402

# The admin UI lives on its own port and must answer on it: a server already listening there
# (an earlier run that did not end) would answer instead, and the test would read its answers.
import socket                                                          # noqa: E402
import subprocess                                                      # noqa: E402


def _listening(port):
    """True when something really listens on `port` (TIME_WAIT sockets do not count)."""
    found = subprocess.run(['netstat', '-ano'], capture_output=True, text=True).stdout
    for line in found.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1].endswith(f':{port}') and parts[3] == 'LISTENING':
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
