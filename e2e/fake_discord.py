"""A fake Discord for the tests: the three endpoints the team server calls, plus a tiny console
where the test sets who logs in and with which roles.

    POST /__setup   {"user": {"id": "1", "username": "kay"}, "roles": ["r-miner"]}
                    the next authorization: that user, those roles in the guild
    POST /__fail    {"where": "token" | "member"}   make that step fail (error cases)
    GET  /__calls   the paths called so far (the test checks what was asked)

    GET  /oauth2/authorize            -> redirects to <redirect_uri>?code=<code>&state=<state>
    POST /api/oauth2/token            -> {"access_token": "<the setup's token>", ...} for that code
    GET  /api/users/@me               -> the user of the token
    GET  /api/users/@me/guilds/<id>/member -> {"roles": [...], "nick": ...} or 404
    GET  /api/guilds/<id>             -> {"id", "name", "roles": [{"id", "name"}]}
    GET  /api/webhooks/<id>/<token>   -> {"id", "name", "channel_id", "guild_id"} (the bare id
                                         is refused with 401, as Discord does)
    POST /api/webhooks/<id>/<token>   -> 204 and the message into _state['webhook_messages']

Started by e2e/discord_runner.py on its own port; DISCORD_API_BASE points the server at it.
"""
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GUILD_ID = '900000000000000001'
ROLES = [('800000000000000001', '@everyone'), ('800000000000000002', 'Rhino-Miner'),
         ('800000000000000003', 'Guest')]

_state = {'user': {'id': '700000000000000001', 'username': 'kay', 'global_name': 'Kay'},
          'roles': [], 'fail': None, 'calls': [], 'webhook_messages': [],
          'token': 'fake-token'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length).decode() if length else ''
        _state['calls'].append(('POST', path))
        if path.startswith('/__'):
            pass
        elif path.startswith('/api/webhooks/'):
            try:
                message = json.loads(body or '{}')
            except ValueError:
                return self._send(400, {'message': 'Invalid JSON'})
            _state['webhook_messages'].append({'path': path,
                                               'content': message.get('content', '')})

            return self._send(204, {})

        if path == '/__setup':
            # Every field is reset here, not only the ones sent: a role list of the check before
            # must not leak into this one (the "no allowed role" case once got the role of the
            # previous setup that way).
            data = json.loads(body or '{}')
            _state['user'] = data.get('user') or {'id': '700000000000000001', 'username': 'kay',
                                                  'global_name': 'Kay'}
            _state['roles'] = list(data.get('roles') or [])
            _state['fail'] = None
            _state['webhook_messages'] = []
            # The token of this setup: the authorize page hands it out, the token exchange gives
            # its user back. Without it every login came back as the user of the last setup (the
            # log said "made account" for a fresh member and the first-login page never came up).
            _state['token'] = 'fake-token-' + str(_state['user'].get('id', ''))

            return self._send(200, {'ok': True})

        if path == '/__fail':
            _state['fail'] = json.loads(body or '{}').get('where')

            return self._send(200, {'ok': True})

        if path == '/api/oauth2/token':
            if _state['fail'] == 'token':
                return self._send(400, {'error': 'invalid_grant',
                                        'error_description': 'Invalid "code" in request.'})
            form = urllib.parse.parse_qs(body)
            if form.get('grant_type', [''])[0] != 'authorization_code' \
                    or form.get('client_secret', [''])[0] != 'fake-secret':
                return self._send(401, {'error': 'invalid_client'})

            return self._send(200, {'access_token': _state.get('token', 'fake-token'),
                                    'token_type': 'Bearer',
                                    'expires_in': 604800, 'scope': 'identify guilds.members.read'})

        return self._send(404, {'message': 'Not Found'})

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        _state['calls'].append(('GET', path))

        if path == '/__calls':
            return self._send(200, {'calls': _state['calls'],
                                    'webhook_messages': _state['webhook_messages']})

        if path == '/oauth2/authorize':
            query = urllib.parse.parse_qs(parts.query)
            redirect = query.get('redirect_uri', [''])[0]
            state = query.get('state', [''])[0]
            target = f'{redirect}?code=fake-code&state={urllib.parse.quote(state)}&iss='
            self.send_response(302)
            self.send_header('Location', target + urllib.parse.quote('https://discord.com'))
            self.send_header('Content-Length', '0')
            self.end_headers()

            return None

        if path == '/api/users/@me':
            if self.headers.get('Authorization') != 'Bearer ' + _state.get('token', 'fake-token'):
                return self._send(401, {'message': '401: Unauthorized'})

            return self._send(200, _state['user'])

        if path.startswith('/api/users/@me/guilds/'):
            if self.headers.get('Authorization') != 'Bearer ' + _state.get('token', 'fake-token'):
                return self._send(401, {'message': '401: Unauthorized'})
            if _state['fail'] == 'member':
                return self._send(403, {'message': 'Missing Access', 'code': 50001})
            # /api/users/@me/guilds/<guild>/member -> index 5 (4 is the guild id).
            guild_id = path.split('/')[5]
            if guild_id != GUILD_ID or not _state['roles']:
                return self._send(404, {'message': 'Unknown Guild', 'code': 10004})

            return self._send(200, {'roles': _state['roles'],
                                    'nick': _state['user'].get('global_name'),
                                    'user': _state['user']})

        if path.startswith('/api/webhooks/') and len(path.strip('/').split('/')) == 4:
            # GET /api/webhooks/<id>: no token needed, no message sent - this is how the team
            # server reads which server and channel a webhook belongs to.
            webhook = path.strip('/').split('/')[2]

            return self._send(200, {'id': webhook, 'name': 'RhinoSpotter',
                                    'channel_id': '600000000000000001',
                                    'guild_id': GUILD_ID})

        if path.startswith('/api/guilds/'):
            # A bot token goes as 'Bot <token>' (Discord answers 401 for it as Bearer), so the
            # fake insists on exactly that: the mistake of the first version then fails here.
            if self.headers.get('Authorization') != 'Bot fake-bot-token':
                return self._send(401, {'message': '401: Unauthorized'})
            guild_id = path.split('/')[3]
            if guild_id != GUILD_ID:
                return self._send(404, {'message': 'Unknown Guild', 'code': 10004})

            return self._send(200, {'id': GUILD_ID, 'name': 'Rhino Test Server',
                                    'roles': [{'id': i, 'name': n} for i, n in ROLES]})

        return self._send(404, {'message': 'Not Found'})


def _refuse_if_taken(port):
    """Stop with a clear message when something already listens on `port`."""
    import socket
    import subprocess

    found = subprocess.run(['netstat', '-ano'], capture_output=True, text=True).stdout
    for line in found.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1].endswith(f':{port}') and parts[3] == 'LISTENING':
            raise SystemExit(f'port {port} on 127.0.0.1 is taken: an earlier test server is '
                             f'still running (taskkill /IM uvicorn.exe /F)')


def start(port):
    """Run the fake in a daemon thread; returns the server (shutdown() to stop it)."""
    # The server itself binds and listens on start. allow_reuse_address is set on the class, so
    # Windows lets the socket bind although a socket of an earlier run is still in TIME_WAIT -
    # but it must never take over a port something is listening on. Hence the check first.
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    _refuse_if_taken(port)
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    return server
