"""Release check and update for the team server.

    python deposits_update.py check     prints the newest release; exit 0 when it is newer
                                        than VERSION
    python deposits_update.py apply     stop the server (server.pid), copy the newest release
                                        over this folder, install packages, upgrade the db,
                                        start run_server.sh / .bat again

Kept on update: .env, .venv, backups/, logs/, the db, server.pid, server.log.
RELEASES (env TEAMSERVER_RELEASES) is this fork's GitHub repo,
https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2; its /releases/latest redirects to
/releases/tag/<tag>. No release there yet: `check` says so and exits 0, `apply` changes nothing.
"""
import io
import json
import os
import re
import shutil
import signal
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

VERSION = '2.0.88'

# Newest release tag of the server's last check (deposits_server._update_check).
found = None
# When `found` was last read (time.monotonic()); 0 = never in this process.
checked = 0.0
# A page opened sooner than this after the last check does not ask GitHub again.
CHECK_EVERY_S = 3600

# This fork's own repository: the releases published there are the ones this server installs.
# TEAMSERVER_RELEASES overrides it (a test, a mirror).
RELEASES = (os.environ.get('TEAMSERVER_RELEASES')
            or 'https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2')
HERE = os.path.dirname(os.path.abspath(__file__))

# PID_FILE: tests, a second server.
PID_FILE = os.environ.get('PID_FILE') or os.path.join(HERE, 'server.pid')

KEEP = ('.env', '.venv', 'backups', 'logs', 'server.pid', 'server.log', '.git')
TIMEOUT_S = 20

# The maintenance page (2.0.66): the web server in front answers with maintenance.html while this
# marker file exists next to it, and every path except /health is redirected there. `apply` sets it
# before the server stops and removes it once /health answers again - a stop that goes wrong leaves
# it in place, and the page then tells every visitor what is going on instead of a 502.
#
# The marker belongs in the website's root folder, not necessarily in the repo (2.0.67): the repo
# is not served under IIS, so a marker here was never seen. MAINTENANCE_MARKER in the environment
# names the folder of the website; the folder holding `maintenance.json` is taken when it is not.
def _marker_from_config():
    """`MAINTENANCE_MARKER` from the environment or .env, or ''. Read here and not only from
    os.environ: .env is not exported to a shell, so `update.bat` (which only reads .env for its
    own process) wrote the marker into the repo - where IIS never looks - and the maintenance
    page never appeared while the server was away (found on 2026-12-17, live update)."""
    given = os.environ.get('MAINTENANCE_MARKER', '')
    if given:
        return given

    try:
        import deposits_config

        return deposits_config.get('MAINTENANCE_MARKER', '')
    except Exception:
        return ''


MAINTENANCE_MARKER = _marker_from_config() or os.path.join(HERE, 'maintenance.on')
MAINTENANCE_WAIT_S = 60
SITE_FILE = 'maintenance.json'
SITE_FILES = ('maintenance.html', SITE_FILE)


def _site_folder():
    """The folder of the maintenance page - the one that holds `maintenance.html` and
    `maintenance.json` (2.0.73). MAINTENANCE_MARKER in the environment or .env wins: a folder,
    or the marker file itself. Without it, the folder of the website's copy of the two page
    files - the one that is not the repo's own copy, since the repo is not served under IIS.
    Falls back to the repo's own folder (a site served straight from the repo)."""
    given = _marker_from_config() or MAINTENANCE_MARKER
    if given and not os.path.isdir(given) and given.lower().endswith('.on'):
        return os.path.dirname(given) or HERE

    if given:
        return given

    candidates = [folder for folder in (HERE, os.path.join(HERE, 'web'),
                                        os.path.join(HERE, 'inetpub', 'wwwroot'))
                  if all(os.path.isfile(os.path.join(folder, part)) for part in SITE_FILES)]

    if len(candidates) > 1:
        print('Note: more than one copy of the maintenance page is beside the repo '
              f'({", ".join(candidates)}); set MAINTENANCE_MARKER to the website\'s folder.')

    return candidates[0] if candidates else HERE


def _site_marker():
    """The marker file of the maintenance page: `maintenance.on` in the website's folder."""
    return os.path.join(_site_folder(), 'maintenance.on')


def _site_json():
    """The file the page reads its text from: `maintenance.json` beside it."""
    return os.path.join(_site_folder(), SITE_FILE)


def site_file(name):
    """A file of the maintenance page (`maintenance.html`, `maintenance.json`, `maintenance.on`)
    as (bytes, 'text/html'|'application/json'|'text/plain'), or None. The admin UI serves the
    page itself while the web server sends visitors there (2.0.73): the main login has to see
    the page it switched on, and only /health stays free - exactly as the web server does it."""
    if name not in SITE_FILES + ('maintenance.on',):
        return None

    path = os.path.join(_site_folder(), name)
    try:
        with open(path, 'rb') as file:
            data = file.read()
    except OSError:
        return None

    kind = ('text/html' if name.endswith('.html') else 'application/json'
            if name.endswith('.json') else 'text/plain')

    return data, kind


def site_details():
    """`maintenance.json` as a dict (what the page shows), or {} when it is missing or broken."""
    try:
        with open(_site_json(), encoding='utf-8') as file:
            data = json.load(file)
    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}


def site_wants():
    """Whether the page asks for the team server to be away: `"away": true` in
    maintenance.json. The main login sets it by hand when it does work on the machine - an
    operating system update - and the team server steps aside so the update can run (2.0.73).
    It is not `maintenance.on`: that marker only says "show the page", and an update of the
    server itself sets it for a few seconds."""
    return site_details().get('away') is True


def _write_site_details(changes):
    """Write `maintenance.json` with `changes` merged into what is there; the other keys stay."""
    data = site_details()
    data.update(changes)
    path = _site_json()
    try:
        with open(path, 'w', encoding='utf-8') as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n')
    except OSError as exc:
        return f"the page's text cannot be written ({exc.strerror})"

    return ''


def site_on(reason, started, until='', by=''):
    """Switch the maintenance page on by hand: the marker, and the text the page shows.
    Returns '' or what went wrong."""
    problem = _write_site_details({'reason': reason, 'started': started, 'until': until,
                                   'by': by, 'away': True})
    if problem:
        return problem

    marker = _site_marker()
    try:
        with open(marker, 'w', encoding='utf-8') as file:
            file.write(f'manual at {time.strftime("%Y-%m-%d %H:%M:%S")} by {by or "the main login"}\n')
    except OSError as exc:
        return f'the marker cannot be written ({exc.strerror})'

    return ''


def site_off():
    """Switch the page off again: marker away, and the page's text back to "not away".
    Returns '' or what went wrong."""
    marker = _site_marker()
    try:
        os.remove(marker)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return f'the marker stays ({exc.strerror}); delete {marker} by hand'

    return _write_site_details({'away': False, 'until': '', 'by': ''})


def _numbers(tag):
    """'v1.2.3' -> (1, 2, 3); None when the tag is not X.Y.Z."""
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', tag or '')
    if not match:
        return None

    return tuple(int(n) for n in match.groups())


def latest():
    """Tag of the newest release, or None (no network, no release, not X.Y.Z)."""
    try:
        # GitHub answers a request without a User-Agent with 403; Python's default one is not
        # that, but a proxy or a mirror may drop it. The name goes along.
        request = urllib.request.Request(f'{RELEASES}/releases/latest',
                                         headers={'User-Agent': f'RhinoSpotter-TeamServer/{VERSION}'})
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
            final = answer.geturl()
    except OSError:
        return None

    match = re.search(r'/releases/tag/([^/?#]+)$', final)
    if not match or not _numbers(match.group(1)):
        return None

    return match.group(1)


def newer(tag):
    """Whether `tag` is a release after VERSION."""
    return _numbers(tag) is not None and _numbers(tag) > _numbers(VERSION)


def refresh(now=None, every=CHECK_EVERY_S):
    """Ask GitHub for the newest release when the last answer is older than `every` seconds, and
    keep it in `found`. Called when an admin page is opened: the thread in deposits_server asks
    once a day, so a release published while the server runs stayed unseen for up to a day
    (2.0.54). A failed ask keeps the old answer: a moment without network is no release."""
    global found, checked

    moment = time.monotonic() if now is None else now
    if checked and moment - checked < every:
        return found

    tag = latest()
    if tag is not None or not checked:
        found = tag

    checked = moment

    return found


def _answers():
    """Whether the server answers /health on HOST:PORT of .env
    (0.0.0.0 / :: asked on 127.0.0.1)."""
    import deposits_config

    host = deposits_config.get('HOST', '127.0.0.1')
    if host in ('0.0.0.0', '::', ''):
        host = '127.0.0.1'

    url = f'http://{host}:{deposits_config.get("PORT", 9000)}/health'

    try:
        with urllib.request.urlopen(url, timeout=5) as answer:
            return answer.status == 200
    except OSError:
        return False


def _service():
    """The Windows service that runs this folder (nssm), or None. A service starts the server
    itself at boot, so an update must not stop or start a process of its own."""
    if os.name != 'nt':
        return None

    try:
        import winreg
    except ImportError:
        return None

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Services') as services:
            for index in range(winreg.QueryInfoKey(services)[0]):
                name = winreg.EnumKey(services, index)
                try:
                    with winreg.OpenKey(services, name + r'\Parameters') as params:
                        app = winreg.QueryValueEx(params, 'Application')[0]
                except OSError:
                    continue
                if os.path.normcase(str(app)) != os.path.normcase(os.path.join(HERE, 'run_server.bat')):
                    continue
                with winreg.OpenKey(services, name) as key:
                    start = winreg.QueryValueEx(key, 'Start')[0]
                return name, start == 2
    except OSError:
        return None

    return None


def _admin_rights():
    """Whether this process runs elevated. Windows lets only an administrator start or stop a
    service, so an update in a normal window cannot do it."""
    if os.name != 'nt':
        return True

    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _nssm(*args):
    """Run nssm with `args`; (code, output). nssm is on the PATH (the service page says how);
    else the copy that runs the service is used."""
    exe = shutil.which('nssm') or r'C:\Program Files\nssm-2.24\win64\nssm.exe'
    try:
        done = subprocess.run([exe, *args], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f'{type(exc).__name__}: {exc}'

    # nssm writes UTF-16 with a byte-order mark; without it the text is unreadable.
    raw = (done.stdout or b'') + (done.stderr or b'')
    for encoding in ('utf-16', 'utf-8', 'oem'):
        try:
            return done.returncode, raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue

    return done.returncode, raw.decode('utf-8', 'replace')


def _service_stop(name):
    """Stop the service and wait until Windows says it stopped; (ok, output). nssm itself gives
    up early with "Unexpected status SERVICE_STOP_PENDING" - the service is still stopping, so
    this waits for it instead."""
    _nssm('stop', name)
    out = ''
    # The stop timeout of the unit is 30 s (AppStopMethod*); give it 90 s.
    for _ in range(90):
        _, out = _nssm('status', name)
        if 'SERVICE_STOPPED' in out:
            return True, out

        time.sleep(1)

    return False, out


def _service_restart(name):
    """Stop the service and start it again: the new files must be loaded. (code, output)."""
    ok, out = _service_stop(name)
    if not ok:
        return 1, f'still not stopped after 90 s ({out.strip()})'

    return _nssm('start', name)


def _maintenance_on():
    """Set the marker, so the site shows the maintenance page while the server is away."""
    marker = _site_marker()
    try:
        with open(marker, 'w', encoding='utf-8') as file:
            file.write(f'update {VERSION} at {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
    except OSError as exc:
        print(f'Note: the maintenance page cannot be switched on ({exc.strerror}); '
              f'the site shows IIS\'s error page while the server is away.')

        return False

    print(f'Maintenance page is on ({marker}): the site says the server is updating.')

    return True


def _maintenance_off():
    """Remove the marker: the site answers normally again."""
    marker = _site_marker()
    try:
        os.remove(marker)
    except FileNotFoundError:
        return

    except OSError as exc:
        print(f'Note: the maintenance page stays on ({exc.strerror}); '
              f'delete {marker} by hand.')

        return

    print('Maintenance page is off.')


def _wait_health():
    """Wait until /health answers again (a service needs a few seconds): True when it does."""
    for _ in range(MAINTENANCE_WAIT_S):
        if _answers():
            return True

        time.sleep(1)

    return False


def _stop():
    """End the server: the pid in server.pid, only while /health answers (a stale file after a
    crash can name another process). Returns 'stopped', 'not running', 'unsure' (pid alive, no
    /health: a hung server or another process), or 'still running' after 10 s."""
    try:
        pid = int(open(PID_FILE, encoding='utf-8').read().strip())
    except (OSError, ValueError):
        return 'not running'

    if not _alive(pid):
        return 'not running'

    if not _answers():
        return 'unsure'

    # Windows: TerminateProcess.
    os.kill(pid, signal.SIGTERM)

    for _ in range(100):
        if not _alive(pid):
            return 'stopped'
        time.sleep(0.1)

    return 'still running'


def _alive(pid):
    """Whether process `pid` runs."""
    if os.name == 'nt':
        return _alive_windows(pid)

    try:
        os.kill(pid, 0)
    except OSError:
        return False

    return True


def _alive_windows(pid):
    """Whether process `pid` runs: OpenProcess + GetExitCodeProcess."""
    import ctypes

    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False

    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel.CloseHandle(handle)

    return code.value == STILL_ACTIVE


def _download(tag):
    """The release zip of `tag`. Raises OSError or zipfile.BadZipFile."""
    url = f'{RELEASES}/archive/refs/tags/{tag}.zip'

    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as answer:
        return zipfile.ZipFile(io.BytesIO(answer.read()))


def _target(root, name):
    """Where archive entry `name` goes below `root`, or None for an entry that is skipped:
    a folder, a KEEP entry, the db, or one that would land outside `root`."""
    # GitHub wraps everything in <repo>-<tag>/.
    parts = name.split('/', 1)
    if len(parts) < 2 or not parts[1] or name.endswith('/'):
        return None

    relative = parts[1]
    kept = (relative.split('/')[0] in KEEP or relative.startswith('ed_deposits.db')
            # The site's own maintenance settings stay as the admin wrote them (2.0.66).
            or relative in ('maintenance.on', 'maintenance.json'))
    if kept or '\\' in relative or ':' in relative:
        return None

    target = os.path.realpath(os.path.join(root, *relative.split('/')))
    if os.path.commonpath([root, target]) != root or target == root:
        return None

    return target


def _copy(archive):
    """Copy the files of `archive` over HERE, KEEP left alone; entries that would land outside
    HERE skipped."""
    root = os.path.realpath(HERE)

    for name in archive.namelist():
        target = _target(root, name)
        if target is None:
            continue

        os.makedirs(os.path.dirname(target), exist_ok=True)
        with archive.open(name) as src, open(target, 'wb') as dst:
            shutil.copyfileobj(src, dst)

    if os.name == 'nt':
        return

    for script in ('install.sh', 'run_server.sh', 'update.sh'):
        path = os.path.join(HERE, script)
        if os.path.exists(path):
            os.chmod(path, 0o755)


def _start():
    """run_server.sh / run_server.bat in the background; log in logs/ (deposits_log). Linux:
    the output before deposits_log.start() and a crash go to server.log. Windows: no window at
    all (CREATE_NO_WINDOW), so nothing is left behind when update.bat is done; server.log stays
    empty. DETACHED_PROCESS gave the server an invisible console and its conhost.exe stayed
    (2.0.56). A service is started by nssm, never here: a second process would take the ports
    from it and nssm would restart the service forever (Errno 10048, 2.0.58)."""
    service = _service()
    if service:
        print(f'The server runs as the service "{service[0]}"; not starting a second one.')
        return

    log = open(os.path.join(HERE, 'server.log'), 'ab')

    if os.name == 'nt':
        command = ['cmd', '/c', os.path.join(HERE, 'run_server.bat')]
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        subprocess.Popen(command, cwd=HERE, stdout=log, stderr=log, creationflags=flags)
    else:
        command = [os.path.join(HERE, 'run_server.sh')]
        subprocess.Popen(command, cwd=HERE, stdout=log, stderr=log, start_new_session=True)


def _install(tag, archive, state, service=None):
    """Backup, copy `archive`, run install.sh / install.bat; start the server again when
    `state` is 'stopped' and it is no service (a service is started by `_service_restart`).
    Returns the exit code."""
    # .env read here, not on import of this module.
    import deposits_orm, deposits_util       # noqa: E401

    if os.path.exists(deposits_orm.DB_FILEPATH):
        print(f'Backup: {os.path.basename(deposits_util.backup())}')

    if os.name == 'nt':
        install = ['cmd', '/c', os.path.join(HERE, 'install.bat')]
    else:
        install = ['sh', os.path.join(HERE, 'install.sh')]

    code = 0
    try:
        _copy(archive)
        print(f'Files of {tag} copied; .env, db and backups kept.')
        subprocess.run(install, cwd=HERE, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f'Update failed ({type(exc).__name__}); see above. '
              f'The backup in backups/ holds the db from before.')
        code = 1

    if state == 'stopped' and not service:
        _start()
        print('Server started again; log in logs/.')

    return code


def main(argv):
    command = argv[1] if len(argv) > 1 else 'check'

    if command not in ('check', 'apply'):
        print('Usage: python deposits_update.py [check|apply]')
        return 2

    tag = latest()

    # No release tag in this repository yet (a fresh clone): nothing to install, and this copy
    # is the newest. Not an error - `check` stays quiet, `apply` says so and stops.
    if tag is None:
        if command == 'check':
            print(f'No release published in {RELEASES} yet; {VERSION} stays.')
            return 0

        print(f'Nothing to install: {RELEASES} has no release tag yet '
              f'(this server runs {VERSION}). Publish a release there first, or copy the '
              f'files over this folder yourself. Nothing changed.')
        return 1

    if not newer(tag):
        print(f'Up to date: {VERSION} (newest release {tag}).')
        # `apply` on an equal version is how a service gets the files that are already in the
        # folder: the running process still holds the old code (2.0.55). Stopping, copying the
        # same files and starting again is what makes it load them.
        if command != 'apply' or not _service():
            return 1

    if command == 'check':
        print(f'Update available: {tag} (running {VERSION}). Run update.sh / update.bat.')
        return 0

    if not newer(tag):
        print(f'Files of {VERSION} are already in this folder; a service holds them only after '
              f'a restart - stopping it, copying, starting it again.')

    try:
        archive = _download(tag)
    except (OSError, zipfile.BadZipFile) as exc:
        print(f'Download of {tag} failed ({type(exc).__name__}); nothing changed, '
              f'the server keeps running. Try again later.')
        return 1

    # A service starts the server itself at boot: stop it, copy, start it again - the update
    # never kills a process of its own here (a service started by hand in a window would come
    # back, and the new files must be loaded).
    found = _service()
    if found and not _admin_rights():
        name = found[0]
        print(f'The server runs as the service "{name}", and stopping a service needs '
              f'administrator rights.\nNothing changed.\n'
              f'Open the terminal as administrator (right-click, "Run as administrator") and run '
              f'update.bat again. Or do it in three steps yourself:\n'
              f'    nssm stop {name}\n'
              f'    update.bat\n'
              f'    nssm start {name}')
        return 1

    _maintenance_off()      # a marker of an earlier, broken run must not hide the site now
    if found:
        name, auto = found
        print(f'Server runs as the service "{name}"'
              f'{"" if auto else " (not started at boot)"}: stopping it.')
        # The marker goes on first (2.0.71): between the service being gone and the marker being
        # written, a visitor would still get IIS's 502 instead of the maintenance page.
        marker = _maintenance_on()
        ok, out = _service_stop(name)
        if not ok:
            if marker:
                _maintenance_off()  # the site was never away, so it must not claim otherwise
            print(f'Stopping the service failed: {out.strip()}\n'
                  f'Nothing changed. Try again in a moment, or stop it yourself: '
                  f'nssm stop {name}')
            return 1

        # service=name: _install must not start a second server of its own, nssm starts it
        # (2.0.58 - without this the service fought the copy for ports 9000/9001).
        code = _install(tag, archive, 'stopped', service=name)
        code2, out = _service_restart(name)
        if code2 != 0:
            print(f'Files copied, but the service did not start ({code2}): {out.strip()}\n'
                  f'Start it yourself: nssm start {name}; log in logs/. '
                  f'The maintenance page stays on until then.')
            return 1

        if _wait_health():
            _maintenance_off()
        else:
            print(f'The service started, but /health does not answer yet: the maintenance page '
                  f'stays on. Check logs/, then delete {_site_marker()}.')

        print(f'Service "{name}" started again; log in logs/.')
        return code

    marker = _maintenance_on()
    state = _stop()

    if state == 'still running':
        if marker:
            _maintenance_off()
        print('The server did not stop within 10 s; nothing changed. '
              'Stop it yourself, then run the update again.')
        return 1

    if state == 'unsure':
        if marker:
            _maintenance_off()
        print('server.pid names a running process that does not answer /health; nothing changed. '
              'Stop the server yourself, or delete server.pid if that process is not the server, '
              'then run the update again.')
        return 1

    print('Server stopped.' if state == 'stopped' else 'Server was not running.')

    code = _install(tag, archive, state)
    if _wait_health():
        _maintenance_off()
    else:
        print(f'The server does not answer /health yet: the maintenance page stays on. '
              f'Check logs/, then delete {_site_marker()}.')

    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
