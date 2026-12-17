# Migration guide

How to bring a running team server to the newest release (2.0.66) without
losing deposits, commanders or keys.

Commanders change nothing in RhinoSpotter. Their keys, upload tokens and team
downloads keep working across every step below.

## Which version do I run?

The admin page footer shows the version (`version 2.0.66`), and the server log
says `update check: … is current`.

- **2.0.0 or newer** (this fork): update the files, `upgrade` runs on its own.
  Section [A](#a-from-20x-to-the-newest).
- **1.6.x** (the fork's base): section [B](#b-from-16x-to-20x).

`upgrade` always takes the database straight to the newest schema, from any
older one. There is no need to stop at a version in between.

## Before you start

- SQLite 3.35 or newer under the server's Python (the schema drops columns):
  `.venv/bin/python -c "import sqlite3; print(sqlite3.sqlite_version)"`
  (Windows: `.venv\Scripts\python.exe`). Python 3.13 for Windows ships 3.45+;
  Debian 12 / Raspberry Pi OS 12 have 3.40. Older: `upgrade` stops with an
  error and changes nothing.
- Note the time. Every update or `upgrade` prints `Backup: <path>`: that file is
  your way back.

## What each release changed in the database

| Release | Database change | Done by |
|---|---|---|
| 2.0.12 | `body.planet_class` (the planet type, filled from Spansh in the background) | `upgrade` |
| 2.0.11 | `account.totp_secret`, `account.totp_last`, `account.recovery_codes` | `upgrade` |
| 2.0.10 | `blacklist` table | `upgrade` |
| 2.0.9 | `account.discord_id` | `upgrade` |
| 2.0.8 | `group_webhook.where_text` | `upgrade` |
| 2.0.7 | `commander.sharing_default`, `deposit.sharing` (new rows private) | `upgrade` |
| 2.0.6 | tables `account`, `group_member`; `commander.account_id`, `commander.is_main`, `deposit.account_id`, `deposit.deleted_by_id` | `upgrade` |
| 2.0.1 | none | - |
| 2.0.0 | tables `admin_login`, `admin_session`; `db_version` = `2.0.0` | `upgrade` |
| 1.6.2 | none (log files in `logs/`) | - |
| 1.6.1 | none | - |
| 1.6.0 | no schema change; `deposit.planet_radius` filled from the body's other deposits; duplicates within 100 m marked deleted once (`setting` `dedupe_done`); `db_version` = `1.6.0` | `upgrade` |

Releases before 1.6.0 are not covered here. A database that old goes to 1.6.2
with the original repository
([Fumlop/EDRhinoSpotterTeamServer](https://github.com/Fumlop/EDRhinoSpotterTeamServer))
first, then follows section B.

Which schema a database has:

```
sqlite3 ed_deposits.db "SELECT value FROM setting WHERE name = 'db_version'"
```

---

## A. From 2.0.x to the newest

1. Stop the server or the service.
2. Copy the new files over the folder (`update.sh` / `update.bat` does this, and
   keeps `.env`, the database, `backups/` and `logs/`).
3. `install.sh` / `install.bat` – it runs `upgrade` when the schema is behind.
   On its own: `.venv/bin/python deposits_cli.py upgrade`.
4. Start the server. The log names the version, and `upgrade` says what it did.

Keys, upload tokens, sharing and the Discord settings survive.

## B. From 1.6.x to 2.0.x

The fork's base is 1.6.0. Copy the 2.0 files over it and run `install.sh` /
`install.bat`:

- It creates the new tables (`account`, `group_member`, `blacklist`,
  `group_webhook`, …) and the new columns, and sets `db_version` to the current
  one.
- **Every existing commander becomes a name without an account**: they keep
  their access key and uploads keep working. The first web login of such a name
  is made with Discord (or a login link); from then on it belongs to an account.
- **`deposit.sharing` is filled**: 1.6.0 had no sharing column, so everything
  already there counts as shared with the team. New deposits start private
  (2.0.7).
- The old admin login (`admin_login` / `admin_session`) is not used any more:
  the admin page is opened with the main login (account `--`,
  `ADMIN_PASSWORD` in `.env`).

## If something goes wrong

- **The server does not start** and the log says `run "python deposits_cli.py
  upgrade" first` with a list: `upgrade` did not run or failed. Run it by hand
  in the server folder (`.venv/bin/python deposits_cli.py upgrade`, Windows
  `.venv\Scripts\python.exe deposits_cli.py upgrade`) and read its output.
- **`upgrade` ends with an error**: nothing of its migration was kept. Send the
  output, `server.log` and the newest file in `logs/` (names commanders) to the issue tracker
  (https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2/issues).
- **Back to the old version**: stop the server; copy the backup `upgrade`
  printed (`Backup: backups/ed_deposits-<UTC time>.db`, or in `backups/` the
  newest file older than the update) over `ed_deposits.db`; put the old
  release's files back (unpack its zip from the releases page); start the
  server. Not the newest file in `backups/`: the server backs up at every
  start, so that one is already on the new schema. Deposits uploaded after the update are
  lost on the server; RhinoSpotter sends a bookmark again only when it changes,
  or when the commander deletes `upload_data.json` (plugin docs/UPLOAD.md).
- A release before 2.0.0 does not start on a 2.0.0 database ("run upgrade"): restore the backup as
  above. Logins of further admins made after the update are lost with it.
- A release before 2.0.23 does not start on a 2.0.23 database only if it predates 2.0.11: restore
  the backup as above. The two-step login, the Discord switch and the favicon add no columns, so a
  database of 2.0.23 also opens with 2.0.11 and later.
- Never run an older release on a newer database: it refuses with "run
  upgrade", or worse, its `upgrade` adds columns that no longer fit. Restore the
  backup instead.

## Commanders (RhinoSpotter plugin)

Nothing to do for an upgrade. For a new setup, or when uploads fail after a
server move:

- The server URL ends in `/submit`: `https://deposits.example.org/submit`. Without
  it the server log shows `"POST / HTTP/1.1" 404 Not Found`.
- `https://` straight to the uvicorn port (no proxy) shows `WARNING: Invalid HTTP
  request received.` in the server log: use the proxy's https address, or
  `http://127.0.0.1:9000/submit` on the server PC itself.
- RhinoSpotter 8.1.2 also takes `body_id` from the team download; older
  plugins ignore it.
