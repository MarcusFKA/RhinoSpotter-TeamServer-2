"""Visibility of deposits: who may see a deposit, who may act on it, and the per-commander
download cursor that makes late shares reach a commander.

One rule everywhere (upload, download, web UI, admin):

    sees(c, d)  = d is not deleted
                  and (d.commander_id == c                -- the spotter
                       or share(team)
                       or share(group) for a group c is in
                       or share(commander = c))

    marks(c, d) = sees(c, d): the Depleted mark is a field report, anyone who can see the
                  deposit may set and clear it (the plugin sends it from every installation)
    acts(c, d)  = the spotter only (rigs, density, terrain, position, shares)
    owns(c, d)  = the deposit's account is c's account: delete for good, shares, position

A commander name belongs to an account (deposits_orm.Account): a player's main and alts.
Everything that is "mine" is the account's, so one login reaches every alt's deposits.

The plugin's download is a delta over `rev`. A global `rev` cannot carry a share granted later
(the deposit's own rev is old by then), so every share change writes a `share_event` row with a
number that is monotonic per commander; the answer to "after N" is the union of both streams.
Details: docs/SHARING.md
"""
import datetime

import sqlalchemy
import sqlalchemy.orm

import deposits_orm
import deposits_util


def _session():
    return deposits_orm.SessionFactory()


def group_ids_of(session, commander_id):
    """Ids of the groups the commander is a member of."""
    statement = (sqlalchemy.select(deposits_orm.GroupMember.group_id)
                 .where(deposits_orm.GroupMember.commander_id == commander_id))

    return set(session.scalars(statement).all())


def account_of(session, commander_id):
    """The account id of a commander (account 0 for a name without one)."""
    account_id = session.scalar(sqlalchemy.select(deposits_orm.Commander.account_id)
                                .where(deposits_orm.Commander.id == commander_id))

    return account_id if account_id is not None else deposits_orm.ACCOUNT_SYSTEM[0]


def names_of(session, account_id):
    """All commander names (ids) of an account, oldest first."""
    statement = (sqlalchemy.select(deposits_orm.Commander.id)
                 .where(deposits_orm.Commander.account_id == account_id)
                 .order_by(deposits_orm.Commander.id))

    return list(session.scalars(statement).all())


def blacklisted_for_me(session, commander_id):
    """Ids of the systems on the blacklist whose deposits commander_id does NOT download
    (2.0.80, upstream 2.2.0): a commander whose name has `gets_blacklisted` ticked gets them
    like any other find. Off for everyone by default."""
    row = session.get(deposits_orm.Commander, commander_id)
    if row is not None and row.gets_blacklisted:
        return set()

    return deposits_util.blacklisted_systems(session)


def visible_condition(commander_id):
    """SQLAlchemy condition: the deposit is visible to commander_id (deleted excluded)."""
    Deposit = deposits_orm.Deposit
    Share = deposits_orm.DepositShare
    Member = deposits_orm.GroupMember

    # Correlation is explicit (deposit_share.deposit_id == deposit.id): without it SQLAlchemy
    # pulls `deposit` into the subquery and `deposit.id` means its own id, so the condition
    # came out true for every row.
    shares = (sqlalchemy.select(Share.id)
              .where(Share.deposit_id == Deposit.id)
              .correlate(Deposit))
    # A system on the blacklist reaches nobody through a share (2.0.21, upstream 2.1.0): its
    # deposits are stored, but only admins see them. A name's own deposits stay its own.
    team = shares.where(Share.scope == 'team').exists() & ~blocked()
    direct = shares.where(Share.scope == 'commander',
                          Share.scope_id == commander_id).exists()
    via_group = (shares.where(Share.scope == 'group',
                              Share.scope_id.in_(
                                  sqlalchemy.select(Member.group_id)
                                  .where(Member.commander_id == commander_id)))
                 .exists())

    # A name's own deposits: every name of its account (a player sees their alts' bookmarks).
    # A name without an account of its own (account_id NULL, as `deposits_cli.py add` makes them)
    # belongs to no other name: the system account is where such names are counted together in
    # other places, but it holds the admin's names too, and a bookmark of one commander is not
    # the admin's. So that name is alone here.
    account = (sqlalchemy.select(deposits_orm.Commander.account_id)
               .where(deposits_orm.Commander.id == commander_id)
               .scalar_subquery())
    same_account = sqlalchemy.and_(
        account.is_not(None),
        deposits_orm.Commander.account_id == account)
    mine = sqlalchemy.or_(
        Deposit.commander_id == commander_id,
        Deposit.commander_id.in_(
            sqlalchemy.select(deposits_orm.Commander.id).where(same_account)))

    # The blacklist applies to every way in, the spotter's own deposits included (2.0.21): the
    # server keeps them, only an admin sees them (the deposits page, not the download).
    return sqlalchemy.and_(Deposit.deleted_time.is_(None), ~blocked(),
                           sqlalchemy.or_(mine, team, direct, via_group))


def blocked():
    """SQLAlchemy condition: the deposit's system is on the blacklist (name, address or both)."""
    Deposit = deposits_orm.Deposit
    System = deposits_orm.System
    Blacklist = deposits_orm.Blacklist

    return (sqlalchemy.select(Blacklist.id)
            .where(sqlalchemy.or_(
                sqlalchemy.and_(Blacklist.name.is_not(None),
                                sqlalchemy.func.lower(Blacklist.name)
                                == sqlalchemy.func.lower(System.name)),
                sqlalchemy.and_(Blacklist.address.is_not(None),
                                Blacklist.address == System.address)))
            .where(System.id == Deposit.system_id)
            .correlate(Deposit)
            .exists())


def is_blocked(session, system_id):
    """Python twin of blocked() for one system: True when the blacklist holds it."""
    if system_id is None:
        return False

    System = deposits_orm.System
    Blacklist = deposits_orm.Blacklist
    row = session.execute(
        sqlalchemy.select(Blacklist.id)
        .where(sqlalchemy.or_(
            sqlalchemy.and_(Blacklist.name.is_not(None),
                            sqlalchemy.func.lower(Blacklist.name)
                            == sqlalchemy.func.lower(System.name)),
            sqlalchemy.and_(Blacklist.address.is_not(None), Blacklist.address == System.address)))
        .where(System.id == system_id)
        .limit(1)).first()

    return row is not None


def blacklist_rows(session):
    """The blacklist, oldest first."""
    return session.scalars(sqlalchemy.select(deposits_orm.Blacklist)
                           .order_by(deposits_orm.Blacklist.id)).all()


def blacklist_add(session, name, address, now=None):
    """One line on the blacklist: (row, problem). `problem` is the sentence to show, or None.
    Name (any case), address or both; the same entry twice is refused."""
    Blacklist = deposits_orm.Blacklist
    name = (name or '').strip() or None
    address = address or None
    if name is None and address is None:
        return None, 'Type the system name, the system address, or both.'

    if address is not None and not isinstance(address, int):
        return None, 'The system address is a number, as the journal writes it.'

    same = session.scalars(sqlalchemy.select(Blacklist)).all()
    for row in same:
        same_name = (row.name or '').lower() == (name or '').lower() if name and row.name else False
        same_address = row.address == address if address is not None else False
        if same_name or same_address:
            return None, 'That system is on the blacklist already.'

    row = Blacklist(name=name, address=address,
                    added_time=now or datetime.datetime.now(datetime.timezone.utc)
                    .replace(tzinfo=None))
    session.add(row)
    session.flush()

    return row, None


def blacklist_remove(session, entry_id):
    """Take one entry off the blacklist. True when there was one."""
    row = session.get(deposits_orm.Blacklist, entry_id)
    if row is None:
        return False

    session.delete(row)
    session.flush()

    return True


def sees(session, commander_id, deposit):
    """Python twin of visible_condition() for one loaded deposit."""
    if deposit is None or deposit.deleted_time is not None:
        return False

    # A blacklisted system: nobody gets it by download, not even the spotter (2.0.21).
    if is_blocked(session, deposit.system_id):
        return False

    if deposit.commander_id == commander_id:
        return True

    if (deposit.commander is not None
            and account_of(session, deposit.commander_id) == account_of(session, commander_id)):
        return True

    Share = deposits_orm.DepositShare
    shares = session.scalars(sqlalchemy.select(Share)
                             .where(Share.deposit_id == deposit.id)).all()

    groups = None
    for share in shares:
        if share.scope == 'team':
            return True
        if share.scope == 'commander' and share.scope_id == commander_id:
            return True
        if share.scope == 'group':
            if groups is None:
                groups = group_ids_of(session, commander_id)
            if share.scope_id in groups:
                return True

    return False


def acts(commander_id, deposit):
    """Only the spotter changes a deposit (and only the spotter shares it)."""
    return deposit is not None and deposit.commander_id == commander_id


def owns(commander_id, deposit):
    """The deposit belongs to the commander's account (main name or alt): it may be shared,
    moved, deleted for good."""
    if deposit is None:
        return False

    if deposit.commander_id == commander_id:
        return True

    if deposit.account_id is None:
        return False

    # The deposit carries its account; the commander's is read fresh from the row (a link or an
    # unlink in the admin UI must count at once, so no cache here).
    Commander = deposits_orm.Commander
    with _session() as session:
        account_id = session.scalar(sqlalchemy.select(Commander.account_id)
                                    .where(Commander.id == commander_id))

    return deposit.account_id == (account_id if account_id is not None
                                  else deposits_orm.ACCOUNT_SYSTEM[0])


_account_cache = {}


def _account_id_of(commander_id):
    """Cached account id of a commander (cleared when an account changes)."""
    if commander_id not in _account_cache:
        if len(_account_cache) > 256:
            _account_cache.clear()
        with _session() as session:
            _account_cache[commander_id] = account_of(session, commander_id)

    return _account_cache[commander_id]


def forget_accounts():
    """Drop the cached account ids (after a name moved to another account)."""
    _account_cache.clear()


def shares_of(session, deposit_id):
    """[(scope, scope_id, name)] of a deposit's shares, names resolved for display."""
    Share = deposits_orm.DepositShare
    rows = session.scalars(sqlalchemy.select(Share).where(Share.deposit_id == deposit_id)
                           .order_by(Share.scope, Share.scope_id)).all()

    out = []
    for share in rows:
        name = None
        if share.scope == 'group':
            group = session.get(deposits_orm.Group, share.scope_id)
            name = group.name if group else None
        elif share.scope == 'commander':
            commander = session.get(deposits_orm.Commander, share.scope_id)
            name = commander.name if commander else None
        out.append((share.scope, share.scope_id, name))

    return out


def _audience(session, deposit, scope, scope_id):
    """Commander ids that gain (or lose) sight of a deposit with this share scope."""
    Commander = deposits_orm.Commander

    if scope == 'team':
        statement = sqlalchemy.select(Commander.id).where(Commander.deleted_time.is_(None))

        return set(session.scalars(statement).all())

    if scope == 'group':
        statement = sqlalchemy.select(deposits_orm.GroupMember.commander_id).where(
            deposits_orm.GroupMember.group_id == scope_id)

        return set(session.scalars(statement).all())

    if scope == 'commander':
        return {scope_id}

    return set()


def _event_rev(session, commander_id):
    """Next number in that commander's share_event stream (callers hold the write lock)."""
    statement = sqlalchemy.select(sqlalchemy.func.max(deposits_orm.ShareEvent.rev)).where(
        deposits_orm.ShareEvent.commander_id == commander_id)
    top = session.scalar(statement) or 0

    return top + 1


def set_shares(session, deposit, shares, now=None):
    """Replace a deposit's shares with `shares` [(scope, scope_id)], write share events for
    every commander whose sight changed, and set deposit.sharing.

    Returns (added, removed) counts. The caller commits. Callers hold deposits_server.WRITE_LOCK.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    Share = deposits_orm.DepositShare

    wanted = {(scope, scope_id if scope != 'team' else None) for scope, scope_id in shares}
    current = {(share.scope, share.scope_id)
               for share in session.scalars(sqlalchemy.select(Share)
                                            .where(Share.deposit_id == deposit.id)).all()}

    added = wanted - current
    removed = current - wanted

    for scope, scope_id in added:
        session.add(Share(deposit_id=deposit.id, scope=scope, scope_id=scope_id,
                          created_time=now))

    for share in session.scalars(sqlalchemy.select(Share)
                                 .where(Share.deposit_id == deposit.id)).all():
        if (share.scope, share.scope_id) in removed:
            session.delete(share)

    session.flush()

    for scope, scope_id in added:
        for commander_id in _audience(session, deposit, scope, scope_id):
            session.add(deposits_orm.ShareEvent(commander_id=commander_id,
                                                deposit_id=deposit.id, revoked=0,
                                                rev=_event_rev(session, commander_id),
                                                created_time=now))

    for scope, scope_id in removed:
        # Still visible through another share? Then nothing changes for that commander.
        for commander_id in _audience(session, deposit, scope, scope_id):
            if owns(commander_id, deposit):
                continue
            if sees(session, commander_id, deposit):
                continue
            session.add(deposits_orm.ShareEvent(commander_id=commander_id,
                                                deposit_id=deposit.id, revoked=1,
                                                rev=_event_rev(session, commander_id),
                                                created_time=now))

    deposit.sharing = 'shared' if wanted else 'private'
    session.flush()

    # What a webhook may want to hear about (2.0.80): the group and team shares that are new.
    # Returned instead of sent here, so the sharing rules stay free of Discord.
    fresh = [(scope, scope_id) for scope, scope_id in added if scope in ('group', 'team')]

    if added or removed:
        # The audit log keeps every change of who may see what (PLAN.md phase 3). Deposits
        # created by an upload are not audited here: a new deposit is the upload's own line.
        deposits_util.audit(session, 'sharing', subject=deposit.body.name,
                            commander_id=deposit.commander_id,
                            detail={'deposit': deposit.id, 'added': sorted(
                                f'{scope}:{scope_id}' if scope_id else scope
                                for scope, scope_id in added),
                                'removed': sorted(
                                    f'{scope}:{scope_id}' if scope_id else scope
                                    for scope, scope_id in removed)}, now=now)

    return len(added), len(removed), fresh


def tell_webhooks(session, deposit, fresh, now=None):
    """Tell the Discord webhooks of the groups - and of the team server - that a find was just
    shared with them (2.0.80) -> how many messages went out.

    A webhook is a plain POST, so this needs no login and no bot. The group's own switch
    (`on_new`) decides, and the main webhook switch inside `send_webhooks`. Best effort: a
    webhook that fails never stops the share.
    """
    if not fresh:
        return 0

    import deposits_discord                       # here, not at the top: that module imports this one

    try:
        sent = 0
        commander_name = deposit.commander.name if deposit.commander is not None else '?'
        text = None
        for scope, scope_id in fresh:
            if scope == 'team':
                target = deposits_discord.TEAM_SCOPE
            elif deposits_discord.wants(
                    deposits_discord.webhooks(session, scope_id), 'on_new'):
                target = scope_id
            else:
                continue

            text = text or deposits_discord.find_text(deposit, commander_name)
            sent += deposits_discord.send_webhooks(session, target, 'on_new', text)
    except Exception:
        import logging
        logging.getLogger('deposits_server').exception(
            f'sharing: announcing deposit {deposit.id} failed')

        return 0

    return sent


def new_account(session, commander):
    """A commander name added by the admin becomes the main name of its own account.
    A name that had one before (deleted and added again) gets it back."""
    old = session.scalar(sqlalchemy.select(deposits_orm.Account)
                         .where(deposits_orm.Account.name == commander.name))
    if old is not None:
        commander.account_id, commander.is_main = old.id, True
        forget_accounts()

        return old

    account = deposits_orm.Account(name=commander.name,
                                   created_time=datetime.datetime.now(datetime.timezone.utc)
                                   .replace(tzinfo=None))
    session.add(account)
    session.flush()
    commander.account_id, commander.is_main = account.id, True
    forget_accounts()

    return account


# What a commander's account says about new finds (commander.sharing_default, 2.0.66):
#   '' or 'private'  private, shared afterwards by hand (the rule: every find starts private)
#   'team'           the whole team sees it at once
#   'group:<id>'     that group sees it at once (the spotter may add more, never less)
DEFAULT_PRIVATE = 'private'


def parse_default(value):
    """A stored or typed default -> 'private', 'team' or 'group:<id>' (None for anything else)."""
    text = (value or '').strip().lower()
    if text in ('', DEFAULT_PRIVATE):
        return DEFAULT_PRIVATE
    if text == 'team':
        return 'team'
    if text.startswith('group:') and text[6:].isdigit():
        return f'group:{int(text[6:])}'

    return None


def default_of(session, account_id):
    """The account's own default: what its main name says (the one the commander sets on /me),
    else the most permissive of its names, else private."""
    Commander = deposits_orm.Commander
    rows = session.execute(sqlalchemy.select(Commander.sharing_default, Commander.is_main)
                           .where(Commander.account_id == account_id)).all()

    for value, main in rows:
        if main and value:
            given = parse_default(value)
            if given:
                return given

    for value, _ in rows:
        if parse_default(value) == 'team':
            return 'team'
    for value, _ in rows:
        if (parse_default(value) or '').startswith('group:'):
            return parse_default(value)

    return DEFAULT_PRIVATE


def set_default(session, account_id, value, now=None):
    """Write the default for the whole account: its main name carries it, the other names follow
    (so nothing is left on the old setting). Returns the value as stored, or None if `value` is
    not a default."""
    given = parse_default(value)
    if given is None:
        return None

    Commander = deposits_orm.Commander
    for commander in session.scalars(sqlalchemy.select(Commander)
                                    .where(Commander.account_id == account_id)).all():
        commander.sharing_default = given if commander.is_main else None

    return given


def account_default(session, commander_id):
    """The sharing default of a commander's account (default_of)."""
    return default_of(session, account_of(session, commander_id))


def apply_default(session, commander, deposit, now=None):
    """A new deposit takes its account's default shares: nothing (private), the whole team, or
    one group. `deposit.sharing` is set by set_shares."""
    default = account_default(session, commander.id)

    if default == 'team':
        return set_shares(session, deposit, [('team', None)], now)
    if default.startswith('group:'):
        return set_shares(session, deposit, [('group', int(default[6:]))], now)

    deposit.sharing = 'private'

    return 0, 0


def share_event_top(session, commander_id):
    """Highest share_event rev of that commander, 0 for none."""
    statement = sqlalchemy.select(sqlalchemy.func.max(deposits_orm.ShareEvent.rev)).where(
        deposits_orm.ShareEvent.commander_id == commander_id)

    return session.scalar(statement) or 0


def share_news(session, commander_id, after):
    """(taken away, given) deposit ids of that commander's share events after `after`: the
    download sends the first as "deleted", the second listed again. Only the newest event of a
    deposit counts."""
    Event = deposits_orm.ShareEvent
    statement = (sqlalchemy.select(Event.deposit_id, Event.revoked)
                 .where(Event.commander_id == commander_id, Event.rev > after)
                 .order_by(Event.rev))

    newest = {}
    for deposit_id, revoked in session.execute(statement).all():
        newest[deposit_id] = revoked

    gone = {deposit_id for deposit_id, revoked in newest.items() if revoked}
    given = {deposit_id for deposit_id, revoked in newest.items() if not revoked}

    return gone, given


def share_changes(session, commander_id, after, limit):
    """Share events of that commander with rev > after, oldest first, at most `limit`
    -> (rev to ask from next, [deposit ids revoked], [deposit ids granted])."""
    Event = deposits_orm.ShareEvent
    statement = (sqlalchemy.select(Event)
                 .where(Event.commander_id == commander_id, Event.rev > after)
                 .order_by(Event.rev)
                 .limit(limit))
    rows = session.scalars(statement).all()

    granted, revoked = [], []
    for event in rows:
        (revoked if event.revoked else granted).append(event.deposit_id)

    return (rows[-1].rev if rows else after), revoked, granted


# --- "new" on the Deposits page (2.0.77) -------------------------------------------------------
# A find is new for an account when it arrived after the moment that account last looked at the
# page - but a login a few hours ago does not count as a visit, or a spotter who logs in every
# evening would never see anything as new. The user's rule (2026-12-17): "since my last visit,
# unless the last login was less than 18 hours ago" - then the login before it counts.

NEW_AFTER_HOURS = 18


def new_after_hours(account):
    """The account's own threshold in hours; NULL or nonsense: the default (18)."""
    try:
        hours = int(account.new_after_hours)
    except (TypeError, ValueError):
        return NEW_AFTER_HOURS

    return hours if hours >= 0 else NEW_AFTER_HOURS


def new_since(account, now=None):
    """The moment "new" starts for this account, or None when nothing counts as new yet.

    * nothing stored (an account that never opened the page): None - not everything is new
    * the last login is younger than the threshold: the login before it (`login_before`), and
      when there is none, the stored `deposits_seen`
    * otherwise the stored `deposits_seen`
    """
    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    seen = getattr(account, 'deposits_seen', None)
    login = getattr(account, 'last_login', None)
    if login is not None and login > now - datetime.timedelta(hours=new_after_hours(account)):
        return getattr(account, 'login_before', None) or seen

    return seen


def seen_now(session, account, now=None):
    """The account has the page open: its finds stop being new after this moment."""
    account.deposits_seen = (now or datetime.datetime.now(datetime.timezone.utc)
                             .replace(tzinfo=None))


def new_count(session, account, names=(), since=None):
    """How many finds the account would see as new (0 without a starting point). `since`: the
    moment the caller already read (the page being drawn); without it, read now."""
    since = since if since is not None else new_since(account)
    if since is None or not names:
        return 0

    Deposit = deposits_orm.Deposit
    statement = (sqlalchemy.select(sqlalchemy.func.count(Deposit.id))
                 .where(visible_condition(names[0].id), Deposit.uploaded_time > since))

    return session.scalar(statement) or 0
