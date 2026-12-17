"""What the site's maintenance page shows - tried against a copy of the repo, never the service.

    python maintenance_probe.py                     # serves ./ copies on port 9081
    python maintenance_probe.py <folder> <port>

The probe copies the repo's maintenance.html and maintenance.json into a temp folder, writes a
stand-in web server that behaves like the IIS rule (a marker file redirects every path except
/health to the page), and asks it with urllib:

  1. no marker        -> / answers normally, /health answers normally
  2. marker, no json  -> / and /login answer with the page, /health still answers
  3. marker + json    -> the page carries reason, started, until and by
  4. marker gone      -> / answers normally again
  5. a site copy in a folder of its own -> the marker goes there, not into the repo (2.0.67)

Exit code 0 when every check holds. It touches nothing of the running server: no DB, no .env,
no ports 9000/9001.
"""
import http.cookiejar
import http.server
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo root
MARKER = 'maintenance.on'
SITE = os.path.join(tempfile.gettempdir(), 'rhinospotter-site')


class Site(http.server.SimpleHTTPRequestHandler):
    """IIS' rules in small (2.0.67): with the marker next to the page, every path except /health
    and the page's own files is answered with the page itself - a rewrite, not a redirect."""

    def do_GET(self):
        root = self.directory
        path = self.path.split('?')[0]
        # The page, its json and the marker stay reachable; /health stays honest.
        free = path in ('/health', '/maintenance.html', '/maintenance.json', '/maintenance.on')
        if os.path.exists(os.path.join(root, MARKER)) and not free:
            body = pathlib.Path(os.path.join(root, 'maintenance.html')).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == '/health':
            body = b'{"status": "ok"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == '/':
            body = b'<html><body>the admin page</body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        super().do_GET()

    def log_message(self, *args):
        pass


def marker_where():
    """The site's page files in a folder of their own (as IIS serves them): _site_marker() has to
    name that folder. The repo's own marker is not touched - the check puts one there only if
    there is none and removes it again."""
    shutil.rmtree(SITE, ignore_errors=True)
    os.makedirs(SITE)
    for name in ('maintenance.html', 'maintenance.json'):
        shutil.copy(os.path.join(HERE, name), SITE)

    repo_marker = os.path.join(HERE, MARKER)
    had_repo_marker = os.path.exists(repo_marker)
    os.environ['MAINTENANCE_MARKER'] = os.path.join(SITE, MARKER)

    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import deposits_update

    seen = deposits_update._site_marker()
    if os.path.exists(seen):
        os.remove(seen)

    return seen == os.path.join(SITE, MARKER) and not (
        not had_repo_marker and os.path.exists(repo_marker))


def main(folder=HERE, port=9081):
    work = tempfile.mkdtemp(prefix='maintenance-probe-')
    for name in ('maintenance.html', 'maintenance.json'):
        shutil.copy(os.path.join(folder, name), work)
    marker = os.path.join(work, MARKER)
    site_json = os.path.join(work, 'maintenance.json')

    handler = lambda *a, **k: Site(*a, directory=work, **k)   # noqa: E731
    server = http.server.ThreadingHTTPServer(('127.0.0.1', port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect())
    base = f'http://127.0.0.1:{port}'
    problems = []

    def get(path):
        try:
            with opener.open(base + path) as answer:
                return answer.status, answer.headers.get('Location'), answer.read().decode('utf-8')
        except urllib.error.HTTPError as exc:      # a 302 is the answer to look at here
            return exc.code, exc.headers.get('Location'), exc.read().decode('utf-8', 'replace')

    def check(name, ok):
        print(('ok   ' if ok else 'FAIL ') + name)
        if not ok:
            problems.append(name)

    # 1. no marker: the site answers as usual
    status, _, body = get('/')
    check('no marker: / answers normally', status == 200 and 'the admin page' in body)
    status, _, body = get('/health')
    check('no marker: /health answers', status == 200 and 'ok' in body)

    # 2. marker, no json
    pathlib.Path(marker).write_text('probe\n', encoding='utf-8')
    os.rename(site_json, site_json + '.away')
    status, location, body = get('/')
    check('marker: / answers with the page (rewrite, no redirect)',
          status == 200 and not location and 'under maintenance' in body)
    status, location, body = get('/login?next=/deposits')
    check('marker: every path answers with the page', status == 200 and 'under maintenance' in body)
    status, _, body = get('/health')
    check('marker: /health stays free', status == 200 and 'ok' in body)
    status, _, body = get('/maintenance.html')
    check('page: title and reload button', 'under maintenance' in body and 'Reload now' in body)
    check('page: reads the json, general sentence as a fallback',
          "fetch('maintenance.json'" in body and 'No details were given' in body)
    check('page: reloads itself', 'http-equiv="refresh"' in body)

    # 3. marker + json
    os.rename(site_json + '.away', site_json)
    site_json_text = json.dumps({'reason': 'Update to 2.0.66', 'started': '2026-12-17T16:00:00+01:00',
                                 'until': '2026-12-17T16:15:00+01:00', 'by': 'MarcusFKA'})
    pathlib.Path(site_json).write_text(site_json_text, encoding='utf-8')
    status, _, body = get('/maintenance.json')
    data = json.loads(body)
    status, _, page = get('/maintenance.html')
    check('json: reason, started, until, by', set(data) == {'reason', 'started', 'until', 'by'})
    check('page: shows all four fields', all(f'id="{k}"' in page for k in data))

    # 4. marker gone: "/" is answered by the server again - and it answers with a page, not
    # with a redirect (2.0.68: the start page, the one address the maintenance rule keeps free)
    os.remove(marker)
    status, location, body = get('/')
    check('marker gone: / answers with a page of the server again (no redirect)',
          status == 200 and location is None and 'the admin page' in body)

    server.shutdown()

    # 5. where the marker goes when the site is not the repo (2.0.67)
    check('site copy: the marker goes beside the site files, not into the repo', marker_where())

    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(SITE, ignore_errors=True)
    print(f'\n{len(problems)} problem(s)' if problems else '\nall checks hold')
    return 1 if problems else 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is the answer to look at, not something to follow."""

    def redirect_request(self, *args, **kwargs):
        return None


if __name__ == '__main__':
    folder = sys.argv[1] if len(sys.argv) > 1 else HERE
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 9081
    sys.exit(main(folder, port))
