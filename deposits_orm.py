"""
Object Relational Mapper (ORM) classes for the SQLite database used by the deposits_server example.

For more information on SQLAlchemy and its ORM features:
https://docs.sqlalchemy.org/en/21/orm/
"""

# Python std lib
import datetime
import os

# SQLAlchemy
import sqlalchemy
from sqlalchemy import ForeignKey, DateTime, Boolean, Integer, Float, String
import sqlalchemy.orm
from sqlalchemy.orm import Mapped, mapped_column, relationship

import deposits_config


# DEPOSITS_DB overrides the db path (E2E runs, a second server).
_DEFAULT_DB = os.path.join(os.path.dirname(__file__), 'ed_deposits.db')
DB_FILEPATH_DEFAULT = _DEFAULT_DB
DB_FILEPATH = deposits_config.get('DEPOSITS_DB', _DEFAULT_DB)

### SQLALCHEMY SETUP ###

engine = sqlalchemy.create_engine(f'sqlite:///{DB_FILEPATH}', echo=False,
                                  connect_args={'timeout': 60})

Declarative_Base = sqlalchemy.orm.declarative_base()

# One session per request or CLI command: `with SessionFactory() as session:`.
SessionFactory = sqlalchemy.orm.sessionmaker(bind=engine, expire_on_commit=False)


def _restrict(target, index=True):
    """Nullable foreign key to `target` ("table.id"), ON DELETE RESTRICT."""
    return mapped_column(ForeignKey(target, ondelete="RESTRICT"), nullable=True, index=index)


## ORM CLASSES ###

class System(Declarative_Base):
    __tablename__ = "system"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Not unique: same-named systems get one row per address (deposits_util.get_system).
    name:           Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    # Journal SystemAddress; None until an upload carries it. UNIQUE allows several NULLs.
    address:        Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Body(Declarative_Base):
    """One row per body of a system row: same-named systems have their own bodies
    (deposits_util.get_body)."""
    __tablename__ = "body"
    __table_args__ = (sqlalchemy.UniqueConstraint('system_id', 'journal_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, index=True)

    # None: a body no deposit pointed to at `upgrade` (1.5.0).
    # Not indexed: UNIQUE(system_id, journal_id) leads with it.
    system_id:      Mapped[int | None] = _restrict("system.id", index=False)
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])

    # Journal BodyID (upload key body_id), 0..MAX_BODY_ID; None until an upload carries it.
    journal_id:     Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Planet type as Spansh names it (Rocky, Icy, High metal content body, ...), filled by the
    # team server itself (deposits_spansh, DB 2.0.12). None: not looked up yet.
    planet_class:   Mapped[str | None] = mapped_column(String(60), nullable=True)

    # What Spansh says about the body beyond its type (deposits_spansh, DB 2.0.14): the
    # volcanism as Spansh writes it ("Major Rocky Magma"), the ground it makes the body
    # (deposits_grounds.classify), how many mining locations it has, gravity in m/s2 and
    # the distance to arrival in ls. None: not asked yet.
    volcanism:      Mapped[str | None] = mapped_column(String(60), nullable=True)
    ground:         Mapped[str | None] = mapped_column(String(40), nullable=True)
    # The system's reserve level as EDSM writes it (2.0.84): "Low", "Common", "Major",
    # "Depleted". Spansh has no such field; a system's reserve is the same for all its bodies.
    reserve:        Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Whether a body can be landed on (Spansh's `isLandable`, 2.0.85). None: not asked yet.
    # Only landable bodies get a row of their own from the system lookup (deposits_spansh
    # .fill_system): a body nobody has mined yet is shown on the Deposits page with its type,
    # volcanism and reserve - the reason the column exists.
    landable:       Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    locations:      Mapped[int | None] = mapped_column(Integer, nullable=True)
    gravity:        Mapped[float | None] = mapped_column(Float, nullable=True)
    distance:       Mapped[float | None] = mapped_column(Float, nullable=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Material(Declarative_Base):
    __tablename__ = "material"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Density(Declarative_Base):
    __tablename__ = "density"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Amount(Declarative_Base):
    __tablename__ = "amount"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Terrain(Declarative_Base):
    __tablename__ = "terrain"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Role(Declarative_Base):
    __tablename__ = "role"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Commander(Declarative_Base):
    __tablename__ = "commander"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)

    # SQLite does not enforce the length: old 32-hex keys stay valid.
    access_key:     Mapped[str] = mapped_column(String(64), nullable=False, unique=True,
                                                index=True)
    active:         Mapped[bool] = mapped_column(Boolean, nullable=False)

    # ROLES; uploads ignore it. NULL only in a db `upgrade` has not finished.
    # Joined: callers read role.name after the session closed.
    role_id:        Mapped[int] = mapped_column(ForeignKey("role.id", ondelete="RESTRICT"),
                                                nullable=False)
    role:           Mapped["Role"] = relationship("Role", foreign_keys=[role_id], lazy="joined")

    # Admin deleted: key replaced, hidden; the name stays on its deposits.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # No download before then; TRIAL_OPEN.
    trial_until:    Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # 'private' or 'team': what a NEW deposit of this name starts as. Private is the default,
    # also for an empty value (2.0.7): sharing is a deliberate second step.
    sharing_default: Mapped[str | None] = mapped_column(String(10), nullable=True)

    # The account the name belongs to (one login, several names); NULL only before `upgrade`.
    account_id:     Mapped[int | None] = _restrict("account.id")
    account:        Mapped["Account | None"] = relationship("Account", foreign_keys=[account_id])

    # One name per account is the main one: it gets the account's profile, the key and the login.
    is_main:        Mapped[bool] = mapped_column(Boolean, nullable=True)

    # When the admin added the name (2.0.80, upstream 2.2.0); NULL for the ones from before.
    added_time:     Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # This name also downloads deposits in blacklisted systems (upstream 2.2.0). Off by default.
    gets_blacklisted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Account(Declarative_Base):
    """One login for a player, with one or more commander names (Commander.account_id).
    Details: docs/SHARING.md, docs/code.md#deposits_auth"""
    __tablename__ = "account"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)

    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # deposits_auth.hash_password; NULL until the person set one.
    password_hash:  Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_login:     Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # When this account last had the Deposits page open: what counts as "new" there (2.0.77).
    deposits_seen:  Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # The login before last_login - "new" starts here when the last login is younger than the
    # account's threshold, so a login a few hours ago does not empty the list of new finds.
    login_before:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # Hours a login has to be old before it counts as a visit; NULL: the default (18).
    new_after_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Admin let the account in; NULL: still waiting.
    approved_time:  Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # The next login has to set a new password.
    must_change_pw: Mapped[bool] = mapped_column(Boolean, nullable=True)

    # Discord user id, the one this account logs in with.
    discord_id:     Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)

    # Two-step login (TOTP): base32 secret, the step of the last code used, and the recovery
    # codes (sha256 hex, one per line).
    totp_secret:    Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_last:      Mapped[int | None] = mapped_column(Integer, nullable=True)
    recovery_codes: Mapped[str | None] = mapped_column(sqlalchemy.Text, nullable=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Group(Declarative_Base):
    """A group of commanders (table group_member holds who is in it, and with which role)."""
    __tablename__ = "commander_group"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description:    Mapped[str | None] = mapped_column(String(255), nullable=True)

    owner_id:       Mapped[int | None] = _restrict("commander.id", index=False)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class GroupMember(Declarative_Base):
    """One commander in one group: owner, admin or member (GROUP_ROLES)."""
    __tablename__ = "group_member"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    group_id:       Mapped[int] = mapped_column(ForeignKey("commander_group.id",
                                                           ondelete="CASCADE"), nullable=False)
    commander_id:   Mapped[int] = mapped_column(ForeignKey("commander.id",
                                                           ondelete="CASCADE"), nullable=False)

    role:           Mapped[str] = mapped_column(String(10), nullable=False)
    added_time:     Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class DepositShare(Declarative_Base):
    """One audience a deposit is shared with: a commander, a group or the team (scope_id NULL)."""
    __tablename__ = "deposit_share"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    deposit_id:     Mapped[int] = mapped_column(ForeignKey("deposit.id", ondelete="CASCADE"),
                                                nullable=False)
    scope:          Mapped[str] = mapped_column(String(10), nullable=False)
    scope_id:       Mapped[int | None] = mapped_column(Integer, nullable=True)
    # created_time: the column the dbs have (docs/SHARING.md); it was called added_time in the
    # model, and every read of a deposit's shares failed on the real database (2.0.59).
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class ShareEvent(Declarative_Base):
    """The sharing changes of one commander, in order: what RhinoSpotter pulls to follow them."""
    __tablename__ = "share_event"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    commander_id:   Mapped[int] = mapped_column(ForeignKey("commander.id", ondelete="CASCADE"),
                                                nullable=False)
    deposit_id:     Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The column the dbs have is `revoked` (0 = granted, 1 = revoked), not an `action` string,
    # and `created_time` rather than `time`: writing a share failed with
    # "table share_event has no column named action" (2.0.60).
    revoked:        Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rev:            Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class GroupWebhook(Declarative_Base):
    """A Discord webhook a group (or the team, group_id NULL) sends its news to."""
    __tablename__ = "group_webhook"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    group_id:       Mapped[int | None] = _restrict("commander_group.id", index=False)
    url:            Mapped[str] = mapped_column(String(500), nullable=False)
    label:          Mapped[str | None] = mapped_column(String(100), nullable=True)

    on_new:         Mapped[bool] = mapped_column(Boolean, nullable=True)
    on_depleted:    Mapped[bool] = mapped_column(Boolean, nullable=True)
    on_member:      Mapped[bool] = mapped_column(Boolean, nullable=True)
    on_digest:      Mapped[bool] = mapped_column(Boolean, nullable=True)

    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # "Server / Channel", looked up once (2.0.8).
    where_text:     Mapped[str | None] = mapped_column(sqlalchemy.Text, nullable=True)


class DiscordRoleMap(Declarative_Base):
    """One Discord role mapped to a team server role and/or a group."""
    __tablename__ = "discord_role_map"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    discord_role_id: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    role_name:      Mapped[str | None] = mapped_column(String(20), nullable=True)
    group_id:       Mapped[int | None] = _restrict("commander_group.id", index=False)
    group_role:     Mapped[str | None] = mapped_column(String(10), nullable=True)

    # The Discord role's own name, as Discord shows it (2.0.9).
    server_role:    Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


# The audit log is append-only in the database itself: these two triggers refuse every change
# and every delete, whatever writes them (the app, a script, sqlite3). They are made with the
# table, so a fresh install is as strict as the production database.
AUDIT_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
       BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
       BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
)


# Their names, for a reader that has to tell them from a trigger it does not know.
AUDIT_TRIGGER_NAMES = ('audit_no_update', 'audit_no_delete')


def make_audit_triggers(connection):
    """The append-only triggers of the audit log (safe on a database that has them)."""
    for statement in AUDIT_TRIGGERS:
        connection.execute(sqlalchemy.text(statement))


class Audit(Declarative_Base):
    """The admin log, append-only (a trigger refuses changes; docs/code.md)."""
    __tablename__ = "audit"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    time:           Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    account_id:     Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor:          Mapped[str | None] = mapped_column(String(100), nullable=True)
    action:         Mapped[str] = mapped_column(String(40), nullable=False)
    subject:        Mapped[str | None] = mapped_column(String(200), nullable=True)
    commander_id:   Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail:         Mapped[str | None] = mapped_column(sqlalchemy.Text, nullable=True)
    client:         Mapped[str | None] = mapped_column(String(100), nullable=True)


class Session(Declarative_Base):
    """A login of the team server's own page. The cookie holds the token itself; the table keeps
    only its sha256 (`token_hash`), and `csrf_hash` the sha256 of the session's CSRF token.
    `commander_id` NULL: the main login (account ACCOUNT_SYSTEM).
    Details: docs/code.md#deposits_login
    """
    __tablename__ = "session"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash:     Mapped[str] = mapped_column(String(64), nullable=False, unique=True,
                                                index=True)
    account_id:     Mapped[int] = mapped_column(Integer, nullable=False)
    csrf_hash:      Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    seen_time:      Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    client:         Mapped[str | None] = mapped_column(String(45), nullable=True)

    # The commander this login was opened with; NULL for the main login.
    commander_id:   Mapped[int | None] = mapped_column(Integer, nullable=True)


class Invitation(Declarative_Base):
    """An invitation code for the join page (only its sha256 is stored)."""
    __tablename__ = "invitation"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_hash:      Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    created_by:     Mapped[str | None] = mapped_column(String(100), nullable=True)
    used_time:      Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    used_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # A code can expire, belong to a group, carry a note, or be meant for one commander name.
    expires_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    group_id:       Mapped[int | None] = mapped_column(Integer, nullable=True)
    note:           Mapped[str | None] = mapped_column(String(200), nullable=True)
    commander_name: Mapped[str | None] = mapped_column(String(100), nullable=True)


class ImportState(Declarative_Base):
    __tablename__ = "import_state"

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str] = mapped_column(String(10), nullable=False, unique=True)

    def __repr__(self):
        return f'<{self.__class__.__name__} "{self.name}">'


class Deposit(Declarative_Base):
    """One row per deposit: same body + material within MATCH_DISTANCE_M is the same row.
    `commander` is the spotter (first uploader)."""
    __tablename__ = 'deposit'

    id:                     Mapped[int] = mapped_column(Integer, primary_key=True,
                                                        autoincrement=True, unique=True)

    system_id:              Mapped[int | None] = _restrict("system.id")
    system:                 Mapped["System | None"] = relationship("System",
                                                                   foreign_keys=[system_id])

    body_id:                Mapped[int | None] = _restrict("body.id")
    body:                   Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])

    material_id:            Mapped[int | None] = _restrict("material.id")
    material:               Mapped["Material | None"] = relationship("Material",
                                                                     foreign_keys=[material_id])

    location:               Mapped[int] = mapped_column(Integer, nullable=True)
    latitude:               Mapped[float] = mapped_column(Float, nullable=True)
    longitude:              Mapped[float] = mapped_column(Float, nullable=True)

    # m; None on old uploads.
    planet_radius:          Mapped[float] = mapped_column(Float, nullable=True)

    density_id:             Mapped[int | None] = _restrict("density.id")
    density:                Mapped["Density | None"] = relationship("Density",
                                                                    foreign_keys=[density_id])

    amount_id:              Mapped[int | None] = _restrict("amount.id")
    amount:                 Mapped["Amount | None"] = relationship("Amount",
                                                                   foreign_keys=[amount_id])

    depleted:               Mapped[bool] = mapped_column(Boolean, nullable=True)
    depleted_time:          Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # First ton that took depleted off.
    mined_again_time:       Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)
    rigs:                   Mapped[int] = mapped_column(Integer, nullable=True)

    # TERRAINS; the spotter's only.
    terrain_id:             Mapped[int | None] = _restrict("terrain.id", index=False)
    terrain:                Mapped["Terrain | None"] = relationship("Terrain",
                                                                    foreign_keys=[terrain_id])

    # Set with the Depleted mark, cleared with it.
    depleted_by_id:         Mapped[int | None] = _restrict("commander.id", index=False)
    depleted_by:            Mapped["Commander | None"] = relationship(
                                "Commander", foreign_keys=[depleted_by_id])

    commander_id:           Mapped[int | None] = _restrict("commander.id")
    commander:              Mapped["Commander | None"] = relationship(
                                "Commander", foreign_keys=[commander_id])

    marked_time:            Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    import_state_id:        Mapped[int | None] = _restrict("import_state.id")
    import_state:           Mapped["ImportState | None"] = relationship(
                                "ImportState", foreign_keys=[import_state_id])

    # First upload.
    uploaded_time:          Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # Admin delete; not downloaded, resends ignored.
    deleted_time:           Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True),
                                                                      nullable=True)

    # Raised to max(rev) + 1 on insert and on every change; a client asks for rev > its last.
    rev:                    Mapped[int] = mapped_column(Integer, nullable=True, index=True)

    # 'private' (the spotter's and their account's own) or 'team'; NULL on old rows counts as
    # team. New rows start private: sharing is a deliberate second step.
    sharing:                Mapped[str | None] = mapped_column(String(10), nullable=True)

    # The spotter's account at upload time: what the sharing rules go by.
    account_id:             Mapped[int | None] = _restrict("account.id")
    account:                Mapped["Account | None"] = relationship(
                                "Account", foreign_keys=[account_id])

    # Admin delete: who did it.
    deleted_by_id:          Mapped[int | None] = _restrict("account.id", index=False)

    def __repr__(self):
        return (f'<{self.__class__.__name__} "{self.body.name}" loc:{self.location} '
                f'({self.latitude}, {self.longitude}) {self.material.name}>')


class Blacklist(Declarative_Base):
    """A system whose deposits no download gives out (deposits_util.blacklisted_systems):
    by name, by journal SystemAddress, or both; at least one is set."""
    __tablename__ = 'blacklist'

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name:           Mapped[str | None] = mapped_column(String(100), nullable=True)
    address:        Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Naive UTC.
    added_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)


class UploadToken(Declarative_Base):
    """Short-lived key the server hands out in a 200 answer; the plugin sends it instead of
    the access key."""
    __tablename__ = 'upload_token'

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    commander_id:   Mapped[int] = mapped_column(ForeignKey("commander.id", ondelete="CASCADE"),
                                                nullable=False, index=True)
    commander:      Mapped["Commander"] = relationship("Commander", foreign_keys=[commander_id])

    # Signed, ~150 chars (deposits_util.issue_token); SQLite ignores the length.
    token:          Mapped[str] = mapped_column(String(64), nullable=False, unique=True,
                                                index=True)

    # Naive UTC.
    expires:        Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)

    # 2.0.81: one token per device, so a plugin on a second machine no longer ends the first
    # one's. 'Device 1', 'Device 2', ... - the plugin sends no name of its own.
    label:          Mapped[str | None] = mapped_column(String(60), nullable=True)
    created_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    seen_time:      Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    seen_ip:        Mapped[str | None] = mapped_column(String(60), nullable=True)


class Seen(Declarative_Base):
    """A material a commander saw at a mining location without a deposit (plugin 8.7.3 "seen",
    original 2.5.0): one row per commander, body, location, material. Stored and downloaded,
    shown nowhere here. Live rows at a body + location belong to one commander (store_seen,
    original 2.5.2)."""
    __tablename__ = 'seen'
    __table_args__ = (sqlalchemy.UniqueConstraint('commander_id', 'body_id', 'location',
                                                  'material_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system_id:      Mapped[int | None] = _restrict("system.id")
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])
    body_id:        Mapped[int | None] = _restrict("body.id", index=False)
    body:           Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])

    # 1..MAX_LOCATION (deposits_server).
    location:       Mapped[int] = mapped_column(Integer, nullable=False)
    material_id:    Mapped[int | None] = _restrict("material.id", index=False)
    material:       Mapped["Material | None"] = relationship("Material", foreign_keys=[material_id])
    commander_id:   Mapped[int | None] = _restrict("commander.id", index=False)
    commander:      Mapped["Commander | None"] = relationship("Commander",
                                                              foreign_keys=[commander_id])

    # The plugin's saved_at of the set this row came with; naive UTC.
    saved_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    uploaded_time:  Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)

    # Set when a later set of the commander drops the material; the row stays for the download.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Own counter, not deposit.rev: plugins before 8.7.3 read deposit revs only (seen_rev).
    rev:            Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class MapSet(Declarative_Base):
    """A commander's driven ground on one body (plugin 9.0.0 team maps, original 2.6.0): every
    drive point of their maps there, and the centre + border of each mining location they set one
    on. One row per commander and body; a new upload replaces it. A centre at a body + location
    belongs to the first commander who sent one (store_map_set)."""
    __tablename__ = 'map_set'
    __table_args__ = (sqlalchemy.UniqueConstraint('commander_id', 'body_id'),)

    id:             Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system_id:      Mapped[int | None] = _restrict("system.id")
    system:         Mapped["System | None"] = relationship("System", foreign_keys=[system_id])
    body_id:        Mapped[int | None] = _restrict("body.id", index=False)
    body:           Mapped["Body | None"] = relationship("Body", foreign_keys=[body_id])
    commander_id:   Mapped[int | None] = _restrict("commander.id", index=False)
    commander:      Mapped["Commander | None"] = relationship("Commander",
                                                              foreign_keys=[commander_id])

    # JSON [[lat, lon], ...], 6 decimals; "[]" on a deleted set.
    points:         Mapped[str] = mapped_column(sqlalchemy.Text, nullable=False)
    # JSON [{"location", "center": [lat, lon], "border_m"}, ...]: only those this commander owns.
    centres:        Mapped[str] = mapped_column(sqlalchemy.Text, nullable=False)

    # The plugin's saved_at of the set; naive UTC.
    saved_time:     Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    uploaded_time:  Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    # Set by the admin's Delete (page Maps); the row stays for the download.
    deleted_time:   Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    # Map rev of the first upload, never changed: the order plugins paint sets in (earlier wins).
    first_rev:      Mapped[int] = mapped_column(Integer, nullable=False)
    # Own counter (map_rev), not deposit.rev or seen.rev.
    rev:            Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class Setting(Declarative_Base):
    """Server-wide values kept in the db (and its backups): token_secret, db_version."""
    __tablename__ = 'setting'
    name:           Mapped[str] = mapped_column(String(40), primary_key=True)
    value:          Mapped[str] = mapped_column(String(200), nullable=False)


# Release that last changed the schema: setting 'db_version', written by create_tables() and
# upgrade. A db without it is from before 1.5.0.
DB_VERSION = '2.0.20'

# Rigs a spot holds at most (RhinoSpotter's MAX_RIGS). A stored row above it is capped by
# `upgrade`, and the server does not start until then (2.1.3).
MAX_RIGS = 6

# Columns added after the first release of this example: (table, column, SQL type).
# upgrade() adds them.
ADDED_COLUMNS = (('body', 'planet_class', 'VARCHAR(60)'),
                 ('commander', 'sharing_default', 'VARCHAR(10)'),
                 ('deposit', 'sharing', 'VARCHAR(10)'),
                 ('commander', 'account_id', 'INTEGER REFERENCES account(id)'),
                 ('commander', 'is_main', 'BOOLEAN'),
                 ('deposit', 'account_id', 'INTEGER REFERENCES account(id)'),
                 ('deposit', 'deleted_by_id', 'INTEGER REFERENCES account(id)'),
                 ('account', 'discord_id', 'VARCHAR(32)'),
                 ('group_webhook', 'where_text', 'TEXT'),
                 ('account', 'totp_secret', 'VARCHAR(64)'),
                 ('account', 'totp_last', 'INTEGER'),
                 ('account', 'recovery_codes', 'TEXT'),
                 ('session', 'commander_id', 'INTEGER'),
                 ('invitation', 'expires_time', 'DATETIME'),
                 ('invitation', 'group_id', 'INTEGER'),
                 ('invitation', 'note', 'VARCHAR(200)'),
                 ('invitation', 'commander_name', 'VARCHAR(100)'),
                 ('invitation', 'used_account_id', 'INTEGER'),
                 ('deposit', 'planet_radius', 'FLOAT'),
                 ('deposit', 'rev', 'INTEGER'),
                 ('deposit', 'mined_again_time', 'DATETIME'),
                 ('deposit', 'deleted_time', 'DATETIME'),
                 ('deposit', 'depleted_by_id', 'INTEGER REFERENCES commander(id)'),
                 ('commander', 'deleted_time', 'DATETIME'),
                 ('commander', 'trial_until', 'DATETIME'),
                 ('commander', 'role_id', 'INTEGER REFERENCES role(id)'),
                 ('deposit', 'terrain_id', 'INTEGER REFERENCES terrain(id)'),
                 ('account', 'deposits_seen', 'DATETIME'),
                 ('account', 'login_before', 'DATETIME'),
                 ('account', 'new_after_hours', 'INTEGER'),
                 ('body', 'volcanism', 'VARCHAR(60)'),
                 ('body', 'ground', 'VARCHAR(40)'),
                 ('body', 'locations', 'INTEGER'),
                 ('body', 'gravity', 'FLOAT'),
                 ('body', 'distance', 'FLOAT'),
                 ('body', 'reserve', 'VARCHAR(20)'),
                 ('body', 'landable', 'BOOLEAN'),
                 ('commander', 'added_time', 'DATETIME'),
                 ('commander', 'gets_blacklisted', 'BOOLEAN'),
                 ('upload_token', 'label', 'VARCHAR(60)'),
                 ('upload_token', 'created_time', 'DATETIME'),
                 ('upload_token', 'seen_time', 'DATETIME'),
                 ('upload_token', 'seen_ip', 'VARCHAR(60)'))

# 1.5.0 (#12, #13): (table, column) moved to role / terrain / system.address.
# upgrade() copies and drops them.
MOVED_COLUMNS = (('deposit', 'system_address'), ('deposit', 'terrain'), ('commander', 'role'))

# The plugin's rs_core/cards.TERRAINS without None (EDRhinoSpotter).
TERRAINS = ('flat', 'hills')

# Commander.trial_until: upload only until the admin allows the download.
TRIAL_OPEN = datetime.datetime(9999, 12, 31)

# Account 0 is the server itself (the admin login `--`), never a player.
ACCOUNT_SYSTEM = (0, '--')

# A deposit's sharing, and what a new one starts as (2.0.7): private is the default.
SHARING_PRIVATE = 'private'
SHARING_TEAM = 'team'

# admin: may get a login for the admin page (AdminLogin); upload and download are the same for both.
ROLES = ('user', 'admin')

LOOKUPS = ((Amount, ('Depleted', 'Low', 'Medium', 'High')),
           (Density, ('Low', 'Medium', 'High')),
           (ImportState, ('pending', 'imported', 'rejected')),
           (Terrain, TERRAINS),
           (Role, ROLES))


### FUNCTIONS ###

def ensure_schema():
    """What an existing database needs on every start: the audit log's append-only triggers
    (a database made before they were part of create_tables gets them here). Nothing is dropped."""
    with engine.begin() as connection:
        make_audit_triggers(connection)


def _protected_db():
    """Why `DB_FILEPATH` must not be wiped, or '' when it may be (2026-12-17).

    `create_tables()` drops every table. On 2026-12-17 a test run let that happen to the
    production database: the app was already imported, `DEPOSITS_DB` pointed at the real file,
    and one `create_if_empty()` emptied it. Two things protect it now, whatever the caller did:
    a file that already holds an account, a find or an audit line is never wiped, and the file
    that `.env` names (the server's own) is only wiped when `DEPOSITS_ALLOW_WIPE=1` is set
    beside it - a test sets that only for a database of its own."""
    if not os.path.isfile(DB_FILEPATH):
        return ''

    try:
        import sqlite3

        with sqlite3.connect(f'file:{DB_FILEPATH}?mode=ro', uri=True) as connection:
            for table in ('account', 'deposit', 'audit'):
                try:
                    if connection.execute(f'select 1 from {table} limit 1').fetchone():
                        return (f'{DB_FILEPATH} holds data ({table}): refusing to wipe it '
                                f'(create_tables drops every table)')
                except sqlite3.DatabaseError:
                    continue
    except sqlite3.Error as error:
        return f'{DB_FILEPATH} cannot be read ({error}): refusing to wipe it'

    env_path = os.path.abspath(str(_DEFAULT_DB))
    if (os.path.abspath(DB_FILEPATH) == env_path
            and os.environ.get('DEPOSITS_ALLOW_WIPE', '') != '1'):
        return (f'{DB_FILEPATH} is the database .env names (the server\'s own): refusing to wipe '
                f'it without DEPOSITS_ALLOW_WIPE=1')

    return ''


def create_tables():
    """Create every table and fill the lookup tables. Drops existing tables first - but never
    a database that holds data, and never the server's own (see _protected_db)."""
    why = _protected_db()
    if why:
        raise SystemExit(f'create_tables: {why}')

    Declarative_Base.metadata.drop_all(engine)
    Declarative_Base.metadata.create_all(engine)
    with engine.begin() as connection:
        make_audit_triggers(connection)

    with SessionFactory() as session:
        for model, names in LOOKUPS:
            session.add_all(model(name=name) for name in names)

        session.add(Setting(name='db_version', value=DB_VERSION))
        session.commit()


def create_if_empty():
    """create_tables() and mode 600 when the db file is missing or has no tables; True when it
    did. A db with any table is left alone (missing_columns() / upgrade handle older ones)."""
    if not os.path.isdir(os.path.dirname(os.path.abspath(DB_FILEPATH))):
        raise SystemExit(f'DEPOSITS_DB: folder of {DB_FILEPATH} does not exist; '
                         f'create it or fix DEPOSITS_DB in .env')

    if sqlalchemy.inspect(engine).get_table_names():
        return False

    create_tables()

    # Holds every access key; Linux: owner only.
    os.chmod(DB_FILEPATH, 0o600)

    return True


def missing_columns(bind=engine):
    """ADDED_COLUMNS entries the db behind `bind` (engine, or upgrade's connection) does not
    have yet. Raises SystemExit when the db has no tables."""
    inspector = sqlalchemy.inspect(bind)
    tables = {table for table, _, _ in ADDED_COLUMNS}

    if not tables <= set(inspector.get_table_names()):
        raise SystemExit(f'{DB_FILEPATH} has no deposit table: '
                         f'run "python deposits_cli.py init" first')

    have = {table: {column['name'] for column in inspector.get_columns(table)}
            for table in tables}

    return [entry for entry in ADDED_COLUMNS if entry[1] not in have[entry[0]]]


def pending_upgrade():
    """What `upgrade` still has to do, one short text each; empty when the db is current.
    Raises SystemExit when the db has no tables (missing_columns)."""
    todo = [f'add {table}.{column}' for table, column, _ in missing_columns()]
    inspector = sqlalchemy.inspect(engine)
    tables = set(inspector.get_table_names())

    todo += [f'create {model.__tablename__}' for model, _ in LOOKUPS
             if model.__tablename__ not in tables]

    # Tables added after the lookups (2.0.19: seen): every model, not just LOOKUPS.
    todo += [f'create {name}' for name in sorted(Declarative_Base.metadata.tables)
             if name not in tables]

    if 'address' not in {column['name'] for column in inspector.get_columns('system')}:
        todo.append('rebuild system with address')

    if 'journal_id' not in {column['name'] for column in inspector.get_columns('body')}:
        todo.append('rebuild body with system_id, journal_id')

    for table, column in MOVED_COLUMNS:
        if column in {c['name'] for c in inspector.get_columns(table)}:
            todo.append(f'move {table}.{column}')

    version = db_version(engine)
    if version != DB_VERSION:
        todo.append(f'db_version {version or "before 1.5.0"} -> {DB_VERSION}')

    if 'deposit' in tables:
        with engine.connect() as conn:
            over = conn.execute(sqlalchemy.text(
                'SELECT count(*) FROM deposit WHERE rigs > :top'),
                {'top': MAX_RIGS}).scalar()

        if over:
            todo.append(f'cap {over} deposits to {MAX_RIGS} rigs')

    return todo


def db_version(bind):
    """setting 'db_version' of the db behind `bind` (engine or connection), or None."""
    if 'setting' not in sqlalchemy.inspect(bind).get_table_names():
        return None

    statement = sqlalchemy.text("SELECT value FROM setting WHERE name = 'db_version'")
    if isinstance(bind, sqlalchemy.engine.Engine):
        with bind.connect() as conn:
            return conn.execute(statement).scalar()

    return bind.execute(statement).scalar()
