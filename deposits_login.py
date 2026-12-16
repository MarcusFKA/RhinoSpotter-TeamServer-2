"""Login of the admin UI: password, authenticator code (TOTP, RFC 6238), sessions, guess limits.

Main login: ADMIN_PASSWORD and ADMIN_TOTP in .env. Further admins: commanders with role admin,
each with a password of their own and, when they want it, an authenticator key (table admin_login),
set up through a one-time link.
Sessions are in the db (table admin_session) and outlive a restart; wrong logins are in memory.
ADMIN_PROXY names the https proxy whose X-Forwarded-For / X-Forwarded-Proto are believed; without
it a request that came through a proxy is refused.
"""
import base64
import binascii
import collections
import datetime
import hashlib
import hmac
import ipaddress
import logging
import secrets
import struct
import threading
import time
import urllib.parse

import sqlalchemy as sa

import deposits_config
import deposits_auth
import deposits_orm
import deposits_util

PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
TOTP_KEY = deposits_config.get('ADMIN_TOTP', '').replace(' ', '').upper()
PROXY = deposits_config.get('ADMIN_PROXY', '').replace(' ', '')

# Characters.
MIN_PASSWORD = 12
MAX_PASSWORD = 200

# A one-time link works this long.
INVITE_H = 24

# 16 MB and about 50 ms a try.
SCRYPT = {'n': 2 ** 14, 'r': 8, 'p': 1}

# salt:hash no password has: an unknown name costs one scrypt, as a known one.
NOBODY = f'{"00" * 16}:{"00" * 64}'

# Bytes of the authenticator key; RFC 4226 asks for 16 or more.
TOTP_BYTES = 20
MIN_TOTP_BYTES = 16
TOTP_STEP_S = 30

# Wrong logins within FAIL_WINDOW_S: per address, and of all addresses together; then 429.
FAILS_ALLOWED = 10
FAILS_TOTAL = 100
FAIL_WINDOW_S = 600

# A login lasts this long.
SESSION_S = 24 * 3600

COOKIE = 'rs_admin'

# Between password and code: this cookie, for so long.
CODE_COOKIE = 'rs_admin_code'
CODE_S = 300
FORWARDED = ('x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'forwarded')

logger = logging.getLogger('deposits_server')

_lock = threading.Lock()

# (monotonic time, address) of wrong logins, oldest first; at most FAILS_TOTAL + FAILS_ALLOWED.
_fails = collections.deque()

# sha256 of CODE_COOKIE -> (start, monotonic; name; AdminSession.opened_with): right password, code
# still to come.
_pending = {}

# Authenticator key -> 30 s step of its last accepted code: a code logs in once.
_used_steps = {}

# Reasons of proxy_error already in the log; each once per start.
_told = set()


class Refused(Exception):
    """(message for the page, HTTP status)."""


def _totp_bytes(text):
    """A base32 key as bytes. Raises ValueError when it is not base32 or too short."""
    try:
        key = base64.b32decode(text + '=' * (-len(text) % 8))
    except binascii.Error as exc:
        raise ValueError('not a base32 key') from exc

    if len(key) < MIN_TOTP_BYTES:
        raise ValueError(f'under {MIN_TOTP_BYTES} bytes')

    return key


def settings_error():
    """What keeps the admin UI off, naming the key in .env; '' when the settings are fine.
    Details: docs/code.md#deposits_login
    """
    if len(PASSWORD) < MIN_PASSWORD:
        return f'ADMIN_PASSWORD in .env needs {MIN_PASSWORD} characters or more'

    if TOTP_KEY:
        try:
            _totp_bytes(TOTP_KEY)
        except ValueError as exc:
            return f'ADMIN_TOTP in .env: {exc}; make one with "deposits_cli.py totp"'

    if not PROXY:
        return ''

    for part in PROXY.split(','):
        try:
            network = ipaddress.ip_network(part)
        except ValueError:
            return f'ADMIN_PROXY={PROXY}: not an address or a list of addresses'

        if network.prefixlen == 0:
            return f'ADMIN_PROXY={PROXY}: trusts every address'

    if not TOTP_KEY:
        return 'ADMIN_PROXY needs ADMIN_TOTP; make one with "deposits_cli.py totp"'

    return ''


def totp_uri(key, name):
    """otpauth:// address of `key` for an authenticator app, listed there as `name`."""
    return f'otpauth://totp/{urllib.parse.quote(name, safe="")}?secret={key}&issuer=RhinoSpotter'


def new_totp():
    """New base32 key."""
    return base64.b32encode(secrets.token_bytes(TOTP_BYTES)).decode('ascii')


def _code_step(text, code):
    """The 30 s step `code` of key `text` belongs to (now, one before or after), None when
    wrong or used."""
    code = code.replace(' ', '')
    key = _totp_bytes(text)
    used = _used_steps.get(text, 0)
    now = int(time.time()) // TOTP_STEP_S

    for step in (now - 1, now, now + 1):
        digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
        offset = digest[-1] & 15
        number = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7fffffff
        right = f'{number % 1_000_000:06d}'

        if step > used and secrets.compare_digest(code.encode(), right.encode()):
            return step

    return None


def _loopback(request):
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False


def address(request):
    """The visitor's address for the guess limit and the log: IPv4, or the /64 of an IPv6
    address (one connection has a whole /64); '?' when unknown."""
    try:
        ip = ipaddress.ip_address(request.client.host)
    except (AttributeError, ValueError):
        return '?'

    if ip.version == 4:
        return str(ip)

    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)

    return str(ipaddress.ip_network((ip, 64), strict=False))


def proxy_error(request):
    """Why a request is refused for how it came here, '' when it may go on; logged once each.
    Details: docs/code.md#deposits_login
    """
    error = _proxy_error(request)
    if error and error not in _told:
        _told.add(error)
        logger.warning(f'admin: request from {address(request)} refused: {error}')

    return error


def _proxy_error(request):
    forwarded = [name for name in FORWARDED if name in request.headers]

    if not PROXY:
        return 'Came through a proxy: set ADMIN_PROXY in .env, see README.md.' if forwarded else ''

    if forwarded and 'x-forwarded-for' not in forwarded:
        return 'The proxy does not send X-Forwarded-For, see README.md.'

    # An SSH tunnel is plain http from this machine, without proxy headers.
    if request.url.scheme != 'https' and (forwarded or not _loopback(request)):
        return 'Only over https.'

    return ''


def _sha(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass'))


def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def hash_password(password, salt=None):
    """'salt:hash', hex, scrypt."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8', 'surrogatepass'), salt=salt, **SCRYPT)

    return f'{salt.hex()}:{digest.hex()}'


def _is_admin(commander):
    return commander.active and commander.deleted_time is None and commander.role.name == 'admin'


def _approved(commander):
    """Whether the account behind `commander` was let in: a registration waits on /requests
    until an admin approves it. A name without an account counts as approved."""
    if commander.account_id is None:
        return True

    with deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, commander.account_id)

    return account is not None and account.approved_time is not None


def _live(commander):
    """Whether a commander may log in here: an approved, active name."""
    return (commander is not None and commander.active and commander.deleted_time is None
            and _approved(commander))


def has_named():
    """Whether more than the main login exists, so the login page asks for a name."""
    # Every approved, active name can log in here, so the page has to ask which one.
    statement = sa.select(deposits_orm.Commander)
    with deposits_orm.SessionFactory() as session:
        names = [c for c in session.scalars(statement) if _live(c)]

    return len(names) > 0


def _named(name):
    """The commander `name` when it may log in here, else None."""
    statement = sa.select(deposits_orm.Commander).where(deposits_orm.Commander.name == name)
    with deposits_orm.SessionFactory() as session:
        commander = session.scalars(statement).one_or_none()

    return commander if _live(commander) else None


def _password_ok(commander, name, password):
    """`password` is the main one (`name` empty), or that of `commander`'s account."""
    if not name:
        return secrets.compare_digest(password.encode('utf-8', 'surrogatepass'), PASSWORD.encode())

    if commander is None:
        hash_password(password[:MAX_PASSWORD + 1])      # same work as a real check
        return False

    stored = _account_hash(commander)
    if not stored:
        hash_password(password[:MAX_PASSWORD + 1])
        return False

    if not deposits_auth.verify_password(stored, password):
        return False

    # A hash of an older scheme (the scrypt one of 2.0.x) is rewritten as Argon2id: the login is
    # the only moment the password is there to hash.
    if not deposits_auth.needs_rehash(stored):
        return True

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, commander.account_id)
        if account is not None:
            account.password_hash = deposits_auth.hash_password(password)
            session.commit()

    return True


def _account_hash(commander):
    """The stored password hash of the account behind `commander` ('' when none)."""
    with deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, commander.account_id)

    return (account.password_hash or '') if account is not None else ''


# The main login's two-step secret, kept in the `setting` table (it has no account row).
MAIN_TOTP = 'main_totp_secret'
MAIN_TOTP_LAST = 'main_totp_last'


def main_totp(session):
    """The main login's two-step secret ('' when off), from the `setting` table."""
    row = session.get(deposits_orm.Setting, MAIN_TOTP)

    return (row.value or '') if row is not None else ''


def set_main_totp(session, secret, last=None):
    """Store (or with secret '' remove) the main login's two-step secret."""
    for name, value in ((MAIN_TOTP, secret), (MAIN_TOTP_LAST, last)):
        row = session.get(deposits_orm.Setting, name)
        if not value:
            if row is not None:
                session.delete(row)
            continue
        if row is None:
            session.add(deposits_orm.Setting(name=name, value=str(value)))
        else:
            row.value = str(value)


def _totp_secret(commander):
    """The two-step secret of `commander`'s account ('' when off). For the main login
    (`commander` None) it is the server's own, from the `setting` table."""
    if commander is None:
        with deposits_orm.SessionFactory() as session:
            return main_totp(session)

    with deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, commander.account_id)

    return (account.totp_secret or '') if account is not None else ''


def _opened_with(commander, token):
    """What a login was opened with: the account's password hash, or the main password. Another
    password ends the session. Keyed with the cookie `token`, which the db does not hold."""
    password = _account_hash(commander) if commander is not None else PASSWORD

    return hmac.new(token.encode(), password.encode('utf-8', 'surrogatepass'),
                    hashlib.sha256).hexdigest()


def _open(commander):
    """New session for `commander` (None: main login) -> its token. Takes WRITE_LOCK."""
    token = secrets.token_urlsafe(32)
    now = _now()
    account_id = commander.account_id if commander is not None else deposits_orm.ACCOUNT_SYSTEM[0]
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        session.execute(sa.delete(deposits_orm.Session)
                        .where(deposits_orm.Session.seen_time < now - datetime.timedelta(seconds=SESSION_S)))
        session.add(deposits_orm.Session(token_hash=_sha(token).hexdigest(), account_id=account_id,
                                         csrf_hash=_sha(token).hexdigest(),
                                         commander_id=commander.id if commander else None,
                                         created_time=now, seen_time=now))
        # The log says who came in (the audit's own line, also for the main login).
        deposits_util.audit(session, 'login', account_id=account_id,
                            actor=commander.name if commander is not None
                            else deposits_orm.ACCOUNT_SYSTEM[1],
                            subject=commander.name if commander is not None else None,
                            now=now)
        session.commit()

    return token


def _close(key):
    """Remove the session with `token` `key`. Takes WRITE_LOCK."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        session.execute(sa.delete(deposits_orm.Session)
                        .where(deposits_orm.Session.token_hash == key))
        session.commit()


def _check_limit(request):
    """Raises Refused 429 over the guess limits; caller holds _lock."""
    now = time.monotonic()
    while _fails and now - _fails[0][0] > FAIL_WINDOW_S:
        _fails.popleft()

    visitor = address(request)
    wrong = sum(1 for _, who in _fails if who == visitor)

    # The SSH tunnel stays open while strangers use up the limit for all addresses.
    full = len(_fails) >= FAILS_TOTAL and not _loopback(request)
    if wrong >= FAILS_ALLOWED or full:
        raise Refused('Too many wrong logins: wait 10 minutes.', 429)


def _count_wrong(request, what):
    """One more wrong try, with its log lines; caller holds _lock."""
    visitor = address(request)
    _fails.append((time.monotonic(), visitor))
    wrong = sum(1 for _, who in _fails if who == visitor)

    logger.warning(f'admin: {what} from {visitor}, {wrong} in 10 min')
    if wrong == FAILS_ALLOWED:
        logger.warning(f'admin: logins from {visitor} refused for 10 min')
    if len(_fails) == FAILS_TOTAL:
        logger.warning(f'admin: {FAILS_TOTAL} wrong logins in 10 min, new logins refused')


def _let_in(request, login):
    who = f' {login.name!r}' if login else ''
    logger.info(f'admin{who}: login from {address(request)}')

    return _open(login)


def log_in(request, name, password):
    """First page: (COOKIE, session token), or (CODE_COOKIE, token for enter_code) when this login
    has an authenticator key. `name`: commander with an admin login, '' for the main login.
    Raises Refused.
    Details: docs/code.md#deposits_login
    """
    # The admin login's own name ("--") means the same as an empty name.
    name = name.strip()
    if name == deposits_orm.ACCOUNT_SYSTEM[1]:
        name = ''
    login = _named(name) if name else None

    with _lock:
        _check_limit(request)

        # scrypt under _lock: several at once take 16 MB each.
        if not _password_ok(login, name, password):
            _count_wrong(request, 'wrong login')
            raise Refused('Wrong name or password.' if name else 'Wrong password.', 401)

    secret = _totp_secret(login)
    if not secret:
        return COOKIE, _let_in(request, login)

    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for old, (start, _, _) in list(_pending.items()):
            if now - start > CODE_S:
                del _pending[old]
        _pending[_sha(token).digest()] = (now, name, _opened_with(login, token))

    return CODE_COOKIE, token


def enter_code(request, code):
    """Second page: session token; None when the password is to be entered again (over CODE_S ago,
    or changed since). Raises Refused."""
    token = request.cookies.get(CODE_COOKIE, '')
    pending = _sha(token).digest()

    with _lock:
        start, name, opened_with = _pending.get(pending, (0, '', ''))

    login = _named(name) if name else None
    late = time.monotonic() - start > CODE_S
    if late or (name and login is None) or opened_with != _opened_with(login, token):
        return None

    key = _totp_secret(login)

    with _lock:
        _check_limit(request)
        step = _code_step(key, code)
        if step is None:
            _count_wrong(request, 'right password, wrong code')
            raise Refused('Wrong code, or used already: wait for the next one.', 401)

        _used_steps[key] = step
        _pending.pop(pending, None)

    return _let_in(request, login)


def logged_in(request):
    """Who sends the request: '' main login, a commander's name, None without a live session.
    Asks the db each time: disable (also by deposits_cli.py), delete, make user and a new key
    end a session at its next request."""
    token = request.cookies.get(COOKIE, '')
    key = _sha(token).hexdigest()
    now = _now()

    with deposits_orm.SessionFactory() as db:
        row = db.scalar(sa.select(deposits_orm.Session)
                        .where(deposits_orm.Session.token_hash == key))
        if row is None or row.seen_time is None:
            return None

        if row.seen_time < now - datetime.timedelta(seconds=SESSION_S):
            db.delete(row)
            db.commit()
            return None

        row.seen_time = now
        if row.commander_id is None:
            if row.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
                db.delete(row)
                db.commit()
                return None
            db.commit()
            return ''

        commander = db.get(deposits_orm.Commander, row.commander_id)
        if not _live(commander) or commander.account_id != row.account_id:
            db.delete(row)
            db.commit()
            return None

        db.commit()
        return commander.name


def log_out(request):
    """End the session of this request."""
    _close(_sha(request.cookies.get(COOKIE, '')).hexdigest())
    logger.info(f'admin: logout from {address(request)}')


def account_by_token(token):
    """The Account of a session token just made (the cookie is not in the request yet), or None."""
    if not token:
        return None

    with deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Session)
                             .where(deposits_orm.Session.token_hash == _sha(token).hexdigest()))
        if row is None or row.account_id is None:
            return None

        return session.get(deposits_orm.Account, row.account_id)


def account_of(request):
    """The Account of the session that sends the request, or None (no session, or the main
    login). Opens its own db session: the caller reads it after the session closed."""
    token = request.cookies.get(COOKIE, '')
    if not token:
        return None

    with deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Session)
                             .where(deposits_orm.Session.token_hash == _sha(token).hexdigest()))
        if row is None or row.commander_id is None:
            return None

        account = session.get(deposits_orm.Account, row.account_id)

    return account


def commander_of_by_name(name):
    """The Commander row of `name`, or None: for the side bar's rights line."""
    if not name:
        return None

    with deposits_orm.SessionFactory() as session:
        return session.scalar(sa.select(deposits_orm.Commander)
                              .where(deposits_orm.Commander.name == name))


def commander_of(request):
    """The id of the Commander the session sends the request with, or None (this is what the
    group tables hold: `group_member.commander_id` - never the account's id)."""
    token = request.cookies.get(COOKIE, '')
    if not token:
        return None

    with deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Session)
                             .where(deposits_orm.Session.token_hash == _sha(token).hexdigest()))
        if row is None or row.commander_id is None:
            return None

        return session.get(deposits_orm.Commander, row.commander_id).id


def csrf_of(request):
    """The CSRF token of the session that sends the request ('' without a session)."""
    token = request.cookies.get(COOKIE, '')
    if not token:
        return ''

    with deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Session)
                             .where(deposits_orm.Session.token_hash == _sha(token).hexdigest()))
        if row is None:
            return ''

        return token if row.csrf_hash else ''


def csrf_ok(request, sent):
    """Whether `sent` is the CSRF token of this request's session (the session cookie carries the
    token itself; the session row must exist and have one)."""
    token = request.cookies.get(COOKIE, '')
    if not token or not sent:
        return False

    with deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Session)
                             .where(deposits_orm.Session.token_hash == _sha(token).hexdigest()))
        if row is None or not row.csrf_hash:
            return False

    return secrets.compare_digest(token, sent)


def end_other_sessions(request, account_id, keep=None):
    """End every session of `account_id` except the one that sends the request (a password
    change ends the others). Takes WRITE_LOCK."""
    keep = keep or _sha(request.cookies.get(COOKIE, '')).hexdigest()

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        rows = session.scalars(sa.select(deposits_orm.Session)
                               .where(deposits_orm.Session.account_id == account_id)).all()
        for row in rows:
            if row.token_hash != keep:
                session.delete(row)
        session.commit()
