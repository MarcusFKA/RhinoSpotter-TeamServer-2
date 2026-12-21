"""Discord (PLAN.md phase 4): the application's settings, the OAuth2 login and the role gate.

The settings live in the `setting` table, not in .env: the admin enters them on /discord, and
the client secret is encrypted with the db's own `token_secret` (deposits_util._secret), so a
copy of the db alone does not hand it out. The page shows only its last four characters.

Login flow (authorization code grant):
    GET /discord/login    -> state in a short-lived cookie, redirect to discord.com/oauth2/authorize
    GET /discord/callback -> state checked, code exchanged at /api/oauth2/token, then
                             /api/users/@me (identify) and /api/users/@me/guilds/<guild>/member
                             (guilds.members.read). Only a member of the configured guild with one
                             of the allowed role ids gets in.

Discord is optional: without settings every function here says so and the UI stays as it was.
Nothing here talks to Discord unless asked - the tests point DISCORD_API_BASE at a fake.

Details: docs/code.md#deposits_discord
"""
import base64
import contextlib
import datetime
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import sqlalchemy as sa

import deposits_auth
import deposits_orm
import deposits_sharing
import deposits_util

logger = logging.getLogger('deposits_server')

# Where Discord answers. DISCORD_API_BASE exists for the tests (a fake Discord on 127.0.0.1);
# production leaves it unset.
API_BASE = (os.environ.get('DISCORD_API_BASE') or 'https://discord.com').rstrip('/')
TIMEOUT_S = 15

# Settings keys in the `setting` table.
KEY_CLIENT_ID = 'discord_client_id'
KEY_CLIENT_SECRET = 'discord_client_secret'      # encrypted
KEY_GUILD_ID = 'discord_guild_id'
KEY_ROLE_IDS = 'discord_role_ids'                # JSON list of role ids
KEY_REDIRECT_URI = 'discord_redirect_uri'
KEY_GROUP_ID = 'discord_group_id'                # optional: put new members into this group
KEY_BOT_TOKEN = 'discord_bot_token'              # encrypted, for reading the guild's name
KEY_SWITCH = 'discord_on'                        # the main admin's on/off switch
KEY_WEBHOOKS = 'discord_webhooks_on'             # webhook messages, their own switch (2.0.66)
KEY_DIGEST = 'discord_digest_on'                 # the daily summary, its own switch (2.0.66)

# OAuth2 scopes: who is it, and which roles do they have in the guild.
SCOPES = ('identify', 'guilds.members.read')

# The state cookie lives a few minutes; it is what ties a callback to the browser that started it.
STATE_COOKIE = 'rs_discord_state'
STATE_MAX_AGE_S = 600


# --- settings -------------------------------------------------------------

def _get(session, name):
    row = session.get(deposits_orm.Setting, name)

    return row.value if row is not None else None


def _set(session, name, value):
    """Write (or with value None delete) one setting; the caller commits."""
    row = session.get(deposits_orm.Setting, name)
    if value is None:
        if row is not None:
            session.delete(row)

        return

    if row is None:
        session.add(deposits_orm.Setting(name=name, value=value))
    else:
        row.value = value


def _mask(secret):
    """The last four characters of a secret, for the page: never the whole thing."""
    if not secret:
        return ''

    return '…' + secret[-4:]


def _cipher(session):
    """A 32-byte key from the db's token_secret, derived so the HMAC key itself is not reused
    as a cipher key."""
    return hashlib.sha256(deposits_util._secret(session) + b'discord-secret').digest()


def _xor(data, key):
    """XOR with a SHA-256 keystream; fine for a value of this size and this use."""
    out = bytearray()
    block = 0
    while len(out) < len(data):
        out += bytes(a ^ b for a, b in zip(data[len(out):],
                                           hashlib.sha256(key + block.to_bytes(4, 'big')).digest()))
        block += 1

    return bytes(out)


def encrypt(session, plain):
    """Client secret -> storable string: 'v1:<base64 nonce+mac+data>'."""
    if not plain:
        return None

    key = _cipher(session)
    nonce = secrets.token_bytes(16)
    data = _xor(plain.encode('utf-8'), key + nonce)
    mac = hmac.new(key, nonce + data, hashlib.sha256).digest()[:16]

    return 'v1:' + base64.urlsafe_b64encode(nonce + mac + data).decode('ascii')


def decrypt(session, stored):
    """Stored string -> client secret; None when it is missing or was tampered with."""
    if not stored or not stored.startswith('v1:'):
        return None

    try:
        raw = base64.urlsafe_b64decode(stored[3:])
    except (ValueError, TypeError):
        return None

    nonce, mac, data = raw[:16], raw[16:32], raw[32:]
    key = _cipher(session)
    if not hmac.compare_digest(mac, hmac.new(key, nonce + data, hashlib.sha256).digest()[:16]):
        logger.warning('discord: the stored client secret does not match its checksum')

        return None

    return _xor(data, key + nonce).decode('utf-8', 'replace')


def settings(session, with_secret=False):
    """{client_id, client_secret, guild_id, role_ids, redirect_uri, group_id}. The secret is
    only filled in with `with_secret`; otherwise it is '' and `has_secret` says whether one is
    stored."""
    stored = _get(session, KEY_CLIENT_SECRET)
    role_ids = []
    raw_roles = _get(session, KEY_ROLE_IDS)
    if raw_roles:
        try:
            role_ids = [str(r) for r in json.loads(raw_roles)]
        except (ValueError, TypeError):
            role_ids = [r.strip() for r in raw_roles.split(',') if r.strip()]

    group_id = _get(session, KEY_GROUP_ID)
    out = {
        'client_id': _get(session, KEY_CLIENT_ID) or '',
        'client_secret': decrypt(session, stored) if with_secret else '',
        'has_secret': bool(stored),
        'secret_mask': _mask(decrypt(session, stored) or '') if stored else '',
        'guild_id': _get(session, KEY_GUILD_ID) or '',
        'role_ids': role_ids,
        'redirect_uri': _get(session, KEY_REDIRECT_URI) or '',
        'group_id': int(group_id) if group_id and group_id.isdigit() else None,
    }

    return out


def save(session, *, client_id, client_secret, guild_id, role_ids, redirect_uri, group_id):
    """Write the settings; `client_secret` None keeps the stored one, '' deletes it."""
    _set(session, KEY_CLIENT_ID, client_id.strip() or None)
    if client_secret is not None:
        _set(session, KEY_CLIENT_SECRET, encrypt(session, client_secret.strip())
             if client_secret.strip() else None)
    _set(session, KEY_GUILD_ID, guild_id.strip() or None)
    _set(session, KEY_ROLE_IDS, json.dumps(role_ids) if role_ids else None)
    _set(session, KEY_REDIRECT_URI, redirect_uri.strip() or None)
    _set(session, KEY_GROUP_ID, str(group_id) if group_id else None)


def switched_on(session):
    """Whether the main admin's switch is on. Absent means on, so an installation that was set up
    before the switch existed keeps working; only a stored 'off' turns the whole integration off."""
    return (_get(session, KEY_SWITCH) or 'on') != 'off'


def switch(session, on):
    """Turn the whole Discord integration on or off. Nothing is deleted: the settings, the role
    lines and the webhooks stay as they are and come back when it is switched on again."""
    _set(session, KEY_SWITCH, 'on' if on else 'off')


def webhooks_on(session):
    """Whether webhook messages go out (a find, a Depleted mark, a new member). Absent means on,
    like the main switch: an installation set up before these switches existed keeps working.
    A webhook is a plain POST to its URL - no bot, no app, no guild - so this works with the
    Discord login switched off."""
    return (_get(session, KEY_WEBHOOKS) or 'on') != 'off'


def set_webhooks(session, on):
    """Turn the webhook messages on or off. The webhooks themselves stay; they just go quiet."""
    _set(session, KEY_WEBHOOKS, 'on' if on else 'off')


def digest_on(session):
    """Whether the daily summary goes out (absent means on, like webhooks_on)."""
    return (_get(session, KEY_DIGEST) or 'on') != 'off'


def set_digest(session, on):
    """Turn the daily summary on or off. Nothing else changes."""
    _set(session, KEY_DIGEST, 'on' if on else 'off')


def enabled(session):
    """Whether the Discord login can be offered: the switch is on, and there is a client id and
    secret, a guild and at least one role. A half-filled configuration keeps the login off
    instead of failing on click. Webhook messages and the daily summary do NOT need this - they
    have their own switches (webhooks_on, digest_on) and no login."""
    if not switched_on(session):
        return False

    row = settings(session, with_secret=True)

    return bool(row['client_id'] and row['client_secret'] and row['guild_id'] and row['role_ids'])


def tie_ready(session):
    """Whether an account can be tied to a Discord login: app (client id and secret), guild and
    the role gate. The main switch is NOT asked (2.0.66): tying is something one commander does
    for their own account, and it works while the Discord login itself is off. The role list is
    part of it because the tie runs the same check - without roles, a tie would say nothing."""
    row = settings(session, with_secret=True)

    return bool(row['client_id'] and row['client_secret'] and row['guild_id'] and row['role_ids'])


def tie_missing(session):
    """What a tie still needs, in words (tie_ready)."""
    return missing(session)


def missing(session):
    """What is still missing, in words, for the page."""
    row = settings(session, with_secret=True)
    gaps = []
    if not row['client_id']:
        gaps.append('client id')
    if not row['client_secret']:
        gaps.append('client secret')
    if not row['guild_id']:
        gaps.append('guild id')
    if not row['role_ids']:
        gaps.append('at least one role id')

    return gaps


# --- talking to Discord ---------------------------------------------------

def _call(url, *, data=None, token=None, form=False, bot=False):
    """One request to Discord -> (status, parsed JSON or {'raw': text}). Never raises for an
    HTTP error: the caller reads the status.

    `bot` sends the token the way a bot token has to go: 'Bot <token>'. A user token (the one
    the login gets) goes as 'Bearer <token>'. Discord answers 401 for a bot token sent as
    Bearer - that was the "401: Unauthorized" on Test connection."""
    headers = {'User-Agent': 'RhinoSpotter-TeamServer (team server, phase 4)'}
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        else:
            body = json.dumps(data).encode()
            headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = f'{"Bot" if bot else "Bearer"} {token}'

    request = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
            text = answer.read().decode('utf-8', 'replace')

            return answer.status, _json(text)
    except urllib.error.HTTPError as error:
        text = error.read().decode('utf-8', 'replace')

        return error.code, _json(text)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, {'error': str(error)}


def _json(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return {'raw': text[:300]}


def authorize_url(row, state, consent=False):
    """Where the browser goes to log in with Discord.

    `prompt=consent` makes Discord show its "authorize" page again on every login - the reason
    the page asked for permission each time (2.0.66). It is only needed once, when a new scope
    was added; without it Discord remembers the answer and sends the browser straight back.
    """
    query = {'client_id': row['client_id'],
             'response_type': 'code',
             'scope': ' '.join(SCOPES),
             'redirect_uri': row['redirect_uri'] or '',
             'state': state}
    if consent:
        query['prompt'] = 'consent'

    return f'{API_BASE}/oauth2/authorize?{urllib.parse.urlencode(query)}'


def exchange_code(row, code):
    """The authorization code -> access token, or (None, reason)."""
    status, answer = _call(f'{API_BASE}/api/oauth2/token',
                           data={'grant_type': 'authorization_code', 'code': code,
                                 'redirect_uri': row['redirect_uri'] or '',
                                 'client_id': row['client_id'],
                                 'client_secret': row['client_secret']}, form=True)
    if status != 200 or 'access_token' not in answer:
        logger.warning(f'discord: token exchange failed ({status}): '
                       f'{answer.get("error") or answer.get("raw", "")}')

        return None, answer.get('error_description') or answer.get('error') or f'status {status}'

    return answer['access_token'], None


def whoami(token):
    """(user id, username) of the token's owner, or (None, reason)."""
    status, answer = _call(f'{API_BASE}/api/users/@me', token=token)
    if status != 200 or 'id' not in answer:
        return None, None, answer.get('message') or f'status {status}'

    name = answer.get('global_name') or answer.get('username') or answer['id']

    return str(answer['id']), name, None


def member(token, guild_id):
    """(roles, nick, reason) of the token's owner in `guild_id`; roles None when not a member."""
    status, answer = _call(f'{API_BASE}/api/users/@me/guilds/{urllib.parse.quote(guild_id)}/member',
                           token=token)
    if status == 404:
        return None, None, None
    if status != 200:
        return None, None, answer.get('message') or f'status {status}'

    return [str(r) for r in answer.get('roles', [])], answer.get('nick'), None


def allowed(roles, wanted):
    """Whether any of the member's `roles` is one of the `wanted` role ids."""
    return bool(set(roles or []) & set(wanted or []))


def guild(token, guild_id):
    """(name, roles [(id, name)], reason) of a guild, for the "Test connection" button.
    `token` is a *bot* token: Discord takes it as 'Bot <token>', not as Bearer."""
    status, answer = _call(f'{API_BASE}/api/guilds/{urllib.parse.quote(guild_id)}', token=token,
                           bot=True)
    if status == 401:
        return None, [], ('401 Unauthorized: the bot token is not accepted. Copy it again from '
                          'Bot → Reset Token (it is shown once), and no "Bot " in front of it.')
    if status == 403:
        return None, [], ('403 Forbidden: the bot is not on this server yet. Open the invite URL '
                          'from OAuth2 → URL Generator with the scopes bot and applications.commands '
                          'and add it to the server.')
    if status != 200 or 'id' not in answer:
        return None, [], answer.get('message') or f'status {status}'

    roles = [(str(r.get('id')), r.get('name', '')) for r in answer.get('roles', [])]

    return answer.get('name'), roles, None


# --- accounts -------------------------------------------------------------

def user_of(session, discord_id):
    """The account logged in with this Discord user, or None."""
    return session.scalar(sa.select(deposits_orm.Account)
                          .where(deposits_orm.Account.discord_id == str(discord_id)))


def link(session, account, discord_id):
    """Tie an account to a Discord user; False when another account already has it."""
    other = user_of(session, discord_id)
    if other is not None and other.id != account.id:
        return False

    account.discord_id = str(discord_id)
    # The name this login came in with is the account's main name (a session needs one to be a
    # commander at all, and the sharing rules read it).
    commander = session.scalar(sa.select(deposits_orm.Commander)
                               .where(deposits_orm.Commander.account_id == account.id)
                               .order_by(deposits_orm.Commander.id))
    if commander is not None and not commander.is_main:
        for other in session.scalars(sa.select(deposits_orm.Commander)
                                     .where(deposits_orm.Commander.account_id == account.id)):
            other.is_main = other.id == commander.id

    return True


# --- state (CSRF of the login round trip) ---------------------------------

def new_state():
    return secrets.token_urlsafe(24)


def state_cookie(response, state):
    """The state in a short-lived cookie: SameSite=Lax so it comes back with Discord's redirect,
    HttpOnly so no script reads it."""
    # Quoted like a cookie value: the state carries the way back ("state|/next"), and a pipe
    # (or the commas of a JSON value) may not reach the client as an escape.
    response.set_cookie(STATE_COOKIE, urllib.parse.quote(state), max_age=STATE_MAX_AGE_S,
                        httponly=True, samesite='lax', path='/',
                        secure=deposits_auth.SESSION_SECURE)

    return response


def state_ok(cookie, given):
    return bool(cookie and given and hmac.compare_digest(cookie, given))


def drop_state(response):
    response.delete_cookie(STATE_COOKIE, path='/')

    return response


# A login started from a profile (/me/discord) must not make a new account when Discord comes
# back: the tie belongs to the account that started it. This cookie carries that account and the
# state it belongs to, so the callback can tell the two ways apart.
TIE_COOKIE = 'rs_discord_tie'
TIE_MAX_AGE_S = STATE_MAX_AGE_S


def tie_cookie(response, state, account_id):
    # Quoted like every other cookie value here: the raw JSON has commas, and those reach the
    # client as \054 - tie_of() then cannot read it and the round trip looks like a plain login.
    value = urllib.parse.quote(json.dumps({'state': state, 'account': int(account_id)},
                                          separators=(',', ':')))
    response.set_cookie(TIE_COOKIE, value, max_age=TIE_MAX_AGE_S, httponly=True,
                        samesite='lax', path='/', secure=deposits_auth.SESSION_SECURE)

    return response


def tie_of(request, state):
    """The account id of a tie started from a profile, or None when this round trip is a login."""
    raw = request.cookies.get(TIE_COOKIE)
    if not raw or not state:
        return None

    try:
        data = json.loads(urllib.parse.unquote(raw))
        if not hmac.compare_digest(str(data.get('state', '')), state):
            return None

        return int(data['account'])
    except (ValueError, TypeError, KeyError):
        return None


def drop_tie(response):
    response.delete_cookie(TIE_COOKIE, path='/')

    return response


# What Discord said about the login that is about to be tied (id, name, roles), until the account's
# own password has confirmed it.
TICKET_COOKIE = 'rs_discord_ticket'
TICKET_MAX_AGE_S = 600


def ticket_cookie(response, user_id, user_name, roles):
    # Quoted like the other cookie values here (the commas of the JSON would reach the client
    # as \054 and the ticket could not be read back).
    value = urllib.parse.quote(json.dumps({'id': str(user_id), 'name': user_name or '',
                                           'roles': [str(r) for r in roles or []]},
                                          separators=(',', ':')))
    response.set_cookie(TICKET_COOKIE, value, max_age=TICKET_MAX_AGE_S, httponly=True,
                        samesite='lax', path='/', secure=deposits_auth.SESSION_SECURE)

    return response


def ticket(request):
    """(user id, name, roles) of the ticket cookie above, or None when it is missing or broken."""
    raw = request.cookies.get(TICKET_COOKIE)
    if not raw:
        return None

    try:
        data = json.loads(urllib.parse.unquote(raw))

        return str(data['id']), str(data.get('name') or ''), [str(r) for r in data.get('roles') or []]
    except (ValueError, TypeError, KeyError):
        return None


def drop_ticket(response):
    response.delete_cookie(TICKET_COOKIE, path='/')

    return response


# --- the role sync (PLAN.md phase 4) --------------------------------------

KEY_SYNC = 'discord_sync'                       # '1' when the sync is on
GROUP_ROLES = ('owner', 'admin', 'member')      # group_member.role

# Where a browser lands after the Discord login, so the page knows it may still ask about a
# link: (discord user id, expires at, the roles Discord said).
PENDING_COOKIE = 'rs_discord_pending'
PENDING_MAX_AGE_S = 1800


def sync_on(session):
    return (_get(session, KEY_SYNC) or '') == '1'


def set_sync(session, on):
    _set(session, KEY_SYNC, '1' if on else None)


def role_maps(session):
    """{discord role id: DiscordRoleMap}, for the login and the sync."""
    rows = session.scalars(sa.select(deposits_orm.DiscordRoleMap)).all()

    return {row.discord_role_id: row for row in rows}


def save_role_map(session, discord_role_id, *, role_name=None, group_id=None,
                  group_role='member', server_role=None):
    """Write (or with no group and no server role delete) one line of the mapping."""
    row = session.scalar(sa.select(deposits_orm.DiscordRoleMap)
                         .where(deposits_orm.DiscordRoleMap.discord_role_id
                                == str(discord_role_id)))
    if not group_id and not server_role:
        if row is not None:
            session.delete(row)

        return None

    if row is None:
        row = deposits_orm.DiscordRoleMap(discord_role_id=str(discord_role_id),
                                          created_time=_now())
        session.add(row)
    row.role_name = (role_name or '')[:100] or None
    row.group_id = group_id
    row.group_role = group_role if group_role in GROUP_ROLES else 'member'
    row.server_role = server_role if server_role in deposits_orm.ROLES else None

    return row


def apply_roles(session, account, roles):
    """What the mapping says a member's Discord `roles` do to `account`: join the groups, set the
    role of its names. Returns what changed, for the page and the audit line.

    A name's role is set only when a mapped role of this member says so; a Discord role that is
    not mapped (or the sync switched off) never takes a role away. So a role an admin gave by
    hand survives a Discord login that says nothing about it.
    """
    if account is None or not sync_on(session):
        return {}

    maps = role_maps(session)
    done = {'groups': [], 'roles': []}
    Commander = deposits_orm.Commander
    for role_id in roles or []:
        row = maps.get(str(role_id))
        if row is None:
            continue

        if row.group_id is not None:
            group = session.get(deposits_orm.Group, row.group_id)
            if group is not None:
                member = session.scalar(sa.select(deposits_orm.GroupMember)
                                        .where(deposits_orm.GroupMember.group_id == group.id)
                                        .join(Commander,
                                              deposits_orm.GroupMember.commander_id == Commander.id)
                                        .where(Commander.account_id == account.id,
                                               Commander.deleted_time.is_(None)))
                if member is None:
                    names = session.scalars(sa.select(Commander)
                                            .where(Commander.account_id == account.id,
                                                   Commander.deleted_time.is_(None))
                                            .order_by(Commander.is_main.desc(),
                                                      Commander.id)).all()
                    if names:
                        session.add(deposits_orm.GroupMember(group_id=group.id,
                                                             commander_id=names[0].id,
                                                             role=row.group_role,
                                                             added_time=_now()))
                        deposits_sharing.forget_accounts()
                        done['groups'].append(f'{group.name} ({row.group_role})')
                        # The group may want to hear that somebody joined (a webhook).
                        try:
                            announce_member(session, group.id, names[0].name, row.group_role)
                        except Exception:
                            logger.exception(f'discord: webhook for group {group.id} failed')

        if row.server_role is not None:
            names = session.scalars(sa.select(Commander)
                                    .where(Commander.account_id == account.id,
                                           Commander.deleted_time.is_(None))).all()
            role = deposits_util.lookup(session, deposits_orm.Role, row.server_role)
            for name in names:
                if role is not None and (name.role_id != role.id):
                    name.role = role
                    done['roles'].append(f'{name.name}: {row.server_role}')

    return done


def _now():
    """Naive UTC, as the db stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def pending_cookie(response, discord_id, roles):
    """Remember, in a short-lived cookie, who just logged in with Discord and what roles it has:
    the page after the login may still ask "do you have an account here?" without asking Discord
    again."""
    # Compact JSON, then quoted the way a cookie value is: the commas inside would otherwise
    # reach the client as \054 and the page after the login would not find the cookie.
    value = urllib.parse.quote(json.dumps({'id': str(discord_id),
                                          'roles': [str(r) for r in roles or []],
                                          'until': int(time.time()) + PENDING_MAX_AGE_S},
                                         separators=(',', ':')))

    response.set_cookie(PENDING_COOKIE, value, max_age=PENDING_MAX_AGE_S, httponly=True,
                        samesite='lax', path='/', secure=deposits_auth.SESSION_SECURE)

    return response


def pending(request):
    """(discord id, roles) of the cookie above, or (None, []) when it is missing, old or
    tampered with."""
    raw = request.cookies.get(PENDING_COOKIE)
    if not raw:
        return None, []

    try:
        data = json.loads(urllib.parse.unquote(raw))
        if int(data.get('until', 0)) < time.time():
            return None, []

        return str(data['id']), [str(r) for r in data.get('roles') or []]
    except (ValueError, TypeError, KeyError):
        return None, []


def drop_pending(response):
    response.delete_cookie(PENDING_COOKIE, path='/')

    return response


# --- webhooks (PLAN.md phase 4) -------------------------------------------

# What a webhook can send; the keys are the column names on group_webhook.
WEBHOOK_KINDS = (('on_new', 'a new find'), ('on_depleted', 'a find is depleted'),
                 ('on_member', 'a new member'),
                 ('on_digest', 'the daily summary (18:00)'))

# Discord allows about 30 messages a minute per webhook; a burst of finds would hit it and
# Discord would answer 429. One message per group and kind within this many seconds is enough.
QUIET_S = 30


TEAM_SCOPE = 'team'          # the scope of a webhook for the whole team server (group NULL)


def webhooks(session, group_id):
    """The group's webhooks (group_id TEAM_SCOPE: the team server's own)."""
    scope = sa.func.coalesce(deposits_orm.GroupWebhook.group_id, TEAM_SCOPE)

    return session.scalars(sa.select(deposits_orm.GroupWebhook)
                           .where(scope == group_id)
                           .order_by(deposits_orm.GroupWebhook.id)).all()


def all_webhooks(session):
    """Every webhook, for the senders (they ask whether anything wants this at all)."""
    return session.scalars(sa.select(deposits_orm.GroupWebhook)).all()


def wants(hooks, kind):
    """The webhooks that ask for `kind` ('on_new', ...)."""
    return [hook for hook in hooks if getattr(hook, kind, False)]


def add_webhook(session, group_id, url, label=None, kinds=()):
    """Store one webhook for a group (or TEAM_SCOPE for the whole server); the URL is
    encrypted, and the server and channel it points at are read once (webhook_where)."""
    hook = deposits_orm.GroupWebhook(group_id=None if group_id == TEAM_SCOPE else group_id,
                                     url=encrypt(session, url),
                                     label=(label or '')[:100] or None,
                                     where_text=None,
                                     created_time=_now(),
                                     on_new='on_new' in kinds,
                                     on_depleted='on_depleted' in kinds,
                                     on_member='on_member' in kinds,
                                     on_digest='on_digest' in kinds)
    session.add(hook)
    session.flush()
    with contextlib.suppress(Exception):
        webhook_where(session, hook)

    return hook


def update_webhook(session, hook, label=None, kinds=None):
    """Rename a webhook and/or change what it sends."""
    if label is not None:
        hook.label = label[:100] or None
    if kinds is not None:
        for kind, _ in WEBHOOK_KINDS:
            setattr(hook, kind, kind in kinds)

    return hook


def webhook_url(session, hook):
    return decrypt(session, hook.url) or ''


def webhook_id(url):
    """The webhook's id out of its URL - what the page shows instead of the secret."""
    parts = (url or '').rstrip('/').split('/')

    return parts[-2] if len(parts) >= 2 else ''


def webhook_info(url):
    """What Discord says about a webhook -> {'name', 'channel', 'guild'} (each may be None).

    Discord only answers this with the webhook's own token in the URL (`GET
    /api/webhooks/<id>/<token>`); the bare id gives 401. So the stored URL is used as it is and
    the answer's own token is dropped. `?wait=true` keeps Discord from posting anything: the
    GET never posts, it only makes the answer come back here. Never raises.
    """
    url = (url or '').strip()
    if '/api/webhooks/' not in url:
        return {}

    status, answer = _call(f'{url.rstrip("/")}?wait=true')
    if status != 200 or not isinstance(answer, dict):
        return {}

    return {'name': answer.get('name'), 'channel': answer.get('channel_id'),
            'guild': answer.get('guild_id'), 'guild_name': answer.get('guild_name'),
            'channel_name': answer.get('channel_name')}


def guild_name(guild_id):
    """The name of a guild, from the bot token (empty when there is none or Discord is quiet)."""
    guild = (guild_id or '').strip()
    if not guild:
        return ''
    with deposits_orm.SessionFactory() as session:
        token = decrypt(session, _get(session, KEY_BOT_TOKEN))
    if not token:
        return ''

    status, answer = _call(f'{API_BASE}/api/guilds/{guild}', token=token, bot=True)
    if status != 200 or not isinstance(answer, dict):
        return ''

    return answer.get('name') or ''


def webhook_where(session, hook, refresh=False):
    """The server and channel of a webhook, as one line: "Guild · #channel".

    Read once when the webhook is added (stored in `where_text`), so the table does not ask
    Discord on every page view; `refresh` asks again (the "Look it up again" button).
    """
    if hook.where_text and not refresh:
        return hook.where_text

    info = webhook_info(webhook_url(session, hook))
    if not info:
        return hook.where_text or ''

    # Discord gives IDs here, not names: the guild's name comes from the bot token, and the
    # channel is only known as an id (there is no name without reading the channel).
    guild = guild_name(info.get('guild'))
    channel = info.get('channel') or '?'
    where = ' · '.join(part for part in (guild, f'#{channel}' if channel != '?' else '') if part)
    hook.where_text = (where or 'not looked up')[:200]
    session.flush()

    return hook.where_text


def webhook_problem(url):
    """Why `url` is not a Discord webhook URL, or None.

    Taken are Discord's own hosts (https) and - for the tests - the fake Discord on this
    machine (`DISCORD_API_BASE`). Anything else is refused: the URL is a secret, and a typo must
    not send it to some other host."""
    parts = (url or '').strip()
    if not parts.startswith(('https://', 'http://')):
        return 'The webhook URL starts with https://'
    hosts = ['https://discord.com/api/webhooks/', 'https://discordapp.com/api/webhooks/',
             'https://ptb.discord.com/api/webhooks/', 'https://canary.discord.com/api/webhooks/']
    if API_BASE != 'https://discord.com':
        hosts.append(f'{API_BASE}/api/webhooks/')
    if not any(parts.startswith(host) for host in hosts):
        return 'That is not a Discord webhook URL: it looks like https://discord.com/api/webhooks/...'

    return None


def post_webhook(url, text, username='RhinoSpotter'):
    """One message to a Discord webhook -> (status, reason). Never raises."""
    return _call(url, data={'content': text[:1900], 'username': username,
                            'allowed_mentions': {'parse': []}})


def send_webhooks(session, group_id, kind, text, quiet=None):
    """Send `text` to the group's webhooks that ask for `kind` -> how many went out.

    Called from the server inside WRITE_LOCK (a webhook answers in a second, and Discord
    throttles the URL, so a burst cannot run away), so it only writes, never waits for much.
    A webhook that fails is logged and skipped: a deposit is stored whether Discord answers or not.
    Its own switch decides (webhooks_on): a webhook needs no bot and no login, so it also runs
    while the Discord integration is off. With it off nothing goes out; the webhooks stay.
    """
    if not webhooks_on(session):
        return 0

    # 2.0.87: the quiet brake (QUIET_S, 30 s) was meant for bursts, but it swallowed the news
    # itself: a share of several finds at once (or two finds in the same half minute) had only
    # the first one reach Discord. Only a digest, which is one message for many finds, still
    # passes `quiet`; a single find's message always goes out.
    if quiet is None:
        quiet = QUIET_S if kind == 'on_digest' else 0

    hooks = [hook for hook in webhooks(session, group_id) if getattr(hook, kind, False)]
    sent = 0
    for hook in hooks:
        url = webhook_url(session, hook)
        if not url:
            continue
        if quiet and not _quiet(group_id, hook.id, kind, quiet):
            continue
        status, answer = post_webhook(url, text)
        if status not in (200, 204):
            logger.warning(f'discord: webhook {hook.id} (group {group_id}) failed: '
                           f'{status} {answer.get("message") or answer.get("raw", "")[:120]}')
            continue
        sent += 1

    return sent


_LAST_SENT = {}


def _quiet(group_id, hook_id, kind, quiet):
    """True when this webhook has not sent `kind` within `quiet` seconds."""
    key = (group_id, hook_id, kind)
    now = time.monotonic()
    if now - _LAST_SENT.get(key, 0) < quiet:
        return False
    _LAST_SENT[key] = now

    return True


def group_ids_of(session, commander_id):
    """The groups a commander name is in."""
    return set(session.scalars(sa.select(deposits_orm.GroupMember.group_id)
                               .where(deposits_orm.GroupMember.commander_id == commander_id)))


def manages(session, commander_id, group_id):
    """Whether this name runs the group: its owner, or a member with the role owner/admin."""
    member = session.scalar(sa.select(deposits_orm.GroupMember)
                            .where(deposits_orm.GroupMember.group_id == group_id,
                                   deposits_orm.GroupMember.commander_id == commander_id))

    return member is not None and member.role in ('owner', 'admin')


def groups_managed(session, commander_id):
    """The groups this name runs (owner/admin), name order."""
    return session.scalars(
        sa.select(deposits_orm.Group)
        .join(deposits_orm.GroupMember, deposits_orm.GroupMember.group_id == deposits_orm.Group.id)
        .where(deposits_orm.GroupMember.commander_id == commander_id,
               deposits_orm.GroupMember.role.in_(('owner', 'admin')))
        .order_by(deposits_orm.Group.name)).all()


def groups_wanting(session, commander_id, kind):
    """The scopes to tell about a commander's `kind`: the whole team server when it has such a
    webhook, plus the groups of that commander that ask for it."""
    wanted = {hook.group_id for hook in wants(all_webhooks(session), kind)}
    scopes = sorted(group_ids_of(session, commander_id) & wanted)
    if None in wanted:
        scopes.insert(0, TEAM_SCOPE)

    return scopes


def find_text(deposit, commander_name, depleted=False):
    """One line for a webhook: where and what. `deposit` is a loaded row (system, body,
    material, location)."""
    system = deposit.system.name if deposit.system else '?'
    body = deposit.body.name if deposit.body else '?'
    material = deposit.material.name if deposit.material else '?'
    where = f'{system} · {body} · site {deposit.location}' if deposit.location is not None \
        else f'{system} · {body}'
    if depleted:
        return (f'**Depleted**: {material} at {where} '
                f'(marked by {commander_name})')
    parts = [f'**New find**: {material} at {where}']
    if deposit.amount is not None:
        parts.append(f'content {deposit.amount.name}')
    if deposit.density is not None:
        parts.append(f'density {deposit.density.name}')
    if deposit.terrain is not None:
        parts.append(f'terrain {deposit.terrain.name}')
    parts.append(f'spotted by {commander_name}')

    return ' · '.join(parts)


def announce_find(session, commander, deposit, depleted):
    """Tell the groups of a spotter - and the whole team server - about a find it just uploaded
    -> how many messages went out. A new find and a Depleted mark are the two news; an edit is
    not. A private bookmark stays private: the team webhook does not hear of it."""
    kind = 'on_depleted' if depleted else 'on_new'
    # A private bookmark stays private - everywhere. No sharing row and no default means "not
    # shared yet", and a find that is not shared yet is private too (DB 2.0.7: every find is a
    # private bookmark first, so an empty default counts as private).
    if (deposit.sharing or 'private') == 'private':
        return 0
    if not wants(all_webhooks(session), kind):
        return 0
    scopes = groups_wanting(session, commander.id, kind)
    if not scopes:
        return 0
    sent = 0
    text = find_text(deposit, commander.name, depleted=depleted)
    for scope in scopes:
        sent += send_webhooks(session, scope, kind, text)

    return sent


def announce_member(session, group_id, commander_name, role='member'):
    """Tell a group that somebody joined -> how many messages went out."""
    text = f'**New member**: {commander_name} joined the group ({role})'

    return send_webhooks(session, group_id, 'on_member', text)


# --- the daily digest ------------------------------------------------------

DIGEST_TZ = datetime.timezone(datetime.timedelta(hours=1))     # Europe/Berlin (CET); no DST
DIGEST_HOUR = 18                          # the default; an admin can pick another time
DIGEST_STATE = 'discord_digest_last'      # setting: the digest was last sent for this date
DIGEST_TIME_KEY = 'discord_digest_time'   # setting: HH:MM the digest goes out


def digest_time(session):
    """(hour, minute) of the daily digest: what an admin set, else DIGEST_HOUR:00."""
    row = session.scalar(sa.select(deposits_orm.Setting)
                         .where(deposits_orm.Setting.name == DIGEST_TIME_KEY))
    text = (row.value if row is not None else '') or ''

    return parse_digest_time(text) or (DIGEST_HOUR, 0)


def parse_digest_time(text):
    """'18:00', '7:5', '0700' -> (hour, minute), or None when it is no time of day."""
    clean = (text or '').strip().replace('.', ':')
    if not clean:
        return None
    if ':' in clean:
        hour, _, minute = clean.partition(':')
    elif len(clean) == 4 and clean.isdigit():
        hour, minute = clean[:2], clean[2:]
    else:
        hour, minute = clean, '0'
    if not (hour.isdigit() and minute.isdigit()):
        return None
    hour, minute = int(hour), int(minute)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    return hour, minute


def set_digest_time(session, hour, minute):
    """Store the time the digest goes out; the default (18:00) is stored as no setting."""
    row = session.scalar(sa.select(deposits_orm.Setting)
                         .where(deposits_orm.Setting.name == DIGEST_TIME_KEY))
    if (hour, minute) == (DIGEST_HOUR, 0):
        if row is not None:
            session.delete(row)
        session.flush()

        return
    if row is None:
        session.add(deposits_orm.Setting(name=DIGEST_TIME_KEY,
                                         value=f'{hour:02d}:{minute:02d}'))
    else:
        row.value = f'{hour:02d}:{minute:02d}'
    session.flush()


def digest_last(session):
    """The local date of the last digest sent, or None."""
    row = session.scalar(sa.select(deposits_orm.Setting)
                         .where(deposits_orm.Setting.name == DIGEST_STATE))

    return row.value if row is not None else None


def set_digest_last(session, day):
    """Remember that the digest for `day` (local date, YYYY-MM-DD) went out."""
    row = session.scalar(sa.select(deposits_orm.Setting)
                         .where(deposits_orm.Setting.name == DIGEST_STATE))
    if row is None:
        row = deposits_orm.Setting(name=DIGEST_STATE, value=day)
        session.add(row)
    else:
        row.value = day
    session.flush()


def digest_due(session, now=None):
    """The local date whose digest is due now, or None.

    Due when it is past the digest's local time (18:00 unless an admin picked another) and that
    date has no digest yet. A digest the server missed while it was off is not sent later: a find
    two days old is no news. Its own switch decides (digest_on), not the main one: a summary is
    a plain webhook POST and needs no login.
    """
    if not digest_on(session):
        return None

    local = (now or _now()).replace(tzinfo=datetime.timezone.utc).astimezone(DIGEST_TZ)
    hour, minute = digest_time(session)
    if (local.hour, local.minute) < (hour, minute):
        return None

    day = local.date().isoformat()

    return None if digest_last(session) == day else day


def digest_text(session, group, since, until):
    """One message for a group's finds between two naive UTC times, or None when there were
    none; `group` None is the whole team server. Only what the group could see: the finds of its
    members that are not private."""
    Deposit = deposits_orm.Deposit
    Commander = deposits_orm.Commander
    Member = deposits_orm.GroupMember

    members = sa.select(Member.commander_id).where(Member.group_id == group.id) if group else None
    mine = Deposit.commander_id.in_(members) if members is not None else sa.true()
    rows = session.execute(
        sa.select(Deposit, Commander.name)
        .join(Commander, Deposit.commander_id == Commander.id)
        .where(mine,
               Deposit.deleted_time.is_(None),
               Deposit.uploaded_time >= since,
               Deposit.uploaded_time < until,
               sa.or_(Deposit.sharing.is_(None), Deposit.sharing != 'private'))
        .order_by(Deposit.uploaded_time)).all()
    if not rows:
        return None

    lines = []
    for deposit, name in rows[:25]:
        system = deposit.system.name if deposit.system else '?'
        body = deposit.body.name if deposit.body else '?'
        material = deposit.material.name if deposit.material else '?'
        lines.append(f'• {material} · {system} · {body} ({name})')
    if len(rows) > 25:
        lines.append(f'… and {len(rows) - 25} more')

    day = since.replace(tzinfo=datetime.timezone.utc).astimezone(DIGEST_TZ).date().isoformat()
    scope_name = group.name if group is not None else 'Team server'
    head = f'**{scope_name} - {day}**: {len(rows)} new find{"s" if len(rows) != 1 else ""}'

    return head + '\n' + '\n'.join(lines)


def send_digests(session, now=None, quiet=0):
    """Send today's digest to every group whose webhooks ask for it -> how many groups got one.
    Marks the day as done even when nothing was there (so it is not looked at again)."""
    day = digest_due(session, now)
    if day is None:
        return 0

    local = (now or _now()).replace(tzinfo=datetime.timezone.utc).astimezone(DIGEST_TZ)
    start = datetime.datetime.combine(local.date(), datetime.time(0, 0), DIGEST_TZ)
    since = start.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    until = (now or _now())
    sent = 0
    # The team server first (group None), then every group.
    scopes = [None] + list(session.scalars(sa.select(deposits_orm.Group)
                                           .order_by(deposits_orm.Group.id)))
    for group in scopes:
        scope = TEAM_SCOPE if group is None else group.id
        if not [hook for hook in webhooks(session, scope) if hook.on_digest]:
            continue
        text = digest_text(session, group, since, until)
        if text is None:
            continue
        if send_webhooks(session, scope, 'on_digest', text, quiet=quiet):
            sent += 1

    set_digest_last(session, day)
    session.commit()
    logger.info(f'discord: digest for {day} sent to {sent} group(s)')

    return sent


# --- the daily summary's own thread (2.0.87) ------------------------------------------------
# Until 2.0.87 send_digests() had no caller at all: the digest was due, the page offered the
# time, the tests called the function by hand - and in the running server nothing ever sent
# it. The thread looks every DIGEST_WAIT_S seconds; digest_due() says whether today's summary
# is still to be sent (its own switch, the time, and the day already done).
DIGEST_WAIT_S = 60
_DIGEST_STARTED = threading.Event()
_DIGEST_STOP = threading.Event()


def start_digest():
    """Start the daily summary's thread once per process (from the lifespan)."""
    if _DIGEST_STARTED.is_set():
        return None

    _DIGEST_STARTED.set()
    thread = threading.Thread(target=_digest_loop, name='digest', daemon=True)
    thread.start()

    return thread


def stop_digest():
    _DIGEST_STOP.set()


def _digest_loop():
    while not _DIGEST_STOP.is_set():
        try:
            with deposits_orm.SessionFactory() as session:
                send_digests(session)
        except Exception:
            # The thread must outlive a broken row or a locked db: the digest is a nicety.
            logger.exception('discord: digest failed')

        _DIGEST_STOP.wait(DIGEST_WAIT_S)
