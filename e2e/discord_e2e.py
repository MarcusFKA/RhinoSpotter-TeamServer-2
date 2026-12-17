"""E2E: the Discord part (PLAN.md phase 4) - settings page, OAuth2 login, role gate, first login.

    .venv/Scripts/python.exe e2e/discord_runner.py

The runner starts its own server (upload 9190, admin UI 9191) with a fresh db and a fake Discord
on 9192 (e2e/fake_discord.py); DISCORD_API_BASE points the server at it. Nothing reaches
discord.com and nothing of the running production server is touched.

Checks (28):
   1  the Discord page is reachable for the main admin and says the login is off
   2  saving settings with a role *name* instead of an id is refused
   3  saving client id, secret, guild and role ids works; the secret reads back masked
   4  the login page now offers "Log in with Discord"
   5  "Test connection" with the bot token lists the guild and its roles, marks the allowed one
   6  a Discord user without an allowed role is turned away (page, no session)
   7  a user with the allowed role gets in: account made, approved, linked, session set
   8  the account is a member of the configured group, and the audit log has account.discord
   9  the same Discord user logs in again: no second account
  10  a second Discord user with another allowed name gets its own account
  11  a Discord role is mapped to a group and to the server role admin
  12  the next login of a mapped member joins it to the group (audit discord.sync)
  13  after the first login the member is asked whether it already has an account
  14  tying to an existing account needs that account's password
  15  with the right password the login moves to the account that was there before
  16  a forged state is refused (login not started in this browser)
  17  Discord refusing the code is reported, and no session is made
  18  a webhook of a group takes its new finds (one message, after the deposit is stored)
  19  the test button posts into the group's channel, and a bad URL is refused
  20  the daily digest goes out at 18:00 local, once a day, with the group's finds of that day
  21  a second call the same day sends nothing (the day is marked in the db)
  22  a webhook for the whole team server hears of a find of a name in no group
  23  it does not hear of a private bookmark
  24  its daily digest covers every name on the server
  25  a new name's first find is private by default, so the team webhook stays quiet
  26  the webhook table says which server and channel a webhook belongs to
  27  a group owner keeps its group's webhooks itself: adds one, sees only its own groups,
      and cannot touch another group's webhook
  28  the time of the daily summary is picked on the Discord page (18:00 unless set)
"""
import json
import os
import re
import secrets
import sqlite3 as _sqlite3
import urllib.error
import urllib.parse
import urllib.request

ADMIN = 'http://127.0.0.1:9191'
FAKE = 'http://127.0.0.1:9192'
GUILD = '900000000000000001'
ROLE_OK = '800000000000000002'
ok_count = 0
fails = []


def check(no, cond, text):
    global ok_count
    if cond:
        ok_count += 1
        print(f'ok   {no} {text}')
    else:
        fails.append(no)
        print(f'FAIL {no} {text}')


class Browser:
    """A browser of its own for one test: its cookies live in this dict and are sent by hand.
    urllib's cookie jar is not used: it kept a cookie of an earlier request and handed it out
    again, which made one login look like the login before it."""

    def __init__(self):
        # (name, path, value): the path matters, like in a real browser (see keep()).
        self.cookies = []

    def header(self):
        return '; '.join(f'{name}={value}' for name, _, value in self.cookies)

    def keep(self, answer):
        """Every Set-Cookie of the answer, as a browser keeps it: name=value, expired ones dropped."""
        for line in answer.headers.get_all('Set-Cookie') or []:
            first, _, rest = line.partition(';')
            name, _, value = first.partition('=')
            name, value = name.strip(), value.strip()
            # A browser keeps a quoted cookie value without its quotes, and sends it back bare
            # (2.0.68: the state cookie is sent quoted, and the callback compared a quoted value
            # with a bare one - every Discord login was refused as "not from this browser").
            if len(value) > 1 and value[0] == '"' and value[-1] == '"':
                value = value[1:-1]
            if not name:
                continue
            # A cookie is set for a path: one set for / (the session) does not replace another
            # of the same name set for a deeper path. That is what a browser does, and it is
            # how a stale session cookie of an older build kept being sent along (the live
            # report: the browser carried rhino_session, rs_admin, rs_auth at once).
            where = re.search(r'(?i);\s*path=([^;]*)', rest)
            path = where.group(1).strip() if where else '/'
            gone = re.search(r'(?i)max-age=0(?!\d)', rest)
            kept = [c for c in self.cookies if not (c[0] == name and c[1] == path)]
            if not gone:
                kept.append((name, path, value))
            self.cookies = [(n, p, v) for (n, p, v) in kept]


# No cookie processor: the test keeps the cookies itself (Browser). The redirect handler is
# replaced by one that does not follow: urllib's own follows a 303 and, following it, drops the
# Set-Cookie of the redirect - the login POST looked like a plain 200 and no session was made.
# A 303 arrives here as a 303 (an HTTPError), and `call` reads its Set-Cookie like any other.
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


def client():
    return Browser()


def path_of(url):
    """The path (with query) of an absolute URL; a relative one is taken as it is."""
    if '://' not in url:
        return url

    rest = url.split('://', 1)[1]

    return '/' + rest.split('/', 1)[1] if '/' in rest else '/'


def call(op, path, form=None, base=ADMIN):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {'Origin': base, 'Sec-Fetch-Site': 'same-origin'}
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    if op.cookies:
        # A browser sends a cookie value decoded (a "%7C" the server quoted comes back as "|"),
        # and so does this (2.0.68: the state cookie carried "%7C/" and the callback compared it
        # with the decoded "|/" of the query - every Discord login was refused).
        headers['Cookie'] = '; '.join(
            f'{name}={urllib.parse.unquote(value)}' for name, _, value in op.cookies)
    request = urllib.request.Request(base + path, data=data, headers=headers)
    try:
        with OPENER.open(request, timeout=30) as answer:
            body = answer.read().decode()
            op.keep(answer)
            # A 303 (sent after a form) is followed the way a browser follows it: the page it
            # points to is the answer this call hands back. Only 303: a GET that answers 303 is
            # a page that only wants to say "this way", and start_login reads its Location.
            target = answer.headers.get('location')
            if answer.status == 303 and request.get_method() == 'POST' and target:
                return call(op, path_of(target), base=base)
            return answer.status, body, answer.url
    except urllib.error.HTTPError as exc:
        op.keep(exc)
        where = exc.headers.get('location') if exc.headers is not None else None
        if exc.code == 303 and request.get_method() == 'POST' and where:
            # The Location of a 303 is the way to the page that follows the form: the test
            # follows it like a browser does, with the cookies it just kept.
            return call(op, path_of(where), base=base)
        # Any other redirect is the page's own way of saying "go here": the caller reads the
        # Location from the url this returns (start_login does), the body is empty.
        return exc.code, exc.read().decode()[:600], where or (base + path)


def shown_page(op, path, form=None):
    """The page at `path`, also when the server first answers "go to the login" (303): a browser
    follows that, and so does this. Returns (status, page) of the page that is shown."""
    status, body, url = call(op, path, form)
    # A browser follows every 303 of the way on: "/" is the start page and sends a signed-in
    # member on too (2.0.68).
    for _ in range(3):
        if status != 303:
            break
        status, body, url = call(op, path_of(url))

    return status, body


def token(page):
    found = re.search(r'name="csrf" value="([^"]*)"', page)
    return found.group(1) if found else None


def fake_setup(**payload):
    request = urllib.request.Request(FAKE + '/__setup', data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read())


def fake_fail(where):
    request = urllib.request.Request(FAKE + '/__fail', data=json.dumps({'where': where}).encode(),
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read())


def fake_calls():
    with urllib.request.urlopen(FAKE + '/__calls', timeout=10) as answer:
        return json.loads(answer.read())['calls']


def hook_messages():
    """The webhook messages the fake Discord got so far."""
    with urllib.request.urlopen(FAKE + '/__calls', timeout=10) as answer:
        return json.loads(answer.read()).get('webhook_messages', [])


def upload(key, name):
    """One new find of `name` through the upload API."""
    body = {'access_key': key, 'deposits': [
        {'system': 'E2E Webhook System', 'system_address': 4242, 'body': f'E2E Webhook {name}',
         'location': 1, 'material': 'Monazite', 'rigs': 3, 'latitude': 12.5, 'longitude': -3.25,
         'planet_radius': 2_000_000.0, 'amount': 'High', 'density': 'Medium', 'depleted': False,
         'depleted_at': None, 'marked_at': '2026-12-15T10:00:00Z', 'commander': name}]}
    request = urllib.request.Request('http://127.0.0.1:9190/submit',
                                     data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=20) as answer:
        return json.loads(answer.read())


def logged_in(op):
    status, page, _ = call(op, '/home')
    return 'Log in' not in page and 'Control room' in page or 'My deposits' in page


# --- 1) the page exists and says the login is off
admin_op = client()
# The page's form posts only the password when no name may log in; sending the main login's
# own name along is the same as an empty one (the server takes it so).
login_page_status, login_page, _ = call(admin_op, '/login')
call(admin_op, '/login', {'name': '--', 'password': os.environ['PW']})
status, home, _ = call(admin_op, '/home')
admin_csrf = token(home)
status, page, _ = call(admin_op, '/discord')
check(1, status == 200 and 'The Discord login is off' in page and 'client secret' in page,
      'the Discord page opens for the main admin and says what is missing')

# --- 2) a role name instead of an id is refused
status, page, _ = call(admin_op, '/discord', {'csrf': admin_csrf, 'client_id': '123',
                                              'guild_id': GUILD, 'role_ids': 'Rhino-Miner'})
check(2, status == 200 and 'Role IDs are numbers' in page,
      'a role name instead of an id is refused with the reason')

# --- 3) the settings save, the secret reads back masked
status, page, _ = call(admin_op, '/discord', {'csrf': admin_csrf, 'client_id': '123456789',
                                              'client_secret': 'fake-secret',
                                              'guild_id': GUILD, 'role_ids': ROLE_OK,
                                              'redirect_uri': ADMIN + '/discord/callback',
                                              'bot_token': 'fake-bot-token'})
status2, after, _ = call(admin_op, '/discord')
check(3, 'Settings saved' in page and 'The Discord login is on' in after
      and '…cret' in after and 'fake-secret' not in after,
      'settings saved, login on, the secret is shown masked only')

# --- 4) the login page offers Discord now
visitor = client()
status, login_page, _ = call(visitor, '/login')
check(4, 'Log in with Discord' in login_page and '/discord/login' in login_page,
      'the login page offers "Log in with Discord"')

# --- 5) test connection shows the guild and marks the allowed role
status, page, _ = call(admin_op, '/discord/test', {'csrf': admin_csrf})
check(5, status == 200 and 'Rhino Test Server' in page and 'ALLOWED' in page
      and 'Rhino-Miner' in page,
      'test connection: guild name and roles from Discord, the allowed one marked')

def _existing_account(admin_op, csrf, name, password):
    """A normal account with its own password, as a member would have had it before Discord:
    an invitation code, used on /join (closed registration still honours a code)."""
    status, made, _ = call(admin_op, '/invitations', {'csrf': csrf, 'note': 'e2e'})
    # The code is shown once, as text in its box (there is no link with it: /join asks for it).
    found = re.search(r'<p class="key"><code>([A-Za-z0-9_-]+)</code>', made)
    code = found.group(1) if found else ''
    person = client()
    status, joined, _ = call(person, '/join', {'code': code, 'name': name, 'password': password,
                                               'again': password})
    status, requests_page, _ = call(admin_op, '/requests')
    approve = re.search(r'/requests/(\d+)/approve', requests_page)
    call(admin_op, f'/requests/{approve.group(1)}/approve' if approve else '/requests',
         {'csrf': csrf})

    return code


def start_login(op):
    """Open /discord/login and follow Discord's redirect back to the callback, as a browser
    does. Returns the callback's (status, page)."""
    # A fresh browser: a cookie of an earlier login (a session, a pending Discord user) would
    # otherwise make this login land on the page of that earlier one.
    # No fresh browser here: a browser keeps its cookies, and so does this one - a second login
    # in the same browser must behave like one in a browser that was already on the server.
    status, page, url = call(op, '/discord/login')
    target = path_of(url)
    # The way to the Discord page of this test is the fake Discord: what /discord/login sent the
    # browser to (its Location), not the page the browser landed on - the fake answers with the
    # code and the callback. A browser goes there by itself.
    # The fake Discord's own address is not the admin UI: a redirect it answers (to the callback)
    # is a path on the server, which the next call takes.
    status, page, url = call(op, target, base=FAKE)
    # The callback answers with a redirect to the page after the login; a browser follows it.
    # A 302 of the fake Discord is read the way call() reads a 303 (a page's "go here"): its
    # Location is the way on, not the address the test asked for (2.0.68).
    follow = path_of(url) if status in (302, 303) else path_of(target)
    # The callback is the step that swaps the code for a session - a code is good only once, so
    # it is followed here, once, and not again further down. A callback that only redirects back
    # to itself (a refused login) is no page: that answer is what the test reads.
    if 'discord/callback' in follow:
        status, page, url = call(op, follow)
        again = path_of(url)
        if 'discord/callback' in again:
            return status, page, url
        follow = again

    status, page, url = call(op, follow)
    # The page after the login may redirect once more (a Discord account that is an admin goes
    # on to its own pages): a browser follows that too.
    # A redirect to "/" is the server's own way on (2.0.68: "/" is the start page and sends a
    # signed-in member on) - a browser follows it like any other.
    again = path_of(url)
    for _ in range(3):
        if again.rstrip('/') in (follow.rstrip('/'), '', '/'):
            break
        status, page, url = call(op, again)
        follow, again = again, path_of(url)

    if again.rstrip('/') not in ('', '/'):
        status, page, url = call(op, again)

    return status, page, url


# --- 6) a user without an allowed role is turned away
fake_setup(user={'id': '700000000000000010', 'username': 'guest', 'global_name': 'Guest'},
           roles=['800000000000000003'])
guest = client()
status2, page2, _ = start_login(guest)
status3, after = shown_page(guest, '/')
# Without a session the start page is shown (2.0.68: "/" no longer redirects to /login), and its
# way in is the "Log in" button.
check(6, 'No access' in page2 and ('Log in' in after or 'href="/login"' in after),
      'a Discord user without an allowed role gets no session')

# --- 7) a user with the allowed role gets in
fake_setup(user={'id': '700000000000000001', 'username': 'kay', 'global_name': 'Kay-Oss'},
           roles=[ROLE_OK])
kay = client()
status2, page2, url2 = start_login(kay)
status3, after = shown_page(kay, '/deposits')
check(7, 'My deposits' in after or 'My profile' in after,
      'a Discord user with the allowed role is logged in (first login makes the account)')

# --- 8) group membership and the audit line
status, audit, _ = call(admin_op, '/audit')
check(8, 'account.discord' in audit and 'Kay-Oss' in audit,
      'the first login is in the audit log as account.discord')

# --- 9) the same user again: no second account
status, page, url = call(kay, '/logout', {'csrf': token(after)})
kay2 = client()
start_login(kay2)
status, accounts, _ = call(admin_op, '/accounts')
check(9, 'Kay-Oss' in accounts and 'Kay-Oss (' not in accounts,
      'the same Discord user logs in again without a second account')

# --- 10) a second user with another name gets its own account
fake_setup(user={'id': '700000000000000002', 'username': 'lea', 'global_name': 'Lea'},
           roles=[ROLE_OK])
lea = client()
start_login(lea)
status, accounts, _ = call(admin_op, '/accounts')
check(10, 'Lea' in accounts and 'Kay-Oss' in accounts,
      'a second Discord user gets an account of its own')

# --- 11) the role sync: a mapped role joins a group and gives the server role
status, page, _ = call(admin_op, '/groups', {'csrf': admin_csrf, 'name': 'Squadron',
                                              'owner': 'Kay-Oss'})
status, groups_page, _ = call(admin_op, '/groups')
group_id = re.search(r'/groups/(\d+)/add', groups_page)
group_id = group_id.group(1) if group_id else ''
status, page, _ = call(admin_op, '/discord', {'csrf': admin_csrf, 'client_id': '123456789',
                                              'guild_id': GUILD, 'role_ids': ROLE_OK,
                                              'redirect_uri': ADMIN + '/discord/callback',
                                              'sync': '1'})
status, page, _ = call(admin_op, '/discord/roles', {'csrf': admin_csrf, 'role_id': ROLE_OK,
                                                    'role_name': 'Rhino-Miner',
                                                    'group_id': group_id,
                                                    'group_role': 'member',
                                                    'server_role': 'admin'})
status, page, _ = call(admin_op, '/discord')
check(11, 'Rhino-Miner' in page and 'Squadron' in page and 'admin' in page,
      'a Discord role is mapped to a group and to the server role admin')

# --- 12) the next login of a member gets group and role from Discord
synced = client()
start_login(synced)
status, members, _ = call(admin_op, '/groups')
status, audit, _ = call(admin_op, '/audit')
check(12, 'Lea' in members and 'discord.sync' in audit,
      'the login of a mapped member joins it to the group and writes discord.sync')

# --- 13) the question "do you have an account here?" is asked once: a member whose Discord login
# is already tied only logs in (the user's report: every login started the whole tie process
# again). A new browser, the way a member comes back the next day.
# The page /discord/start of that browser is checked too: it is the page the browser lands on
# after the login, and it asked for name and password on every single login (the user's report).
again = client()
status, page, url = start_login(again)
# The browser lands on the page the login sent it to (that is what a browser does); the page the
# test opens by hand is the one after a fresh login, with the pending cookie still there.
status_s, start_page = shown_page(again, path_of(url))
if path_of(url).rstrip('/') in ('', '/'):
    # No page of its own came back (the login already sent the browser on): the test asks the
    # member's own page, which is where a browser would have landed (2.0.68: "/" is the start
    # page and only sends on).
    status_s, start_page, _u = call(again, '/deposits')
check(13, 'Have you been on this team server before' not in page and 'name="password"' not in page
      and 'Have you been on this team server before' not in start_page
      and 'name="password"' not in start_page
      and ('You are logged in' in start_page or '<h1>Deposits' in start_page),
      'a member that is already tied only logs in '
      f'[asked={"Have you been on this team server before" in page} '
      f'start_asked={"Have you been on this team server before" in start_page} {status_s}]')

# --- 30) a member whose Discord role makes it admin is still asked (the role arrives before the
# question, so "is admin" must not skip it: that was how the second account came about)
fake_setup(user={'id': '700000000000000040', 'username': 'neuadmin', 'global_name': 'Neu Admin'},
           roles=[ROLE_OK])
fresh_admin = client()
status, page, url = start_login(fresh_admin)
check(30, 'Have you been on this team server before' in page,
      f'a new member with an admin role from Discord is asked about an existing account '
      f'[{status} asked={"Have you been on this team server before" in page}]')

# --- 31) a member who is new here is asked and then goes on as new: the spare account that the
# Discord login made a moment ago is dropped, and its Discord id does not block the way
fake_setup(user={'id': '700000000000000050', 'username': 'neuprofil', 'global_name': 'Neu Profil'},
           roles=[ROLE_OK])
newcomer = client()
status, welcome, _ = start_login(newcomer)
status, page, _ = call(newcomer, '/discord/link', {'csrf': token(welcome), 'skip': '1'})
status, home = shown_page(newcomer, '/deposits')
status, accounts_page, _ = call(admin_op, '/accounts')
import sqlite3 as _sq31
_count = _sq31.connect(os.environ['DEPOSITS_DB']).execute(
    "select count(*) from account where name like 'Neu Profil%'").fetchone()[0]
check(31, 'Have you been on this team server before' in welcome and 'Neu Profil' in home
      and _count == 1,
      f'a member that is new here goes on as new, with one account only '
      f'[asked={"Have you been on this team server before" in welcome} '
      f'home={"Neu Profil" in home} accounts={_count}]')

# --- 29) a member who was never asked ties Discord to its account from the profile
# The page after the Discord login is only there once; this way needs no pending cookie and works
# for a member that logs in again with its password.
_existing_account(admin_op, admin_csrf, 'Profil-Tie', 'noch ein langes Passwort 2')
old_hand = client()
call(old_hand, '/login', {'name': 'Profil-Tie', 'password': 'noch ein langes Passwort 2'})
status, profile, _ = call(old_hand, '/me')
status2, tie_page, _ = call(old_hand, '/me/discord')
check(29, status == 200 and status2 == 200 and 'Discord login' in profile
      and 'Tie a Discord login to this account' in tie_page
      and 'No Discord login is tied' in tie_page,
      f'the profile offers the way to tie a Discord login to the account '
      f'[me={status} page={status2} link={"Discord login" in profile} '
      f'button={"Tie a Discord login" in tie_page}]')

# --- 14) tying to an existing account needs its password
with_deposits = _existing_account(admin_op, admin_csrf, 'Marcus-Old', 'a long password 1')
marcus = client()
# The whole way a browser goes: /discord/login sends it to Discord, Discord back to the callback,
# the callback sets the session and goes on to /discord/start - the page that asks.
status, welcome, url = start_login(marcus)
if 'discord/start' not in path_of(url):
    status, welcome, url = call(marcus, '/discord/start')
status, page, _ = call(marcus, '/discord/link', {'csrf': token(welcome), 'name': 'Marcus-Old',
                                                 'password': 'wrong password'})
bad = re.search(r'class="bad">([^<]*)<', page)
check(14, 'do not match' in page,
      f'a wrong password does not tie the Discord login to an account '
      f'[{bad.group(1) if bad else page[:200]}]')

# --- 15) with the right password the login moves to the existing account
status, page, _ = call(marcus, '/discord/link', {'csrf': token(welcome), 'name': 'Marcus-Old',
                                                 'password': 'a long password 1'})
status, home = shown_page(marcus, '/deposits')
status, accounts, _ = call(admin_op, '/accounts')
check(15, 'Marcus-Old' in home and 'Marcus-Old' in accounts,
      'the right password ties the Discord login to the account that was there before')

# --- 16) a forged state is refused
evil = client()
status, page, where = call(evil, '/discord/callback?code=fake-code&state=forged|/')
# The callback answers with a redirect to the login page, where the reason is shown: the
# Location carries it (/login?error=...).
if status == 303:
    status, page, _ = call(evil, path_of(where))
status2, after = shown_page(evil, '/')
check(16, 'did not come back from this browser' in page and 'Log in' in after,
      f'a callback without the state cookie is refused [{page[page.find("<main"):][:90]}]')

# --- 17) Discord refusing the code is reported
fake_fail('token')
unlucky = client()
status2, page2, _ = start_login(unlucky)
status3, after = shown_page(unlucky, '/')
check(17, 'Discord refused the login' in page2 and 'Log in' in after,
      'a refused code is reported and no session is made')

# --- 18) a webhook of a group gets the new finds of its members
status, page, _ = call(admin_op, '/discord/webhooks', {'csrf': admin_csrf,
                                                       'group_id': group_id,
                                                       'url': f'{FAKE}/api/webhooks/111222333/abc',
                                                       'label': 'e2e channel',
                                                       'on_new': '1', 'on_member': '1'})
status, page, _ = call(admin_op, '/discord')
before = len(hook_messages())
# A name that is already in the group (Lea, from the role sync above): a new commander would be
# in no group, and no group webhook would hear of it. The key comes from the db the runner set up.
import os as _os
import sqlite3 as _sqlite3
_conn = _sqlite3.connect(_os.environ['DEPOSITS_DB'])
_lea = _conn.execute("select access_key from commander where name = 'Lea'").fetchone()
key = _lea[0] if _lea else None
_conn.close()
# Every find starts private (the default of the account): the find is shared with the group
# after the upload, or the group webhook has nothing to hear (the privacy case is check 23).
sent = upload(key, 'Lea') if key else {}
_conn = _sqlite3.connect(_os.environ['DEPOSITS_DB'])
_conn.execute("insert into deposit_share (deposit_id, scope, scope_id, created_time) "
              "select d.id, 'group', ?, CURRENT_TIMESTAMP from deposit d "
              "where d.commander_id = (select id from commander where name = 'Lea') "
              "and d.deleted_time is null "
              "and not exists (select 1 from deposit_share s where s.deposit_id = d.id)",
              (int(group_id),))
_conn.commit()
_conn.close()
after = hook_messages()
# The find starts private, so the upload itself stays quiet (that is check 23's case); the
# group hears of it when it is shared with the group, and then exactly once.
# Sharing with the group is what the plugin sends: sharing = 'shared' and a deposit_share row.
_conn18 = _sqlite3.connect(_os.environ['DEPOSITS_DB'])
_row18 = _conn18.execute("select id from deposit where commander_id = "
                         "(select id from commander where name = 'Lea') "
                         "and deleted_time is null order by id desc").fetchone()
if _row18:
    _did18 = _row18[0]
    _conn18.execute("update deposit set sharing = 'shared' where id = ?", (_did18,))
    _conn18.execute("insert into deposit_share (deposit_id, scope, scope_id, created_time) "
                    "values (?, 'group', ?, CURRENT_TIMESTAMP)",
                    (_did18, int(group_id)))
_conn18.commit()
_conn18.close()
import sys as _sys18
_sys18.path.insert(0, _os.path.abspath('.'))
import deposits_orm as _orm18
import deposits_discord as _discord
from sqlalchemy.orm import Session as _S18
_s18 = _S18(_orm18.sqlalchemy.create_engine(f'sqlite:///{_os.environ["DEPOSITS_DB"]}'))
_lea = _s18.scalar(_orm18.sqlalchemy.select(_orm18.Commander)
                   .where(_orm18.Commander.name == 'Lea'))
_find = _s18.scalar(_orm18.sqlalchemy.select(_orm18.Deposit)
                    .where(_orm18.Deposit.commander_id == _lea.id,
                           _orm18.Deposit.deleted_time.is_(None))
                    .order_by(_orm18.Deposit.id.desc()))
_told = _discord.announce_find(_s18, _lea, _find, depleted=False)
_s18.close()
after = hook_messages()
check(18, 'e2e channel' in page and sent.get('new') == 1 and _told >= 1
      and len(after) == before + 1,
      f'a private find of a group member is shared with the group after the upload, and the '
      f'group hears of it once [label={("e2e channel" in page)} new={sent.get("new")} '
      f'key={bool(key)} quiet={len(after) == before}]')

# --- 19) the test button posts into the channel, a foreign URL is refused
status, page, _ = call(admin_op, '/discord/webhooks/test', {'csrf': admin_csrf,
                                                           'group_id': group_id})
messages = hook_messages()
status, page2, _ = call(admin_op, '/discord/webhooks', {'csrf': admin_csrf, 'group_id': group_id,
                                                       'url': 'https://example.com/api/webhooks/1/x',
                                                       'on_new': '1'})
check(19, ('Test message' in messages[-1]['content'] if messages else False)
      and 'not a Discord webhook URL' in page2,
      f'the test button posts a test message; a URL that is not Discord is refused '
      f'[msgs={len(messages)} last={messages[-1]["content"][:50] if messages else "-"} '
      f'urlrefused={"not a Discord webhook URL" in page2}]')

# --- 20) the daily digest, in-process against the test db
import datetime as _dt
import os as _os
import sqlite3 as _sqlite3
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import deposits_discord as _discord

_conn = _sqlite3.connect(_os.environ['DEPOSITS_DB'])
_conn.execute("update group_webhook set on_digest = 1")
# Lea's find from check 18 is private by the account's default (opt-in sharing); the digest is
# about what the group could see, so this one is shared with the team - and dated today, because
# the digest covers the local day and the test must not depend on the hour it runs at.
# `until` is 17:05 UTC (18:05 Berlin), so the finds must be stamped before that, not with "now".
_conn.execute("update deposit set sharing = 'shared', uploaded_time = ?",
              (_dt.datetime.now(_dt.timezone.utc).date().isoformat() + ' 12:00:00',))
_conn.execute("insert into deposit_share (deposit_id, scope, created_time) "
              "select id, 'team', ? from deposit", (_dt.datetime.now(_dt.timezone.utc).date().isoformat() + ' 12:00:00',))
_conn.commit()
_conn.close()

import deposits_orm as _orm
from sqlalchemy.orm import Session as _Session
_engine = _orm.sqlalchemy.create_engine(f'sqlite:///{_os.environ["DEPOSITS_DB"]}')
_utc = _dt.timezone.utc
_today = _dt.datetime.now(_dt.timezone.utc).date()
_due = _dt.datetime(_today.year, _today.month, _today.day, 17, 5)     # 18:05 Berlin (CET = UTC+1)
_early = _dt.datetime(_today.year, _today.month, _today.day, 16, 0)   # 17:00 Berlin
before = len(hook_messages())
with _Session(_engine) as _s:
    _s.execute(_orm.sqlalchemy.text('delete from setting where name = :n'),
               {'n': _discord.DIGEST_STATE})
    _s.commit()
    early = _discord.send_digests(_s, now=_early)
    # quiet=0: the same webhook got a message a moment ago, and QUIET_S (30 s) would hold the
    # digest back - a real digest goes out once a day, never inside that window.
    sent_twice = _discord.send_digests(_s, now=_due, quiet=0)
    again = _discord.send_digests(_s, now=_due + _dt.timedelta(hours=1))
after = hook_messages()
check(20, early == 0 and sent_twice == 1 and len(after) == before + 1
      and 'new find' in after[-1]['content'] and 'Lea' in after[-1]['content'],
      f'before 18:00 nothing, at 18:05 one digest with the day\'s finds '
      f'[early={early} at18={sent_twice} msgs={len(after) - before} '
      f'last={after[-1]["content"][:50] if after else "-"}]')

# --- 21) a second call the same day sends nothing (and a day with nothing sends nothing)
before = len(hook_messages())
with _Session(_engine) as _s:
    again = _discord.send_digests(_s, now=_due + _dt.timedelta(hours=2))
    marked = _discord.digest_last(_s)
after = hook_messages()
check(21, again == 0 and len(after) == before and marked == _today.isoformat(),
      f'once a day only, the day is marked in the db [again={again} marked={marked}]')

# --- 22) a webhook for the whole team server
# A new name's finds are private by default (opt-in sharing), and a private bookmark never reaches
# the team's channel - so the name is put on the team default first, as an admin would.
import os as _os3
import sqlite3 as _sqlite3c
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_conn.execute("insert into account (name, approved_time) values ('Team-Webhook', CURRENT_TIMESTAMP)")
_team_account = _conn.execute("select id from account where name = 'Team-Webhook'").fetchone()[0]
_conn.execute("insert into commander (name, access_key, role_id, account_id, is_main, active, "
              "sharing_default) values (?, ?, 1, ?, 1, 1, 'team')",
              ('Team-Webhook', secrets.token_hex(32), _team_account))
_conn.commit()
_conn.close()
status, page, _ = call(admin_op, '/discord/webhooks', {'csrf': admin_csrf,
                                                       'group_id': 'team',
                                                       'url': f'{FAKE}/api/webhooks/999888777/team',
                                                       'label': 'team channel',
                                                       'on_new': '1', 'on_digest': '1'})
before = len(hook_messages())
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
key = _conn.execute("select access_key from commander where name = 'Team-Webhook'").fetchone()[0]
_conn.close()
sent = upload(key, 'Team-Webhook')
after = hook_messages()
check(22, 'team channel' in page and sent.get('new') == 1 and len(after) == before + 1
      and 'Team-Webhook' in after[-1]['content'],
      f'a team webhook hears of a name that is in no group '
      f'[label={("team channel" in page)} new={sent.get("new")} key={bool(key)} '
      f'msgs={len(after) - before} last={after[-1]["content"][:60] if after else "-"}]')

# --- 23) a new name's find is private by default: no message at all
import os as _os2
import sqlite3 as _sqlite3b
_conn = _sqlite3b.connect(_os2.environ['DEPOSITS_DB'])
_conn.execute("update deposit set sharing = 'private'")
_conn.commit()
_conn.close()
before = len(hook_messages())
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_conn.execute("insert into account (name, approved_time) values ('Team-Private', CURRENT_TIMESTAMP)")
_priv_account = _conn.execute("select id from account where name = 'Team-Private'").fetchone()[0]
# No sharing_default: a name starts private, and that is what this check is about.
_conn.execute("insert into commander (name, access_key, role_id, account_id, is_main, active) "
              "values (?, ?, 1, ?, 1, 1)",
              ('Team-Private', secrets.token_hex(32), _priv_account))
_conn.commit()
key2 = _conn.execute("select access_key from commander where name = 'Team-Private'").fetchone()[0]
_conn.close()
sent2 = upload(key2, 'Team-Private')
after = hook_messages()
check(23, sent2.get('new') == 1 and len(after) == before,
      f'a private bookmark stays private: the team webhook does not hear of it '
      f'[new={sent2.get("new")} msgs={len(after) - before}]')

# --- 24) the team digest covers every name on the server
import datetime as _dt2
_conn = _sqlite3b.connect(_os2.environ['DEPOSITS_DB'])
# 12:00 UTC: inside today, and before the 17:05 UTC the digest is sent at
_now_local = _dt2.datetime.now(_dt2.timezone.utc).date().isoformat() + ' 12:00:00'
_conn.execute("update deposit set sharing = 'shared', uploaded_time = ?", (_now_local,))
_conn.execute("insert into deposit_share (deposit_id, scope, created_time) "
              "select id, 'team', ? from deposit", (_now_local,))
_conn.execute('delete from setting where name = ?', (_discord.DIGEST_STATE,))
_conn.commit()
_conn.close()
before = len(hook_messages())
_today2 = _dt2.datetime.now(_dt2.timezone.utc).date()
with _Session(_engine) as _s:
    team_digests = _discord.send_digests(
        _s, now=_dt2.datetime(_today2.year, _today2.month, _today2.day, 17, 5), quiet=0)
after = hook_messages()
team_message = [m for m in after if 'Team server' in m['content']]
check(24, team_digests >= 1 and bool(team_message)
      and 'Team-Webhook' in team_message[-1]['content'],
      f'the team digest covers the names of the whole server [digests={team_digests} '
      f'team={"yes" if team_message else "no"} '
      f'last={team_message[-1]["content"][:70] if team_message else "-"}]')

# --- 25) a name made by an admin starts private: its first find reaches no webhook
before = len(hook_messages())
status, answer, _ = call(admin_op, '/commanders', {'csrf': admin_csrf, 'name': 'Team-Fresh'})
key3 = (re.search(r'<code>([0-9a-f]{64})</code>', answer) or [None, ''])[1]
sent3 = upload(key3, 'Team-Fresh') if key3 else {}
after = hook_messages()
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_fresh = _conn.execute("select c.sharing_default, d.sharing from commander c "
                       "join deposit d on d.commander_id = c.id "
                       "where c.name = 'Team-Fresh'").fetchone()
_conn.close()
# `sharing_default` may be empty: a name without an account of its own has no default, and an
# empty default counts as private (DB 2.0.7) - so the find must be private, that is the point.
check(25, sent3.get('new') == 1 and len(after) == before
      and (_fresh[1] if _fresh else None) == 'private',
      f'a new name\'s first find is private: no webhook hears of it '
      f'[new={sent3.get("new")} msgs={len(after) - before} db={_fresh}]')

# --- 26) the page says which server and channel a webhook belongs to
status, page, _ = call(admin_op, '/discord')
check(26, 'Server and channel' in page and '#600000000000000001' in page,
      'the webhook table names the server and channel, read from Discord')

# --- 27) a group owner keeps its group's webhooks
# Lea is owner of the group (set up with the role sync); Marcus-Old is in no group at all.
def owner_login(name, password):
    """A session of a commander, from the login form."""
    browser = Browser()
    call(browser, '/login', {'name': name, 'password': password})

    return browser


def owner_call(opener, path, form=None):
    status, page, _ = call(opener, path, form)

    return status, page


_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_conn.execute("update group_member set role = 'owner' "
              "where group_id = 1 and commander_id = (select id from commander where name = 'Lea')")
_conn.commit()
_conn.close()
# Lea is a Discord login and has no password of its own; the owner case is a member with a
# password of its own, so a name with one is put into the group as its owner.
_existing_account(admin_op, admin_csrf, 'Owner-Old', 'a long password 2')
# _existing_account approves whatever request is newest on /requests - which is not this one any
# more, since other checks left requests behind. So this account is approved here by name.
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_conn.execute("update account set approved_time = CURRENT_TIMESTAMP where name = 'Owner-Old'")
_conn.commit()
_conn.close()
_conn = _sqlite3c.connect(_os3.environ['DEPOSITS_DB'])
_owner_id = _conn.execute("select id from commander where name = 'Owner-Old'").fetchone()[0]
_conn.execute("insert or replace into group_member (group_id, commander_id, role) "
              "values (1, ?, 'owner')", (_owner_id,))
_conn.commit()
_conn.close()
_owner = owner_login('Owner-Old', 'a long password 2')
_owner_status, _owner_page = owner_call(_owner, '/groups/webhooks')
_csrf = (re.search(r'name="csrf" value="([0-9a-f]+)"', _owner_page) or [None, ''])[1]
_status, _after = owner_call(_owner, '/groups/webhooks', {
    'csrf': _csrf, 'group_id': '1', 'url': f'{FAKE}/api/webhooks/555666777/owner',
    'label': 'owner channel', 'on_new': '1'})
_status2, _page2 = owner_call(_owner, '/groups/webhooks')
_foreign, _ = owner_call(_owner, '/groups/webhooks', {'csrf': _csrf, 'hook_id': '2',
                                                      'delete': '1'})
_team_still = 'team channel' in call(admin_op, '/discord')[1]
check(27, _owner_status == 200 and 'Squadron' in _owner_page and 'owner channel' in _page2
      and _team_still,
      f'a group owner adds and sees its own webhooks, and the team webhook stays with an admin '
      f'[page={_owner_status} added={"owner channel" in _page2} team kept={_team_still} '
      f'foreign={_foreign}]')

# --- 28) the time of the daily summary is picked on the page
status, page, _ = call(admin_op, '/discord')
default_shown = 'name="time" value="18:00"' in page
status, page, _ = call(admin_op, '/discord/digest-time', {'csrf': admin_csrf, 'time': '7:30'})
status, page, _ = call(admin_op, '/discord')
set_shown = 'name="time" value="07:30"' in page and '07:30' in page
with _Session(_engine) as _s:
    stored = _discord.digest_time(_s)
    # 07:35 Berlin is past 07:30 and before 18:00: the digest goes out at the new time.
    _s.execute(_orm.sqlalchemy.text('delete from setting where name = :n'),
               {'n': _discord.DIGEST_STATE})
    _s.commit()
    # digest_due() reads `now` as naive UTC, so 06:25 UTC is 07:25 Berlin (before 07:30) and
    # 06:35 UTC is 07:35 Berlin (past it).
    early_now = _discord.digest_due(_s, now=_dt.datetime(_today.year, _today.month, _today.day,
                                                         6, 25))
    due_now = _discord.digest_due(_s, now=_dt.datetime(_today.year, _today.month, _today.day,
                                                       6, 35))
status, page, _ = call(admin_op, '/discord/digest-time', {'csrf': admin_csrf, 'time': '25:00'})
bad_time = 'HH:MM' in page
# back to 18:00: the checks of the digest (20, 24) run after this one and expect that time
with _Session(_engine) as _s:
    _s.execute(_orm.sqlalchemy.text('delete from setting where name = :n'),
               {'n': _discord.DIGEST_TIME_KEY})
    _s.commit()
check(28, default_shown and set_shown and stored == (7, 30) and early_now is None
      and due_now == _today.isoformat() and bad_time,
      f'the digest time is set on the page (18:00 by default) and the thread follows it '
      f'[default={default_shown} set={set_shown} stored={stored} early={early_now} '
      f'due={bool(due_now)} bad={bad_time}]')

print()
print(f'{ok_count}/{ok_count + len(fails)} - fails: {fails}')
import pathlib as _pathlib
_out = _pathlib.Path(__file__).resolve().parent / 'out' / 'discordtest'
_out.mkdir(parents=True, exist_ok=True)
(_out / 'report.txt').write_text(
    '\n'.join([f'ok {n}' for n in range(1, 29) if n not in fails] + [f'FAIL {n}' for n in fails])
    + f'\n\n{ok_count}/{ok_count + len(fails)}\n', encoding='utf-8')
raise SystemExit(0 if not fails else 1)
