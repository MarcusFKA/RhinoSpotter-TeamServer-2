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

import fake_discord                                                   # noqa: E402
import deposits_admin                                                 # noqa: E402
import deposits_server                                                # noqa: E402

fake = fake_discord.start(FAKE_PORT)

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
