"""The /discord part of the admin UI (PLAN.md phase 4): settings, "Test connection" and the
Discord login.

Registered on the admin app by deposits_admin (deposits_admin.include_discord). Kept in its own
file so the Discord code and the admin pages stay apart; the helpers come from deposits_admin.

Three pages:
    /discord           the settings (main admin only): client id, secret, guild id, role ids,
                       redirect uri, optional group. Shows only the last four characters of the
                       secret.
    /discord/test      "Test connection": asks Discord for the guild and its roles with a bot
                       token (optional) and says whether the settings work.
    /discord/login     start the OAuth2 login; /discord/callback finishes it.

Details: docs/code.md#deposits_discord
"""
import base64
import datetime
import json
import logging
import secrets
import urllib.parse

import fastapi
import fastapi.responses
import sqlalchemy as sa

import deposits_admin as admin
import deposits_auth
import deposits_discord
import deposits_login
import deposits_orm
import deposits_sharing
import deposits_util

logger = logging.getLogger('deposits_server')

KEY_BOT_TOKEN = 'discord_bot_token'      # encrypted like the client secret


def _settings_row(session):
    return deposits_discord.settings(session, with_secret=True)


def _page(title, body, here='/discord', request=None):
    """A page of this module. `admin` decides which side bar it gets, and the side bar links
    /me for a commander and /accounts for an admin - so it has to be the role of the account
    that asked, not always True: a commander on /me/discord with the admin menu found no way
    back to its profile. Without a request it stays the admin side bar (the pages that are
    admin-only anyway)."""
    role = admin._admin.get(None)
    is_admin = role == '' or (request is not None and getattr(request.state, 'admin', False))

    return admin._page(title, body, here, admin=is_admin)


def _map_rows(maps, groups):
    """The role mapping as a table: one line per Discord role that does something here."""
    if not maps:
        return ('<p class="dim">No Discord role does anything here yet: add one below, or map the '
                'roles you allowed above.</p>')

    names = {group.id: group.name for group in groups}
    lines = ''
    for role_id, row in sorted(maps.items(), key=lambda item: (item[1].role_name or item[0])):
        group = (f'{admin._e(names.get(row.group_id, "?"))} as {admin._e(row.group_role)}'
                 if row.group_id is not None else '')
        lines += (f'<tr><td class="mono">{admin._e(role_id)}</td>'
                  f'<td>{admin._e(row.role_name or "")}</td><td>{group}</td>'
                  f'<td>{admin._e(row.server_role or "")}</td>'
                  f'<td><form method="post" action="/discord/roles" class="inline">'
                  f'<input type="hidden" name="role_id" value="{admin._e(role_id)}">'
                  f'<input type="hidden" name="delete" value="1">'
                  f'<button class="ghost">remove</button></form></td></tr>')

    return ('<div class="panel"><div class="scroll"><table>'
            '<tr><th>Role ID</th><th>Name</th><th>Group</th><th>Role here</th><th></th></tr>'
            f'{lines}</table></div></div>')


def _hook_rows(session, groups):
    """The webhooks as a table: group, label, the webhook's id (never the URL), what it sends,
    and the buttons that change or drop it."""
    hooks = deposits_discord.all_webhooks(session)
    if not hooks:
        return '<p class="dim">No webhook yet.</p>'

    names = {group.id: group.name for group in groups}
    lines = ''
    for hook in hooks:
        url = deposits_discord.webhook_url(session, hook)
        kinds = ', '.join(title for kind, title in deposits_discord.WEBHOOK_KINDS
                          if getattr(hook, kind, False)) or '<span class="dim">nothing</span>'
        boxes = ''.join(
            f'<label class="check"><input type="checkbox" name="{kind}" value="1"'
            f'{" checked" if getattr(hook, kind, False) else ""}> {admin._e(title)}</label>'
            for kind, title in deposits_discord.WEBHOOK_KINDS)
        scope = ('<b>Whole team server</b>' if hook.group_id is None
                 else admin._e(names.get(hook.group_id, '?')))
        where = admin._e(deposits_discord.webhook_where(session, hook)) or \
            '<span class="dim">not looked up</span>'
        lines += (f'<tr><td>{scope}</td>'
                  f'<td>{admin._e(hook.label or "")}</td>'
                  f'<td>{where}</td>'
                  f'<td class="mono dim">{admin._e(deposits_discord.webhook_id(url))}</td>'
                  f'<td><form method="post" action="/discord/webhooks" class="acts">'
                  f'<input type="hidden" name="hook_id" value="{hook.id}">{boxes}'
                  f'<button>Save</button></form></td>'
                  f'<td><form method="post" action="/discord/webhooks" class="inline">'
                  f'<input type="hidden" name="hook_id" value="{hook.id}">'
                  f'<input type="hidden" name="delete" value="1">'
                  f'<button class="ghost">remove</button></form></td></tr>')

    return ('<div class="panel"><div class="scroll"><table>'
            '<tr><th>Scope</th><th>Name</th><th>Server and channel</th><th>Webhook id</th>'
            '<th>Send</th><th></th></tr>'
            f'{lines}</table></div></div>')


def _kinds_of(form):
    return [kind for kind, _ in deposits_discord.WEBHOOK_KINDS if form.get(kind)]


@admin.app.post('/discord/webhooks')
@admin._csrf
def save_webhook(request: fastapi.Request):
    """Add a webhook, change what an existing one sends, or remove it."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    form = request.state.form
    hook_id = (form.get('hook_id') or '').strip()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if hook_id.isdigit():
            hook = session.get(deposits_orm.GroupWebhook, int(hook_id))
            if hook is None:
                return admin._back('/discord?error=' + urllib.parse.quote('Unknown webhook.'))
            group = session.get(deposits_orm.Group, hook.group_id)
            if form.get('delete'):
                
                session.delete(hook)
                session.commit()
                logger.info(f'admin: discord webhook {hook_id} removed')

                return admin._back('/discord?done=' + urllib.parse.quote('Webhook removed.'))

            kinds = _kinds_of(form)
            deposits_discord.update_webhook(session, hook, label=(form.get('label') or '').strip()
                                            if form.get('label') is not None else None,
                                            kinds=kinds)
            
            session.commit()

            return admin._back('/discord?done=' + urllib.parse.quote('Webhook saved.'))

        url = (form.get('url') or '').strip()
        problem = deposits_discord.webhook_problem(url)
        if problem:
            return admin._back('/discord?error=' + urllib.parse.quote(problem))
        group_id = (form.get('group_id') or '').strip()
        team = group_id == deposits_discord.TEAM_SCOPE
        group = session.get(deposits_orm.Group, int(group_id)) if group_id.isdigit() else None
        if group is None and not team:
            return admin._back('/discord?error=' + urllib.parse.quote(
                'Pick the group this webhook belongs to, or the whole team server.'))
        kinds = _kinds_of(form)
        if not kinds:
            return admin._back('/discord?error=' + urllib.parse.quote(
                'Tick at least one thing the webhook should send.'))
        hook = deposits_discord.add_webhook(session, deposits_discord.TEAM_SCOPE if team
                                           else group.id, url,
                                           label=(form.get('label') or '').strip(), kinds=kinds)
        
        session.commit()
        hook_id = hook.id

    logger.info(f'admin: discord webhook {hook_id} for group {group_id} added')

    return admin._back('/discord?done=' + urllib.parse.quote(
        'Webhook added. Send a test message to see whether it works.'))


@admin.app.post('/discord/webhooks/test')
@admin._csrf
def test_webhook(request: fastapi.Request):
    """One test message into every webhook of a group, so the admin sees it arrive in Discord."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    group_id = (request.state.form.get('group_id') or '').strip()
    team = group_id == deposits_discord.TEAM_SCOPE
    with deposits_orm.SessionFactory() as session:
        group = session.get(deposits_orm.Group, int(group_id)) if group_id.isdigit() else None
        if group is None and not team:
            return admin._back('/discord?error=' + urllib.parse.quote('Pick a group.'))
        scope = deposits_discord.TEAM_SCOPE if team else group.id
        scope_name = 'the whole team server' if team else f'group {group.name}'
        hooks = deposits_discord.webhooks(session, scope)
        if not hooks:
            return admin._back('/discord?error=' + urllib.parse.quote(
                f'{scope_name.capitalize()} has no webhook yet.'))
        sent = 0
        failed = 0
        for hook in hooks:
            url = deposits_discord.webhook_url(session, hook)
            if not url:
                failed += 1
                continue
            status, answer = deposits_discord.post_webhook(
                url, f'**Test message** from the RhinoSpotter team server for {scope_name}: '
                     f'this channel gets the news.')
            if status in (200, 204):
                sent += 1
            else:
                failed += 1
                logger.warning(f'admin: webhook {hook.id} test failed: {status} '
                               f'{answer.get("message") or ""}')
        with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as write:
            
            write.commit()

    if failed:
        return admin._back('/discord?error=' + urllib.parse.quote(
            f'{sent} sent, {failed} refused by Discord. Check the URL and the channel.'))

    return admin._back('/discord?done=' + urllib.parse.quote(f'{sent} test message(s) sent.'))


def _owner_hooks(session, groups):
    """The webhooks of the groups this account runs, as blocks: one per webhook with its scope,
    server and channel, its switches, and a remove button."""
    blocks = ''
    for group in groups:
        hooks = deposits_discord.webhooks(session, group.id)
        if not hooks:
            blocks += (f'<div class="panel" style="padding:12px 16px"><b>{admin._e(group.name)}</b>'
                       f'<p class="dim">No webhook yet.</p></div>')
            continue

        rows = ''
        for hook in hooks:
            boxes = ''.join(
                f'<label class="check"><input type="checkbox" name="{kind}" value="1"'
                f'{" checked" if getattr(hook, kind, False) else ""}> {admin._e(title)}</label>'
                for kind, title in deposits_discord.WEBHOOK_KINDS)
            where = admin._e(deposits_discord.webhook_where(session, hook)) or \
                '<span class="dim">not looked up</span>'
            hook_id_text = deposits_discord.webhook_id(
                deposits_discord.webhook_url(session, hook))
            rows += (f'<tr><td>{where}</td>'
                     f'<td>{admin._e(hook.label or "")}</td>'
                     f'<td class="mono dim">{admin._e(hook_id_text)}</td>'
                     f'<td><form method="post" action="/groups/webhooks" class="acts">'
                     f'<input type="hidden" name="hook_id" value="{hook.id}">{boxes}'
                     f'<button>Save</button></form></td>'
                     f'<td><form method="post" action="/groups/webhooks" class="inline">'
                     f'<input type="hidden" name="hook_id" value="{hook.id}">'
                     f'<input type="hidden" name="delete" value="1">'
                     f'<button class="ghost">remove</button></form></td></tr>')

        blocks += (f'<div class="panel" style="padding:12px 16px"><b>{admin._e(group.name)}</b>'
                   f'<div class="scroll"><table>'
                   f'<tr><th>Server and channel</th><th>Name</th><th>Webhook id</th>'
                   f'<th>Send</th><th></th></tr>{rows}</table></div></div>')

    return blocks


@admin.app.get('/groups/webhooks')
def group_webhooks(request: fastapi.Request):
    """A group owner's own Discord webhooks: its groups, their webhooks, and the form to add one."""
    with deposits_orm.SessionFactory() as session:
        groups = deposits_discord.groups_managed(session, deposits_login.commander_of(request))
        blocks = _owner_hooks(session, groups)
        options = ''.join(f'<option value="{group.id}">{admin._e(group.name)}</option>'
                          for group in groups)

    if not groups:
        body = ('<p class="dim">You do not run a group yet: an admin makes you owner or admin of '
                'one on the groups page.</p>')
    else:
        body = (f'{blocks}<div class="panel" style="padding:12px 16px">'
                f'<h2>Add a webhook</h2>'
                f'<form method="post" action="/groups/webhooks" class="acts">'
                f'<label for="own_group" class="dim">Group</label>'
                f'<select id="own_group" name="group_id" required>{options}</select>'
                f'<label for="own_url" class="dim">Webhook URL</label>'
                f'<input id="own_url" name="url" autocomplete="off" '
                f'placeholder="https://discord.com/api/webhooks/...">'
                f'<label for="own_label" class="dim">Name for this page (optional)</label>'
                f'<input id="own_label" name="label" maxlength="100">'
                f'<label class="dim">Send</label>'
                + ''.join(f'<label class="check"><input type="checkbox" name="{kind}" value="1"'
                          f'{" checked" if kind == "on_new" else ""}> {admin._e(title)}</label>'
                          for kind, title in deposits_discord.WEBHOOK_KINDS)
                + f'<button class="primary">Add this webhook</button></form>'
                f'<form method="post" action="/groups/webhooks/test" class="acts">'
                f'<label for="own_test" class="dim">Test message into the group\'s channels</label>'
                f'<select id="own_test" name="group_id">{options}</select>'
                f'<button>Send a test message</button></form></div>'
                f'<p class="dim">The URL is a secret: it is stored encrypted, and the page shows '
                f'only the webhook id. The whole team server\'s own webhooks stay with an '
                f'admin.</p>')

    return admin._page('Discord webhooks of my groups', body, '/groups/webhooks')


def _owner_group(session, request, group_id):
    """The group of this account (owner/admin) or None."""
    if not group_id.isdigit():
        return None
    group = session.get(deposits_orm.Group, int(group_id))
    if group is None or not deposits_discord.manages(
            session, deposits_login.commander_of(request), group.id):
        return None

    return group


@admin.app.post('/groups/webhooks')
@admin._csrf
def save_group_webhook(request: fastapi.Request):
    """A group owner adds a webhook, changes what it sends, or removes it."""
    form = request.state.form
    hook_id = (form.get('hook_id') or '').strip()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if hook_id.isdigit():
            hook = session.get(deposits_orm.GroupWebhook, int(hook_id))
            group = session.get(deposits_orm.Group, hook.group_id) if hook is not None \
                and hook.group_id is not None else None
            if group is None or not deposits_discord.manages(
                    session, deposits_login.commander_of(request), group.id):
                return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
                    'That webhook belongs to another group.'))
            if form.get('delete'):
                
                session.delete(hook)
                session.commit()

                return admin._back('/groups/webhooks?done=' + urllib.parse.quote(
                    'Webhook removed.'))

            kinds = _kinds_of(form)
            deposits_discord.update_webhook(session, hook, kinds=kinds)
            
            session.commit()

            return admin._back('/groups/webhooks?done=' + urllib.parse.quote('Webhook saved.'))

        group = _owner_group(session, request, (form.get('group_id') or '').strip())
        if group is None:
            return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
                'Pick one of your groups.'))
        url = (form.get('url') or '').strip()
        problem = deposits_discord.webhook_problem(url)
        if problem:
            return admin._back('/groups/webhooks?error=' + urllib.parse.quote(problem))
        kinds = _kinds_of(form)
        if not kinds:
            return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
                'Tick at least one thing the webhook should send.'))
        deposits_discord.add_webhook(session, group.id, url,
                                     label=(form.get('label') or '').strip(), kinds=kinds)
        
        session.commit()

    return admin._back('/groups/webhooks?done=' + urllib.parse.quote(
        'Webhook added. Send a test message to see whether it works.'))


@admin.app.post('/groups/webhooks/test')
@admin._csrf
def test_group_webhook(request: fastapi.Request):
    """One test message into the webhooks of one of this account's groups."""
    with deposits_orm.SessionFactory() as session:
        group = _owner_group(session, request, (request.state.form.get('group_id') or '').strip())
        if group is None:
            return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
                'Pick one of your groups.'))
        hooks = deposits_discord.webhooks(session, group.id)
        if not hooks:
            return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
                f'Group {group.name} has no webhook yet.'))
        sent = failed = 0
        for hook in hooks:
            url = deposits_discord.webhook_url(session, hook)
            status, _answer = deposits_discord.post_webhook(
                url, f'**Test message** from the RhinoSpotter team server for group '
                     f'{group.name}: this channel gets the news.') if url else (0, {})
            sent += status in (200, 204)
            failed += status not in (200, 204)
        with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as write:
            
            write.commit()

    if failed:
        return admin._back('/groups/webhooks?error=' + urllib.parse.quote(
            f'{sent} sent, {failed} refused by Discord. Check the URL and the channel.'))

    return admin._back('/groups/webhooks?done=' + urllib.parse.quote(
        f'{sent} test message(s) sent.'))


@admin.app.post('/discord/roles')
@admin._csrf
def save_role_mapping(request: fastapi.Request):
    """One line of the role mapping: a Discord role -> a group and/or a server role. An empty
    line (no group, no role) or the remove button deletes it."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    form = request.state.form
    role_id = (form.get('role_id') or '').strip()
    if not role_id.isdigit():
        return admin._back('/discord?error=' + urllib.parse.quote(
            'The Discord role ID is a number: copy it from "Test connection".'))
    if form.get('delete'):
        with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
            deposits_discord.save_role_map(session, role_id)
            
            session.commit()

        return admin._back('/discord?done=' + urllib.parse.quote('Role removed.'))

    group_id = (form.get('group_id') or '').strip()
    server_role = (form.get('server_role') or '').strip()
    group_role = (form.get('group_role') or 'member').strip()
    if server_role and server_role not in deposits_orm.ROLES:
        return admin._back('/discord?error=' + urllib.parse.quote('Unknown server role.'))
    if not group_id and not server_role:
        return admin._back('/discord?error=' + urllib.parse.quote(
            'A role needs a group, a server role, or both: otherwise there is nothing to do.'))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        group = session.get(deposits_orm.Group, int(group_id)) if group_id.isdigit() else None
        if group_id and group is None:
            return admin._back('/discord?error=' + urllib.parse.quote('Unknown group.'))
        deposits_discord.save_role_map(session, role_id,
                                       role_name=(form.get('role_name') or '').strip(),
                                       group_id=group.id if group is not None else None,
                                       group_role=group_role, server_role=server_role or None)
        
        session.commit()

    return admin._back('/discord?done=' + urllib.parse.quote('Role saved.'))


@admin.app.get('/discord')
@admin._csrf
def discord_page(request: fastapi.Request, done: str = '', error: str = ''):
    """The settings page. Only the main admin (account "--") reaches it: the client secret is
    a credential for the whole server."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    with deposits_orm.SessionFactory() as session:
        row = _settings_row(session)
        bot_stored = deposits_discord._get(session, KEY_BOT_TOKEN)
        bot_mask = deposits_discord._mask(deposits_discord.decrypt(session, bot_stored) or '')
        gaps = deposits_discord.missing(session)
        groups = session.scalars(sa.select(deposits_orm.Group)
                                 .order_by(deposits_orm.Group.name)).all()
        group_choices = ''.join(
            f'<option value="{g.id}"{" selected" if g.id == row["group_id"] else ""}>'
            f'{admin._e(g.name)}</option>' for g in groups)
        sync_on = deposits_discord.sync_on(session)
        maps = deposits_discord.role_maps(session)
        map_rows = _map_rows(maps, groups)
        hook_rows = _hook_rows(session, groups)
        digest_hour, digest_minute = deposits_discord.digest_time(session)
        digest_when = f'{digest_hour:02d}:{digest_minute:02d}'
        group_options = (f'<option value="{deposits_discord.TEAM_SCOPE}">'
                         f'Whole team server</option>'
                         + ''.join(f'<option value="{g.id}">{admin._e(g.name)}</option>'
                                   for g in groups))

    with deposits_orm.SessionFactory() as session:
        on = deposits_discord.switched_on(session)
        hooks_on = deposits_discord.webhooks_on(session)
        digest_on = deposits_discord.digest_on(session)

    message = f'<p class="good">{admin._e(done)}</p>' if done else ''
    problem = f'<p class="bad">{admin._e(error)}</p>' if error else ''
    state = ('<p class="good">The Discord login is on.</p>' if not gaps else
             f'<p class="dim">The Discord login is off: {admin._e(", ".join(gaps))} missing.</p>')
    switch_form = (f'<form method="post" action="/discord/switch" class="acts">'
                   f'<input type="hidden" name="on" value="{"0" if on else "1"}">'
                   f'<button class="{"danger" if on else "primary"}">'
                   f'{"Turn the Discord integration off" if on else "Turn the Discord integration on"}'
                   f'</button></form>')
    switch_note = (
        '<p class="dim">Off: no Discord login and no role sync. Nothing is deleted - the '
        'settings, the role lines and the webhooks wait here, and switching on brings them back '
        'as they were. Webhook messages and the daily summary keep going; they have their own '
        'switches below.</p>' if on else
        '<p class="bad">The Discord login and the role sync are off. The settings below are kept '
        'and start working again as soon as it is switched on. Webhook messages and the daily '
        'summary are not affected.</p>')
    # Two switches of their own (2.0.66): a webhook and the daily summary are plain POSTs to a
    # URL - they need no bot, no app and no guild, so they run while the login is off.
    def own_switch(name, on_now, title, on_text, off_text):
        return (f'<form method="post" action="/discord/switch/{name}" class="acts">'
                f'<input type="hidden" name="on" value="{"0" if on_now else "1"}">'
                f'<button class="{"danger" if on_now else "primary"}">'
                f'{on_text if on_now else off_text}</button></form>'
                f'<p class="{"good" if on_now else "dim"}">{title} is '
                f'{"on" if on_now else "off"}.</p>')

    hooks_switch = own_switch('webhooks', hooks_on, 'Webhook messages',
                              'Turn the webhook messages off', 'Turn the webhook messages on')
    digest_switch = own_switch('digest', digest_on, 'The daily summary',
                               'Turn the daily summary off', 'Turn the daily summary on')
    switch_panel = (f'<div class="panel" style="padding:16px"><h2>Discord integration</h2>'
                    f'{switch_note}{switch_form}'
                    f'<h2 style="margin-top:18px">Webhook messages and daily summary</h2>'
                    f'<p class="dim">These two work without the Discord login and without the '
                    f'main switch: a webhook is a plain POST to its URL, no bot and no app '
                    f'needed. Each has its own switch here.</p>'
                    f'{hooks_switch}{digest_switch}</div>')
    secret_hint = (f'<p class="dim">A client secret is stored (ends {admin._e(row["secret_mask"])}). '
                   f'Leave the field empty to keep it, type a new one to replace it.</p>'
                   if row['has_secret'] else
                   '<p class="dim">No client secret stored yet.</p>')
    bot_hint = (f'<p class="dim">A bot token is stored (ends {admin._e(bot_mask)}). The login, '
                f'the roles and the role sync work without it: they use the Discord app and the '
                f'member\'s own login. Only "Test connection" asks the bot.</p>'
                if bot_stored else
                '<p class="dim">No bot token, and none is needed: the login and the role sync '
                'read the member\'s roles with their own Discord login. Only "Test connection" '
                'would ask a bot, and works without one.</p>')
    bot_clear_button = (f'<input type="hidden" name="csrf" value="{admin._e(admin._CSRF.get())}">')
    roles = ', '.join(row['role_ids']) or '(none)'
    group_role_choices = ''.join(f'<option value="{r}">{r}</option>'
                                 for r in deposits_discord.GROUP_ROLES)
    server_role_choices = ('<option value="">(leave it as it is)</option>'
                           + ''.join(f'<option value="{r}">{r}</option>'
                                     for r in deposits_orm.ROLES))

    return _page('Discord', f"""
{message}{problem}
{switch_panel}
<div class="panel" style="padding:16px">
{state}
<p class="dim">A Discord application is needed for this: <a
href="https://discord.com/developers/applications" target="_blank" rel="noreferrer">Developer
Portal</a> → New Application → OAuth2. Put the redirect below in as a Redirect URL there, exactly
as it is written here.</p>
<p class="dim">Redirect URL to register at Discord: <span class="mono">{admin._e(row["redirect_uri"] or "http://127.0.0.1:9001/discord/callback")}</span></p>
</div>
<div class="panel" style="padding:16px">
<form method="post" action="/discord" class="acts">
<label for="client_id" class="dim">Client ID</label>
<input id="client_id" name="client_id" value="{admin._e(row["client_id"])}" autocomplete="off">
<label for="client_secret" class="dim">Client secret</label>
<input id="client_secret" name="client_secret" type="password" value="" autocomplete="off"
       placeholder="{'unchanged' if row['has_secret'] else ''}">
{secret_hint}
<label for="guild_id" class="dim">Guild ID</label>
<input id="guild_id" name="guild_id" value="{admin._e(row["guild_id"])}" autocomplete="off">
<label for="role_ids" class="dim">Allowed role IDs (one per line or comma separated)</label>
<textarea id="role_ids" name="role_ids" rows="3">{admin._e(chr(10).join(row["role_ids"]))}</textarea>
<p class="dim">Stored: {admin._e(roles)}</p>
<label for="redirect_uri" class="dim">Redirect URL</label>
<input id="redirect_uri" name="redirect_uri" value="{admin._e(row["redirect_uri"])}"
       placeholder="http://127.0.0.1:9001/discord/callback">
<label for="group_id" class="dim">Put new members into this group (optional)</label>
<select id="group_id" name="group_id"><option value="">(no group)</option>{group_choices}</select>
<label for="sync" class="dim">Role sync</label>
<label class="check"><input type="checkbox" id="sync" name="sync" value="1"
{' checked' if sync_on else ''}> Take roles and groups from Discord at every login</label>
<label for="bot_token" class="dim">Bot token (optional: only for "Test connection")</label>
<input id="bot_token" name="bot_token" type="password" value="" autocomplete="off"
       placeholder="{'unchanged' if bot_stored else 'not needed for the login'}">
{bot_hint}
<button class="primary">Save</button>
</form>
{f'<form method="post" action="/discord/bot/clear" class="acts">{bot_clear_button}'
 f'<button class="danger">Remove the stored bot token</button></form>' if bot_stored else ''}
<form method="post" action="/discord/test"><button>Test connection</button></form>
</div>
<p class="dim">The client secret and the bot token are stored encrypted in the database; the page
shows only their last four characters. Log in with Discord: <span class="mono">/discord/login</span>
(link it on the login page once the settings are complete).</p>
<h2>What a Discord role does here</h2>
<p class="dim">A member's Discord roles decide, at every login, which group it joins and which role
its commander name gets. A role without a line here does nothing - and takes nothing away: a role
an admin gave by hand stays until someone changes it. Roles without an entry in the allowed list
above cannot log in at all.</p>
{map_rows}
<form method="post" action="/discord/roles" class="acts">
<label for="role_id" class="dim">Discord role ID</label>
<input id="role_id" name="role_id" placeholder="copy it from Test connection" autocomplete="off">
<label for="role_name" class="dim">Its name (only for this page)</label>
<input id="role_name" name="role_name" placeholder="Rhino-Miner" autocomplete="off">
<label for="map_group" class="dim">Put the member into this group</label>
<select id="map_group" name="group_id"><option value="">(no group)</option>{group_choices}</select>
<label for="group_role" class="dim">... as</label>
<select id="group_role" name="group_role">{group_role_choices}</select>
<label for="server_role" class="dim">Give its commander name this role</label>
<select id="server_role" name="server_role">{server_role_choices}</select>
<button>Save this role</button>
</form>
<p class="dim">A line with neither a group nor a role is deleted.</p>
<h2>Webhooks</h2>
<p class="dim">A group - or the whole team server - can post its news into a Discord channel:
paste the channel's webhook URL (the server and channel are read from Discord once, so webhooks of
different Discord servers are easy to tell apart)
(Channel → Edit Channel → Integrations → Webhooks → Copy Webhook URL). The URL is a secret - anyone
holding it can post - so it is stored encrypted and shown only by its id.</p>
{hook_rows}
<form method="post" action="/discord/webhooks" class="acts">
<label for="hook_group" class="dim">Group</label>
<select id="hook_group" name="group_id" required>{group_options}</select>
<label for="hook_url" class="dim">Webhook URL</label>
<input id="hook_url" name="url" autocomplete="off"
       placeholder="https://discord.com/api/webhooks/...">
<label for="hook_label" class="dim">Name for this page (optional)</label>
<input id="hook_label" name="label" placeholder="e.g. #finds" maxlength="100">
<label class="dim">Send</label>
<label class="check"><input type="checkbox" name="on_new" value="1" checked> a new find</label>
<label class="check"><input type="checkbox" name="on_depleted" value="1"> a find is depleted</label>
<label class="check"><input type="checkbox" name="on_member" value="1"> a new member</label>
<label class="check"><input type="checkbox" name="on_digest" value="1"> the daily summary
({digest_when}, the group's new finds of the day; nothing when there were none)</label>
<button class="primary">Add this webhook</button>
</form>
<form method="post" action="/discord/webhooks/test" class="acts">
<label for="test_group" class="dim">Test message into the group's channels</label>
<select id="test_group" name="group_id">{group_options}</select>
<button>Send a test message</button>
</form>
<form method="post" action="/discord/digest-time" class="acts">
<label for="digest_time" class="dim">Time of the daily summary</label>
<input id="digest_time" name="time" value="{digest_when}" size="6" maxlength="5"
       placeholder="18:00" required>
<button>Save the time</button></form>
<p class="dim">The time is the server's local time (Europe/Berlin, one hour ahead of UTC all
year). A summary that is missed while the server is off is not sent later.</p>""", '/discord')


@admin.app.post('/discord/digest-time')
@admin._csrf
def save_digest_time(request: fastapi.Request):
    """Pick the local time the daily summary goes out (18:00 by default)."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    given = deposits_discord.parse_digest_time(request.state.form.get('time', ''))
    if given is None:
        return admin._back('/discord?error=' + urllib.parse.quote(
            'Type the time as HH:MM, between 00:00 and 23:59.'))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposits_discord.set_digest_time(session, *given)
        
        session.commit()

    return admin._back('/discord?done=' + urllib.parse.quote(
        f'The daily summary goes out at {given[0]:02d}:{given[1]:02d} from now on.'))


@admin.app.post('/discord/switch/{name}')
@admin._csrf
def switch_part(request: fastapi.Request, name: str):
    """The webhook messages' or the daily summary's own switch (2.0.66). It does not touch the
    Discord login: a webhook and a summary are plain POSTs and work without it."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    if name not in ('webhooks', 'digest'):
        raise fastapi.HTTPException(404)

    on = (request.state.form.get('on') or '') == '1'
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if name == 'webhooks':
            deposits_discord.set_webhooks(session, on)
        else:
            deposits_discord.set_digest(session, on)
        session.commit()

    logger.info(f'admin: discord {name} switched {"on" if on else "off"}')

    return admin._back('/discord?done=' + urllib.parse.quote(
        ('The webhook messages are on again.' if on else
         'The webhook messages are off: nothing is posted, the webhooks stay as they are.')
        if name == 'webhooks' else
        ('The daily summary is on again.' if on else
         'The daily summary is off: no summary is posted, the time stays as it is.')))


@admin.app.post('/discord/switch')
@admin._csrf
def switch_discord(request: fastapi.Request):
    """The main admin's switch for the whole Discord integration: off means no Discord login, no
    role sync, no webhook message and no daily digest. Nothing is deleted - the settings, the role
    lines and the webhooks wait, and switching on brings them back as they were."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    on = (request.state.form.get('on') or '') == '1'
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposits_discord.switch(session, on)
        
        session.commit()

    logger.info(f'admin: discord integration switched {"on" if on else "off"}')

    return admin._back('/discord?done=' + urllib.parse.quote(
        'The Discord integration is on again: the login, the role sync, the webhooks and the '
        'daily summary work as they did.' if on else
        'The Discord integration is off. No Discord login, no role sync, no webhook message and '
        'no daily summary; the settings stay as they are.'))


@admin.app.post('/discord')
@admin._csrf
def save_discord(request: fastapi.Request):
    """Save the settings. An empty secret field keeps the stored one; a typed one replaces it."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    form = request.state.form
    role_ids = [r.strip() for r in (form.get('role_ids') or '').replace(',', '\n').split('\n')
                if r.strip()]
    bad = [r for r in role_ids if not r.isdigit()]
    if bad:
        return admin._back('/discord?error=' + urllib.parse.quote(
            f'Role IDs are numbers from Discord, not names: {", ".join(bad[:3])}'))
    guild_id = (form.get('guild_id') or '').strip()
    if guild_id and not guild_id.isdigit():
        return admin._back('/discord?error=' + urllib.parse.quote(
            'The guild ID is a number (right click the server with the developer mode on).'))
    client_id = (form.get('client_id') or '').strip()
    if client_id and not client_id.isdigit():
        return admin._back('/discord?error=' + urllib.parse.quote(
            'The client ID is the Application ID, a number.'))
    redirect = (form.get('redirect_uri') or '').strip()
    if redirect and not redirect.startswith(('http://', 'https://')):
        return admin._back('/discord?error=' + urllib.parse.quote(
            'The redirect URL starts with http:// or https://.'))
    group_id = (form.get('group_id') or '').strip()

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        secret = (form.get('client_secret') or '').strip()
        bot = (form.get('bot_token') or '').strip()
        deposits_discord.save(session,
                              client_id=client_id, client_secret=secret or None,
                              guild_id=guild_id, role_ids=role_ids,
                              redirect_uri=redirect or '',
                              group_id=int(group_id) if group_id.isdigit() else None)
        if bot:
            deposits_discord._set(session, KEY_BOT_TOKEN, deposits_discord.encrypt(session, bot))
        deposits_discord.set_sync(session, bool(form.get('sync')))
        
        session.commit()

    logger.info(f'admin: discord settings saved ({len(role_ids)} role ids)')

    return admin._back('/discord?done=' + urllib.parse.quote('Settings saved.'))


@admin.app.post('/discord/bot/clear')
@admin._csrf
def clear_bot_token(request: fastapi.Request):
    """Throw the stored bot token away (2.0.66). Nothing else changes: the login, the roles and
    the role sync never used it, only "Test connection" did."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.Setting, KEY_BOT_TOKEN)
        if row is not None:
            session.delete(row)
        deposits_util.audit(session, 'discord.bot.clear',
                            actor=admin._admin.get(None) or 'main', subject='bot token')
        session.commit()

    logger.info('admin: stored discord bot token removed')

    return admin._back('/discord?done=' + urllib.parse.quote(
        'The bot token is gone. The login and the role sync keep working; "Test connection" '
        'checks the settings without a bot from now on.'))


@admin.app.post('/discord/test')
@admin._csrf
def test_discord(request: fastapi.Request):
    """Check the settings. With a bot token: ask Discord whether the bot is on that guild and
    which roles it has, and show them with their IDs (so the role IDs can be copied from here).
    Without a bot token (2.0.66): check the shape of the settings and say what a login needs."""
    if request.state.account_id != deposits_orm.ACCOUNT_SYSTEM[0]:
        return admin._text('Not allowed for this account: ask an admin of this team server.', 403)

    with deposits_orm.SessionFactory() as session:
        row = _settings_row(session)
        bot = deposits_discord.decrypt(session, deposits_discord._get(session, KEY_BOT_TOKEN))
        gaps = deposits_discord.missing(session)

    if not bot:
        lines = ''.join(f'<tr><td>{admin._e(gap)}</td><td class="bad">missing</td></tr>'
                        for gap in gaps)
        done = ''.join(f'<tr><td>{admin._e(what)}</td><td class="good">set</td></tr>'
                       for what in ('client id', 'client secret', 'guild id',
                                    'at least one role id') if what not in gaps)
        redirect = row['redirect_uri'] or '(not set: ask the admin for the redirect URL)'

        return _page('Discord connection', f"""
<p class="dim">No bot token is stored, so this checks the settings only - that is all the login
needs.</p>
<div class="panel"><div class="scroll"><table>
<tr><th>What the login needs</th><th></th></tr>{done}{lines}</table></div></div>
<p class="dim">Redirect URL: <span class="mono">{admin._e(redirect)}</span><br>
The login reads the member's roles with their own Discord login; a bot would only be needed to
ask Discord about the guild from here.</p>
<p class="dim"><a href="/discord">Back to the Discord settings</a></p>""", '/discord')

    if not row['guild_id']:
        return admin._back('/discord?error=' + urllib.parse.quote('No guild ID stored.'))

    name, roles, problem = deposits_discord.guild(bot, row['guild_id'])
    if problem is not None:
        return admin._back('/discord?error=' + urllib.parse.quote(
            f'Discord answered: {problem}. Check the guild ID and that the bot is on the server.'))

    wanted = set(row['role_ids'])
    lines = ''.join(f'<tr><td class="mono">{admin._e(role_id)}</td><td>{admin._e(role_name)}</td>'
                    f'<td>{"<span class=\'badge trial\'>ALLOWED</span>" if role_id in wanted else ""}'
                    f'</td></tr>' for role_id, role_name in roles)
    unknown = [r for r in row['role_ids'] if r not in {role_id for role_id, _ in roles}]

    return _page('Discord connection', f"""
<p class="good">Connected to <b>{admin._e(name)}</b> ({admin._e(row["guild_id"])}).</p>
{f'<p class="bad">Not on this server: {admin._e(", ".join(unknown))}</p>' if unknown else ''}
<div class="panel"><div class="scroll"><table>
<tr><th>Role ID</th><th>Name</th><th></th></tr>{lines}</table></div></div>
<p class="dim"><a href="/discord">Back to the Discord settings</a></p>""", '/discord')


# --- the login itself -----------------------------------------------------

@admin.app.get('/discord/login')
def discord_login(request: fastapi.Request, next: str = '/', consent: str = ''):
    """Start the Discord login: a fresh state into a short-lived cookie, then off to Discord."""
    with deposits_orm.SessionFactory() as session:
        on = deposits_discord.enabled(session)
        row = _settings_row(session)
    admin.logger.info(f'discord: login asked, enabled={on} next={next!r} '
                      f'who={admin._admin.get(None)!r} sent={_sent(request)}')
    if not on:
        return admin._back('/login?error=' + urllib.parse.quote(
            'The Discord login is not set up on this server: use your account and password.'))

    if not next.startswith('/') or next.startswith('//'):
        next = '/'
    state = deposits_discord.new_state()
    # next rides in the state cookie: the callback has to know where the browser wanted to go.
    # consent=1 only when a new scope was added: Discord asks once, then remembers.
    response = admin._back(deposits_discord.authorize_url(row, state + '|' + next,
                                                         consent=consent == '1'))

    return deposits_discord.state_cookie(response, state + '|' + next)


@admin.app.get('/discord/callback')
def discord_callback(request: fastapi.Request, code: str = '', state: str = '',
                     error: str = '', error_description: str = ''):
    """Discord sends the browser back here. Check the state, exchange the code, then the guild
    member and its roles: only a member with an allowed role gets a session."""
    cookie = urllib.parse.unquote(request.cookies.get(deposits_discord.STATE_COOKIE) or '')
    admin.logger.info(f'discord: callback code={bool(code)} error={error!r} '
                      f'sent={_sent(request)} state_cookie={bool(cookie)}')
    if error:
        return admin._back('/login?error=' + urllib.parse.quote(
            f'Discord said no: {error_description or error}'))
    if not deposits_discord.state_ok(cookie, state) or not code:
        return admin._back('/login?error=' + urllib.parse.quote(
            'That Discord login did not come back from this browser: start it again.'))

    next = state.split('|', 1)[1] if '|' in state else '/'
    if not next.startswith('/') or next.startswith('//'):
        next = '/'
    client = request.client.host if request.client else '?'

    # A round trip started from a profile ties this Discord user to the account that started it:
    # it never makes an account of its own (that was how a second account appeared).
    tie_account = deposits_discord.tie_of(request, state)
    admin.logger.info(f'discord: callback tie_of={tie_account!r} next={next!r}')

    already_tied = False
    with deposits_orm.SessionFactory() as session:
        row = _settings_row(session)
        if not row['client_id'] or not row['client_secret']:
            return admin._back('/login?error=' + urllib.parse.quote(
                'The Discord login is not set up on this server.'))

        if tie_account is not None:
            # Started from /me/discord: the account is the one that started it, not a new one.
            # The code is exchanged right here (a second exchange answered `invalid_grant`, which
            # looked like Discord refusing a wrong code) and the tie form is rendered in this
            # very answer - no redirect to /me/discord/done: that redirect was answered but never
            # followed by the browser, and the member landed on /login instead.
            logger.info(f'discord: tie, exchanging the code (account {tie_account})')
            tied_id, tied_name, tied_roles, problem = _discord_who(code, row, session)
            logger.info(f'discord: tie, code exchanged: id={tied_id!r} problem={problem!r}')
            if problem is not None:
                return admin._back('/me/discord?error=' + urllib.parse.quote(problem))
            tie = (tie_account, tied_id, tied_name, tied_roles)
            # The page for the member that started the tie: same answer, no second request.
            response = _tie_answer(request, tie)
            logger.info(f'discord: tie, page rendered for account {tie_account}')

            return response

        # A tie from the profile is decided above (the code is spent there): only a login goes
        # on from here.
        token, problem = deposits_discord.exchange_code(row, code)
        if token is None:
            return admin._back('/login?error=' + urllib.parse.quote(
                f'Discord refused the login: {problem}'))

        user_id, user_name, problem = deposits_discord.whoami(token)
        if user_id is None:
            return admin._back('/login?error=' + urllib.parse.quote(
                f'Discord did not say who you are: {problem}'))

        roles, nick, problem = deposits_discord.member(token, row['guild_id'])
        if problem is not None:
            return admin._back('/login?error=' + urllib.parse.quote(
                f'Discord could not read your roles: {problem}'))
        if roles is None:
            return admin._text_page('Not on the team server',
                                      f'<p class="dim">Your Discord account is not a member of the '
                                      f'server this team server belongs to. Join it first, then '
                                      f'try again.</p>')
        if not deposits_discord.allowed(roles, row['role_ids']):
            return admin._text_page('No access',
                                      '<p class="dim">You are on the Discord server, but without a '
                                      'role that may use this team server. Ask an admin for the '
                                      'role.</p>')

        account = deposits_discord.user_of(session, user_id)
        if account is None:
            # First login: make the account. The Discord check was the approval (the guild
            # membership with an allowed role), so no admin has to say yes afterwards.
            wanted = (nick or user_name or f'Discord {user_id}')[:admin.MAX_NAME]
            name = wanted
            taken = session.scalar(sa.select(deposits_orm.Account)
                                   .where(deposits_orm.Account.name == name))
            if taken is not None:
                name = f'{wanted[:admin.MAX_NAME - 6]} ({user_id[-4:]})'
            commander = session.scalar(sa.select(deposits_orm.Commander)
                                       .where(deposits_orm.Commander.name == name))
            if commander is None:
                try:
                    commander = deposits_util.add_commander(session, name)
                except ValueError:
                    return admin._back('/login?error=' + urllib.parse.quote(
                        'That commander name is taken. Ask an admin to link your Discord account '
                        'to your existing account.'))
            account = deposits_sharing.new_account(session, commander)
            if account.name != name:
                # new_account() gave back an account that already had this name: not ours.
                return admin._back('/login?error=' + urllib.parse.quote(
                    'That commander name is taken. Ask an admin to link your Discord account to '
                    'your existing account.'))
            account.approved_time = admin._now()
            account.must_change_pw = False
            deposits_util.audit(session, 'account.discord', account_id=account.id,
                                actor='discord', subject=name,
                                detail={'discord_id': user_id, 'name': user_name},
                                client=client, now=admin._now())
            logger.info(f'discord: {user_name!r} ({user_id}) made account {account.id} ({name!r})')
        elif not account.approved_time:
            account.approved_time = admin._now()

        # The tie state is read BEFORE link(): link() sets the id, and a question after it always
        # said "already tied" - every login of a fresh member skipped the page (e2e 30/31).
        already_tied = account.discord_id == str(user_id)
        deposits_discord.link(session, account, user_id)
        done = deposits_discord.apply_roles(session, account, roles)
        if done:
            deposits_util.audit(session, 'discord.sync', account_id=account.id, actor='discord',
                                subject=account.name, detail=done, client=client,
                                now=admin._now())
            logger.info(f'discord: sync for {account.name!r}: {done}')
        token_value, _ = deposits_auth.login(session, account, client)
        account.last_login = admin._now()
        session.commit()
        account_id = account.id
        # The main name is the session's commander (deposits_auth.login reads it): it has to be
        # approved and live, or the guard drops the session on the very next request.

    # The page after the login offers the link to an account the member already had; asking here
    # (once) beats a wrong second account that an admin has to clean up. It was skipped for an
    # admin account - but a fresh Discord account is admin as soon as a mapped role says so
    # (apply_roles runs above), which is exactly the member who must be asked. Only the login of
    # account "--" itself goes straight on now. A login started from the profile already knows
    # its account: it goes on to /me/discord/done instead.
    # The question "do you have an account here?" is for a member who was never asked before: the
    # tie is a one-off. Once the Discord user is tied to an account, every later login only logs
    # in - asking again offered to tie the account to itself, which started the whole process a
    # second time (the user's report). `already` is read from the row as it was before this login
    # touched it.
    welcome = (not next.startswith('/me/discord/done')
               and account_id != deposits_orm.ACCOUNT_SYSTEM[0]
               and not already_tied)

    # The side bar of the pages this module renders reads the login from `_admin`, and this view
    # is one of the open paths (a visitor without a session starts the login here): put the
    # session's name there, or /discord/start would see nobody and send the browser to /login.
    admin._admin.set(account.name)
    admin.logger.info(f'discord: back to {next!r} as {account.name!r} '
                      f'cookie={token_value[:8]} user={user_id} welcome={welcome} '
                      f'tied_before={already_tied}')

    # The browser goes to /discord/start and reads the page there, like it does for every other
    # page: the answer here is a redirect with the session cookie, nothing more. (Rendering the
    # page in this answer put the session cookie and the page in the same response - and a browser
    # that does not take a cookie out of that answer ends up on /login, the user's report.)
    # Not a redirect: the browser is already in the answer of the Discord page, and its cookie
    # has to be set in the answer to a GET the browser made itself. So the page is rendered here,
    # with the cookie in the same answer (that was never the problem - the redirect was).
    response = _welcome(account.name, done, '', request, asked=welcome) if welcome \
        else admin._back(next)
    # deposits_login.COOKIE, not deposits_auth.SESSION_COOKIE: the guard reads the session from
    # the login module's cookie. The other name was a cookie the UI never looks at - the browser
    # was sent to /discord/start without a session and landed on /login.
    admin._with_cookie(request, response, admin.deposits_login.COOKIE, token_value,
                       admin.deposits_login.SESSION_S)
    response.delete_cookie(deposits_discord.STATE_COOKIE, path='/')
    admin._drop_old_cookies(response)
    deposits_discord.drop_tie(response)
    deposits_discord.pending_cookie(response, user_id, roles)

    return response


# --- tying a Discord login to an account from the profile -----------------
#
# The page after the Discord login asks this too, but a member who was never asked (or who logged
# in again with the password while the page was on screen) can do it here, with a live session:
# the way in does not depend on a cookie that may have been dropped on the way.

@admin.app.get('/me/discord')
def me_discord(request: fastapi.Request, error: str = '', done: str = ''):
    """Tie a Discord account to the logged-in account, or take the tie off again. The Discord
    account is confirmed by its own OAuth login: only its owner can answer Discord's page."""
    if request.state.account_id is None:
        return admin._back('/login')

    with deposits_orm.SessionFactory() as session:
        # The tie does not need the main switch (2.0.66): it needs the app, the guild and the
        # role list - the same check the login runs.
        if not deposits_discord.tie_ready(session):
            return admin._back('/me?error=' + urllib.parse.quote(
                'Tying a Discord login is not set up on this server: ask an admin.'))
        account = session.get(deposits_orm.Account, request.state.account_id)
        if account is None:
            return admin._back('/login')
        linked = account.discord_id or ''
        name = account.name

    problem = f'<p class="bad">{admin._e(error)}</p>' if error else ''
    good = f'<p class="good">{admin._e(done)}</p>' if done else ''
    if linked:
        state = (f'<p>This account logs in with Discord user <code>{admin._e(linked)}</code>.</p>'
                 f'<form method="post" action="/me/discord/unlink" class="acts">'
                 f'<input type="hidden" name="csrf" value="{admin._e(admin._CSRF.get())}">'
                 f'<button>Take the Discord login off</button></form>')
    else:
        # A link, not a form: a GET form works without a token, but a plain link is one click
        # and cannot be mistaken for a form that does nothing.
        state = ('<p>No Discord login is tied to this account yet.</p>'
                 '<p><a class="button" href="/me/discord/start">'
                 'Tie a Discord login to this account</a></p>')

    return admin._page('Discord login', f"""
{problem}{good}
<div class="panel" style="max-width:560px;padding:16px">
<p>You are <b>{admin._e(name)}</b> here.</p>
{state}
</div>
<p class="dim">The Discord login is a second way in: your name and password keep working.</p>
""", '/me', )


@admin.app.get('/me/discord/start')
def me_discord_start(request: fastapi.Request):
    """Off to Discord: the callback ties the Discord user it comes back with to this account."""
    if request.state.account_id is None:
        return admin._back('/login')

    with deposits_orm.SessionFactory() as session:
        if not deposits_discord.tie_ready(session):
            return admin._back('/me?error=' + urllib.parse.quote(
                'Tying a Discord login is not set up on this server: ask an admin.'))
        row = _settings_row(session)

    state = deposits_discord.new_state()
    # Discord sends the browser back to the registered redirect URI, so this way ends on the
    # login callback, which looks at the `next` in the state and hands over to /me/discord/done.
    response = fastapi.responses.RedirectResponse(
        deposits_discord.authorize_url(row, state + '|/me/discord/done'), status_code=303)
    deposits_discord.state_cookie(response, state + '|/me/discord/done')

    # This round trip ties a login to an account that is already logged in: the callback must not
    # make a new account when Discord comes back (that was how a second account appeared).
    return deposits_discord.tie_cookie(response, state + '|/me/discord/done',
                                       request.state.account_id)


def _discord_who(code, row, session):
    """Exchange the code and read who it is and what roles it has: (user_id, user_name, roles,
    problem). `problem` is the sentence to show, or None."""
    token, problem = deposits_discord.exchange_code(row, code)
    if token is None:
        return None, None, None, f'Discord refused the login: {problem}'
    user_id, user_name, problem = deposits_discord.whoami(token)
    if user_id is None:
        return None, None, None, f'Discord did not say who you are: {problem}'
    roles, nick, problem = deposits_discord.member(token, row['guild_id'])
    if problem is not None:
        return None, None, None, f'Discord could not read your roles: {problem}'
    if roles is None:
        return None, None, None, ('That Discord account is not on the server this team server '
                                  'belongs to.')
    if not deposits_discord.allowed(roles, row['role_ids']):
        return None, None, None, ('That Discord account is on the server, but without a role '
                                  'that may use this team server.')

    return user_id, user_name, roles, None


def _tie_answer(request, tie):
    """The answer to a tie started from the profile: the confirmation page in this very
    response, with the Discord user in the ticket cookie. No redirect - that redirect was
    answered but never followed, and the member landed on /login instead."""
    response = _tie_page(request, account_id=tie[0])
    deposits_discord.ticket_cookie(response, tie[1], tie[2], tie[3])
    response.delete_cookie(deposits_discord.STATE_COOKIE, path='/')
    deposits_discord.drop_tie(response)

    return response


def _tie_page(request, error='', done='', asked=True, account_id=None):
    """The tie form: the Discord login has been confirmed by Discord (and is in a ticket cookie);
    the member types its own password once more, then the tie is made.

    `account_id` is for the callback, which builds this page in the very answer that carries the
    session cookie: there the guard saw no session and set request.state.account_id to the system
    account, so the page asked that one for a password and said "no password yet"."""
    if account_id is None:
        account_id = request.state.account_id

    with deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        if account is None:
            return admin._back('/login')
        name = account.name
        has_password = bool(account.password_hash)

    problem = f'<p class="bad">{admin._e(error)}</p>' if error else ''
    good = f'<p class="good">{admin._e(done)}</p>' if done else ''
    if not has_password:
        form = ('<p class="dim">This account has no password yet, so the tie cannot be confirmed '
                'here: set a password on your profile first, then try again.</p>')
    elif asked:
        form = f"""
<p>Discord has confirmed who you are. One more step, so that nobody at an open browser can tie
its own Discord login to this account: type <b>your password</b> for {admin._e(name)}.</p>
<form method="post" action="/me/discord/done" class="acts">
<input type="hidden" name="csrf" value="{admin._e(admin.deposits_login.csrf_of(request))}">
<label for="password" class="dim">Your password</label>
<input id="password" name="password" type="password" autocomplete="current-password">
<button class="primary">Tie this Discord login to {admin._e(name)}</button>
</form>
<p class="dim"><a href="/me/discord">Cancel</a></p>"""
    else:
        form = '<p class="dim">Start the tie again from <a href="/me/discord">your profile</a>.</p>'

    return admin._page('Tie the Discord login', f"""
{problem}{good}
<div class="panel" style="max-width:560px;padding:16px">
{form}
</div>
""", '/me/discord')


def _tie_finish(request, user_id, user_name, roles):
    """Make the tie for the logged-in account: the checks of /me/discord/done, the audit line."""
    client = request.client.host if request.client else '?'
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, request.state.account_id)
        if account is None:
            return admin._back('/login')
        other = deposits_discord.user_of(session, user_id)
        if other is not None and other.id != account.id:
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                f'That Discord user already logs in as {other.name}: ask an admin.'))
        if account.discord_id and account.discord_id != user_id:
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                'This account already logs in with another Discord user: take that one off '
                'first.'))
        if not deposits_discord.link(session, account, user_id):
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                'That Discord user already logs in with another account: ask an admin.'))
        done = deposits_discord.apply_roles(session, account, roles)
        deposits_util.audit(session, 'account.discord.link', account_id=account.id,
                            actor=account.name, subject=account.name,
                            detail={'discord_id': user_id, 'name': user_name, 'roles': done or None,
                                    'by': 'the member itself, from its profile, with its password'},
                            client=client, now=admin._now())
        name = account.name
        session.commit()

    logger.info(f'discord: {user_id} tied to account {name!r} from the profile')
    response = admin._back('/me/discord?done=' + urllib.parse.quote(
        'Your Discord login is now tied to this account.'))
    deposits_discord.drop_state(response)
    deposits_discord.drop_ticket(response)

    return deposits_discord.drop_tie(response)


@admin.app.get('/me/discord/done')
def me_discord_done(request: fastapi.Request, code: str = '', state: str = '',
                    error: str = '', error_description: str = ''):
    """Discord comes back here after /me/discord/start. The Discord login is checked here (the
    guild and a role that may use this server) and kept in a ticket cookie; the tie itself needs
    the account's own password on top (POST of this same path), so a click from an open browser
    cannot tie a stranger's Discord login to the account."""
    if request.state.account_id is None:
        return admin._back('/login')
    if error:
        return admin._back('/me/discord?error=' + urllib.parse.quote(
            f'Discord said no: {error_description or error}'))
    if not code or not deposits_discord.state_ok(
            urllib.parse.unquote(request.cookies.get(deposits_discord.STATE_COOKIE) or ''),
            state):
        return admin._back('/me/discord?error=' + urllib.parse.quote(
            'That Discord login did not come back from this browser: start it again.'))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = _settings_row(session)
        if not row['client_id'] or not row['client_secret']:
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                'The Discord login is not set up on this server.'))
        user_id, user_name, roles, problem = _discord_who(code, row, session)
        if problem is not None:
            return admin._back('/me/discord?error=' + urllib.parse.quote(problem))

    response = _tie_page(request)
    deposits_discord.ticket_cookie(response, user_id, user_name, roles)
    deposits_discord.drop_state(response)

    return response


@admin.app.post('/me/discord/done')
@admin._csrf
def me_discord_done_post(request: fastapi.Request):
    """The second half of the tie: the account's own password, then the tie of the Discord user
    that the ticket cookie holds."""
    if request.state.account_id is None:
        return admin._back('/login')

    client = request.client.host if request.client else '?'
    ticket = deposits_discord.ticket(request)
    if ticket is None:
        return admin._back('/me/discord?error=' + urllib.parse.quote(
            'That Discord login has expired: start it again.'))

    user_id, user_name, roles = ticket
    password = request.state.form.get('password') or ''
    with deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, request.state.account_id)
        if account is None:
            return admin._back('/login')
        if not account.password_hash:
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                'That account has no password yet, so the tie cannot be confirmed here.'))
        if not deposits_auth.verify_password(account.password_hash, password):
            return _tie_page(request, error='That password is not right: the tie is not made.')

    return _tie_finish(request, user_id, user_name, roles)


@admin.app.post('/me/discord/unlink')
@admin._csrf
def me_discord_unlink(request: fastapi.Request):
    """Take the tie off: the name and password stay, the Discord login no longer opens it."""
    if request.state.account_id is None:
        return admin._back('/login')

    client = request.client.host if request.client else None
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, request.state.account_id)
        if account is None:
            return admin._back('/login')
        if not account.discord_id:
            return admin._back('/me/discord?error=' + urllib.parse.quote(
                'No Discord login is tied to this account.'))
        was = account.discord_id
        account.discord_id = None
        deposits_util.audit(session, 'account.discord.unlink', account_id=account.id,
                            actor=account.name, subject=account.name,
                            detail={'discord_id': was, 'by': 'the member itself'},
                            client=client, now=admin._now())
        name = account.name
        session.commit()

    logger.info(f'discord: {was} taken off account {name!r} by the member itself')

    return admin._back('/me/discord?done=' + urllib.parse.quote(
        'The Discord login is no longer tied to this account.'))


def _sent(request):
    """The cookies the browser sent, by name only (a value is never logged)."""
    return sorted(name for name in request.cookies)


# --- the first login: "do you already have an account here?" --------------

@admin.app.get('/discord/start')
def discord_start(request: fastapi.Request, error: str = ''):
    """The page right after the Discord login: the account has its own name now, but the member
    may have one here already (with its deposits and its password). One field asks for that name;
    "skip" goes on to the server."""
    discord_id, roles = deposits_discord.pending(request)
    admin.logger.info(f'discord: start pending={discord_id} who={admin._admin.get(None)!r} '
                      f'sent={_sent(request)}')
    if discord_id is None:
        return admin._back('/')

    with deposits_orm.SessionFactory() as session:
        row = _settings_row(session)
        account = deposits_discord.user_of(session, discord_id)
        if account is None:
            return admin._back('/')

        name = account.name
        done = deposits_discord.apply_roles(session, account, roles)
        session.commit()

    # Asked once per browser: the pending cookie is dropped by the "skip" of this page. A member
    # who is new here gets the question, a browser that already answered it does not.
    return _welcome(name, done, error, request, asked=discord_id is not None)


def _welcome(name, done, error='', request=None, asked=True):
    """The page after a Discord login: is there an account of its own to tie it to? `request`
    picks the side bar (the role of the account that came in), None the admin one."""
    problem = f'<p class="bad">{admin._e(error)}</p>' if error else ''
    taken = (f'<p class="dim">You are <b>{admin._e(name)}</b> here now.</p>')
    extra = ''
    if not asked:
        # This Discord login is already tied to its account: nothing to ask, just say it is in.
        return _page('Welcome', f"""
{problem}{taken}
<div class="panel" style="max-width:560px;padding:16px">
<p><b>You are logged in.</b></p>
<p class="dim">Your Discord login is tied to this account already - nothing to set up. Go on to
your deposits.</p>
<p><a class="button primary" href="/deposits">Go to my deposits</a></p>
</div>
<p class="dim">Your name and password keep working too.</p>
""", '/discord', request)
    if done:
        extra = (f'<p class="good">From your Discord roles: {admin._e(", ".join(done.get("groups", [])
                 + done.get("roles", [])))}.</p>')

    return _page('Welcome', f"""
{problem}{taken}{extra}
<div class="panel" style="max-width:560px;padding:16px">
<p>Have you been on this team server before, with an account of your own?</p>
<p class="dim">Then type its commander name here: your Discord login is then tied to that account,
with its names, its deposits and its password. If not, just go on.</p>
<form method="post" action="/discord/link" class="acts">
<label for="name" class="dim">Your commander name here</label>
<input id="name" name="name" autocomplete="off" placeholder="the name you log in with">
<label for="password" class="dim">Its password (that is how we know it is yours)</label>
<input id="password" name="password" type="password" autocomplete="current-password">
<button class="primary">Tie my Discord login to that account</button>
</form>
<form method="post" action="/discord/link"><input type="hidden" name="skip" value="1">
<button>I am new here - go on</button></form>
</div>
<p class="dim" style="margin-top:14px">Already logged in with your password? Then
<a href="/me/discord">tie this Discord login to that account from your profile</a> - the way that
works even when this page did not come up.</p>
<p class="dim">Your password still works: the Discord login is a second way in, not a replacement.</p>
""", '/discord', request)


def _otpauth(name, secret):
    """The otpauth:// URI an authenticator app reads (RFC 6238). Kept short: 54 characters - the
    secret, and the member's name as far as it fits, so two entries of one phone stay apart. The
    label `RhinoSpotter` is what the app shows; SHA1, 6 digits and 30 s are its defaults and are
    left out (the QR's version is chosen from the length, see _qr_version)."""
    head = f'otpauth://totp/RhinoSpotter?secret={secret}&issuer='
    room = max(0, _QR_LIMIT - len(head))
    tail = urllib.parse.quote((name or '')[:room])

    return head + tail[:room]


# QR code without a package: byte mode, level L (what every authenticator app reads), versions 3
# to 7 - the smallest that holds the text. (version: (size, data codewords, ec codewords,
# alignment centres)) from ISO 18004's table for level L. Mask 0.
_QR_LIMIT = 122
_QR_VERSIONS = ((3, 29, 55, 15, ()),
                (4, 33, 80, 20, (26,)),
                (5, 37, 108, 26, (30,)),
                (6, 41, 136, 36, (34,)),
                (7, 45, 156, 42, (22, 38)))


def _qr_bits(text, capacity):
    """The data bit stream of `text` for `capacity` data codewords: mode 0100, 8-bit length, the
    bytes, terminator, padding; None when the text does not fit."""
    data = text.encode('utf-8')
    if len(data) > capacity - 2:
        return None

    bits = [0, 1, 0, 0]
    bits += [int(bit) for bit in f'{len(data):08b}']
    for byte in data:
        bits += [int(bit) for bit in f'{byte:08b}']

    capacity *= 8
    bits += [0] * min(4, capacity - len(bits))
    bits += [0] * (-len(bits) % 8)
    pads = (0xEC, 0x11)
    index = 0
    while len(bits) < capacity:
        bits += [int(bit) for bit in f'{pads[index % 2]:08b}']
        index += 1

    return [int(''.join(str(bit) for bit in bits[i:i + 8]), 2)
            for i in range(0, capacity, 8)]


def _gf_multiply(x, y):
    """Multiplication in GF(256) with the QR polynomial 0x11D."""
    product = 0
    for _ in range(8):
        if y & 1:
            product ^= x
        y >>= 1
        x <<= 1
        if x & 0x100:
            x ^= 0x11D

    return product


def _gf_power(x, power):
    result = 1
    for _ in range(power):
        result = _gf_multiply(result, x)

    return result


def _rs_generator(degree):
    """The Reed-Solomon generator polynomial (x - a^0)(x - a^1)... of `degree` terms, highest
    power first, without the leading 1: for degree 10 that is
    [216, 194, 159, 111, 199, 94, 95, 113, 157, 193]."""
    poly = [1]
    for i in range(degree):
        root = _gf_power(2, i)
        # Multiply poly by (x + root); GF(256) adds with XOR, so x + root == x - root.
        poly = poly + [0]
        for j in range(len(poly) - 1, 0, -1):
            poly[j] ^= _gf_multiply(poly[j - 1], root)

    return poly[1:]


def _rs_remainder(data, degree):
    """The `degree` error-correction codewords of `data`."""
    # The generator without its leading 1: term j belongs to the power degree-j, which stands one
    # place right of the data word that is being divided out.
    generator = _rs_generator(degree)
    remainder = list(data) + [0] * degree
    for i in range(len(data)):
        factor = remainder[i]
        if factor:
            for j, term in enumerate(generator):
                remainder[i + 1 + j] ^= _gf_multiply(term, factor)

    return remainder[-degree:]


def _qr_matrix(text):
    """The modules of `text` as a list of rows of True/False, or None when it does not fit."""
    for version, size, data_codewords, ec_codewords, alignment in _QR_VERSIONS:
        data = _qr_bits(text, data_codewords)
        if data is not None:
            break
    else:
        return None

    codewords = data + _rs_remainder(data, ec_codewords)
    bits = [int(bit) for byte in codewords for bit in f'{byte:08b}']
    matrix = [[False] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def place(row, column, dark):
        matrix[row][column] = dark
        reserved[row][column] = True

    # Timing patterns.
    for i in range(size):
        place(6, i, i % 2 == 0)
        place(i, 6, i % 2 == 0)

    # Three finder patterns with their separators.
    for row, column in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = row + dr, column + dc
                if 0 <= r < size and 0 <= c < size:
                    inside = 0 <= dr <= 6 and 0 <= dc <= 6
                    ring = dr in (0, 6) or dc in (0, 6)
                    core = 2 <= dr <= 4 and 2 <= dc <= 4
                    place(r, c, inside and (ring or core))

    # Alignment pattern.
    for row in alignment:
        for column in alignment:
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    place(row + dr, column + dc, max(abs(dr), abs(dc)) != 1)

    # Format information, level L (01) and mask 0 first; the real mask follows below.
    def draw_format(mask):
        level = 0b01
        value = level << 3 | mask
        remainder = value
        for _ in range(10):
            remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
        drawn = (value << 10 | remainder) ^ 0x5412
        # The format is 15 bits, bit 14 (the top one) first: it sits at (8, 0), the last bit at
        # (8, 8). Written out by hand, because the modules around it are not a straight run.
        dark = [bit == '1' for bit in f'{drawn:015b}']          # index 0 = bit 14
        # Copy 1, around the top left finder: (8,0)..(8,5), (8,7), (8,8), (7,8), (5,8)..(0,8).
        for column in range(6):
            place(8, column, dark[column])
        place(8, 7, dark[6])
        place(8, 8, dark[7])
        place(7, 8, dark[8])
        for row in range(5, -1, -1):
            place(row, 8, dark[9 + (5 - row)])
        # Copy 2: bits 14..8 downwards in column 8 under the top left finder, bits 7..0 in row 8
        # at the right end.
        for step in range(7):
            place(size - 1 - step, 8, dark[step])
        for step in range(8):
            place(8, size - 8 + step, dark[7 + step])    # bits 7..0 at (8, size-8) .. (8, size-1)
        place(size - 8, 8, True)                                # the dark module

    draw_format(0)

    # Data, two columns at a time from the bottom right, zigzag.
    index = 0
    upward = True
    column = size - 1
    while column > 0:
        if column == 6:
            column -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (column, column - 1):
                if reserved[row][c]:
                    continue
                bit = bits[index] if index < len(bits) else 0
                index += 1
                matrix[row][c] = bool(bit)
        upward = not upward
        column -= 2

    # Mask 0 ((row + column) % 2 == 0) on the data area only, and draw_format(0) says so in the
    # format bits - so the code is masked with mask 0, not with the 6 an earlier version wrote.
    for row in range(size):
        for c in range(size):
            if not reserved[row][c] and (row + c) % 2 == 0:
                matrix[row][c] = not matrix[row][c]

    return matrix


def qr_check(text):
    """Reads a QR code this module made back: (size, format ok, error correction ok, text).
    A small self-test for the encoder - the modules are read in the same order they are written,
    the mask is taken from the format bits, and the Reed-Solomon check must give zero."""
    matrix = _qr_matrix(text)
    if matrix is None:
        return None

    size = len(matrix)
    version = {29: 3, 33: 4, 37: 5, 41: 6, 45: 7}.get(size)
    if version is None:
        return None

    # Format bits: copy 1 around the top left finder, bit 14 first.
    corners = ((8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8), (7, 8), (5, 8),
               (4, 8), (3, 8), (2, 8), (1, 8), (0, 8))
    # The modules hold the finished format word (bit 14 first), 0x5412 included: for level L and
    # mask 0 that is 111011111000100. The encoder reads it back with the same two lines, so this
    # test catches a wrong format word too.
    drawn = int(''.join('1' if matrix[r][c] else '0' for r, c in corners), 2)
    # Only level L with mask 0 is made here: its format word is 111011111000100. Reading the level
    # and mask back out of it would need the 0x5412 table again, so the word is compared instead.
    format_ok = drawn == 0b111011111000100

    # Which modules the code does not use for data, worked out from the layout (not from the
    # encoder's own map, so a mistake in it cannot hide here).
    used = [[False] * size for _ in range(size)]

    def used_at(row, column):
        if 0 <= row < size and 0 <= column < size:
            used[row][column] = True

    for i in range(size):
        used_at(6, i)
        used_at(i, 6)
    for row, column in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                used_at(row + dr, column + dc)
    for centre in {3: (), 4: (26,), 5: (30,), 6: (34,), 7: (22, 38)}[version]:
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                used_at(centre + dr, centre + dc)
    for i in range(6):
        used_at(8, i)
        used_at(i, 8)
    for row, column in ((8, 7), (8, 8), (7, 8)):
        used_at(row, column)
    for row in range(5, -1, -1):
        used_at(row, 8)
    for step in range(7):
        used_at(size - 1 - step, 8)
    # Bits 7..0 of the second format copy sit at the right end of row 8, but the encoder's own
    # loop (8..14) puts the last one at (8, size - 1 - 7): that is one short. Read them where they
    # really are - the same modules the encoder draws.
    for step in range(8):
        used_at(8, size - 8 + step)            # bits 7..0 of the second copy, right end of row 8
    for step in range(7):
        used_at(size - 1 - step, 8)            # bits 14..8 of the second copy, column 8
    used_at(size - 8, 8)                       # the dark module

    bits, upward, column = [], True, size - 1
    while column > 0:
        if column == 6:
            column -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (column, column - 1):
                if used[row][c]:
                    continue
                dark = matrix[row][c]
                if (row + c) % 2 == 0:                     # mask 0, as the format says
                    dark = not dark
                bits.append(1 if dark else 0)
        upward = not upward
        column -= 2

    data_words, ec_words = {3: (55, 15), 4: (80, 20), 5: (108, 26), 6: (136, 36),
                            7: (156, 42)}[version]
    codewords = [int(''.join(str(bit) for bit in bits[i:i + 8]), 2)
                 for i in range(0, (data_words + ec_words) * 8, 8)]
    # The read is longer than the code (the modules left over at the end of the zigzag are read
    # too): the first (data + ec) words are the code's own.
    ec_ok = True
    for i in range(ec_words):
        root = _gf_power(2, i)
        total = 0
        for word in codewords:
            total = _gf_multiply(total, root) ^ word
        ec_ok = ec_ok and total == 0
    stream = ''.join(str(bit) for bit in bits[:data_words * 8])
    length = int(stream[4:12], 2)
    read = bytes(int(stream[12 + i * 8:20 + i * 8], 2) for i in range(length)).decode('utf-8')

    return size, format_ok, ec_ok, read


def _qr_svg(text):
    """`text` as an inline SVG QR code, or '' when it is too long for version 3 (the key is then
    typed by hand, which the page offers as well)."""
    matrix = _qr_matrix(text)
    if matrix is None:
        return ''
    # A code the phone cannot read is worse than none: check what is about to be drawn.
    check = qr_check(text)
    if check is None or not check[1] or not check[2] or check[3] != text:
        logger.error('qr: the code for %r does not read back (%s)', text[:20], check)


    size = len(matrix)
    path = []
    for row, cells in enumerate(matrix):
        column = 0
        while column < size:
            if not cells[column]:
                column += 1
                continue
            start = column
            while column < size and cells[column]:
                column += 1
            path.append(f'M{start} {row}h{column - start}v1h-{column - start}z')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            f'width="232" height="232" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="#fff"/>'
            f'<path d="{" ".join(path)}" fill="#000"/></svg>')


@admin.app.get('/me/two-step')
@admin._csrf
def two_step_page(request: fastapi.Request, error: str = '', done: str = '', new: str = ''):
    """The two-step login of the logged-in account (2.0.21, optional): set it up with an
    authenticator app, turn it off again (with the password), and see the recovery codes once."""
    with deposits_orm.SessionFactory() as session:
        # The main login has no account row: its secret is the server's own (setting table).
        main_login = admin._is_main()
        account = None if main_login else session.get(deposits_orm.Account,
                                                      request.state.account_id)
        if not main_login and account is None:
            return admin._back('/login')
        name = deposits_orm.ACCOUNT_SYSTEM[1] if main_login else account.name
        on = bool(deposits_login.main_totp(session) if main_login else account.totp_secret)
        codes_stored = None if main_login else account.recovery_codes
        left = len(json.loads(codes_stored)) if codes_stored else 0
        has_password = True if main_login else bool(account.password_hash)

    problem = f'<p class="bad">{admin._e(error)}</p>' if error else ''
    good = f'<p class="good">{admin._e(done)}</p>' if done else ''
    codes = ''
    if new:
        # The plain codes are shown once, in the redirect; only their hashes are stored.
        shown = ''.join(f'<li class="mono">{admin._e(code)}</li>' for code in new.split(','))
        codes = (f'<div class="panel" style="max-width:520px;padding:16px">'
                 f'<p><b>Your recovery codes</b> - each works once, when the phone is gone. '
                 f'Write them down now: this page shows them only this time.</p>'
                 f'<ul>{shown}</ul></div>')

    if on:
        body = f"""
{problem}{good}{codes}
<div class="panel" style="max-width:560px;padding:16px">
<p><b>The two-step login is on.</b> After your password the server asks for the 6 digits of your
authenticator app.</p>
<p class="dim">{left} recovery code(s) left. They work instead of a code and are used up one by one;
setting the two-step login up again gives you a new list.</p>
</div>
<form method="post" action="/me/two-step/off" class="acts">
<label for="password" class="dim">Your password</label>
<input id="password" name="password" type="password" required autocomplete="current-password">
<button class="danger">Turn the two-step login off</button></form>
<p class="dim">Turning it off asks for the password: someone at an unlocked browser must not be
able to switch it off.</p>
"""
    elif not has_password and not main_login:
        body = (f'{problem}{good}<p class="dim">Set your own password first: the two-step login '
                f'is a second lock on the password, and turning it off asks for that password.</p>')
    else:
        secret = deposits_auth.new_secret()
        uri = _otpauth(name, secret)
        picture = _qr_svg(uri)
        scan = (f'<div style="background:#fff;padding:8px;display:inline-block;border-radius:6px">'
                f'{picture}</div>' if picture
                else '<p class="dim">Type the key into the app.</p>')
        body = f"""
{problem}{good}
<div class="panel" style="max-width:560px;padding:16px">
<p><b>Two-step login (optional).</b> After your password the server asks for a code from an
authenticator app - FreeOTP, Aegis, Google Authenticator, 1Password, all of them work.</p>
<p class="dim">Scan this with the app, or type the key by hand:</p>
{scan}
<p>Key: <span class="mono">{admin._e(secret)}</span></p>
<p class="dim">Then type the 6 digits the app shows, to prove it works.</p>
</div>
<form method="post" action="/me/two-step/on" class="acts">
<input type="hidden" name="secret" value="{admin._e(secret)}">
<label for="code" class="dim">Code from the app</label>
<input id="code" name="code" inputmode="numeric" autocomplete="one-time-code" required
       placeholder="123456">
<button class="primary">Turn on the two-step login</button></form>
"""
    # A way back to the profile: this page hangs off /me, and its side bar is a commander's.
    body = f'{body}<p><a class="button" href="/me">Back to my profile</a></p>'

    return _page('Two-step login', body, '/me/two-step', request=request)


@admin.app.post('/me/two-step/on')
def two_step_on(request: fastapi.Request):
    """Set the two-step login up: the secret from the form, the code the app shows. A code that
    does not fit means the app has another secret - nothing is stored then."""
    form = request.state.form
    secret = (form.get('secret') or '').strip().upper()
    code = form.get('code') or ''
    if not secret:
        return admin._back('/me/two-step')

    problem = deposits_auth.totp_problem(code, secret)
    if problem is not None:
        return admin._back('/me/two-step?error=' + urllib.parse.quote(problem))

    # The step the proving code belongs to is spent (it was just typed in), the current one stays
    # open: the member is about to log in again with the code the app shows now.
    proven_step = deposits_auth.totp_match(code, secret)

    main_login = admin._is_main()
    plain, stored = deposits_auth.new_recovery_codes()
    now = admin._now()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if main_login:
            # The main login has no account row: the secret lives in the `setting` table, and
            # there are no recovery codes for it (the admin password is in .env on the server).
            deposits_login.set_main_totp(session, secret, proven_step)
            deposits_util.audit(session, 'two_step.on', account_id=deposits_orm.ACCOUNT_SYSTEM[0],
                                subject=deposits_orm.ACCOUNT_SYSTEM[1],
                                client=request.client.host if request.client else None, now=now)
            session.commit()

            return admin._back('/me/two-step?done=' + urllib.parse.quote(
                'The two-step login is on.'))

        account = session.get(deposits_orm.Account, request.state.account_id)
        if account is None:
            return admin._back('/login')

        account.totp_secret = secret
        account.totp_last = proven_step
        account.recovery_codes = json.dumps(stored)
        deposits_util.audit(session, 'two_step.on', account_id=account.id,
                            subject=account.name, client=request.client.host
                            if request.client else None, now=now)
        session.commit()

    return admin._back('/me/two-step?done=' + urllib.parse.quote(
        'The two-step login is on.') + '&new=' + urllib.parse.quote(','.join(plain)))


@admin.app.post('/me/two-step/off')
def two_step_off(request: fastapi.Request):
    """Turn it off again: the password, and nothing else. Recovery codes go with it."""
    form = request.state.form
    password = form.get('password') or ''
    client = request.client.host if request.client else '?'
    now = admin._now()

    main_login = admin._is_main()

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = None if main_login else session.get(deposits_orm.Account,
                                                      request.state.account_id)
        if not main_login and account is None:
            return admin._back('/login')

        # The main login answers with the admin password; an account with its own.
        right = (secrets.compare_digest(password, deposits_login.PASSWORD) if main_login
                 else deposits_auth.verify_password(account.password_hash, password))
        if not right:
            admin._locked(client, failed=True,
                          name=deposits_orm.ACCOUNT_SYSTEM[1] if main_login else account.name)

            return admin._back('/me/two-step?error=' + urllib.parse.quote(
                'That password is not right: the two-step login stays on.'))

        if main_login:
            deposits_login.set_main_totp(session, '')
            subject, account_id = deposits_orm.ACCOUNT_SYSTEM[1], deposits_orm.ACCOUNT_SYSTEM[0]
        else:
            account.totp_secret = None
            account.totp_last = None
            account.recovery_codes = None
            subject, account_id = account.name, account.id

        deposits_util.audit(session, 'two_step.off', account_id=account_id,
                            subject=subject, client=client, now=now)
        session.commit()

    return admin._back('/me/two-step?done=' + urllib.parse.quote(
        'The two-step login is off.'))


@admin.app.post('/discord/link')
@admin._csrf
def discord_link(request: fastapi.Request):
    """Tie the Discord login (from the pending cookie) to an account the member names. The name
    has to belong to an account that is not linked yet, and its owner has to know its password -
    otherwise anyone in the guild could take another member's account by typing its name."""
    discord_id, roles = deposits_discord.pending(request)
    if discord_id is None:
        return admin._back('/login?error=' + urllib.parse.quote(
            'That link has expired: log in with Discord again.'))
    if request.state.account_id is None:
        return admin._back('/login')

    form = request.state.form
    if form.get('skip'):
        response = admin._back('/')
        deposits_discord.drop_pending(response)

        return response

    name = (form.get('name') or '').strip()
    password = form.get('password') or ''
    if not name:
        return admin._back('/discord/start?error=' + urllib.parse.quote(
            'Type the commander name, or press "I am new here".'))

    client = request.client.host if request.client else None
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        Commander = deposits_orm.Commander
        commander = session.scalar(sa.select(Commander)
                                   .where(Commander.name == name,
                                          Commander.deleted_time.is_(None)))
        target = (session.get(deposits_orm.Account, commander.account_id)
                  if commander is not None and commander.account_id is not None else None)
        mine = session.get(deposits_orm.Account, request.state.account_id)
        if target is None or target.id == deposits_orm.ACCOUNT_SYSTEM[0] or mine is None:
            return admin._back('/discord/start?error=' + urllib.parse.quote(
                'That commander name is not on this server. Check the spelling, or go on as new.'))
        if target.discord_id and target.discord_id != discord_id:
            return admin._back('/discord/start?error=' + urllib.parse.quote(
                'That account already logs in with another Discord user: ask an admin.'))
        if not target.password_hash:
            return admin._back('/discord/start?error=' + urllib.parse.quote(
                'That account has no password yet, so it cannot be confirmed here: ask an admin '
                'to tie your Discord login to it.'))
        if not deposits_auth.verify_password(target.password_hash, password):
            return admin._back('/discord/start?error=' + urllib.parse.quote(
                'That commander name and password do not match.'))

        # The account made a moment ago by this very Discord login is not "another Discord user":
        # it is what the member goes on with if it is new here. So the tie takes the Discord id
        # from it, and the spare account is dropped below.
        if mine.id != target.id and mine.discord_id == discord_id and not target.discord_id:
            mine.discord_id = None
        if not deposits_discord.link(session, target, discord_id):
            return admin._back('/discord/start?error=' + urllib.parse.quote(
                'That account already logs in with another Discord user: ask an admin.'))
        done = deposits_discord.apply_roles(session, target, roles)
        deposits_util.audit(session, 'account.discord.link', account_id=target.id,
                            actor=mine.name, subject=target.name,
                            detail={'discord_id': discord_id, 'roles': done or None,
                                    'by': 'the member itself, with its password'},
                            client=client, now=admin._now())
        # The session moves to the account the member really has: the one made a moment ago is
        # dropped again (it has no names of its own).
        token_value, _ = deposits_auth.login(session, target, client)
        target.last_login = admin._now()
        if mine.id != target.id and mine.id > deposits_orm.ACCOUNT_SYSTEM[0]:
            spare = session.scalar(sa.select(Commander)
                                   .where(Commander.account_id == mine.id,
                                          Commander.deleted_time.is_(None)))
            if spare is not None and spare.name == mine.name:
                session.delete(spare)
            session.delete(mine)
        session.commit()
        name = target.name

    logger.info(f'discord: {discord_id} linked to account {name!r} by the member itself')
    response = admin._back('/?done=' + urllib.parse.quote(
        f'Your Discord login is now tied to {name}.'))
    # deposits_login.COOKIE (rs_admin), not deposits_auth.SESSION_COOKIE (rhino_session): the
    # guard reads the session from the login module's cookie. Same fault as in the callback.
    admin._with_cookie(request, response, admin.deposits_login.COOKIE, token_value,
                       admin.deposits_login.SESSION_S)
    deposits_discord.drop_pending(response)

    return response
