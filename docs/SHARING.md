# Sharing: who sees which deposit

This fork (2.0.0) adds data sovereignty on top of 1.6.0: a deposit is **private to its spotter
by default**, and a spotter can share it with the whole team, with groups, or with single
commanders. The plugin is unchanged; everything is decided on the server.

## The rule

    sees(c, d) = d not deleted
                 and (account(d) == account(c)                -- the spotter, main name or alt
                      or share(team)
                      or share(group) for a group c is in
                      or share(commander = c))

    marks(c, d) = sees(c, d)   -- the Depleted mark: a field report from anyone who can see it
    acts(c, d)  = the spotter only (shares, delete, rigs, density, terrain, position)

## Accounts: one login over main name and alts

A commander name is the name a plugin uploads under (EDMC sends the name that is logged in).
Every name belongs to an **account** (`account` table, `commander.account_id`): one row per
player, its main name `is_main`, its alts as further names. Everything "mine" is the account's:

- the download shows every name's deposits to every name of the account,
- shares, the sharing default and the delete-for-good act on the account,
- `deposit.account_id` is the owner's account (set from the spotter at upload).

Name without an account (an `add` from the CLI, a db before the upgrade): account 0 (`--`).
The admin UI puts every new name in its own account; `deposits_cli.py account link` joins an alt
to a main name, `account unlink` splits it off, `account list|show` shows the state.

## Several installations at once

The same access key is used by every installation of a player (main PC, laptop, Shadow PC) at
the same time. Nothing in the protocol has to change:

- writes are serialised by one lock per server process (`deposits_server.WRITE_LOCK`), so two
  uploads never take the same `rev`,
- the same bookmark from two installations within `MATCH_DISTANCE_M` is one row; the spotter's
  own values win, a teammate's `amount` and Depleted mark are taken (see `store()`),
- upload tokens are per request, not per client: several installations can hold one each,
- the download cursor is per request (`after`), so a laptop and a PC each walk their own delta.

Limits: `NEW_PER_DAY` per commander per 24 h and `RATE_PER_MIN` per key, counted per process.
One server process (one uvicorn worker) is required; a second worker would number `rev` twice.

`deposit.sharing` is `private` (no shares) or `shared` (one or more rows in `deposit_share`);
the rows themselves are `(deposit_id, scope, scope_id)` with scope `team` (scope_id NULL),
`group` (scope_id = `commander_group.id`) or `commander` (scope_id = `commander.id`).

What the plugin does not tell us: it uploads **every** bookmark. "Private" therefore means
*invisible to everyone else on this server*, not "never left the PC". Real data sovereignty on
the client side needs an upload filter in RhinoSpotter itself (feature request to Fumlop).

## The download cursor (`rev`)

The plugin asks `{"access_key", "deposits": [], "after": N}` and repeats while the answer says
`"more": true`. The server answers deposits whose `rev` is above N, at most `PAGE` (200) per
answer, and the top of the stream as the new `rev`.

A global `rev` cannot carry a share granted later: that deposit's own rev is old by the time it
becomes visible. So every share change writes a `share_event` row per affected commander with a
number that is monotonic **per commander**, and the answer to `after N` is the union of

1. deposits with `rev > N` the commander may see,
2. share events with `rev > N`: granted → the deposit is listed, revoked → the deposit is listed
   with `"deleted": true` (the plugin flags its copy, like a server-side delete).

`rev` in the answer is `max(top deposit rev, top share event)`, so one number keeps working for
the plugin.

### The "more" trap

A page can be full of deposits the caller may not see. The plugin only stops asking when
`"more"` is false, and it asks again with the same `after` (the `rev` of the last *listed*
deposit). Without help it would walk a page of 200 private deposits one request at a time.

Fix: the answer carries `"skipped": <hidden deposit revs above after>` — the plugin adds that to
its counter, so the page counts as progress and the loop jumps over the private block. The set
is cached per (commander, top rev) in the process (`deposits_server.hidden_revs`, dropped on
every write that changes rows); one server process only (uvicorn single worker, as before).

Two more parts of the same trap, found in the 1.6.0 test suite:

- A **deleted** row above the page (not sent without `"features": ["deleted"]`) is walked past
  the same way, a `PAGE` of its revs per answer, and the answer's `rev` is the highest rev it
  walked past — a plugin that keeps its own last rev cannot get stuck.
- An answer that says `"more": true` with nothing listed and nothing skipped would be the same
  request forever: the server hands out the rev it reached instead.

## What a new deposit gets

`commander.sharing_default`, read over the whole **account** (any of its names says `team`:
`team`):

| value | new deposits |
|---|---|
| `private` / NULL (default) | the account only |
| `team` | shared with the whole team |

Set per commander: `deposits_cli.py share set-default "CMDR Name" team|private`, later also in
the web UI.

## Command line

```sh
.venv/bin/python deposits_cli.py account list                     # accounts and their names
.venv/bin/python deposits_cli.py account show "CMDR Vega"         # one account's names
.venv/bin/python deposits_cli.py account create "CMDR Vega"       # a name as its own account
.venv/bin/python deposits_cli.py account link "CMDR Vega" "CMDR Vega II"   # alt joins
.venv/bin/python deposits_cli.py account unlink "CMDR Vega II"    # alt gets its own account
.venv/bin/python deposits_cli.py share list [--spotter NAME] [--system NAME]
.venv/bin/python deposits_cli.py share set 42 --team              # one deposit, whole team
.venv/bin/python deposits_cli.py share set 42 --group Squadron --commander "CMDR Vega"
.venv/bin/python deposits_cli.py share set 42 --private           # back to spotter only
.venv/bin/python deposits_cli.py share set all --spotter "CMDR Vega" --team --with-team
.venv/bin/python deposits_cli.py share set-default "CMDR Vega" team
.venv/bin/python deposits_cli.py share group-create "Squadron" --owner "CMDR Vega"
.venv/bin/python deposits_cli.py share group-list
.venv/bin/python deposits_cli.py share group-add "Squadron" "CMDR Kessa"
.venv/bin/python deposits_cli.py share group-remove "Squadron" "CMDR Kessa"
.venv/bin/python deposits_cli.py share migrate            # every deposit shared with the team
.venv/bin/python deposits_cli.py share migrate --private  # every deposit spotter only
```

`share` commands refuse to run while the server answers on `PORT` (two writers would number
`rev` twice).

## Upgrading a server that has data

`deposits_cli.py upgrade` adds `deposit.sharing`, `commander.sharing_default` and the account
columns (`commander.account_id`, `commander.is_main`, `deposit.account_id`,
`deposit.deleted_by_id`), gives every existing commander name an account of its own and sets
each deposit's account from its spotter. Every existing deposit stays **private**. For a running team that would make everything vanish from
everybody's download, so run one of these right after the upgrade:

* `share migrate` — every deposit shared with the team: the old behaviour, nothing changes for
  the team, spotters can then make single ones private.
* `share migrate --private` — a fresh start: everybody sees only their own.

New deposits follow `sharing_default`; set it before your commanders upload again, e.g.
`share set-default "CMDR Vega" team` for the ones who always shared.

## Schema

| table | purpose |
|---|---|
| `deposit_share` | (deposit_id, scope, scope_id), UNIQUE per triple |
| `commander_group` | id, name (unique), description, owner_id, created_time |
| `group_member` | (group_id, commander_id) UNIQUE, role `owner`/`admin`/`member` |
| `share_event` | (commander_id, deposit_id, revoked, rev, created_time), rev per commander |
| `deposit.sharing` | `private` / `shared` (display only; the truth is `deposit_share`) |
| `commander.sharing_default` | `private` (NULL) or `team` |
| `account` | id, name (unique), created_time; id 0 = `--`, the names without an account |
| `commander.account_id` / `is_main` | the login a name belongs to, and whether it is its main name |
| `deposit.account_id` | the owner's account (its spotter's at upload) |
| `deposit.deleted_by_id` | who deleted the row for good (NULL: the admin or an old delete) |

`upgrade` creates the four tables through SQLAlchemy (`create_all`), adds the columns through
`ADDED_COLUMNS` and fills the accounts (`deposits_cli._accounts`).
