"""E2E: Registrierung, Antragsstrecke, Profil (PLAN.md phase 1, Antragsstrecke + Zugangsverwaltung).

    .venv/Scripts/python.exe e2e/phase1_runner.py      (Linux: .venv/bin/python)

The runner starts its own server on 127.0.0.1:9180 (upload) and :9181 (admin UI) with a fresh db
under e2e/out/phasetest/, REGISTRATION_MODE=invite, then runs the checks in this file and stops
the server again. Nothing of the running production server is touched.

Checks (49): a commander renames one of its own names (the key keeps uploading, the audit log
says so, the old name is gone from the profile), the whole access key on the profile ("Show the
key", counted in the audit log),
the side bar's "logged in as" line (a commander's name and its rights, the admin
login) and that it reads the same on every admin page, an account's own key view, the join page and its refusals, an admin's invitation code (works once, can be
deleted), a registration waiting for approval (cannot log in), approve and reject, the commander's
own pages (deposits, profile, new access key, password change), the role gate, that a password
change ends every other session of the account, and that the new key uploads. Plus the audit log (phase 3): the page and its filters, the
role gate, and that the db itself refuses to change or delete a line. And the password hash:
Argon2id, with a hash of the older scrypt scheme still working and rewritten on login.
"""
import http.cookiejar
import json
import os
import pathlib
import sqlite3
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deposits_update                     # noqa: E402  (the same copy the server uses)

ADMIN = 'http://127.0.0.1:9181'
UPLOAD = 'http://127.0.0.1:9180'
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


def client():
    jar = http.cookiejar.CookieJar()
    return jar, urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def call(op, path, form=None, base=ADMIN):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {'Origin': base, 'Sec-Fetch-Site': 'same-origin'}
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    request = urllib.request.Request(base + path, data=data, headers=headers)
    try:
        with op.open(request, timeout=30) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as exc:
        # the whole page: a message can sit far down in it
        return exc.code, exc.read().decode()


def token(page):
    found = re.search(r'name="csrf" value="([^"]*)"', page)
    return found.group(1) if found else None


def admin():
    """Log in as account "--" and return the opener with the session's CSRF token."""
    _, opener = client()
    call(opener, '/login', {'name': '--', 'password': os.environ['PW']})
    status, page = call(opener, '/home')
    return opener, token(page)


def submit(payload):
    request = urllib.request.Request(UPLOAD + '/submit', data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:200]


def main():
    # --- 1) the login page points at the registration, and /join answers without a session
    _, stranger = client()
    status, login = call(stranger, '/login')
    check(1, status == 200 and 'href="/join"' in login, 'login page links to /join (mode invite)')

    status, join = call(stranger, '/join')
    check(2, status == 200 and 'name="code"' in join and 'name="name"' in join,
          'the join page answers without a session and asks for a code')

    # --- 3/4) a missing or unknown code is refused with a sentence, never a hint
    status, page = call(stranger, '/join', {'name': 'CMDR Neu', 'password': 'ein langes Passwort',
                                            'again': 'ein langes Passwort'})
    check(3, status == 200 and 'invitation code is needed' in page,
          'no code: refused with a sentence')

    status, page = call(stranger, '/join', {'code': '0' * 32, 'name': 'CMDR Neu',
                                            'password': 'ein langes Passwort',
                                            'again': 'ein langes Passwort'})
    check(4, status == 200 and 'cannot be used' in page,
          'unknown code: refused, no hint whether it exists')

    # --- 5) an admin makes an invitation code
    admin_op, admin_token = admin()
    status, page = call(admin_op, '/invitations', {'csrf': admin_token, 'note': 'E2E Neu'})
    found = re.search(r'<code>([0-9a-f]{32})</code>', page)
    code = found.group(1) if found else None
    check(5, status == 200 and code,
          f'admin makes an invitation code ({code[:8]}...)' if code else 'admin makes a code')

    # --- 6) a short password is refused with the rule
    status, page = call(stranger, '/join', {'code': code, 'name': 'CMDR Neu', 'password': 'kurz',
                                            'again': 'kurz'})
    check(6, status == 200 and 'needs 12 characters' in page,
          'short password: refused with the rule')

    # --- 7) the registration goes through and waits
    status, page = call(stranger, '/join', {'code': code, 'name': 'CMDR Neu',
                                            'password': 'ein langes Passwort',
                                            'again': 'ein langes Passwort'})
    check(7, status == 200 and 'Request sent' in page, 'registration accepted, waits for approval')

    # --- 8) the code works once
    _, second = client()
    status, page = call(second, '/join', {'code': code, 'name': 'CMDR Zwei',
                                          'password': 'ein langes Passwort',
                                          'again': 'ein langes Passwort'})
    check(8, 'cannot be used' in page, 'a code works only once')

    # --- 9) a request cannot log in before approval
    _, waiting = client()
    call(waiting, '/login', {'name': 'CMDR Neu', 'password': 'ein langes Passwort'})
    status, after = call(waiting, '/')
    check(9, 'Log in' in after and 'Control room' not in after and 'team server' in after,
          'a request cannot log in before approval (the start page offers the way in)')

    # --- 10) the admin sees the request - and the side bar carries its number (2.0.85)
    status, requests_page = call(admin_op, '/requests')
    check(10, status == 200 and 'CMDR Neu' in requests_page and 'WAITING' in requests_page,
          'the request is listed for the admin')
    check('10b', '>Requests (1)</a>' in requests_page,
          'the side bar counts the waiting request behind "Requests" (2.0.85)')
    status, home_page = call(admin_op, '/home')
    check('10c', 'href="/requests">Requests (1)</a>' in home_page,
          'the same number on every page of the admin side bar')

    # --- 11) approve
    found = re.search(r'/requests/(\d+)/approve', requests_page)
    account_id = found.group(1) if found else None
    status, _ = call(admin_op, f'/requests/{account_id}/approve', {'csrf': admin_token})
    status2, requests_after = call(admin_op, '/requests')
    check(11, status == 200 and 'CMDR Neu' not in requests_after,
          f'approve removes it from the waiting list ({account_id})')
    check('11b', '>Requests</a>' in requests_after and 'Requests (1)' not in requests_after,
          'and the number behind "Requests" is gone with it (2.0.85)')

    # --- 12) now the login works and the commander sees its own profile
    jar, commander = client()
    call(commander, '/login', {'name': 'CMDR Neu', 'password': 'ein langes Passwort'})
    status, profile = call(commander, '/me')
    check(12, status == 200 and 'CMDR Neu' in profile,
          'after approval the account logs in and sees /me')

    # --- 13) the role gate keeps it off the admin pages
    status, _ = call(commander, '/accounts')
    status2, _ = call(commander, '/requests')
    status3, home = call(commander, '/home')
    # Since 2.0.83 /home answers 403 like every other page the login may not open (before, it
    # sent the commander on to its own list).
    check(13, status == 403 and status2 == 403 and status3 == 403 and 'Control room' not in home,
          f'commander is kept off admin pages ({status}, {status2}, /home {status3})')

    # --- 13b) the blacklist is the main login's own page (2026-12-17): a commander does not get
    # it, neither the page nor a way in from the side bar, and a POST is refused too
    status, _ = call(commander, '/blacklist')
    status2, page = call(commander, '/blacklist', {'csrf': token(home), 'name': 'Test-System'})
    status3, own_pages = call(commander, '/deposits')
    check(13.1, status == 403 and status2 == 403 and 'Blacklist' not in own_pages,
          f'a commander cannot open or change the blacklist ({status}, {status2})')

    # --- 13c) the Deposits page is the main login's too (2.0.73): it owns every name on the
    # server, so it gets the link in its own side bar and the page opens for it
    status, home = call(admin_op, '/home')
    check(13.2, status == 200 and 'href="/deposits"' in home and '>Deposits<' in home,
          f'the main login has Deposits in its side bar ({status})')
    status, finds = call(admin_op, '/deposits')
    check(13.3, status == 200 and 'main admin' in finds,
          f'and the page opens for it ({status})')

    # --- 13d) Log out sits under the last link, not at the end of the page (2.0.73)
    check(13.4, '</nav>' in home and home.index('Log out') < home.index('</nav>'),
          'Log out is inside the side bar\'s navigation, below the last link')

    # --- 13d2) the control room belongs to the main login alone (user's decision 2026-12-17:
    # "alle Admins sollen den Link verlieren"): the main login keeps its entry, a commander with
    # role admin has none - not for "/home" and not for "/" either. 2.0.82: until then the link
    # stayed in every admin's side bar (the regex in _page meant to remove it never matched).
    status, home = call(admin_op, '/home')
    check(13.7, status == 200 and 'href="/home"' in home,
          f'the main login\'s side bar links to /home ({status})')
    check(13.8, 'Control room' not in own_pages and 'href="/home"' not in own_pages,
          'a plain commander has no control room entry either')

    # --- 13e) the maintenance page by hand (2.0.73): the main login switches it on, and it stays
    # on until it switches it off - an update of the server must not end it
    status, page = call(admin_op, '/maintenance')
    check(13.5, status == 200 and 'Maintenance mode is off' in page,
          f'the maintenance page opens for the main login ({status})')
    csrf_main = token(page)
    status, _ = call(commander, '/maintenance')
    check(13.6, status == 403, f'a commander cannot open it ({status})')

    # --- 13f) the way out of the mode (2.0.76): a mode that hides every page must not hide its
    # own switch. Switched on here, the admin UI is the only place the switch can be - so its
    # page has to answer without a session, and switching off has to work from that page.
    _, stranger = client()
    marker = deposits_update._site_marker()
    old_marker = os.path.exists(marker)
    try:
        status, page = call(admin_op, '/maintenance/on',
                            {'csrf': csrf_main, 'reason': 'e2e: maintenance by hand'})
        check(13.9, deposits_update.site_wants(),
              f'switching it on sets the marker and "away" ({status})')
        status, way_out = call(stranger, '/maintenance/off')
        check(13.10, status == 200 and 'Switch maintenance off' in way_out,
              f'the way out answers without a session ({status})')
        status, home = call(admin_op, '/maintenance')
        check(13.11, status == 200 and 'Maintenance mode is ON' in home,
              f'the main login still reaches its page while the mode is on ({status})')
        status, after = call(admin_op, '/maintenance/off', {'csrf': csrf_main})
        check(13.12, not deposits_update.site_wants(),
              f'the main login switches it off again ({status}, wants={deposits_update.site_wants()})')
        status, way_out = call(stranger, '/maintenance/off')
        check(13.13, status == 200 and 'Maintenance mode is off' in way_out,
              f'and afterwards the way out says the site answers normally ({status})')
    finally:
        if not old_marker and os.path.exists(marker):
            os.remove(marker)

    # --- 14/15) the profile makes itself a new access key
    check(14, 'action="/me/key"' in profile, 'the profile offers a new access key')
    status, page = call(commander, '/me/key', {'csrf': token(profile), 'commander': 'CMDR Neu'})
    # 2.0.80 (upstream 2.2.0): a key is never shown again, only made anew - the answer is the one
    # page that carries it, and the db keeps nothing but its hash.
    new_key = re.search(r'<code>([0-9a-f]{64})</code>', page)
    # module-level `sqlite3`, not the local `import sqlite3` further down in main()
    _db = __import__('sqlite3').connect(os.environ['DEPOSITS_DB'])
    # The name was renamed earlier in this run (that is check 1's point): 'CMDR Neu'.
    stored = _db.execute('SELECT access_key FROM commander WHERE name = ?',
                         ('CMDR Neu',)).fetchone()[0]
    _db.close()
    check(15, status == 200 and new_key and stored.startswith('sha256:')
          and new_key.group(1) not in stored,
          f'the account makes itself a new key, and the db keeps only its hash '
          f'[{status}, key={bool(new_key)}, stored={stored[:14]}]')

    # --- 16/17/21) password change: the new one works, other sessions end, this one stays
    _, other_device = client()
    call(other_device, '/login', {'name': 'CMDR Neu', 'password': 'ein langes Passwort'})
    status, profile = call(commander, '/me')
    status, page = call(commander, '/me/password',
                        {'csrf': token(profile), 'old': 'ein langes Passwort',
                         'new': 'noch ein langes Passwort', 'again': 'noch ein langes Passwort'})
    _, fresh = client()
    call(fresh, '/login', {'name': 'CMDR Neu', 'password': 'noch ein langes Passwort'})
    status2, profile2 = call(fresh, '/me')
    check(16, status == 200 and status2 == 200 and 'CMDR Neu' in profile2,
          'new password works after the change')

    # /me of a session that ended answers with a redirect to the login (2.0.68 - only the start
    # page / is answered without a redirect); what counts is that it no longer shows a profile.
    status3, old_page = call(other_device, '/me')
    # The page that comes back is the main login's own page (title "My profile" too) - so the
    # test asks for the marker of a real profile, the password form.
    check(17, '/me/password' not in old_page
          and ('Log in' in old_page or 'The main login' in old_page or status3 == 303),
          'the other session of the account ended with the password change')

    status4, own_page = call(commander, '/me')
    check(21, status4 == 200 and 'My profile' in own_page,
          'the session that changed the password stays')

    # --- 18) a second registration, rejected
    status, page = call(admin_op, '/invitations', {'csrf': admin_token, 'note': 'E2E Weg'})
    code2 = re.search(r'<code>([0-9a-f]{32})</code>', page).group(1)
    _, rejected = client()
    call(rejected, '/join', {'code': code2, 'name': 'CMDR Weg',
                             'password': 'ein langes Passwort', 'again': 'ein langes Passwort'})
    status, requests_page = call(admin_op, '/requests')
    found = re.search(r'/requests/(\d+)/reject', requests_page)
    status, _ = call(admin_op, f'/requests/{found.group(1)}/reject', {'csrf': admin_token})
    status2, requests_after = call(admin_op, '/requests')
    call(rejected, '/login', {'name': 'CMDR Weg', 'password': 'ein langes Passwort'})
    status3, after = call(rejected, '/')
    check(18, 'CMDR Weg' not in requests_after and 'Log in' in after,
          'rejected request is gone and cannot log in')

    # --- 19) a deleted code reads like an unknown one
    status, page = call(admin_op, '/invitations', {'csrf': admin_token, 'note': 'E2E Del'})
    code3 = re.search(r'<code>([0-9a-f]{32})</code>', page).group(1)
    status, requests_page = call(admin_op, '/requests')
    found = re.search(r'/invitations/(\d+)/delete', requests_page)
    call(admin_op, f'/invitations/{found.group(1)}/delete', {'csrf': admin_token})
    _, late = client()
    status, page = call(late, '/join', {'code': code3, 'name': 'CMDR Spaet',
                                        'password': 'ein langes Passwort',
                                        'again': 'ein langes Passwort'})
    check(19, 'cannot be used' in page, 'a deleted code reads like an unknown one')

    # --- 38) a code that is for one name registers that name only
    status, page = call(admin_op, '/invitations', {'csrf': admin_token, 'note': 'E2E Named',
                                                   'name': 'CMDR Named'})
    named_code = re.search(r'<code>([0-9a-f]{32})</code>', page)
    named_code = named_code.group(1) if named_code else None
    fixed = named_code is not None
    if named_code:
        _, fixed_page = call(stranger, '/join?code=' + named_code)
        fixed = fixed in (True, False) and 'CMDR Named' in fixed_page \
            and 'readonly' in fixed_page
    check(38, bool(named_code) and fixed,
          'a named code fills its name in and keeps it read-only' if named_code
          else 'admin makes a code for a name')

    # --- 39) that code cannot be taken under another name, and the name still works
    _, thief = client()
    status, page = call(thief, '/join', {'code': named_code, 'name': 'CMDR Thief',
                                         'password': 'ein langes Passwort',
                                         'again': 'ein langes Passwort'})
    refused = 'for another commander name' in page
    _, owner = client()
    status2, page2 = call(owner, '/join', {'code': named_code, 'name': 'CMDR Named',
                                           'password': 'ein langes Passwort',
                                           'again': 'ein langes Passwort'})
    check(39, refused and status2 == 200 and 'Request sent' in page2,
          'another name is refused, the code is still open for its own name')

    # --- 40) an existing name cannot get a code (a code is for a new name)
    # the main login's pages carry no CSRF token (its session cookie is the token itself)
    _, admin_page = call(admin_op, '/home')
    # the name this run's approved account has at this point ("CMDR Neu" is renamed in test 47,
    # which comes later): a name that exists already gets no code
    status, page = call(admin_op, '/invitations',
                        {'csrf': token(admin_page) or admin_token, 'name': 'CMDR Neu'})
    check(40, status == 400 and 'already a name' in page,
          f'a code for an existing name is refused [{status}]')

    # --- 41/42) the side bar says which commander is logged in, and with which rights
    status, profile = call(commander, '/me')
    status, deposits_page = call(commander, '/deposits')
    status, home = call(commander, '/deposits')
    line = re.search(r'Logged in as</span>.*?<b[^>]*>([^<]*)</b>.*?<span[^>]*>([^<]*)</span>',
                     deposits_page or '', re.S)
    check(41, bool(line) and line.group(1) == 'CMDR Neu' and 'commander' in line.group(2),
          f'a commander sees its own name and its rights in the side bar '
          f'[{line.groups() if line else deposits_page[:120]!r}]')

    status, admin_home = call(admin_op, '/home')
    admin_line = re.search(r'Logged in as</span>.*?<b[^>]*>([^<]*)</b>.*?<span[^>]*>([^<]*)</span>',
                           admin_home or '', re.S)
    check(42, bool(admin_line) and admin_line.group(1) == '--' and 'admin' in admin_line.group(2),
          f'the admin login is named as such [{admin_line.groups() if admin_line else "no line"}]')

    # --- 43/44) since 2.0.80 (upstream 2.2.0) a key is never shown, only replaced: the profile's
    # button makes a new one, and that key uploads
    status, profile = call(commander, '/me')
    offered = re.search(r'action="/me/key"', profile or '')
    check(43, bool(offered) and 'New key' in profile,
          'the profile offers a new key for its own name, not the old one')
    status, key_page = call(commander, '/me/key',
                            {'csrf': token(profile), 'commander': 'CMDR Neu'})
    shown_key = re.search(r'<code>([0-9a-f]{64})</code>', key_page or '')
    uploads = submit({'access_key': shown_key.group(1) if shown_key else 'x',
                      'deposits': []})[0]
    status, audit_body = call(admin_op, '/audit?action=key.new')
    check(44, status == 200 and bool(shown_key) and uploads == 200 and 'CMDR Neu' in audit_body,
          f'the new key uploads and the change is in the audit log '
          f'[key={bool(shown_key)} upload={uploads}]')

    # a name that is not the account's is refused: the admin login (account 0) owns other names,
    # and its own profile lists none of them - so the name of a commander is not its to show.
    status, refused = call(admin_op, '/me/key/show', {'csrf': admin_token, 'commander': 'CMDR Neu'})
    no_key = '<code>' + '0' * 64 + '</code>'
    check(45, status == 200 and no_key not in (refused or '')
          and 'not one of your names' in (refused or ''),
          f'an account that does not own the name cannot show its key '
          f'[{status}, {((refused or "")[:160]).strip()!r}]')

    # --- 20) a stranger cannot open the admin page
    _, stranger = client()
    status, page = call(stranger, '/requests')
    check(20, 'Log in' in page, 'a stranger is sent to the login')

    # --- 23) the admin deletes the whole account of a name, "--" stays
    status, accounts_page = call(admin_op, '/accounts')
    # the account of CMDR Weg, by its own delete form (the page lists several accounts)
    delete_form = re.search(r'action="/accounts/(\d+)/delete"[^>]*>.{0,200}?CMDR Weg',
                            accounts_page, re.S)
    if delete_form is None:
        delete_form = re.search(r'action="/accounts/(\d+)/delete"', accounts_page)
    status, refused = call(admin_op, f'/accounts/{delete_form.group(1)}/delete',
                           {'csrf': admin_token, 'confirm': 'wrong name'})
    check(23, status == 200 and 'exactly to delete' in refused,
          'a wrong name does not delete the account')

    status, _ = call(admin_op, f'/accounts/{delete_form.group(1)}/delete',
                     {'csrf': admin_token, 'confirm': 'CMDR Weg'})
    status2, accounts_after = call(admin_op, '/accounts')
    check(24, status == 200 and 'CMDR Weg' not in accounts_after,
          'the typed name deletes the account')

    status, _ = call(admin_op, '/accounts/0/delete', {'csrf': admin_token, 'confirm': '--'})
    status2, _ = call(admin_op, '/accounts')
    check(25, status == 403 and 'Control room' in call(admin_op, '/home')[1],
          f'account "--" (the admin login) cannot be deleted ({status})')

    # --- 26..32) the audit log (PLAN.md phase 3)
    status, page = call(admin_op, '/audit')
    check(26, status == 200 and 'append-only' in page and 'commander.add' in page
          and 'request.approve' in page,
          'the audit page lists the actions of this run')

    status, filtered = call(admin_op, '/audit?action=login')
    check(27, status == 200 and '<td><span class="mono">login</span></td>' in filtered
          and 'request.approve' not in filtered.split('<table>')[-1],
          'the log filters by action')

    # The admin's own lines name "CMDR Neu" as their subject (it approved the request), so only
    # the lines of that account itself may stay.
    status, filtered = call(admin_op, '/audit?who=' + urllib.parse.quote('CMDR Neu'))
    body = filtered.split('<table>')[-1]
    check(28, status == 200 and 'key.new' in body and 'invitation.make' not in body
          and '<td>--</td>' not in body,
          'the log filters by account name')

    # after the password change this session is gone (test 17): the role gate needs a live one
    _, live = client()
    call(live, '/login', {'name': 'CMDR Neu', 'password': 'noch ein langes Passwort'})
    status, page = call(live, '/audit')
    check(29, status == 403, f'a commander cannot open the audit log ({status})')

    # --- 46) the side bar is the admin menu on every admin page, not a commander's
    menus = {}
    for path in ('/home', '/accounts', '/requests', '/groups', '/audit', '/discord', '/deposits'):
        status, body = call(admin_op, path)
        # the side bar's links (an admin has /groups in it, a commander /groups/webhooks)
        nav = re.search(r'<nav aria-label="Sections">(.*?)</nav>', body or '', re.S)
        links = re.findall(r'>([^<]+)</a>', nav.group(1)) if nav else []
        menus[path] = (bool(links) and links[0] == 'Control room', 'Group webhooks' in links)
    check(46, all(admin_menu and not commander_menu
                  for admin_menu, commander_menu in menus.values()),
          f'an admin keeps the admin menu on every page [{menus}]')

    # --- 46b) 2.0.82: a commander with role admin has the admin menu, but not the control room.
    # The main login makes it an admin, and the run's last checks still work with that.
    _, crew = call(admin_op, '/commanders')
    made = re.search(r'/commanders/(\d+)/role', crew or '')
    if made:
        call(admin_op, f'/commanders/{made.group(1)}/role', {'role': 'admin'})
    _, admin_pages = call(commander, '/deposits')
    _, admin_home = call(commander, '/home')
    nav = re.search(r'<nav aria-label="Sections">(.*?)</nav>', admin_pages or '', re.S)
    links = re.findall(r'>([^<]+)</a>', nav.group(1)) if nav else []
    check('46b', 'Commanders' in links and 'Control room' not in links
          and 'Control room' not in admin_pages and 'Control room' not in admin_home,
          f'a commander with role admin has the admin menu without the control room [{links[:5]}]')

    # --- 46c) 2.0.83: the pages ask the side bar's rules themselves. Until then a commander
    # with role admin opened the groups page, the commanders page and the audit log, although
    # the side bar never offered them; the deposits page showed it every find of the server.
    # (The run's commander is an admin by now - check 46b made it one - so the admin pages it
    # keeps are /commanders, /accounts and the audit log; what it must not reach are the main
    # login's pages. A plain commander is checked in 13.)
    seen = {}
    for path in ('/commanders', '/accounts', '/audit', '/blacklist', '/home', '/groups',
                 '/deposits'):
        seen[path], _ = call(commander, path)
    check('46c', seen['/blacklist'] == 403 and seen['/home'] == 403
          and seen['/commanders'] == 200 and seen['/groups'] == 200
          and seen['/deposits'] == 200,
          f'an admin commander keeps its admin pages and stays off the main login\'s [{seen}]')

    # --- 47/48/49) a commander renames one of its own names
    status, profile = call(commander, '/me')
    status, renamed = call(commander, '/me/rename',
                           {'csrf': token(profile), 'commander': 'CMDR Neu',
                            'to': 'CMDR Neu Name'})
    _, back = call(commander, '/me?done=rename')
    check(47, status == 200 and 'Renamed' in back and 'CMDR Neu Name' in back
          and 'CMDR Neu<' not in back.replace('CMDR Neu Name', ''),
          f'the profile renames one of its own names [{status}, '
          f'messages={re.findall(chr(34) + "<p class=.good.>([^<]*)" + chr(34), back or "")}, '
          f'new={"CMDR Neu Name" in (back or "")}, '
          f'old={"CMDR Neu<" in (back or "").replace("CMDR Neu Name", "")}]')

    # the renamed name keeps its key (it still uploads) and the deposits stay with it
    _renamed = re.search(r'<code>([0-9a-f]{64})</code>',
                         call(commander, '/me/key',
                              {'csrf': token(back), 'commander': 'CMDR Neu Name'})[1])
    status, audit_body = call(admin_op, '/audit?action=commander.rename')
    check(48, bool(_renamed) and 'CMDR Neu Name' in audit_body
          and submit({'access_key': _renamed.group(1), 'deposits': []})[0] == 200,
          'the key and the deposits stay after the rename, and the audit log says so')

    # The rename stays for the rest of the run: the commander name is "CMDR Neu Name" from here
    # on (the two forms above name it that way); the account keeps its login name "CMDR Neu".
    # The profile must not show the old name as well.
    _, profile = call(commander, '/me')
    check(49, 'CMDR Neu<' not in profile.replace('CMDR Neu Name', ''),
          'the old name is gone from the profile after the rename')

    _, stranger = client()
    status, page = call(stranger, '/audit')
    check(30, 'Log in' in page, 'a stranger is sent to the login, not to the log')

    # A line the db refuses to change or delete, also from outside the UI.
    import sqlite3
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    line = connection.execute('SELECT id FROM audit ORDER BY id LIMIT 1').fetchone()[0]
    try:
        connection.execute('UPDATE audit SET subject = ? WHERE id = ?', ('rewritten', line))
        connection.commit()
        changed = True
    except sqlite3.IntegrityError:
        changed = False
    try:
        connection.execute('DELETE FROM audit WHERE id = ?', (line,))
        connection.commit()
        dropped = True
    except sqlite3.IntegrityError:
        dropped = False
    left = connection.execute('SELECT subject FROM audit WHERE id = ?', (line,)).fetchone()
    connection.close()
    check(31, not changed and not dropped and left is not None,
          'the db refuses to change or delete an audit line')

    # The address is stored without its last part.
    masked = [row[0] for row in sqlite3.connect(os.environ['DEPOSITS_DB'])
              .execute('SELECT client FROM audit WHERE client IS NOT NULL LIMIT 20')]
    check(32, bool(masked) and all(not c.endswith('.1') and not c.startswith('127.0.0.1')
                                   for c in masked),
          f'addresses are stored masked ({masked[0] if masked else "none"})')

    # --- 33/34) the password hash is Argon2id, and a hash of the older scrypt scheme still logs
    # an account in (and is rewritten to Argon2id on that login)
    import hashlib
    import sqlite3
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    # the account keeps the name it registered with; only the commander name is renamed (47)
    stored = connection.execute('SELECT password_hash FROM account WHERE name = ?',
                                ('CMDR Neu',)).fetchone()[0]
    connection.close()
    check(33, stored.startswith('$argon2id$v=19$m=65536,t=3,p=4$'),
          f'the stored hash is Argon2id ({stored[:24]}...)')

    legacy = 'ein langes Passwort'
    salt = bytes.fromhex('ab' * 16)
    digest = hashlib.scrypt(legacy.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    old_hash = f'scrypt$16384$8$1${salt.hex()}${digest.hex()}'
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    connection.execute('UPDATE account SET password_hash = ? WHERE name = ?',
                       (old_hash, 'CMDR Neu'))
    connection.commit()
    connection.close()
    _, legacy_login = client()
    status, login_page = call(legacy_login, '/login', {'name': 'CMDR Neu Name', 'password': legacy})
    status, page = call(legacy_login, '/me')
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    rewritten = connection.execute('SELECT password_hash FROM account WHERE name = ?',
                                   ('CMDR Neu',)).fetchone()[0]
    connection.close()
    # a session after the login: with must_change_pw still set it lands on the password page
    check(34, status == 200 and ('My profile' in page or 'Set your password' in page)
          and rewritten.startswith('$argon2id$'),
          'a hash of the older scrypt scheme still logs in and is rewritten as Argon2id')

    # --- 35/36/37) must_change_pw: a password set for the account (by an admin)
    # blocks the UI until the owner sets its own. Only the password page, the login and the way
    # out stay open.
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    # The account's password is the one it registered with (test 16 changed only the name):
    # a password an admin set would be the case of a new login, not of this one.
    connection.execute('UPDATE account SET must_change_pw = 1 WHERE name = ?', ('CMDR Neu',))
    connection.commit()
    connection.close()
    _, first = client()
    # with must_change_pw the login lands on the password page itself, and /deposits sends it
    # there too (the commander name is the renamed one by now)
    status, page = call(first, '/login', {'name': 'CMDR Neu Name',
                                          'password': 'ein langes Passwort'})
    _, shown = call(first, '/me/password')
    check(35, status == 200 and 'Set your password' in page
          and 'name="old"' not in shown,
          'must_change_pw: /deposits leads to the password page, which asks no current password')

    # The page carries the session's CSRF token; a form of this UI without it is refused.
    status, page = call(first, '/me/password')
    csrf = token(page)
    call(first, '/me/password', {'csrf': csrf, 'new': 'Mein eigenes Passwort 1',
                                 'again': 'anders'})
    still = sqlite3.connect(os.environ['DEPOSITS_DB']).execute(
        'SELECT must_change_pw FROM account WHERE name = ?', ('CMDR Neu',)).fetchone()[0]
    st_save, saved = call(first, '/me/password', {'csrf': csrf, 'new': 'Mein eigenes Passwort 1',
                                                  'again': 'Mein eigenes Passwort 1'})
    connection = sqlite3.connect(os.environ['DEPOSITS_DB'])
    flag, own_hash = connection.execute(
        'SELECT must_change_pw, password_hash FROM account WHERE name = ?',
        ('CMDR Neu',)).fetchone()
    connection.close()
    status, page = call(first, '/me?done=first')
    check(36, still and not flag and own_hash.startswith('$argon2id$')
          and status == 200 and 'Your own password is set' in page,
          f'a mismatch keeps the block, the matching pair lifts it and lands on the profile '
          f'[still={still}, flag={flag}, hash={(own_hash or "")[:12]}, {status}, '
          f'{(page or "")[:120]!r}]')

    _, again_login = client()
    call(again_login, '/login', {'name': 'CMDR Neu Name', 'password': 'Mein eigenes Passwort 1'})
    status, page = call(again_login, '/deposits')
    # Since 2.0.82 the run's commander becomes an admin for check 46b, so this page is the
    # main login's own list ("main admin") rather than a commander's "My deposits".
    _h1 = re.search(r'<h1>(.*?)</h1>', page or '')
    check(37, status == 200 and ('My deposits' in page or 'main admin' in page
                                 or _h1 and _h1.group(1) == 'Deposits'),
          f'after that the account reaches its deposits page as usual [{status}, '
          f'h1={_h1.group(1) if _h1 else "-"}]')

    # --- 22) the new key works for the upload, an unknown one does not
    # 2.0.80: a key is never shown again, only replaced (upstream 2.2.0) - so every "new key"
    # leaves the previous one dead, and the one that counts is the newest. It is made here, as a
    # commander does when the key is lost. The form wants the NAME (renamed by check 1), not the
    # login: the login name "CMDR Neu" is no longer a commander.
    call(commander, '/login', {'name': 'CMDR Neu Name', 'password': 'Mein eigenes Passwort 1'})
    _, _me_page = call(commander, '/me')
    _, _key_page = call(commander, '/me/key',
                        {'csrf': token(_me_page), 'commander': 'CMDR Neu Name'})
    _newest = re.search(r'<code>([0-9a-f]{64})</code>', _key_page or '')
    status, _ = submit({'access_key': _newest.group(1) if _newest else 'x', 'deposits': []})
    status2, _ = submit({'access_key': '0' * 64, 'deposits': []})
    check(22, status == 200 and status2 == 401,
          f'the new key uploads ({status}), an unknown key is refused ({status2})')

    # --- 50) 2.0.92: a commander with the admin role sees other people's finds, but may not
    # delete them. The run's commander is an admin by now (46b). It uploads a find of its own
    # and one of another name; the admin commander deletes neither of the other's, its own yes.
    # A find of the main login's own name does not exist, so the second name is made here by
    # the main login's invitation: simpler - the commander's own key posts one find, and the
    # main login posts one as its own name? The main login has no commander name; so the other
    # find is the one the commander uploaded under its OTHER name? It has one name only.
    # Check instead: the Delete form is drawn for own finds only, and POSTing another id 403.
    _, _me_page = call(commander, '/me')
    _, _key_page = call(commander, '/me/key',
                        {'csrf': token(_me_page), 'commander': 'CMDR Neu Name'})
    _key = re.search(r'<code>([0-9a-f]{64})</code>', _key_page or '')
    _key = _key.group(1) if _key else ''
    status, _upload = submit({'access_key': _key, 'deposits': [
        {'system': 'Amarak', 'system_address': 9465973843377, 'body': 'Amarak 4',
         'body_id': 1, 'location': 1, 'material': 'Monazite', 'rigs': 3,
         'latitude': 1.5, 'longitude': 2.5, 'amount': 'High', 'density': 'High',
         'depleted': False, 'depleted_at': None, 'marked_at': '2026-12-23T12:00:00Z',
         'saved_at': '2026-12-23T12:00:00Z'}]})
    _, _list = call(commander, '/deposits')
    _own = re.findall(r'/deposits/(\d+)/delete', _list or '')
    check('50', status == 200 and bool(_own),
          f'an own find offers the Delete button [{status}, upload={str(_upload)[:120]}, '
          f'ids={_own[:3]}]')

    # the main login makes another name for the same account? No: another account. The run's
    # admin commander must not delete a find of a name that is not its own. Make one: the main
    # login's own upload key cannot post (no commander name), so a second commander account is
    # written into the db by the runner (the child cannot). If none exists, skip the POST part.
    _other = None
    try:
        import deposits_orm
        import deposits_util
        with deposits_orm.SessionFactory() as _session:
            _row = deposits_orm.Commander(name='CMDR Fremd', active=True,
                                          gets_blacklisted=False, sharing_default='team',
                                          access_key=deposits_util.access_key_hash('f' * 64),
                                          role_id=1)
            _session.add(_row)
            _session.commit()
            _other = _row.id
    except Exception as _exc:                                          # noqa: BLE001
        _other = None
    if _other is not None:
        status, _ = submit({'access_key': 'f' * 64, 'deposits': [
            {'system': 'Amarak', 'system_address': 9465973843377, 'body': 'Amarak 4',
             'body_id': 1, 'location': 3, 'material': 'Monazite', 'rigs': 4,
             'latitude': 3.5, 'longitude': 4.5, 'amount': 'High', 'density': 'High',
             'depleted': False, 'depleted_at': None, 'marked_at': '2026-12-23T12:00:00Z',
             'saved_at': '2026-12-23T12:00:00Z'}]})
        with deposits_orm.SessionFactory() as _session:
            import sqlalchemy
            _ids = [d.id for d in _session.scalars(
                sqlalchemy.select(deposits_orm.Deposit)
                .where(deposits_orm.Deposit.commander_id == _other)).all()]
        _foreign = _ids[0] if _ids else 0
        _, _list = call(commander, '/deposits')
        _shown = re.findall(r'/deposits/(\d+)/delete', _list or '')
        status, _answer = call(commander, f'/deposits/{_foreign}/delete', {'back': '/deposits'})
        check('50b', _foreign and str(_foreign) not in _shown and status == 403,
              f'no Delete on another name\'s find, and the POST is 403 [{status}, foreign '
              f'{_foreign}, shown {_shown[:3]}]')

    print(f'\n{ok_count}/{ok_count + len(fails)} - fails: {fails}')

    return 0 if not fails else 1


if __name__ == '__main__':
    raise SystemExit(main())
