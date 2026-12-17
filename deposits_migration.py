"""A database uploaded here from another team server: the file is checked and kept in the folder
migration/ beside the db. The server never loads the file; that stays a step of the server admin.

2.0.66: the one-time upload link is gone - the main admin uploads the file on the control room
(`POST /migration`). Only the main login can do that, and the file is read for its counts only.
"""
import contextlib
import datetime
import os
import pathlib
import secrets
import shutil
import sqlite3

import deposits_orm
import deposits_util

# Bytes of an uploaded database; 2,500 deposits are about 1 MB.
MAX_FILE = 50 * 1024 * 1024

FOLDER = os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'migration')


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _drop(path):
    """Remove a half-written file; never its directory."""
    with contextlib.suppress(OSError):
        os.remove(path)


def _counts(path):
    """(commanders, deposits not deleted) of the database file `path`. Raises ValueError when it
    is no team server database."""
    uri = pathlib.Path(path).as_uri() + '?mode=ro&immutable=1'

    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.execute('PRAGMA trusted_schema = OFF')
            # Its own audit triggers are fine (2.0.66: every database of 2.0+ has them, so the old
            # check refused every real file). Anything else could run on the upgrade.
            known = ', '.join(f"'{name}'" for name in deposits_orm.AUDIT_TRIGGER_NAMES)
            statement = ("SELECT count(*) FROM sqlite_master WHERE type = 'view' "
                         f"OR (type = 'trigger' AND name NOT IN ({known}))")
            if conn.execute(statement).fetchone()[0]:
                raise ValueError('triggers or views')

            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('damaged')

            commanders = conn.execute('SELECT count(*) FROM commander').fetchone()[0]
            has_deleted = any(c[1] == 'deleted_time'
                              for c in conn.execute('PRAGMA table_info(deposit)'))
            live = ' WHERE deleted_time IS NULL' if has_deleted else ''
            deposits = conn.execute(f'SELECT count(*) FROM deposit{live}').fetchone()[0]
    except sqlite3.Error as exc:
        # Not its text: that can quote the file, line breaks included, into the log.
        raise ValueError(type(exc).__name__) from exc

    return commanders, deposits


def receive_file(source):
    """Store the open file `source` in FOLDER: (file name, commanders, deposits). Raises
    ValueError for a file that is no team server database. 2.0.66: the upload form on the control
    room sends the file straight here - the one-time link is gone.
    Details: docs/code.md#deposits_migration
    """
    # The file holds every access key; modes ignored on Windows.
    os.makedirs(FOLDER, mode=0o700, exist_ok=True)
    part = os.path.join(FOLDER, f'{secrets.token_hex(8)}.part')

    try:
        # O_BINARY: Windows only, there the default is text mode.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        with os.fdopen(os.open(part, flags, 0o600), 'wb') as target:
            shutil.copyfileobj(source, target)

        commanders, deposits = _counts(part)

        name = f'upload-{_now():%Y%m%d-%H%M%S}.db'
        os.replace(part, os.path.join(FOLDER, name))
    except ValueError:
        _drop(part)
        raise
    except Exception:
        _drop(part)
        raise

    return name, commanders, deposits


def files():
    """(name, bytes) of the databases received, newest first."""
    if not os.path.isdir(FOLDER):
        return []

    names = sorted((n for n in os.listdir(FOLDER) if n.endswith('.db')), reverse=True)

    return [(n, os.path.getsize(os.path.join(FOLDER, n))) for n in names]
