"""Login, sessions and CSRF for the team server (PLAN.md phase 1, first step).

One password per account (`account.password_hash`), one session per browser
(`session` table), one CSRF token per session. Nothing here knows about a request:
the admin UI (deposits_admin.py) calls it, and so will the registration and the
Discord login of the next steps.

    import deposits_auth
    deposits_auth.hash_password('correct horse battery staple')   # at account creation
    deposits_auth.login(session, account, client_ip)              # -> (token, csrf)
    deposits_auth.current(session, cookie_token)                  # -> Session or None
    deposits_auth.logout(session, cookie_token)

Password hashing: Argon2id (PLAN.md "Technische Leitplanken") through argon2-cffi, with its
RFC 9106 defaults (m=64 MiB, t=3, p=4) - about 0.15 s to hash and 0.28 s to check here.
Stored in the package's own format "$argon2id$v=19$m=...,t=...,p=...$salt$hash". A hash of
the older scrypt scheme ("scrypt$n$r$p$salt$hash") still verifies, and the next successful
login rewrites it as Argon2id (needs_rehash).

Session rules (PLAN.md "Technische Leitplanken"):
  cookie  HttpOnly, SameSite=Lax, Secure when SESSION_SECURE is set (https in front),
          name SESSION_COOKIE, value = 32 random bytes hex
  idle    SESSION_IDLE_MINUTES without a request (default 60) ends the session
  absolute SESSION_ABSOLUTE_HOURS from login (default 12) ends it too
  csrf    a token per session, compared with hmac.compare_digest on every POST
  only the token's SHA-256 is stored, so a stolen db has no live sessions

Details: docs/code.md#deposits_auth
"""
import base64
import datetime
import hashlib
import hmac
import secrets

import argon2.exceptions
import sqlalchemy as sa
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

import deposits_config
import deposits_orm
import deposits_util

SESSION_COOKIE = 'rhino_session'

# scrypt cost of the scheme before Argon2id: still checked, never written any more.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_BYTES = 32
SALT_BYTES = 16

# Argon2id with the RFC 9106 recommended defaults (the package's own default): 64 MiB, 3 passes,
# 4 lanes, 32-byte hash, 16-byte salt. Memory per login, so it is not raised further here.
HASHER = PasswordHasher(type=Type.ID)

# PLAN.md: 12 characters for a commander, 16 for an admin.
MIN_PASSWORD = 12
MIN_ADMIN_PASSWORD = 16

SESSION_IDLE_MINUTES = int(deposits_config.get('SESSION_IDLE_MINUTES', 60))
SESSION_ABSOLUTE_HOURS = int(deposits_config.get('SESSION_ABSOLUTE_HOURS', 12))
SESSION_SECURE = deposits_config.get('SESSION_SECURE', '').lower() in ('1', 'true', 'yes')


## passwords ###

def hash_password(password):
    """The stored form of `password`: Argon2id, '$argon2id$v=19$m=...,t=...,p=...$salt$hash'."""
    return HASHER.hash(password)


def _verify_scrypt(stored, password):
    """A hash of the scheme before Argon2id ('scrypt$n$r$p$salt_hex$hash_hex'), or False."""
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split('$')
        if scheme != 'scrypt':
            return False

        digest = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(salt_hex),
                                n=int(n), r=int(r), p=int(p), dklen=len(hash_hex) // 2)
    except (ValueError, TypeError):
        return False

    return hmac.compare_digest(digest.hex(), hash_hex)


def verify_password(stored, password):
    """Whether `password` matches a stored hash; False for an empty or foreign hash, and for a
    password of a type that cannot be encoded. Accepts the older scrypt scheme too, so a hash
    made before Argon2id still logs its account in (and is rewritten, see needs_rehash)."""
    if not stored or not isinstance(password, str):
        return False

    if not stored.startswith('$'):
        return _verify_scrypt(stored, password)

    try:
        return HASHER.verify(stored, password)
    except (InvalidHashError, VerificationError, ValueError, TypeError):
        return False


def needs_rehash(stored):
    """True when the hash is not Argon2id with today's settings (rewritten on the next login)."""
    if not stored or not isinstance(stored, str) or not stored.startswith('$argon2id$'):
        return True

    try:
        return HASHER.check_needs_rehash(stored)
    except (InvalidHashError, ValueError, TypeError):
        return True


def random_password(length=14):
    """A password an admin hands over once: letters, digits and a few signs that survive being
    read out loud. Every class at least once, so password_problem() accepts it."""
    letters = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ'
    digits = '23456789'
    signs = '!$%*+?'
    alphabet = letters + digits + signs
    pool = ([secrets.choice(letters) for _ in range(length - 3)]
            + [secrets.choice(digits), secrets.choice(signs), secrets.choice(alphabet)])
    secrets.SystemRandom().shuffle(pool)

    return ''.join(pool)


def password_problem(password, admin=False):
    """Why `password` cannot be used (a sentence for the user), or None.
    Length counts characters; spaces inside are allowed (a passphrase)."""
    if not isinstance(password, str) or len(password) < (MIN_ADMIN_PASSWORD if admin
                                                         else MIN_PASSWORD):
        need = MIN_ADMIN_PASSWORD if admin else MIN_PASSWORD

        return f'The password needs {need} characters or more.'

    if password.strip() != password:
        return 'The password must not start or end with a space.'

    if len(set(password)) < 4:
        return 'The password is too uniform: use more different characters.'

    return None


## sessions ###

def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _expired(row, now):
    """True when the session's idle or absolute limit has passed."""
    idle = datetime.timedelta(minutes=SESSION_IDLE_MINUTES)
    absolute = datetime.timedelta(hours=SESSION_ABSOLUTE_HOURS)

    return row.seen_time + idle < now or row.created_time + absolute < now


def login(session, account, client=None):
    """A new session for `account` -> (cookie token, csrf token).
    `client`: the request's address, stored shortened (last part of an IPv4 dropped)."""
    now = _now()
    token = secrets.token_hex(32)
    csrf = secrets.token_hex(32)
    # The account's main commander name: the session carries it, so a login is a commander for
    # the guard (`logged_in`) and the upload API, not only a row in the accounts table.
    main = session.scalar(sa.select(deposits_orm.Commander.id)
                          .where(deposits_orm.Commander.account_id == account.id,
                                 deposits_orm.Commander.is_main.is_(True)))
    row = deposits_orm.Session(token_hash=_token_hash(token), account_id=account.id,
                               commander_id=main, csrf_hash=_token_hash(csrf),
                               created_time=now, seen_time=now, client=short_client(client))
    # The two dates the Deposits page reads as "new" (2.0.77): the login before this one, and
    # this one - `last_login` is the moment it replaced.
    account.login_before = account.last_login
    account.last_login = now
    session.add(row)
    session.flush()
    deposits_util.audit(session, 'login', account_id=account.id, actor=account.name,
                        subject=account.name, client=client, now=now)

    return token, csrf


def log_out(session, row, now=None, client=None):
    """The audit line of a logout or of an ended session."""
    name = ''
    if row is not None and row.account_id is not None:
        account = session.get(deposits_orm.Account, row.account_id)
        if account is not None:
            name = account.name

    deposits_util.audit(session, 'logout', account_id=None if row is None else row.account_id,
                        actor=name, subject=name, client=client, now=now)


def current(session, token, touch=True):
    """The session row for a cookie token, or None: unknown, expired (the row is deleted then),
    or an account that is gone. `touch` moves seen_time (every request of a live page)."""
    if not token:
        return None

    row = session.scalar(sa.select(deposits_orm.Session)
                         .where(deposits_orm.Session.token_hash == _token_hash(token)))
    if row is None:
        return None

    now = _now()
    if _expired(row, now):
        session.delete(row)
        session.flush()

        return None

    if touch:
        row.seen_time = now

    return row


def csrf_ok(row, token):
    """Whether `token` is this session's CSRF token."""
    if row is None or not token or not row.csrf_hash:
        return False

    return hmac.compare_digest(_token_hash(token), row.csrf_hash)


def logout(session, token):
    """Delete the session of a cookie token; False when there was none."""
    if not token:
        return False

    row = session.scalar(sa.select(deposits_orm.Session)
                         .where(deposits_orm.Session.token_hash == _token_hash(token)))
    if row is None:
        return False

    log_out(session, row)
    session.delete(row)
    session.flush()

    return True


def purge(session):
    """Delete every expired session; the number removed."""
    now = _now()
    rows = session.scalars(sa.select(deposits_orm.Session)).all()
    gone = [row for row in rows if _expired(row, now)]
    for row in gone:
        session.delete(row)

    if gone:
        session.flush()

    return len(gone)


def revoke(session, account_id, keep_id=None):
    """End every session of `account_id` (except `keep_id`); the number removed.
    Used after a password change and when an admin withdraws an account."""
    statement = sa.select(deposits_orm.Session).where(deposits_orm.Session.account_id == account_id)
    gone = 0
    for row in session.scalars(statement).all():
        if keep_id is not None and row.id == keep_id:
            continue

        session.delete(row)
        gone += 1

    if gone:
        session.flush()

    return gone


def is_admin_account(session, account_id):
    """Whether the account behind `account_id` is an admin one: account "--" (the ADMIN_PASSWORD
    login), or an account whose main name carries the admin role. Here, not in the admin UI, so
    the CLI and the registration check it the same way."""
    if account_id == deposits_orm.ACCOUNT_SYSTEM[0]:
        return True

    if account_id is None:
        return False

    Commander = deposits_orm.Commander
    Role = deposits_orm.Role
    statement = (sa.select(Commander).where(Commander.account_id == account_id,
                                            Commander.deleted_time.is_(None))
                 .join(Role, Commander.role_id == Role.id).where(Role.name == 'admin'))

    return session.scalar(statement) is not None


## registration and invitations (PLAN.md phase 1, Antragsstrecke) ###

# REGISTRATION_MODE in .env: how an account can come into being.
#   invite  only with a code an admin made (the default: a team server is not a public site)
#   open    anyone who fills the form; still needs an admin's approval
#   closed  no registration at all, accounts only through the admin UI
REGISTRATION_MODE = (deposits_config.get('REGISTRATION_MODE', 'invite') or 'invite').strip().lower()
REGISTRATION_MODES = ('invite', 'open', 'closed')

# A code the admin makes: 32 hex characters, easy to read out over Discord.
INVITE_BYTES = 16
INVITE_DAYS = int(deposits_config.get('INVITE_DAYS', 14))


def registration_mode():
    """The mode the server runs in; an unknown value counts as "closed" and is logged by the
    admin UI at start."""
    return REGISTRATION_MODE if REGISTRATION_MODE in REGISTRATION_MODES else 'closed'


def new_invitation(session, group_id=None, note=None, created_by=None, days=None,
                   commander_name=None):
    """Make a registration code -> (Invitation row, the code). Only the code's SHA-256 is
    stored, so this is the one moment to show it. `commander_name`: the name the code is for;
    the registration then cannot ask with another one."""
    code = secrets.token_hex(INVITE_BYTES)
    now = _now()
    days = INVITE_DAYS if days is None else days
    row = deposits_orm.Invitation(
        code_hash=_token_hash(code), created_time=now,
        expires_time=now + datetime.timedelta(days=days) if days else None,
        group_id=group_id, commander_name=commander_name, note=note, created_by=created_by)
    session.add(row)
    session.flush()

    return row, code


def invitation_state(row, now=None):
    """'open', 'used' or 'expired' for an Invitation row."""
    if row.used_time is not None:
        return 'used'

    now = _now() if now is None else now
    if row.expires_time is not None and row.expires_time < now:
        return 'expired'

    return 'open'


def find_invitation(session, code):
    """The Invitation row for a code, or None. Looks the code up by its hash."""
    if not code:
        return None

    return session.scalar(sa.select(deposits_orm.Invitation)
                          .where(deposits_orm.Invitation.code_hash
                                 == _token_hash(code.strip())))


def use_invitation(session, code, account_id):
    """Mark the code used by `account_id`; False when it was not open (a second use, expired).
    The caller checks the state first, this keeps two simultaneous uses apart."""
    row = find_invitation(session, code)
    if row is None or invitation_state(row) != 'open':
        return False

    row.used_time = _now()
    row.used_account_id = account_id
    session.flush()

    return True


def registration_problem(name, password, again, invite, mode=None):
    """Why a registration cannot go through (a sentence for the user), or None.
    `invite` is the code as typed; an unknown code reads like a wrong password: no hint whether
    codes exist."""
    mode = registration_mode() if mode is None else mode
    if mode == 'closed':
        return 'Registration is closed: ask an admin of this team server.'

    if mode == 'invite' and not (invite or '').strip():
        return 'An invitation code is needed: ask an admin of this team server.'

    if not name:
        return 'A commander name is needed.'

    if password != again:
        return 'The two passwords differ.'

    return password_problem(password)


def set_cookie(response, token):
    """Put the session cookie on a response."""
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_ABSOLUTE_HOURS * 3600,
                        httponly=True, samesite='lax', secure=SESSION_SECURE, path='/')


def clear_cookie(response):
    response.delete_cookie(SESSION_COOKIE, path='/')


## clients ###

def short_client(address):
    """An address for the session row: IPv4 without the last octet, IPv6 without the last
    group (PLAN.md: IPs shortened), None when unknown."""
    if not address:
        return None

    address = address.strip()
    if ':' in address:                      # IPv6, maybe [::1]:1234
        address = address.split('%')[0]
        if address.startswith('['):
            address = address[1:].split(']')[0]
        parts = address.split(':')
        if len(parts) >= 2:
            return ':'.join(parts[:-1]) + ':'

        return address

    parts = address.split('.')
    if len(parts) == 4:
        return '.'.join(parts[:3]) + '.'

    return address

## two-step login (TOTP, 2.0.21) ###

# A code is accepted this many steps around now (one step is 30 s): a phone's clock drifts, and
# a member who types the code as it changes is not locked out.
TOTP_WINDOW = 1
TOTP_STEP_S = 30
TOTP_DIGITS = 6
RECOVERY_CODES = 8


def new_secret():
    """A new TOTP secret: base32, 32 characters (160 bit, the RFC 4226 recommendation)."""
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii').rstrip('=')


def totp_code(secret, moment=None):
    """The 6 digits of `secret` at `moment` (default: now), as an authenticator app shows them.
    RFC 6238 with HMAC-SHA1, the settings every app has by default."""
    counter = int((moment or datetime.datetime.now(datetime.timezone.utc)).timestamp()
                  // TOTP_STEP_S)
    key = base64.b32decode(secret + '=' * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, counter.to_bytes(8, 'big'), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF

    return str(number % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def totp_match(code, secret, moment=None):
    """The step `code` belongs to (a TOTP step number), or None when it fits no step in reach.
    Checked against the step of `moment` and one either side (a phone a moment ahead or behind);
    `totp_problem` adds the rule about a step that was used already."""
    if not secret:
        return None

    text = ''.join(character for character in (code or '') if character.isdigit())
    if len(text) != TOTP_DIGITS:
        return None

    moment = moment or datetime.datetime.now(datetime.timezone.utc)
    step = int(moment.timestamp() // TOTP_STEP_S)
    for offset in range(-TOTP_WINDOW, TOTP_WINDOW + 1):
        if hmac.compare_digest(totp_code(secret, datetime.datetime.fromtimestamp(
                (step + offset) * TOTP_STEP_S, datetime.timezone.utc)), text):
            return step + offset

    return None


def totp_problem(code, secret, moment=None, last_step=None):
    """Why `code` is not right for `secret` (a sentence for the user), or None when it is.
    A step that was already used (`last_step`) is refused too: a code that was seen once cannot be
    replayed inside its 30 s."""
    if not secret:
        return 'The two-step login is not set up for this account.'

    text = ''.join(character for character in (code or '') if character.isdigit())
    if len(text) != TOTP_DIGITS:
        return f'The code is {TOTP_DIGITS} digits, from your authenticator app.'

    step = totp_match(text, secret, moment)
    if step is None:
        return 'That code is not right: check your app and the clock of your phone.'

    if last_step is not None and step <= int(last_step):
        return 'That code was used already: wait for the next one.'

    return None


def new_recovery_codes():
    """`RECOVERY_CODES` one-time codes: (plain list for the member, stored list). Only the
    SHA-256 of each is kept, so the list is shown once."""
    plain = [f'{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}'
             for _ in range(RECOVERY_CODES)]

    return plain, [hashlib.sha256(code.encode('ascii')).hexdigest() for code in plain]


def recovery_match(stored, code):
    """True when `code` is one of the stored recovery codes (any case, dashes optional). Returns
    the stored entry it matched, so the caller can take it out."""
    text = (code or '').strip().lower().replace(' ', '')
    if not text:
        return None

    digest = hashlib.sha256(text.encode('ascii', 'ignore')).hexdigest()
    for entry in (stored or []):
        if hmac.compare_digest(entry, digest):
            return entry

    return None
