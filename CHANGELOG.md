## 2.0.92

**A commander with the admin role could delete other people's finds** (found by the user with
Test-Dummy: it deleted finds of MarcusFKA). The Deposits page asked `deposits_sharing.visible_condition`
since 2.0.83, so an admin commander saw other people's finds - and `_deposit_row` drew the Delete
button on every row, `POST /deposits/{id}/delete` deleted any id, and `POST
/commanders/{id}/delete-deposits` wiped every find of any name.

- **Delete only on your own finds** (`_may_delete_deposit`, `_may_delete_name`): the main login,
  or the account the commander name belongs to. Another login gets **403** from both routes, and
  the button is not drawn at all (`may_delete` on `_deposit_row`: main login or `mine`).
- **"Delete every deposit ..."** is only offered for a name of the login's own (or to the main
  login).
- Seeing is unchanged: an admin commander still sees what `visible_condition` allows, just
  without the Delete button.
- Suite `e2e/phase1_e2e.py` **69/69**: check 50 (an own find offers Delete) and 50b (no Delete on
  another name's find, POST 403).

## 2.0.91

Two fixes from the user's own try after 2.0.90:

- **The range buttons of *Spots scouted* did nothing.** They linked to `/?spots=1m#spots`, but
  the control room has been at `/home` since 2.0.68 - `/?spots=` only sent the admin on to the
  start page, and `/` forwards a main login to `/home` without the query. The links are
  `/home?spots=...#spots` now (1m, 1h, 1d, 1w, 1m, 3m, 1y, all).
- **Statistics and Maps are open to commanders** (the user's wish): `PAGE_NEEDS['/statistics']`
  and `PAGE_NEEDS['/maps']` are `NEEDS_SPOTTER` (main login or any account with a live commander
  name), and both links stand in `NAV_COMMANDER` (`NAV_NEEDS` the same). A plain commander sees
  the numbers of Statistics and the shared ground on Maps **without** the Delete button -
  `_map_row` only draws it for a login that may delete, and `POST /maps/{id}/delete` answers 403
  for a commander without the admin role. The control room stays the main login's.
- Suite `e2e/map_runner.py` now **30/30** (a commander logs in: Maps without Delete, Statistics,
  both links in the side bar, POST 403, control room 403). phase1 67/67, sharing 65/65,
  requests 36/36, discord 31/31, spansh 40/40, seen 24/24.

## 2.0.90

**Team maps** (original 2.6.0, 3.0.0 and 3.0.1, plugin 9.0.0): a commander's driven ground on one
body and the centre + border of each mining location they set one on. Database 2.0.20 (new table
`map_set`, `deposits_cli.py upgrade`; the update runs it).

- **`/submit` takes `"maps"`** beside `"deposits"`: a list of sets, each with `system`, `body`,
  `points` (`[lat, lon]`, rounded to 6 decimals, 1..`MAX_POINTS` 4000; `[]` is refused - only the
  admin deletes a set), `centres` (`location` 1..999, `center`, `border_m` up to 20000) and
  `saved_at`. Unknown keys ignored, a bad set skipped, the rest stored. `"maps"` not a list or
  `"maps_after"` not an integer never fails a request. Over `MAX_BATCH` (50) sets: 413.
- **The 200 answer names `"features": ["seen", "seen_owner", "maps"]`** - a plugin 9.0.0 sends
  `"maps"` only then.
- **One row per commander and body in `map_set`** (`deposits_orm.MapSet`), on its own counter
  `map_rev` (`deposits_util.top_map_rev`): a new upload replaces the row and takes the next rev,
  `first_rev` never changes (the order plugins paint sets in). A resend is no change, an older
  `saved_at` is ignored.
- **A centre belongs to the first commander who sent one** (`store_map_set`, `_owned_centres`): a
  centre at a body + location where another live set has one is dropped and counted in
  `map_counts.centres_skipped`; a disabled or deleted commander owns none.
- **A set the admin deleted stays deleted**: a resend is `skipped`, the row keeps `deleted_time`.
- **Download:** `maps_after` gives the sets after that rev, at most `MAP_PAGE` (50) and
  `MAP_PAGE_CHARS` (200 000) characters of points + centres (at least one set), with `map_rev`,
  `maps_more` and `maps`; `"deleted": true` only on a deleted set (left out of a full download),
  `"mine": true` only on the asker's own; blacklisted systems as for deposits.
- **`MAP_SETS_PER_DAY`** (default 1000): more new sets than that in 24 h answers 429 for the batch.
- **Page `/maps`** (admin side bar below Deposits; `PAGE_NEEDS`/`NAV_NEEDS`: `NEEDS_ADMIN`): the
  sets per system, folded, with body, commander, points, saved, uploaded and a Delete per set; the
  newest 20 uploads without a search (`NEWEST`), a search by system, body or commander shows the
  rest up to `LIST_MAX`; Delete marks the set deleted with a new map rev and `[]` points/centres.
- **Control room**: the cards **Bodies** (bodies with a live deposit, hover text) and **PML Maps**
  (live map sets, links to `/maps`) - `_home_counts` returns all five values.
- **Suite `e2e/map_runner.py`** (24 checks, own server and db under `e2e/out/map_e2e/`, no network):
  features, rounding, resend, changed set and `first_rev`, older `saved_at`, another commander's
  centre, `[]` refused, download with `mine`, bad set, bad `maps`/`maps_after`, 413, 429, the Maps
  page and its Delete, the control-room cards. Probed on a copy of the production db: `upgrade`
  creates `map_set` and takes `db_version` 2.0.18 -> 2.0.20, deposits untouched. Suites: phase1
  67/67, sharing 65/65, requests 36/36, discord 31/31, spansh 40/40, seen 24/24.

## 2.0.89

**Seen materials** (original 2.5.0 and 2.5.2, plugin 8.7.3): a commander's materials seen at a
mining location, without a deposit. Database 2.0.19 (new table `seen`, `deposits_cli.py upgrade`).

- **`/submit` takes `"seen"`** beside `"deposits"`: a list of sets, each with `system`, `body`,
  `location` (1..999), `materials` (surface materials, no material twice) and `saved_at`. Unknown
  keys are ignored; a bad set is skipped, the rest of the batch stored. `"seen"` not a list or
  `"seen_after"` not an integer never fails a request. Over `MAX_BATCH` (50) sets: 413.
- **The 200 answer now names `"features": ["seen", "seen_owner"]`.** A plugin 8.7.3 sends `"seen"`
  only when the answer says the server takes it - before, the fork named no `features` at all.
- **One row per material in table `seen`** (`deposits_orm.Seen`), on its own counter `seen_rev`
  (not `deposit.rev`): a material new to the set is added, a dropped one gets `deleted_time` and
  a new rev, one sent again loses it; the other live rows of the location take a new rev too
  (`_resend_unchanged`), so a download carries the location's whole set. A resend is no change;
  a set older than the stored one (`saved_at`) is ignored; `[]` deletes the whole set.
- **A location belongs to the first commander with live rows there** (original 2.5.2): a set of
  another commander at that location is skipped (`seen_counts.skipped`, log line). A location
  emptied with `[]` is free again.
- **Download:** `seen_after` (or `seen_after=0`) gives the rows after that rev, `PAGE` (200) at a
  time, with `seen_rev`, `seen_more` and `seen`; `"deleted": true` only on a deleted row (a full
  download lists no deleted rows), `"mine": true` only on the asker's own. Blacklisted systems
  are hidden unless the commander has `gets_blacklisted`, as for deposits.
- **`SEEN_PER_DAY`** (default 2000, `deposits_config`): more new seen rows than that in 24 h
  answers 429 for the whole batch and stores nothing.
- **`deposits_util.top_seen_rev`**, `deposits_orm.Seen`, `DB_VERSION` 2.0.19; `pending_upgrade`
  now names every missing table, not only the lookups (so `create seen` shows up).
- **Suite `e2e/seen_runner.py`** (24 checks, own server and db under `e2e/out/seen_e2e/`, no
  network): features, one row per material, resend, drop and return, `[]`, free location, other
  commander's location skipped, older `saved_at`, bad set, unknown key, bad `seen`/`seen_after`,
  `seen_rev`, download with `mine`, deleted rows in a full download, 429 over the daily limit,
  413 over `MAX_BATCH`, blacklist hidden and back. Probed on a copy of the production db:
  `upgrade` adds `seen` and takes `db_version` 2.0.18 -> 2.0.19, deposits untouched (230 rows).
  Suites: phase1 67/67, sharing 65/65, requests 36/36, discord 31/31, spansh 40/40.

## 2.0.88

Three small things taken over from the original team server (2.3.0, 2.4.0, 2.4.2), no database
change:

- **`/robots.txt` on both apps** (original 2.4.2): `User-agent: * / Disallow: /`, open without
  a login (`deposits_util.ROBOTS`, `guard` in `deposits_admin` lets the path through).
- **Control room: Find of the day (FOD), Latest finds, Spots scouted** (original 2.3.0 and
  2.4.0). `deposits_stats.py` comes from the original unchanged (`WORTH` = the plugin's median
  worth per material, `find_of_the_day`, `latest`, `by_material`). The chart counts live
  deposits by the time they were marked (UTC), ranges `12m`/`6m`/`3m`/`1m`/`1d` through
  `?spots=`; the newest bar holds now.
- **Page Statistics** (`/statistics`, admin side bar below Deposits; original 2.4.0): spots found
  so far, not depleted, with 4 rigs or more, materials; per material a bar with the spots of 1 to
  6 and more rigs, materials under `BAR_MIN` = 5 spots named in a line, missing materials in a
  folded list. Rule in `PAGE_NEEDS`/`NAV_NEEDS`: `NEEDS_ADMIN`.
- CSS for the chart and the statistics page is the original's block (`.chart`, `.plot`, `.col`,
  `.fod`, `.finds`, `.stats`, `.share`, `.parts`, `.dot`, `.r1`-`.r6`).
- Probed on a copy of the production db: `/statistics` 200 (229 spots, 227 not depleted, 13 with
  4+ rigs, 38 of 38 materials), control room with `id="fod"`, `id="latest"`, `id="spots"`, all
  five ranges 200, `/robots.txt` on both apps. Suites: phase1 67/67, sharing 65/65, requests
  36/36, discord 31/31, spansh 40/40.

## 2.0.87

- **Every shared find reaches the webhook, not just the first.** `send_webhooks` had a quiet
  brake of 30 s per webhook and kind (`_quiet`, `QUIET_S`) against Discord's rate limit - and it
  swallowed the news: sharing several finds at once (or two finds in the same half minute) let
  only the first message through, the rest were skipped as "too soon". The brake now applies to
  a digest only (one message for many finds, `kind == 'on_digest'`); a find's own message
  (`on_new`) always goes out. Probed: three shares in a row -> three messages; a digest still
  sends once per 30 s.
- **The daily summary has a sender again.** `send_digests()` existed and was tested, and no
  thread ever called it: in the running server nothing sent the digest, however due it was.
  New `deposits_discord.start_digest()` / `stop_digest()` with `_digest_loop` (looks every
  `DIGEST_WAIT_S` = 60 s, `digest_due()` decides), started in the lifespan of
  `deposits_server` next to the Spansh thread. Probed: the thread calls `send_digests` on its
  own; suites: discord 31/31, phase1 67/67, sharing 65/65, requests 36/36, spansh 40/40.

## 2.0.86

- **A plain commander gets the groups page back.** 2.0.83 opened `/groups` to every login
  (`PAGE_NEEDS['/groups'] = NEEDS_ANY`) and let a commander make a group of its own name - but
  the side bar of a plain commander (`NAV_COMMANDER`) still had no entry for it: its menu read
  My deposits, My profile, Group webhooks, Password. The page answered 200 when the address was
  typed, and no link led there, so "normal users still cannot create groups" (the user).
  Now `NAV_COMMANDER` carries **Groups** right after My deposits.
- **A plain commander sees only the groups it runs** (owner or admin in `group_member`), the
  same rule `/groups/webhooks` uses; until now `/groups` listed every group of the server to
  everybody. The main login and a commander with role admin keep the whole list.
- **Changing a group asks for the right to run it.** `_may_run_group(session, group_id)` guards
  `POST /groups/<id>/add`, `/role`, `/remove` and `/delete`: an admin every group, a plain
  commander only its own (owner/admin); anything else answers 403. Before, the page rule alone
  (`NEEDS_ANY`) let any commander add, demote or delete members of any group.
- Probed on a copy of the production database (Samuel Keel, role user): `/groups` 200, menu
  `Groups`, owner choice only its own name, group made (`The group is made`), and the page
  lists only the groups it runs. Suites: phase1 67/67, sharing 65/65, discord 31/31,
  requests 36/36, spansh 40/40.

## 2.0.85

- **A system brings every landable body with it.** Until 2.0.84 a body got a row of its own
  only when an upload carried a deposit for it: a planet nobody had mined did not exist for
  the team server. Now the Spansh lookup (which already answered "which body is what") writes
  every landable body of the system as a row - type, volcanism, ground, mining locations,
  gravity, distance - so a system shows all its landable planets, not only the mined ones.
  New column `body.landable` (DB 2.0.18) from Spansh's `isLandable`; a star, a gas giant or a
  barycentre gets no row. Systems already in the database are asked once more (the memory
  `spansh_landable_done` keeps that to one question per system).
- **Bodies without a deposit are shown on the Deposits page.** Under each system the landable
  bodies nobody has found anything on appear with their type, ground, volcanism, reserve,
  gravity, distance and what the mining sheet says their ground yields - marked "no deposit",
  with no table. The system's line counts them ("3 deposits · 5 without a deposit"). They are
  listed in the plain list only: a search, a spotter, a state or a medal asks about deposits
  and a body without one has none to match. Everybody else sees a body only when the account
  has a name in that system (the main login sees all).
- **The reserve level follows the new bodies.** A system whose landable bodies arrive later
  takes the level its other bodies already carry - no second question to EDSM for the same
  system.
- **The number of waiting requests in the side bar.** "Requests" now carries the count of
  registrations waiting for approval ("Requests (1)"), the same way "Deposits" carries the new
  finds since 2.0.77. It is there only while somebody waits.
- **Tests:** `e2e/spansh_e2e.py` 40/40 (new 28a-28d, 29a-29c for the landable bodies and the
  once-more question, 30a for the inherited reserve level), `e2e/phase1_e2e.py` 67/67 (new
  10b, 10c, 11b for the number behind "Requests"). Needs `python deposits_cli.py upgrade`
  for `body.landable` (DB 2.0.17 -> 2.0.18).

## 2.0.84

- **A new body in an answered system gets its type at once.** The Spansh memory (`setting`
  `spansh_done`) held one date per system, so every body that turned up in a system Spansh had
  already answered waited the full `GOOD_DAYS` (30) with an empty type - seen live in Calor on
  2026-12-19: `Calor A 3` and `Calor A 4` came in with no type, while `A 1`, `A 2 a` and `A 3 a`
  had one from 2026-12-18. The memory now names the bodies that were asked
  (`{'day': 'YYYY-MM-DD', 'bodies': [journal ids]}`); a body not in that list is asked on the
  next run. The old date-only form still reads and holds its system back as before.
- **The volcanism is shown beside the body.** `body.volcanism` was stored since 2.0.14 but the
  Deposits page never printed it; the body's line now carries it ("Major Silicate Vapour
  Geysers"), and Spansh's "No volcanism" stays out.
- **The system's reserve level, asked from EDSM.** Spansh has no such field (checked: no
  `reserveLevel` in the dump of Calor or Sol), EDSM has it in `api-v1/system?showInformation=1`
  (`reserve`: Low / Common / Major / Depleted). New column `body.reserve` (DB 2.0.17), filled by
  the same background thread - one request per system by name, remembered in `edsm_reserve_done`
  for `GOOD_DAYS`, the same pause on failure as the Spansh call. The reserve is a property of
  the system, so every body of it carries the same text. A system EDSM has no reserve for
  (Calor, VVO 19, the two Col 359 systems) is remembered too and not asked again. The page
  shows it as "Common reserve" in the body's line.
- **Tests:** `e2e/spansh_e2e.py` 32/32 (new 7b-7f for the body list, 21-27 for the reserve
  level). Needs `python deposits_cli.py upgrade` for `body.reserve` (DB 2.0.16 -> 2.0.17).

## 2.0.83

- **The Deposits page shows a login only what it may see.** A newly invited commander with role
  admin saw **every find of the server** on `/deposits`, private ones and ones shared with a
  group it is not in. The download (`deposits_server.changes`) always asked
  `deposits_sharing.visible_condition` - the page did not; it listed every deposit. Now the page
  asks the same rule, for every name of the login's account (the main login keeps the whole
  list: it owns every name on the server).
- **The pages ask the side bar's rules themselves.** Until 2.0.82 only the side bar filtered by
  `NAV_NEEDS`; the views did not, so a commander with role admin opened the groups page, the
  commanders page and the audit log although the side bar never offered them, and `/home`
  answered with a redirect instead of 403. A new table `PAGE_NEEDS` holds one rule per page and
  the guard applies it before any view runs:
  - main login only: `/home`, `/home/backups`, `/home/restore`, `/maintenance`, `/blacklist`,
    `/discord` (the server's settings);
  - admin: `/commanders`, `/accounts`, `/requests`, `/invitations`, `/audit`;
  - every login: `/groups`, `/deposits`, `/me` and the profile's pages, `/discord/login`,
    `/discord/start`, `/discord/link` (a member's own way in);
  - `/groups/webhooks`: a login with a live commander name.
- **A commander can make groups again - its own.** `/groups` was locked to admins (2.0.66), so a
  commander with role admin saw the page but a plain one did not, and no commander could make a
  group. Now every login opens it and sees **its own groups** (those its names own or administer):
  it makes a group with one of its own names as owner, runs it, adds its other names and adds its
  Discord webhooks. The main login keeps the whole list and every name as an owner. The same rule
  now holds in the form: an owner has to be one of the login's own names (the form used to offer
  every name of the server).
- **The commanders page shows an invited admin its own names** (with their keys and devices) and
  nothing else; changing roles, keys and deleting stay with the main login.
- `e2e/phase1_e2e.py` check **46c** (an admin commander keeps its admin pages and stays off the
  main login's) and check 13 (`/home` answers 403 to a commander); `e2e/sharing_e2e.py` checks
  **59-62** (a find shared only with a group a commander is not in is not on its page; shared with
  the team it is; private again it is gone; the main login still sees everything).

## 2.0.82

- **A commander with role admin loses the control room link - for real this time.** The decision
  was made on 2026-12-17 ("alle Admins sollen den Link verlieren"), 2.0.75 tried to carry it out
  and 2.0.74 before it; the link stayed. The cause was two rules fighting each other:
  - `_nav()` let `/home` through for **every** admin ("so the first link never vanishes from
    under the cursor"), and `_page()` was supposed to cut the link out again with
    `re.sub(r'<a href="/home"(?:#backups)?"[^>]*>[^<]*</a>', '', links)`. That pattern wants a
    quote after the href, but the nav writes `class=on` **without** quotes - so it never matched
    and the link stayed in every admin's side bar.
  - Now there is one rule instead of two: `_nav()` keeps an entry only where the login passes
    its own rule, and `'/home'` and `'/home#backups'` carry `NEEDS_MAIN`. The regex in `_page()`
    is gone. The main login keeps both entries; a commander with role admin keeps every other
    admin page (Commanders, Accounts, Groups, Deposits, Requests, Invitations, Audit log) and has
    neither the control room nor Backups in its side bar.
  - **The page itself was never open to them:** `/home` answers 403 for a commander, and the
    control room is where a database is uploaded and the backups are managed.

- `e2e/phase1_e2e.py` check **46b** proves it: the run makes its commander an admin and looks at
  the side bar of `/deposits` and `/home` - the admin menu without the control room. Check 37
  accepts the admin's deposits page as well, since that commander is an admin by then.

## 2.0.81

- **One device per token: a second machine no longer ends the first one's.**
  2.0.80 took the upstream rule over as it was - a key is never shown again, only replaced - and
  that was a dead end for anyone who runs the plugin on more than one computer: the key of the
  second machine could not be read anywhere. The real answer is not to show the key again but to
  give every machine its own token:
  - `deposits_util.issue_token()` no longer deletes the commander's other tokens. A commander
    keeps **one token per device**, at most `TOKENS_PER_COMMANDER` (5); a new one makes the
    oldest fall out.
  - **A new access key ends no device.** The token belongs to the machine, not to the key
    (`new_key()` drops only the key and an unused key link).
  - A token not used for `DEVICE_IDLE_DAYS` (60) is not accepted any more: a plugin sends its
    token with every upload, so silence means the machine is gone. A row from before 2.0.81 has
    no times and is judged by its end alone.
  - **The commander card lists the devices**: the name the admin gave it, when it was last
    heard of and from which address, and whether it still works. Each row can be **renamed** and
    **ended** - ending asks on its own page first, and both are in the audit log
    (`device.name`, `device.drop`).
  - The plugin sends no device name of its own, so a new token is `Device 1`, `Device 2`, ... -
    the lowest number no live token uses. A known address keeps its name, so a machine that lost
    its token is recognised in the list.
  - **db 2.0.16**: `upload_token.label`, `created_time`, `seen_time`, `seen_ip`.
  - The box after a new key says it: the same key goes into every machine's plugin, and a new
    key ends none of them.

- **`commander.gets_blacklisted` is now on the card** (upstream 2.2.0 brought the column, 2.0.80
  the rule): a switch "blacklisted systems", off by default, with `commander.blacklist` in the
  audit log. Until now the column could only be set in the database.

- `e2e/requests_e2e.py` checks it: 3b (a second device's token leaves the first one's working),
  30 (the card lists the devices) and 31 (rename, and ending asks first). `e2e/deposits_server_e2e.py`
  check 17 follows the new rule (two rows for Bob, not one).

## 2.0.80

- **A shared find is announced where it is shared.** Until now a webhook only heard of a find
  when it arrived already shared - but the plugin stores every find **private** and shares it
  afterwards, so a group's webhook never said a word about it.
  - `deposits_sharing.set_shares()` now returns what it changed, and the new
    `deposits_sharing.tell_webhooks()` sends the group's and the team's `on_new` message after
    the commit - in the admin UI for every way of sharing (one find, the basket, all at once).
  - A find that **turns depleted** in the upload is announced too (its owner's groups with
    `on_depleted` on); before, that message never left.
  - `deposits_server.store()` answers `(state, marked)` so the caller knows the mark was new.
  - Nothing is sent twice: a find that arrives shared is still announced by `store()`, and
    `apply_default()` keeps quiet because `store()` has already spoken.
  - The sharing module stays free of Discord: the import sits inside the function.

- **Taken over from upstream 2.2.0 (plugin 8.2.4):**
  - **An access key is stored as a hash only.** The database keeps `sha256:` and the SHA-256 of
    the key; the key itself exists on the one page that makes it. A key is therefore **never
    shown again** - the profile's "Show the key" became "New key...", and a lost key is
    replaced (the old one stops working at once). Keys of older names are still plain and keep
    working until a new one replaces them. `key.show` stays in the audit log's list of actions
    for the entries of the old releases.
  - **`commander.gets_blacklisted`**: a name can be exempted from the blacklist (default off);
    `deposits_sharing.blacklisted_for_me()` is what `changes()` now asks.
  - **`commander.added_time`**: when a name was added, for the admin list.
  - **db 2.0.15**: those two `commander` columns.
  - `e2e/phase1_e2e.py` follows: checks 14/15, 22, 43/44 and 48 ask for a **new** key instead of
    reading one off a page, and check 15 also proves the db holds only the hash.

## 2.0.79

- **The "new" picture shows again.** `/new.gif` (and the favicon) were behind the session check:
  a browser asks for a picture on its own, and the request that carried no cookie was answered
  with a redirect to `/login` - the page then drew a broken picture instead of "new". Both are
  now answered before the session is looked at; they carry nothing but the file.
  - Nothing else is opened: every page keeps its check (`/deposits` without a session still
    leads to the login).
  - **Test 58** in `e2e/sharing_e2e.py` asks for the picture without a cookie and expects a GIF.

## 2.0.78

- **What the body itself says.** Beside the planet type, a body now shows what decides whether
  the flight is worth it: the **ground** its type and volcanism make it, how many **mining
  locations** it has, its **gravity** and **distance to arrival** - and, folded into its line,
  the materials that ground usually carries.
  - **The ground** comes from the plugin's own rule (`rs_core/grounds.py` in
    Fumlop/EDRhinoSpotter), kept identical here: a Rocky body with metallic magma is not the
    same ground as one without. `deposits_grounds.classify()` is that rule.
  - **`mining_sheet.json`** ships with the module (same repository, GPL-3.0, with its origin
    noted inside): per ground the materials seen at its mining locations, the share of locations
    that carried them, the median price in Cr/t, and how many locations were measured. The page
    lists the six that pay best, e.g. `Alexandrite 39% · Monazite 36% · Serendibite 29%`.
  - **No extra request to Spansh:** the lookup already fetched the whole dump and kept only
    `subType`. `fill()` now writes volcanism, ground, mining locations (Spansh's
    `$PlanetaryMiningLocation_Name;` count), gravity (g -> m/s2) and distance as well.
  - **db 2.0.14**: `body.volcanism`, `body.ground`, `body.locations`, `body.gravity`,
    `body.distance`. A body whose type was filled before 2.0.14 has no ground yet and is asked
    for once more - the marker of a system already answered is cleared for exactly that case.
  - **Nothing is invented:** a body Spansh lists without volcanism keeps the ground its type
    gives (an Icy body stays Icy); a body Spansh does not list keeps its type and gets no
    materials.
  - **A missing or broken sheet** costs no page: the bodies still show, only the material line
    is empty.
- **Tests:** `e2e/spansh_e2e.py` 20/20 (volcanism, ground, locations, gravity, distance, the
  ground rule against the plugin's cases, the sheet), `e2e/sharing_e2e.py` 60/60 (the body line
  and its material line on the page).

## 2.0.77

- **"new" beside a find.** The Deposits page marks what arrived since you last looked - a small
  picture beside the material, and the count behind the page's name in the side bar
  (`My deposits (3)`). The user's rule: *since my last visit, unless the last login was less than
  18 hours ago* - then the login before counts, so a spotter who logs in every evening still
  sees what came in. Own finds and the ones shared with the account, nothing else.
  - **Filter "Only new"** in the search form: the list, narrowed to what is new, with a link
    back to everything.
  - **Per account, adjustable on the profile** ("A login counts as a visit when it is older
    than"): 18 hours (default), 12, 24, 48, or no wait at all.
  - **`/new.gif`** is served beside the module, so the picture can be replaced without touching
    the code; `img.new` in the stylesheet keeps it in line.
  - **db 2.0.13**: `account.deposits_seen`, `account.login_before`, `account.new_after_hours`.
    The login now records when it happened (`last_login` was never written before) and the login
    before it.
  - **First start:** an account that never had the page open has no starting point - nothing is
    new, instead of everything.
  - **The main login is left out** (no count, no marking): it sees every find of the server, and
    a number for it would mean nothing.
- **Tests 48-54** in `e2e/sharing_e2e.py`: a find after the last visit carries the picture, the
  side bar counts it, a second look clears it, a login three hours ago does not hide it, a login
  older than the threshold lets the visit decide, the filter narrows the list and is empty
  afterwards.

## 2.0.76

- **Ein Wartungsmodus lässt sich nicht mehr einsperren.** Solange er an ist, antwortet der
  Teamserver nur noch auf `/health` - und die Admin-UI hängt hinter demselben Webserver, ihre
  Seiten waren also ebenfalls weg. Wer den Modus einschaltete, kam nicht mehr an den Schalter:
  genau die Falle, die der User beim Ausprobieren bemerkte („ich wollte ja nicht im
  Endlos-Wartungsmode stecken bleiben").
  - **`/maintenance/off` bleibt immer frei** - im Guard der Admin-UI und in `step_aside()` des
    Servers. Ohne Sitzung zeigt die Seite, dass der Modus an ist, und nennt beide Wege: den
    Schalter (nur für den Haupt-Login) und die zwei Dateien von Hand (`maintenance.on` löschen,
    `"away": false` in `maintenance.json`).
  - Die IIS-Regel `Maintenance` lässt `/maintenance/off` durch (`web.config`), sonst hätte der
    Webserver auch diese Adresse auf die Wartungsseite umgeschrieben.
  - Der Guard setzt für diesen Pfad Login und Formular-Token selbst; ohne das sah der POST wie
    einer ohne Sitzung aus und wurde mit 403 abgewiesen.
  - `site_off()` schreibt `"away": false` zurück - der Merker allein genügt nicht.
- **Tests 13.9-13.13** in `e2e/phase1_e2e.py`: einschalten, die Ausgangsseite ohne Sitzung
  abrufen, den Haupt-Login ausschalten lassen, danach wieder aus. Der Runner setzt dafür
  `MAINTENANCE_MARKER` auf seinen eigenen Ordner - ein Testlauf kann den echten Website-Ordner
  damit nicht mehr auf Wartung stellen.

## 2.0.75

- **Der Control room gehört dem Haupt-Login allein.** Ein Commander mit Rolle `admin` bekommt
  keinen Eintrag mehr dafür - weder auf `/home` noch auf `/` (Entscheidung des Users:
  „alle Admins sollen den Link verlieren. Das ist und bleibt alleinige Sache des Main-Admins").
  Bis 2.0.74 ersetzte `_page()` bei ihm `href="/home"` durch `href="/"`, und `/` schickt ihn auf
  `/home` - er kam also über die Startseite an, bei jedem Klick. Jetzt fällt der Eintrag aus der
  Leiste; `/` und `/home` bleiben als Adressen erreichbar, sie stehen nur nicht mehr im Menü.
  Alle anderen Admin-Seiten bleiben ihm (Deposits, Commanders, Accounts, Groups, Requests,
  Invitations, Audit log).
- **Test 13.7/13.8** in `e2e/phase1_e2e.py`: der Haupt-Login behält `href="/home"`, ein Commander
  hat keinen Control-room-Eintrag.

## 2.0.74

- **Der Haupt-Login bekommt seinen Control-room-Link zurück.** Beim Einbau des Maintenance-Punkts
  (2.0.73) fragte `_page()` die Regel `NEEDS_MAIN` statt den angemeldeten Namen zu prüfen – und
  `NEEDS_MAIN` heißt „Name ist leer", also genau das Gegenteil des Haupt-Logins. Ergebnis: sein
  erster Menüpunkt zeigte auf `/` statt auf `/home`, und `/` schickt ihn wieder auf `/home` – ein
  Kreislauf über die Startseite. Jetzt entscheidet der Name: `who != ''` bekommt `/`, der
  Haupt-Login (`''`) behält `/home`.
- **Test 13.7** in `e2e/phase1_e2e.py`: das Menü des Haupt-Logins enthält `href="/home"`.

## 2.0.73

- **„Log out" steht unter dem letzten Menüpunkt**, nicht mehr am Ende der Seite. Die Seitenleiste
  ist ein eigener Streifen und scrollt für sich: bei einer langen Seite sind Menü und Abmelden
  erreichbar, ohne bis ans Ende zu scrollen.
- **Deposits im Menü des Haupt-Logins.** Die Seite hing an der Regel „Commander-Name", und den hat
  der Haupt-Login nicht – obwohl die Seite für ihn längst funktionierte (alle Funde, Freigabe
  änderbar). Neue Regel `NEEDS_SPOTTER`: Haupt-Login **oder** Commander.
- **Die Freigabe-Zelle bleibt eine Zeile.** Statt eines Kästchens je Gruppe und Commander zeigt sie
  „Group: GPLS Archer Crew +2" und darunter einen Aufklapper „Change": ein Auswahlfeld
  (Private / Team / Gruppe / CMDR, bereits Geteiltes markiert), „Set", und je geteiltem Ziel ein
  „Take back". Die Zeilenhöhe hängt damit nicht mehr an der Zahl der Mitglieder.
- **Wartungsmodus von Hand (Menü „Maintenance", nur Haupt-Login).** Für Arbeiten am Betriebssystem:
  Grund und optional „zurück um" eingeben, einschalten – der Besucher sieht die Wartungsseite
  (Grund, Beginn, Countdown), und der Teamserver antwortet nur noch auf `/health` (alles andere
  503). So kann das Update den Dienst stoppen und starten, ohne dass die Prüfung dagegenhält. Der
  Modus bleibt an, bis er ausgeschaltet wird – auch ein Server-Update räumt ihn nicht weg
  (`"away": true` in `maintenance.json`; der Merker `maintenance.on` sagt nur „Seite zeigen").
  Die Seite selbst liefert die Admin-UI mit aus (`/maintenance.html`, `-json`, `.on` ohne Login).
- **`maintenance.html` fragt ihre JSON frisch** (`?nocache=`), sonst zeigte der Browser nach dem
  Einschalten die alte Fassung.
- **Tests:** phase1 55/55 (Deposits im Menü des Haupt-Logins, Log out in der Navigation,
  Wartungsseite offen/403), sharing 50/50 (kurze Zeile, Aufklapper, „(shared)", „Take back").
- Discord-Login: die Autorisierungsseite bei jedem Login bleibt – das ist Discords Verhalten für
  den Scope `guilds.members.read` (Rollen lesen), nicht unser Code. Entscheidung des Users
  (2026-12-17): vorerst so lassen; später eventuell Rollen über den Bot lesen.

## 2.0.72

- **Der Planetentyp kommt jetzt wirklich an.** `deposits_spansh.fill()` hat die Körper von Spansh
  über `id64` zugeordnet – die 17-stellige Adresse aus System und Körpernummer. In `body.journal_id`
  steht aber `bodyId`, die kleine Nummer aus dem Journal (14, 19, 23 …). Also traf keine Zeile, und
  im Log stand bei jedem Lauf `8 system(s) asked, 0 planet type(s) filled`. Jetzt wird über
  `bodyId` zugeordnet, `id64` bleibt als Rückfall. Die Anzeige war nie das Problem: `_body_block()`
  zeigt den Typ als kleine graue Beschriftung neben dem Planetennamen, sobald er in der DB steht.
- **`short()` kennt auch Spanshs Schreibweise „High metal content world"** – die kam bisher als
  langer Text in die Zelle und drückte den Namen auseinander. Jetzt wie „High metal content body"
  als `HMC`.
- **Neue Suite `e2e/spansh_e2e.py` (10/10)**, ohne Spansh zu fragen: eine echte Antwort als
  Fake-Opener. Sie prüft die Zuordnung über `bodyId`, dass ein Körper, den Spansh nicht nennt,
  leer bleibt (kein erfundener Typ), die Kürzung, den 30-Tage-Merker, eine Antwort ohne Körper und
  HTTP 502.

## 2.0.71

- **Kein 502-Fenster mehr beim Update.** `update.bat` setzte den Merker `maintenance.on` erst
  *nachdem* der Dienst gestoppt war: in den Sekunden dazwischen bekam ein Besucher noch IIS' 502 zu
  sehen statt der Wartungsseite. Jetzt steht der Merker **vor** dem Stoppen (2.0.71), und bricht das
  Stoppen ab, wird nur der eigene Merker wieder entfernt – ein Merker, der schon vorher stand, bleibt
  stehen. Geprüft mit gefälschtem Dienst: Merker steht beim Stoppen, beim Kopieren und beim Start,
  danach ist er weg; im Abbruchfall (`SERVICE_STOP_PENDING`) ist er ebenfalls weg.

## 2.0.70

- **Die Wartungsseite erscheint jetzt wirklich beim Update.** `update.bat` schrieb den Merker
  `maintenance.on` in den **Repo-Ordner**, nicht in den Website-Ordner: `MAINTENANCE_MARKER` stand
  in `.env`, aber `deposits_update.py` las nur die Umgebungsvariable – und `.env` wird von `cmd`
  nicht exportiert. IIS sah den Merker deshalb nie, und während der Server weg war, bekam jeder
  Besucher die Fehlerseite von IIS (HTTP 502) statt der Wartungsseite. Live nachgewiesen am
  2026-12-17: `/health` 502, `/login` normal. Jetzt liest `deposits_update.py` den Pfad aus `.env`
  (`_marker_from_config()`, wie die übrigen Einstellungen), Merker an → Wartungsseite auf `/`,
  `/login`, `/deposits`; Merker weg → alles wieder normal.

## 2.0.69

- **Die Blacklist gehört dem Haupt-Login allein.** Sie hält Funde vor dem ganzen Team zurück, also
  darf nur das Konto `--` (das Passwort aus `.env`) sie sehen und ändern: die Seite `/blacklist`
  antwortet jedem anderen Konto mit „Not allowed" (403), das Hinzufügen und Entfernen ebenso, und
  der Eintrag verschwindet aus der Seitenleiste. Ein Commander mit der Rolle `admin` kommt dort
  nicht mehr hinein. Test: `e2e/phase1_e2e.py` 13.1 (Commander: Seite 403, POST 403, kein
  Menüpunkt).

## 2.0.68

- **Die Startseite (`/`) ist jetzt eine eigene Seite des Servers** – der saubere Weg für die
  Wartungsregel. Vorher antwortete `/` mit einer Weiterleitung auf `/login`; die IIS-Regel kann eine
  Weiterleitung nicht mit der Wartungsseite beantworten, deshalb war `/` der einzige Adresse, die
  während der Wartung nicht abgedeckt war.
  - `/` zeigt ohne Sitzung eine kurze Startseite (was der Server ist, „Log in", „Status"); wer
    angemeldet ist, wird weitergeleitet (Commander → `/deposits`, Haupt-Login → `/home`).
  - `/` steht dafür in der Liste der Seiten ohne Sitzung (`is_open` im Guard) und wird dort
    trotzdem angemeldet geprüft: ein angemeldeter Besucher wird weitergeleitet, ein Konto mit
    gesetztem Passwort landet wie überall auf der Passwortseite. Nur ein Besucher **ohne**
    Sitzung bekommt die Startseite – die Wartungsregel schickt IIS an diese Adresse, bevor der
    Server überhaupt gefragt wird.
  - Der Haupt-Login landet auf `/` jetzt auf dem Control room unter **`/home`**; die Seite ist
    dieselbe. Die Seitenleiste führt mit „Control room" auf `/home`, „Backups" auf
    `/home#backups`; für Logins ohne Control room zeigt dieser Link auf `/`, die Startseite
    schickt sie weiter. „Not allowed" führt zurück auf `/home` statt `/`.
- **Tests angepasst:** `e2e/phase1_e2e.py`, `e2e/sharing_e2e.py`, `e2e/discord_e2e.py` und
  `e2e/deposits_server_e2e.py` fragen den Control room unter `/home`; `e2e/discord_e2e.py` folgt
  Weiterleitungen über `/` hinaus (die Startseite leitet angemeldete Besucher weiter).
- **Eine Datenbank mit Daten wird nie mehr geleert.** `create_tables()` (es legt alle Tabellen neu
  an) verweigert jetzt jede Datei, die schon ein Konto, einen Fund oder eine Audit-Zeile enthält,
  und ebenso die Datei, die `.env` nennt – für die muss `DEPOSITS_ALLOW_WIPE=1` gesetzt sein.
  Grund: am 2026-12-17 lief eine Testsuite gegen die echte Datenbank und leerte sie; sie wurde aus
  `backups/` zurückgespielt. `deposits_cli.py init` setzt die Freigabe selbst, die E2E-Runner
  setzen sie für ihre eigene Datei. Nach einem Rückspielen legt `make_audit_triggers()` die beiden
  Append-only-Trigger des Audit-Logs wieder an (das tat der Serverstart schon immer, das Zurückspielen
  von Hand nicht).
- **Discord-Login wieder erreichbar:** der Callback (`/discord/callback`) stand in `is_open`, aber
  nicht in der Liste der Adressen, die der Guard ohne Sitzung weiterreicht – ein Browser, der von
  Discord ohne Sitzung zurückkam, wurde auf `/login` geschickt statt zum Callback. Jetzt kommt der
  Callback durch, und der Login funktioniert in einem frischen Browser wieder.
  `e2e/maintenance_probe.py` prüft, dass `/` ohne Merker wieder eine Seite des Servers liefert
  (keine Weiterleitung).
- **Was noch zu tun ist:** die IIS-Regel in `D:\inetpub\rhino\web.config` muss `/` **nicht** mehr
  ausnehmen – sie deckt es jetzt von selbst ab, weil `/` auf derselben Adresse bleibt. Der alte
  Hinweis „The start page (`/`) is not covered yet" in `docs/OPERATIONS.md` ist damit erledigt
  und im selben Zug ersetzt.

## 2.0.67

> **Language:** from 2.0.67 on, the text of a GitHub release is written in English, like the
> rest of this file and `docs/OPERATIONS.md`. The entries below are still German; they are
> translated the next time this version is described.

- **Die Wartungsseite wurde beim Update nie gezeigt – es kam Cloudflares `502 Bad Gateway`.** Der
  Merker `maintenance.on` wurde in den **Repo-Ordner** geschrieben, `maintenance.html` und
  `maintenance.json` liegen unter IIS aber im **Website-Ordner** – die Regel hat den Merker also nie
  gesehen, und der Proxy fragte ins Leere. Jetzt schreibt `deposits_update.py` den Merker in den
  Ordner der Wartungsseite:
  - `MAINTENANCE_MARKER` (`.env` oder Umgebung) nennt den Ordner, oder die Datei selbst.
  - ohne diese Angabe: der Ordner neben dem Repo, in dem `maintenance.html` **und**
    `maintenance.json` liegen (`repo\web\`, `repo\inetpub\wwwroot\`, sonst das Repo selbst für
    eine Website, die direkt daraus bedient wird).
  - Das Update **sagt**, welchen Pfad es genommen hat (`Maintenance page is on (<Pfad>)`), und die
    Meldung, die zum Löschen auffordert, nennt denselben Pfad.
- **Die Seite lädt `maintenance.json` ohne `cache: 'no-store'`** – manche Webserver lehnen einen
  solchen `fetch` ab; die Felder (Grund, Beginn, Ende, von wem) blieben dann leer, obwohl die
  Datei da ist. Ein Fehler beim Laden zeigt jetzt die allgemeine Zeile statt einer leeren Karte.
- **`e2e/maintenance_probe.py` prüft den Ort des Merkers mit**: eine Website-Kopie in einem eigenen
  Ordner bekommt den Merker dort, nicht im Repo.
- **Doku:** `docs/OPERATIONS.md` sagt jetzt, dass der Repo-Ordner unter IIS **nicht** das
  Website-Root ist, dass die zwei Dateien also in den Website-Ordner kopiert werden müssen, und wie
  `MAINTENANCE_MARKER` gesetzt wird.

**Die IIS-Regel, an der echten Website erprobt** (`D:\inetpub\rhino`, 2026-12-17):

- **`{DOCUMENT_ROOT}\maintenance.on`** - ohne den Trennstrich feuert die Regel nie. Das war der
  eigentliche Grund, warum trotz Merker nichts passierte.
- **`Rewrite` statt `Redirect`**: Der Browser bleibt auf seiner Adresse und bekommt die Seite als
  Antwort. Eine Weiterleitung auf `/maintenance.html` landet bei dieser Website im Backend und
  antwortet `/login` - die Wartungsseite war damit unerreichbar.
- **`ignoreCase="false"`** am Muster, **`maintenance\.(html|json|on)`** freigestellt (sonst loop),
  **`/health`** über `{REQUEST_URI}` mit `negate="true"` frei (eine Überwachung soll nicht 502
  sehen), **`^$`** braucht eine eigene Regel, und das Muster endet auf `.*` statt `.+`.
- **Gemessen:** Merker an → `/`, `/login`, `/deposits`, `/submit` liefern die Wartungsseite,
  `/health` antwortet `{"status":"ok"}`; Merker weg → alles sofort wieder normal. Der Aus-Zustand
  kommt in derselben Sekunde, weil IIS für die nächste Anfrage die Regeln neu durchläuft.

## 2.0.66

Alles aus der Sammelliste vom 2026-12-17 außer der Zweisprachigkeit, dazu die Wünsche zur
Freigabe je Konto.

- **Rigs über 6 werden gekappt, nicht abgelehnt** (aus dem Original 2.1.3). `MAX_RIGS = 6` steht
  an einer Stelle (`deposits_orm`); `clean_entry` nimmt 0–99 an und speichert 7–99 als 6,
  `deposits_cli.py upgrade` kappt gespeicherte Funde (jeder mit neuer `rev`), und der Start
  verweigert eine Datenbank, auf der das noch aussteht.
- **Planetentyp von Spansh** (DB **2.0.12**, `body.planet_class`). Neues Modul
  `deposits_spansh.py`: holt im Hintergrund bis zu 5 Systeme je Lauf (Pause 3600 s), merkt sich
  erledigte 30 Tage (`spansh_done`) und lässt sich mit `spansh_planet_class=off` abschalten. Der
  Typ steht als Kürzel (HMC, Rocky, Icy, GG II …) neben dem Planetennamen.
- **Dichte und Menge in der Fund-Tabelle**, dazu eine **Tonnage-Schätzung** aus Rigs, Dichte und
  Menge (`deposits_util.tons_left` / `describe_tons`) – dieselbe Rechnung wie im Plugin, nichts
  wird gespeichert.
- **Zweite Faltebene: System → Planet → Funde.** Jeder Planet ist ein eigenes `<details>` mit
  Planetentyp und eigener Tabelle.
- **Spalten sortierbar** (`?sort=material|location|rigs|density|amount|tons&dir=asc|desc`), die
  Suche bleibt dabei erhalten.
- **Kein Verschiebe-Balken mehr**, die Tabelle bricht um (`table-layout: fixed`,
  `overflow-wrap: anywhere`).
- **Hinweis für den Haupt-Admin** auf `/deposits`: er sieht alle Namen, die Freigabe ist dort
  änderbar.
- **Freigabe je Konto, mit mehreren Zielen.** Auf `/me` wählt jeder selbst, wohin ein neuer Fund
  zuerst geht: **private** (Vorgabe), **team** oder **eine Gruppe**. Mehrere Gruppen und Commander
  lassen sich gleichzeitig freigeben, „Take back" nimmt ein einzelnes Ziel zurück
  (`group:1,commander:4`).
- **Discord: Webhook-Meldungen und Tagesdigest haben je einen eigenen Schalter.** Beide brauchen
  weder Login noch Bot – eine Webhook-URL ist ein normales POST.
- **Verknüpfen eines Discord-Logins braucht den Hauptschalter nicht mehr** (App, Guild und
  Rollen-IDs genügen).
- **`prompt=consent` nur noch auf Wunsch** (`/discord/login?consent=1`): Discord fragt einmal,
  danach geht es direkt zurück.
- **Bot-Token ganz optional**: *Test connection* prüft ohne Token die Einstellungen, und
  **Remove the stored bot token** löscht ein gespeichertes (Audit `discord.bot.clear`).
- **Einmal-Links sind weg** – auch die letzten drei: Einladung (`/commanders` zeigt den Key
  direkt), neuer Key (Karte *show* / *New key…*) und der Upload-Link der Migration (jetzt ein
  Dateifeld im Control room, `POST /migration`). Die Seiten `/key/<token>` und `/migrate/<token>`
  gibt es nicht mehr. Der Migrations-Upload nimmt jede echte 2.0-Datenbank an – die alten
  Audit-Trigger `audit_no_update` / `audit_no_delete` gelten nicht mehr als fremd.
- **Wartungsseite beim Update**: `maintenance.html` + `maintenance.json` im Website-Ordner, ein
  Merker `maintenance.on` schaltet sie ein. `deposits_update.py` setzt den Merker vor dem Stop und
  nimmt ihn erst ab, wenn `/health` wieder antwortet; `maintenance.json` überlebt jedes Update.
- **Doku:** `docs/BETRIEB.md` heißt jetzt `docs/OPERATIONS.md` und ist englisch (Abschnitte 1–8,
  inkl. Wartungsseite und `SERVICE_STOP_PENDING`). `docs/DISCORD.md` sagt jetzt klar, was der Login
  braucht (App, Guild, Rollen-IDs) und was nicht (Bot), wie man Rollen-IDs ohne Adminrechte
  bekommt und warum man **nie** `@Rolle` in einen Channel tippt (Ping).
- **Nebenbei:** Die Seitenleiste zeigt `Discord (off)`, solange die Integration aus ist.

## 2.0.63

- **`Take in <name>` je Karte war irrefuehrend.** Der Knopf stand auf **jeder** Konto-Karte, also
  viermal mit demselben Text - welches Konto gemeint war, liess sich nicht sehen (bei einem einzigen
  losen Namen sah es aus wie "Take in Admin" auf jeder Karte). Jetzt steht auf jeder Karte eine
  **Auswahlliste** der losen Namen mit dem Knopf `Take in this name`, und nur bei Konten, die
  Namen aufnehmen koennen (nicht beim Admin-Login).
- **Rueckfrage, bevor ein Name mit eigenem Login umgehaengt wird.** Hat der Name ein eigenes Konto
  mit Passwort, kommt zuerst eine Seite: welches Login den Namen bisher haelt, wie viele Funde
  daran haengen, und die Warnung, dass das andere Login danach **ohne Namen** dasteht und sich nicht
  mehr anmelden kann. Erst `Yes, take it into <Konto>` haengt um (`yes=1`), `No` laesst alles.
  Genau dieser Fall hat am 2026-12-16 Leas Login gekostet. Ein Name ohne eigenes Login wird
  weiterhin ohne Rueckfrage aufgenommen.
- Die Audit-Zeile `account.link` haelt jetzt fest, wo der Name vorher hing (`was`) und ob
  umgehaengt wurde, obwohl er ein eigenes Login hatte (`confirmed`).
- **Tests:** Sharing **46/46**, Phase 1 **49/49**, Discord **31/31**, Requests **32/32**; die neuen
  Wege von Hand gegen eine Kopie der Produktions-DB geprueft (Auswahlliste, Rueckfrage ohne
  `yes` laesst das Konto unveraendert, mit `yes` haengt um, Name ohne Login ohne Rueckfrage).

## 2.0.62

- **Die e2e-Suiten koennen die Produktions-Datenbank nicht mehr treffen.** Sie setzen ihre
  Datenbank per `DEPOSITS_DB` in der Umgebung, `deposits_config` liest sie aber **beim Import**.
  Lief eine Suite in einem Prozess, in dem `deposits_config` (oder `deposits_orm`) schon geladen
  war, galten die Werte der Produktions-`.env` - am 2026-12-16 schrieb so ein Lauf 5 Test-Commander,
  2 Probe-Konten, einen Einladungscode und 18 Sitzungen in `ed_deposits.db`. Jetzt bricht jede der
  vier Suiten (`phase1_runner.py`, `requests_runner.py`, `discord_runner.py`, `sharing_e2e.py`) in
  dem Fall mit einer klaren Zeile ab, statt zu laufen. `sharing_e2e.py` laedt `deposits_orm` erst
  nach dem Start seines Servers, weil es das Modul vorher fuer `own_account()` brauchte.
- **Tests:** Phase 1 **49/49**, Requests **32/32**, Discord **31/31**, Sharing **46/46**, jede Suite
  einzeln; die Produktions-DB ist danach Zeile fuer Zeile unveraendert (Konten, Commander, Funde,
  Sitzungen, Audit).

## 2.0.61

- **"Spotted by" sucht jetzt nach einem Teil des Namens, unabhaengig von Gross und Klein.** Der
  Filter verglich den Namen exakt (`Commander.name == commander`), also fand `alexis` nichts -
  nur `ALEXIS STARBRIGHT` genau so getippt. Jetzt `ilike('%...%')`: `alexis` findet alle 38
  Funde, `marcus` 37, `lea` 0 (sie hat keine). Ein leerer Name filtert weiterhin nicht.

## 2.0.60

- **Neue Konten lassen sich in der Oberflaeche anlegen.** Auf `/accounts` steht ein Kasten
  "New account": Commander-Name eingeben, fertig. Der Server macht ein **Zufallspasswort**
  (einmal sichtbar, danach nie wieder), legt das Konto freigegeben an (`must_change_pw`), gibt
  dem Namen einen **frischen Access-Key** und haengt ihn an das neue Konto. Audit-Zeile
  `account.new`. Bisher entstanden Konten nur ueber Einladungscodes oder Discord - und die
  Einladung legt seit dem Wegfall der Einmal-Links ein Konto **ohne** Passwort an.
- **"New password" je Konto.** Setzt ein neues Zufallspasswort (einmal sichtbar), setzt
  `must_change_pw` wieder und **beendet alle anderen Sitzungen** dieses Kontos. Audit-Zeile
  `password.reset`. Der Haupt-Login und das Systemkonto `--` sind ausgenommen.
- **`share_event` heisst im Modell jetzt wie in der Datenbank.** Es stand dort `action` + `time`,
  in jeder DB aber `revoked` (0/1) + `created_time` - jede Freigabe-Aenderung brach mit
  `table share_event has no column named action` ab (HTTP 500 auf `/deposits/<id>/sharing`,
  betraf auch den Download-Pfad `share_news`/`share_changes`).
- **Depleted laesst sich auf der Deposits-Seite setzen und zuruecknehmen.** Bisher kam die Marke
  nur vom Plugin-Upload; wer sie in der Oberflaeche setzen wollte, fand keinen Weg. Jede eigene
  Zeile hat jetzt einen Knopf `Depleted` (setzt Marke, Zeit und Name) bzw. `Mined again` (nimmt
  sie zurueck, `mined_again_time` wird gesetzt). Route `POST /deposits/{id}/depleted`, nur der
  Spotter selbst, nicht bei geloeschten Funden, mit neuem `rev` und Audit-Zeile
  `deposit.depleted`.
- **Tests:** Sharing **46/46**, Phase 1 **49/49**, Discord **31/31**, Requests **32/32**; die
  neuen Wege zusaetzlich von Hand gegen eine Kopie der Produktions-DB geprueft (anlegen,
  anmelden mit dem Zufallspasswort, Passwort neu setzen, altes Passwort abgelehnt).

## 2.0.59

- **Freigaben lassen sich in der Oberflaeche setzen.** Bisher zeigte `/deposits` die Freigabe nur
  an: es gab keine Route, also konnte niemand ein Fundstueck teilen oder zuruecknehmen.
  - Jede Zeile hat jetzt ein Formular mit `Private`, `Team`, jeder eigenen Gruppe und jedem
    Commander; dazu eine Tick-Box und ein Sammelformular (`Set for selected`) fuer mehrere Funde.
  - Regeln: **Team** steht allein und ersetzt Gruppe und Commander (es deckt sie ab); bei einem
    Team-Fund bietet das Formular nur noch `Private` an. **Gruppe** und **Commander** ergaenzen
    sich. **Private** nimmt alles zurueck und ist immer waehlbar.
  - Beim Sammeln werden Funde, die schon am Team haengen, uebersprungen und gezaehlt
    ("3 changed, 1 already shared with the team"); fremde Funde ebenso ("2 not yours").
  - Neue Routen `POST /deposits/{id}/sharing` und `POST /deposits/sharing`, beide mit CSRF-Token
    und `acts()`-Pruefung; die Meldung reist als `note` in der URL (kein ContextVar ueber einen
    Redirect).
- **`deposit_share` heisst im Modell jetzt `created_time`.** Es stand dort als `added_time`, in
  jeder Datenbank aber `created_time` - jedes Lesen der Freigaben scheiterte mit
  `no such column: deposit_share.added_time`. Das war der Grund, warum die Deposits-Seite mit
  HTTP 500 abbrach, sobald sie die Freigaben las.
- **Der Haupt-Login sieht alle Funde als seine.** `_my_names()` gab fuer Konto 0 nur den Commander
  "Admin" zurueck (Konto 0 gehoert nur ihm), also hatte der Haupt-Login auf der Seite kein
  einziges eigenes Fundstueck und damit kein Freigabe-Formular. Jetzt bekommt er alle Namen.
- **`Team` war im Formular wirkungslos.** `_share_wanted()` lieferte fuer `team` eine leere Liste
  zurueck, also tat jede Team-Aenderung nichts und meldete trotzdem Erfolg.
- **Das Formular mit mehreren Werten bleibt ein Starlette-Formular.** `request.state.form` war
  `dict(await request.form())` und verlor damit alle Werte bis auf den letzten - die Tick-Boxen
  des Sammelformulars kamen nie an (`'dict' object has no attribute 'getlist'`). Ein POST-Formular
  bleibt jetzt, wie es ist; die Views lesen Einzelfelder ueber `_form_get()` und Mehrfachfelder
  ueber `_form_list()`.
- **`_shares_after()` liest die bestehenden Freigaben vor dem Schreiben.** Wurde die Liste erst
  nach `set_shares()` gebaut, gab es sie nicht mehr (die Loeschungen waren schon geflusht) - Team
  ersetzte dann nichts, sondern leerte.
- **Tests:** Sharing **46/46**, Phase 1 **49/49**, Discord **31/31**, Requests **32/32**.

## 2.0.58

- **`update.bat` startet keinen zweiten Server mehr neben dem Dienst.** Der Dienst-Zweig rief
  `_install(tag, archive, 'stopped')` **ohne** `service=`, also blieb der Parameter `None` - und
  `_install` griff am Ende zu `_start()`, weil "gestoppt und kein Dienst" fuer es zutraf. Ergebnis:
  der Dienst war gestoppt, `_start()` setzte einen zweiten Server in die Benutzersitzung, dann
  startete nssm den Dienst wieder - und der fand die Ports 9000/9001 belegt. nssm startete ihn
  immer wieder: `[Errno 10048] error while attempting to bind on address ('127.0.0.1', 9000)`
  alle 1,7 Sekunden, 28 Mal in einer Minute. Der Fehler war schon immer da; 2.0.55 hat ihn nur
  sichtbar gemacht, weil `apply` vorher bei "Up to date" abbrach, bevor `_install` erreicht wurde.
  - Die Aufrufstelle gibt jetzt `service=name` mit.
  - `_start()` selbst prueft zusaetzlich `_service()` und tut nichts, wenn ein Dienst den Ordner
    faehrt: "The server runs as the service ...; not starting a second one." Damit kann der Fehler
    auch dann nicht zurueckkommen, wenn `_install` kuenftig anders aufgerufen wird.
  - Geprueft: `_start()` bei laufendem Dienst gibt die Zeile aus, startet nichts, Port bleibt frei.
- phase1 49/49.

## 2.0.57

- **"backup: ... not removed: [WinError 2]" beim Start ist weg.** Beim Neustart laeuft
  `deposits_util.backup()` zweimal dicht hintereinander (einmal aus `_install`, einmal beim
  Serverstart). Der zweite Lauf will die aeltesten Kopien ueber `BACKUPS_KEPT` hinaus entfernen -
  die erste Runde war schneller, und `os.remove` scheiterte mit "Datei nicht gefunden", was wie
  ein Fehler aussah, obwohl die Datei genau so weg sein sollte.
  - `FileNotFoundError` wird jetzt still uebergangen. Andere `OSError` (eine gesperrte Datei unter
    Windows) melden sich weiter - dort bleibt die alte Kopie naemlich liegen.
  - Geprueft: vier Laeufe, zwei Kopien bleiben, keine Zeile auf stderr.
- phase1 49/49.

## 2.0.56

- **`update.bat` laesst kein Konsolenfenster mehr zurueck.** `_start()` startete den Server mit
  `DETACHED_PROCESS` und dem Kommentar "opens a console of its own" - tatsaechlich bekam der
  Prozess eine **unsichtbare** Konsole, und deren `conhost.exe` blieb nach dem Ende stehen. Das
  war das Fenster, das sich nicht schloss.
  - Jetzt `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`: gar keine Konsole, also auch kein Rest.
  - Der Kommentar an der Funktion sagt jetzt, was der Code tut.
  - Gilt nur fuer den Weg ohne Dienst. Laeuft der Server als Windows-Dienst (nssm), startet
    `_service_restart()` ihn, und `_start()` wird gar nicht erreicht.
- phase1 49/49.

## 2.0.55

- **`update.bat` erreicht den Dienst jetzt auch, wenn die Dateien schon aktuell sind.** Stand in
  `deposits_update.main()` die Version im Ordner bereits auf der des neuesten Releases, brach
  `apply` mit "Up to date: ..." und Rueckgabecode 1 ab - **bevor** die Dienst-Pruefung kam. Ein
  Dienst, der noch den alten Code im Speicher hielt, wurde damit nie neu gestartet, auch nicht mit
  Administratorrechten. Betroffen war jeder zweite Lauf: der erste kopiert die Dateien, der zweite
  sagt nur noch "Up to date".
  - `apply` bei gleicher Version **und** laufendem Dienst geht jetzt weiter: stoppen, kopieren
    (dieselben Dateien), starten. `check` bleibt unveraendert, und ohne Dienst bleibt es beim
    bisherigen Abbrechen.
  - Eine Zeile sagt, was gerade passiert: "Files of X are already in this folder; a service holds
    them only after a restart - stopping it, copying, starting it again."
- phase1 49/49.

## 2.0.54

- **Die Update-Pruefung schaut jetzt auch beim Oeffnen der Admin-Seite nach.** Der Thread in
  `deposits_server` fragte einmal beim Start und dann erst nach `UPDATE_CHECK_DAYS` (Standard 1
  Tag) - ein Release, das waehrend des Betriebs veroeffentlicht wurde, blieb bis zu 24 Stunden
  unsichtbar ("release not checked yet, or no network", obwohl GitHub das Release schon hatte).
  - Neu `deposits_update.refresh(now=None, every=CHECK_EVERY_S)`: fragt GitHub, wenn die letzte
    Antwort aelter als eine Stunde ist, und haelt sie in `found`. Ein fehlgeschlagener Aufruf
    behaelt die alte Antwort - ein Moment ohne Netz ist kein Release.
  - `_release_line()` in `deposits_admin` ruft `refresh()`; der Thread nutzt dieselbe Funktion und
    bleibt die Rueckfallebene fuer einen Server, den niemand oeffnet.
  - Der Text ohne Antwort heisst jetzt "release not checked yet, or no network (retried hourly)".
- phase1 49/49.

## 2.0.52

- **Favicon wird wieder angezeigt.** Die Content-Security-Policy auf jeder Antwort sagte
  `default-src 'none'` und hatte keinen `img-src` - damit durfte der Browser kein Bild laden,
  auch keines von der eigenen Adresse. Das Tab-Icon ist ein Bild, also blieb es unsichtbar.
  Jetzt steht `img-src 'self'` in der Policy: Bilder nur von dieser Seite, von nirgendwo sonst.
  `/favicon.svg` und `/favicon.ico` wurden schon vorher mit 200 und richtigem Typ ausgeliefert -
  am Server lag es nicht.
- Tests nach der Aenderung: phase1 49/49, discord 31/31, requests 32/32, sharing 38/38.

## 2.0.51

- **`docs/OPERATIONS.md`: der ARR-Haken, der den Discord-Login bricht.** ARR schreibt von Haus aus
  jeden `Location`-Header in der Antwort auf den eigenen Hostnamen um. Aus der Weiterleitung zu
  `discord.com/oauth2/authorize` wird dann `https://<eigene domain>/oauth2/authorize` - der Browser
  landet in der Rewrite-Regel, ist dort nicht eingeloggt und wird auf `/login` geschickt. Es sieht
  aus, als waere der Login kaputt, dabei war der Browser nie bei Discord.
  - Die `web.config` im IIS-Abschnitt hat jetzt
    `<proxy preserveHostHeader="true" reverseRewriteHostInResponseHeaders="false" />`.
  - Ein eigener Abschnitt nennt beide Stellen (Haken unter *Server Proxy Settings* **und** die
    Zeile in der `web.config`), den Pruefweg ueber die Antwort-Header und warum es spaet auffaellt:
    interne Weiterleitungen zeigen auf denselben Host und funktionieren auch mit dem Haken.
  - Schrittzaehlung im IIS-Abschnitt berichtigt (zwei Schritte hiessen "5.").

## 2.0.50

- **Repo aufgeraeumt.** Raus: `__init__.py` (leer, unbenutzt), `__pycache__/` und
  `e2e/__pycache__/`, die Test-Ausgaben in `e2e/out/`, das versehentlich eingecheckte
  `dedupe-20261215-123646.log` (jetzt per `dedupe-*.log` in `.gitignore`) und vier
  Datenbank-Sicherungen von gestern (`ed_deposits.db.vor-*.bak`, je 240-400 KB).
  `favicon.ico` bleibt: es wird ausgeliefert, und ohne es waere der eine Link tot.
- **`docs/MIGRATION.md` auf das zusammengestrichen, was `upgrade` wirklich kann**: die Wege
  fuer 2.0.x und 1.6.x. Raus sind die Abschnitte fuer das Beispiel vor 8.0.0 und fuer
  1.0.0 bis 1.5.0 - dafuer nimmt man 1.6.2 aus dem Original-Repo, das steht als Hinweis drin.
  Die Versionstabelle nennt nur noch 1.6.x und 2.0.x, und der Fehler-Abschnitt spricht nicht
  mehr von 1.4.0/1.5.0.

## 2.0.49

- **`docs/OPERATIONS.md`: nginx- und IIS-Anleitung ausgebaut.**
  - nginx: Installation von nginx + certbot und der certbot-Aufruf fuer beide Namen.
  - IIS: Servervariablen auch zentral per `allowedServerVariables` in der `web.config`,
    und der haeufigste Fehler benannt - *Require SSL* bzw. eine HTTP-Redirect-Regel auf der
    Backend-Website erzeugt eine Schleife, weil der Weg zu 127.0.0.1 http bleiben muss.
    Dazu ein Abschnitt, was unter IIS anders ist (Dienst-Benutzer, `ADMIN_HOST=127.0.0.1`,
    `ADMIN_PROXY=127.0.0.1`, IIS-Zeitlimit, `X-Forwarded-For`).
  - Die Port-Tabelle sagt bei 9001 nicht mehr "nur du", sondern "die Admins im Team".

## 2.0.48

- **`docs/OPERATIONS.md`, Abschnitt "Erreichbar machen" neu** - der SSH-Tunnel war der falsche Rat
  fuer diesen Fork: Freigaben, Gruppen und Webhooks machen die Admins im Team, an verschiedenen
  Rechnern. Die Admin-Seite gehoert also ueber https ins Netz, mit `ADMIN_PROXY` und `ADMIN_TOTP`.
  Neu drin: warum, die drei Header, die ein Proxy setzen muss (und was passiert, wenn einer fehlt),
  fertige Konfigurationen fuer **nginx**, **Apache**, **Caddy** und **IIS unter Windows Server**
  (URL Rewrite + ARR, Servervariablen freigeben, ARR-Caching aus), eine Pruef-Routine von aussen
  (curl) und die Firewall-Regeln. Der SSH-Tunnel bleibt als ruhiger Weg fuer den Betreiber allein.
- README: "Admin page on the internet" empfiehlt jetzt https hinter einem Proxy statt des
  Tunnels und verweist auf die Betriebsdoku.

## 2.0.47

- **`docs/OPERATIONS.md`** (Phase 5, Betrieb): Einrichten unter Linux und Windows, Betrieb als Dienst
  (systemd-Unit, nssm, getrenntes Stop/Start), Erreichbarkeit mit Caddy fuer die Upload-API und
  die Admin-Seite (`ADMIN_PROXY`, `ADMIN_TOTP`, SSH-Tunnel statt oeffentlicher Login-Seite,
  Firewall, `TEAM_URL`), erste Einrichtung, Sicherung und Wiederherstellen, Update, eine
  Fehlertabelle und die Einstellungen in `.env`.
- README verweist im Kopf auf die Betriebsdoku; `PLAN.md`/`STATUS.md`: Phase 5 auf fertig.
  Die v1-Migration entfaellt (es gab eine einzige v1-Installation).

## 2.0.46

- Seite `/service`, Windows: die Befehle nennen **`nssm stop` und `nssm start` getrennt** statt
  `nssm restart` - `restart` gibt mit `Unexpected status SERVICE_STOP_PENDING` auf, solange der
  Server noch herunterfaehrt (er schreibt beim Beenden noch ein Backup). Der Text darunter sagt
  dazu, dass man wartet, bis `nssm status` `SERVICE_STOPPED` meldet.

## 2.0.45

- **`nssm restart rhinospotter` bricht nicht mehr mit `Unexpected status SERVICE_STOP_PENDING`
  ab.** nssm gibt den Befehl nach seinem eigenen Stop-Timeout auf, obwohl der Dienst noch
  herunterfaehrt. `deposits_update.py` stoppt jetzt selbst und **wartet bis zu 90 s, bis Windows
  `SERVICE_STOPPED` meldet** (`_service_stop`), erst dann wird gestartet - beim Update wie bei
  `_service_restart`.

## 2.0.44

- Seite `/service`, Windows: die zweite Box heisst nicht mehr "Nothing else", sondern "Check it"
  und zeigt die vier Befehle, die man wirklich braucht: `nssm status`, `sc query`,
  `nssm restart` (nach einem Update) und `nssm remove ... confirm`.

## 2.0.43

- **`update.bat` / `deposits_update.py apply` kennen den Dienst.** Laeuft der Server als Dienst
  (nssm, `Application` zeigt auf `run_server.bat` in diesem Ordner), dann stoppt das Update den
  **Dienst** und startet ihn nach dem Kopieren wieder, statt einen eigenen Prozess zu beenden und
  zu starten. Vorher haette ein `apply` im Dienstbetrieb `server.pid` verfolgt (die PID von
  uvicorn, nicht des Dienstes) und danach einen zweiten Server neben dem Dienst gestartet.
- **Ohne Administratorrechte** bricht `apply` mit einer klaren Meldung ab ("Open the terminal as
  administrator ... Or do it in three steps yourself: nssm stop / update.bat / nssm start"), weil
  Windows das Steuern eines Dienstes nur Administratoren erlaubt. `update.bat` fragt die Rechte
  selbst per `Start-Process -Verb RunAs` an, wenn ein Dienst auf diesen Ordner zeigt.
- Die nssm-Ausgabe wird als UTF-16 gelesen (nssm schreibt mit Byte-Order-Mark); vorher waren
  `status`- und Fehlertexte unlesbar.

## 2.0.42

- Seite `/service`, Windows: `nssm restart` kann mit `Unexpected status SERVICE_STOP_PENDING`
  abbrechen, weil `run_server.bat` uvicorn als **Kindprozess** startet und nssm ohne die
  Stop-Methoden nur die Batchdatei beendet - uvicorn laeuft weiter und haelt Port 9000. Die
  Schritte setzen jetzt `AppStopMethodSkip 0`, `AppStopMethodWindow` und `AppStopMethodThreads`
  (je 30 s), damit nssm den ganzen Prozessbaum beendet.

## 2.0.41

- Seite `/service`, Windows: die Schritte nennen jetzt auch, wie `nssm` **systemweit** aufrufbar
  wird (`setx /M PATH "%PATH%;C:\\Program Files\\nssm-2.24\\win64"` in einer neuen
  Administrator-Eingabeaufforderung), damit kein `cd` in den nssm-Ordner mehr noetig ist.
  Pruefen mit `nssm status rhinospotter` statt `sc query`.

## 2.0.40

- Seite `/service` auf **Windows** verstaendlich: Windows startet einen Dienst, indem es eine
  `.exe` aufruft - eine Batchdatei wie `run_server.bat` kann das nicht. Die Seite nennt jetzt
  `nssm` mit allen Schritten (Download, `nssm install`, `AppDirectory`, `SERVICE_AUTO_START`,
  `AppStopMethodConsole`, `nssm start`), statt nur "use nssm" zu sagen. Der Schluss-Hinweis redet
  auf Windows nicht mehr von `systemctl`, sondern von `sc query` und `nssm restart`.
- Ohne systemd (und nicht Windows) nennt die Seite den eigenen Supervisor statt der Unit.

## 2.0.39

- **Neue Seite `/service`** (nur Haupt-Login, aus dem Control room erreichbar): zeigt, ob diese
  Installation als Dienst laeuft, und sonst die fertige `systemd`-Unit fuer genau diese
  Installation - `WorkingDirectory` und `User` aus dem laufenden Prozess, `ExecStart` auf
  `run_server.sh` (damit `HOST`, `PORT` und `.env` gelesen werden wie bisher), `Restart=always`,
  `WantedBy=multi-user.target`. Darunter die vier Befehle (`tee`, `daemon-reload`,
  `enable --now`, `status`, `journalctl`).
- Die Seite **schreibt nichts**: `/etc/systemd/system` gehoert root, die Admin-UI laeuft als
  normaler Benutzer. Keine `sudo`-Regel, kein Befehl aus der Weboberflaeche.
- Auf **Windows** nennt die Seite `nssm` statt einer Unit, auf Systemen ohne systemd den Hinweis,
  den eigenen Supervisor zu nehmen.
- Control room: neue Zeile "Service" mit dem Zustand (eingerichtet / laeuft / beim Boot aktiviert).

## Datenpflege 2026-12-16 (kein Code)

- Audit-Log der Produktions-DB aufgeraeumt: 69 Zeilen aus Testlaeufen (133721, 141837), dem
  Discord-Testlogin "MarcusFKA (3541)" und den Probe-Logins (2fa/qr/back) entfernt - mit
  Sicherung `backups/vor-audit-aufraeumen-20261216-032822.db` und einer eigenen Zeile
  `audit.clean` als Beleg. Die Trigger `audit_no_update`/`audit_no_delete` stehen wieder.

## 2.0.38

- "Disable" hat einen Commander aktiviert statt deaktiviert: das Formular schickt `"0"` oder
  `"1"` als Text, und `bool("0")` ist `True`. `set_active` vergleicht jetzt den Text mit `"1"`
  (e2e/requests Check 13 war rot, ohne dass jemand es sah).
- Ein Commander liess sich nicht loeschen: `deposits_util.delete_commander()` raeumte
  `deposits_orm.AdminLogin` ab - diese Tabelle gibt es in diesem Fork nicht (der Login gehoert
  zum Konto). Der Aufruf endete in `AttributeError`, die Seite antwortete 500, und der Name
  blieb samt Schluessel benutzbar. Jetzt werden die Sitzungen und die Upload-Token des Namens
  entfernt.
- `e2e/requests_e2e.py` auf den aktuellen Stand gebracht: `rights`/`trial` im Formular,
  Commander-Karten von `/commanders`, Trial-Check 26 ohne `spotted_by` (der Name kommt erst mit
  dem Download, Check 27), Check 14 ueber eine leere Seite als Ende des Laufs, Check 22 ohne
  den immer wahren Text "not deleted". **32/32**.

## 2.0.37

- Die Seitenleiste zeigt nur noch, was die angemeldete Rolle auch oeffnen kann. Jeder Link
  traegt eine Regel (`NAV_NEEDS`: `NEEDS_MAIN`, `NEEDS_ADMIN`, `NEEDS_COMMANDER`, `NEEDS_ANY`),
  und `_nav()` fragt dieselben Pruefungen wie der Guard der Seite. Vorher sah ein Admin-Konto
  den Control room (nur Haupt-Login), die Discord-Seite (nur Haupt-Login) und "Backups"
  (Haupt-Login) - jeder Klick endete in einer Umleitung oder "Not allowed".
- `_page(..., admin=None)` entscheidet die Leiste selbst nach den Rechten; die Profilseite
  uebergibt kein `admin=False` mehr, damit ein Admin-Konto dort die Admin-Links behaelt.

## 2.0.36

- Das Sitzungs-Cookie (`rs_admin`) wird mit `SameSite=lax` und `Path=/` gesetzt statt `strict`.
  Nach dem Discord-Rueckweg kommt der Browser von discord.com und wird mit einem 303
  weitergeschickt; Edge schickte ein Strict-Cookie dabei nicht mit und landete auf `/login`,
  waehrend ein Neuladen von `/` eingeloggt war (die Meldung des Nutzers). Lax haelt das Cookie
  weiter von fremden POSTs fern; der Formularschutz vergleicht die Sitzung selbst.

## 2.0.35

- Neue Seite `/clear-cookies` (ohne Sitzung erreichbar): sie laesst alle Cookies dieser UI
  ablaufen (`rs_admin`, `rs_admin_code`, `rhino_session`, `rs_auth` und die vier Discord-Cookies)
  und geht zurueck zum Login. Fuer Browser, die noch Cookies aus einer aelteren Fassung tragen.

## 2.0.34

- Der Login und der Discord-Callback loeschen die Sitzungs-Cookies frueherer Fassungen
  (`rhino_session`, `rs_auth`). Das Live-Log zeigte sie neben `rs_admin` im selben Browser: ein
  veralteter Cookie wurde mitgeschickt, der Guard sah keine gueltige Sitzung und schickte auf
  `/login` - ein Neuladen von `/` war dann eingeloggt.
- `e2e/discord_e2e.py`: der Test-Browser haelt Cookies jetzt mit ihrem Pfad, wie ein echter
  Browser (ein Cookie fuer `/` verdraengt kein gleichnamiges fuer einen tieferen Pfad).

## 2.0.33

- Der Discord-Callback leitet nicht mehr auf `/discord/start` um (2.0.32), sondern liefert die
  Seite nach dem Login wieder selbst aus, mit dem Sitzungs-Cookie in derselben Antwort. Grund: der
  Browser kommt aus dem Discord-Fenster mit einem GET zurueck; eine 303 auf eine andere Seite
  landet in Edge ohne die Sitzung und damit auf `/login` - und `/` danach ist eingeloggt, weil das
  Cookie aus der Antwort der umgeleiteten Seite dann doch ankommt. Die Seite selbst war nie das
  Problem (live geprueft: 200, "You are logged in.").
- Die Frage "Have you been on this team server before?" erscheint nur noch, wenn der Browser sie
  noch nicht beantwortet hat (Pending-Cookie).

## 2.0.32

- Der Discord-Callback rendert die Seite nach dem Login nicht mehr selbst, sondern schickt den
  Browser mit einer 303 auf `/discord/start` (Sitzungs-Cookie im selben Antwortkopf). Vorher
  standen Seite und Set-Cookie in einer Antwort - ein Browser, der das Cookie daraus nicht
  uebernimmt, landete auf `/login`, der Seite mit Benutzername und Passwort (die Meldung des
  Nutzers, dreimal).
- `/discord/start` fragt "Have you been on this team server before?" nur noch, solange der
  Pending-Cookie da ist - also einmal je Login. Danach steht dort "You are logged in."
- `e2e/discord_e2e.py` Test 13 folgt der Umleitung des Logins.

## 2.0.31

- `/discord/start` ist ein offener Pfad im Guard. Vorher leitete er jeden Browser ohne Sitzung
  auf `/login` - die Seite mit Benutzername und Passwort. Deshalb kam nach jedem
  "Log in with Discord" die Abfrage, egal was die Discord-Seite selbst zeigte.
- 2.0.30 zeigt auf dieser Seite fuer einen schon verknuepften Discord-Nutzer nur noch
  "You are logged in." (kein Namens- und Passwortformular).

## 2.0.30

- Die Seite nach dem Discord-Login (`/discord/start`) fragt Name und Passwort nur noch, wenn
  dieser Discord-Nutzer noch an kein Konto gebunden ist. Sonst steht dort "You are logged in."
  mit dem Weg zu den eigenen Funden. (2.0.29 hatte nur den Aufruf im Callback umgestellt - die
  Seite selbst fragte weiter, und ein Browser, der sie aufruft, sah die Frage bei jedem Login.)
- `e2e/discord_e2e.py` Test 13 prueft jetzt auch `/discord/start`.

## 2.0.29

- "Log in with Discord" fragt nur beim ersten Mal, ob schon ein Konto da ist: ist der
  Discord-Nutzer bereits mit einem Konto verknuepft, wird nur eingeloggt und der Browser landet
  auf seiner Seite. Vorher lief jedes Mal der ganze Verknuepfungsvorgang wieder an.
- `e2e/fake_discord.py` gibt jedem Setup sein eigenes Token (vorher kam jeder Login als der
  Nutzer des letzten Setups zurueck - der Test hat das verdeckt).
- `e2e/discord_e2e.py` Test 13 prueft jetzt die neue Erwartung (frischer Browser, keine Frage).

## 2.0.28

- Zwei-Schritt-Login auch fuer den Haupt-Login (`--`): `/me` zeigt den Abschnitt mit Zustand und
  Weg, `/me/two-step` richtet ihn ein. Der Schluessel liegt in der `setting`-Tabelle
  (`main_totp_secret`), weil der Haupt-Login keine Kontozeile hat; Ausschalten fragt das
  Admin-Passwort aus .env. Fuer ihn gibt es keine Recovery-Codes.
- Zurueck-Zeilen ueber der Seitenleiste: "Back to my deposits" auf den Commander-Seiten,
  "Back to my profile" auf den Profil-Unterseiten (/me/two-step, /me/password) und auf der
  Fundliste.
- `e2e/requests_e2e.py` an diese Fassung angepasst: CSRF steckt im Sitzungs-Cookie (kein
  verstecktes Feld), `active` sendet den Zielzustand, `REGISTRATION_MODE=off` fuer die Suite
  ohne Konten.

## 2.0.26

- Zwei-Schritt-Login: der QR-Code ist wieder lesbar. Drei Fehler im selbst gebauten Encoder:
  das Formatwort wurde falsch gelesen (doppeltes XOR), das Reed-Solomon-Generatorpolynom war
  verdreht und die Divisionsschleife um eine Stelle verschoben, und die Format-Bits der zweiten
  Kopie lagen ein Modul zu weit links. Jeder Code wird vor dem Zeichnen mit `qr_check()`
  zurueckgelesen (Format, Fehlerkorrektur, Text) und ein Fehler landet im Server-Log.

# Changelog

## 2.0.23

No database change (2.0.11 stays).

- **Two-step login (2FA)** for a commander account: an authenticator app (TOTP, RFC 6238) with a
  QR code to scan or a key to type, 8 recovery codes shown once, and turning it off asks for the
  password. A code that was used already is refused. The login asks for the 6 digits (or a
  recovery code) after the password. The QR code is drawn by the server itself: no new package.
- **The whole Discord integration can be switched off** by the main admin (`--`) on the Discord
  page: off means no Discord login, no role sync, no webhook message and no daily summary. Nothing
  is deleted; switching on brings everything back as it was. The side bar keeps its entry and
  shows `Discord (off)` meanwhile. Setting `discord_on` (absent = on). Audit: `discord.switch`.
- **Tab icon (favicon)**: `/favicon.svg` and a real `/favicon.ico`, both the side bar's mark.
- **Guess limit, finer**: 5 wrong passwords per account name on top of the 10 per address, in the
  same 10 minute window; a successful login forgets the name's failures.
- **A page an admin keeps reads in the server's design** (403) instead of plain text.
- The 1.x import is gone completely: `deposits_v1.py`, its CLI command and its tests were removed
  (a 1.x database is imported with the 2.0.x release, then updated).
- E2E: `phase1_e2e.py` 49/49, `sharing_e2e.py` 38/38, `requests_e2e.py` 32/32,
  `discord_e2e.py` 31/31, `import_e2e.py` 10/10.

## 2.1.0

Database: new table `blacklist`, `db_version` 2.1.0 (`upgrade`, run by `update` and `install`). No change in the plugin.

- *Blacklist* in the admin page: systems by name, system address or both, whose deposits no player gets. Uploads from there are kept for admins only, marked BLACKLISTED on the Deposits page. Who already downloaded one keeps it. Taken off the list, everyone gets them with the next download.
- E2E: check 36 (blacklist), `new_key_browser.mjs` check 9, `update_e2e.py` also from 2.0.1. `deposits_server_e2e.py` 272/272 with plugin 8.2.2, `new_key_browser.mjs` 14/14, `update_e2e.py` 18/18, `import_e2e.py` 10/10, `dedupe_e2e.py` 26/26.

## 2.0.1

No database change.

- Deposits page: fixed column widths, the same in every system, and a fixed width for the system name. Before, each system's table had widths of its own, so a long name moved all columns beside it. Room for names as `Col 285 Sector QD-I c10-16 ABC 1 c` and commanders of 20 characters; longer ones wrap.
- E2E: `new_key_browser.mjs` check 8 (columns at windows of 2200, 1440 and 700 px), 13/13; `deposits_server_e2e.py` 264/264, `update_e2e.py` 12/12.

## 2.0.0

Database: new tables `admin_login` and `admin_session`, `db_version` 2.0.0 (`upgrade`, run by `update` and `install`). New package: segno (QR code).

- Further admins with a login of their own: *Make admin*, then *Login link* on the commander's card gives a one-time link (24 h); behind it the person sets a password and, optionally, scans a QR code for an authenticator app. Only the main login makes links and backups, changes roles, and disables or deletes admins. The log names who changed what.
- Admin page: a login page in place of the browser's password box (Basic auth is gone; scripts that sent it must log in at `/login`). A login lasts 24 h, also over a server restart; it ends with *Log out* or a new `ADMIN_PASSWORD`.
- Optional authenticator code (TOTP): `deposits_cli.py totp` makes the key, `ADMIN_TOTP` in `.env` turns it on. Asked on a second page after the password. Each code works once.
- Commanders on a page of their own (`/commanders`), filter All / Admins / Users; the control room shows how many. On top *Invite a commander*: name, *Full member* or *Trial: upload only*, then a one-time link to send (24 h, *Copy* button). Opened in a browser it shows the access key once; the admin does not see it. The card says LINK NOT OPENED until then, with *New link*. *New key link...* on a card replaces a key the same way; the old key and its upload token stop at once. With the admin page open on `127.0.0.1` (also through an SSH tunnel) nobody else could open a link: there the page shows the key, as before.
- `install`: the new admin password is shown at the end of the first setup, with the reminder to save it (not when the output of `install.sh` goes to a file: there the place in `.env`). Over SSH also the tunnel command for the admin page.
- Deposits page: filter All / Active / Depleted / Deleted, Gold / Silver / Bronze, and a *From* date; columns *Rigs*, *Lat, Lon* and *Depleted* (day of the mark). Medals as in the plugin (4 rigs bronze, 5 silver, 6+ gold) on the system line, the location and the deposit.
- Same body and material within 120 m is one deposit (before: 100 m), for uploads, `import` and `dedupe`. Stored deposits are not joined by it. RhinoSpotter up to 8.2.2 keeps 100 m: who marks a spot 100 to 120 m from a teammate's gets that one as a second bookmark.
- `TEAM_URL` in `.env`: the server address your commanders enter. The page behind a key link then shows it beside the key, each with a *Copy* button.
- *Upload link* on the control room (main login): a one-time link, 24 h, by which someone sends their team database without a login. Checked and kept in `migration/`, not loaded.
- Guess limit: 10 wrong logins per address (IPv6: per /64) and 100 of all addresses in 10 min. Before, a faked `X-Forwarded-For` gave unlimited guesses on a request from the same machine (a proxy there, or the SSH tunnel), and 10 wrong guesses through a proxy locked out the admin too. Now whoever is logged in stays in, and the server machine itself is exempt from the 100.
- Depleted marks are taken off by the server 40 days after they were set (at start and every hour), and one that old in an upload is ignored. Before, only a ton mined there cleared a mark: each plugin took it off after 40 days, uploaded that without effect, and got the mark back with the next full download.
- Full download (new server URL or new key) without the deposits deleted before; later downloads list newly deleted ones as before. A deleted deposit is sent without its Depleted mark. Before, the mark of a deleted duplicate landed on the plugin's bookmark of the kept one at each full download; the plugin took it off after 40 days and uploaded a bookmark nobody had touched.
- Server log: each login, logout and wrong login with its address.
- `ADMIN_PROXY`: the https proxy in front of a public admin page; needs `ADMIN_TOTP`, accepts only https. Without it, a request with proxy headers is refused (403): an admin page that was reachable through Caddy or a Cloudflare Tunnel against the README stops working until both are set; the log names the reason. [README.md](README.md#admin-page-on-the-internet).
- A malformed `Origin` header gives 403 (before: error 500). Forms over 16 KB refused before the login; `X-Content-Type-Options`, and HSTS over https.
- The login check reads the path from the request line, not from a URL built with the `Host` header.
- E2E: `update_e2e.py` (real update from 1.5.0 and 1.6.2 with both install scripts, 12/12), check 35 (deleted deposits in the download, two PCs of one commander), check 34 (Deposits page: filters, medals, 120 m), check 31 also invite, new key and key link, `new_key_browser.mjs` (the same in headless Edge, 10/10), check 33 (database by upload link), check 32 (marks 40 d old), check 31 (one-time links), check 30 (proxy played by the test, no real nginx), check 26 with the login page. `deposits_server_e2e.py` 264/264 with plugin 8.2.2, `requests_e2e.py` 32/32, `import_e2e.py` 10/10, `dedupe_e2e.py` 26/26. `install.bat` run as a first setup by hand; `install.sh` only in Git Bash on Windows, not on Linux.

## 1.6.2

No database change.

- Log files with limits: `logs/server-<date>.<n>.log`, a new file each day and after 10 MB; 14 days and at most 14 files (140 MB) kept. `LOG_DAYS`, `LOG_MB`, `LOG_DIR` in `.env`. Before: `server.log` without a limit after `update.sh`; no file on Windows or when started by hand.
- Output redirected to a file (`server.log` after `update.sh`) gets only the start and a crash. Terminal, pipe, systemd journal and the window `update.bat` opens show every line as before. An old `server.log` is kept; delete it when you no longer need it.
- E2E: check 29 (size, age, count, a file held open, restart, midnight, `LOG_DIR` not writable, pipe), check 25 (after `update.bat` requests are logged in `logs/`). Linux not run. `deposits_server_e2e.py` 186/186, `import_e2e.py` 10/10.

## 1.6.1

No database change.

- Whitespace around the access key (a space or newline pasted along) is trimmed; before, the key was refused.
- Refused key: a second log line with its length and whitespace count after the trim, never the key: `submit: refused key has 65 characters, 1 whitespace`. Access keys are 64 characters (old ones 32), upload tokens about 140; 65 and 1 = a space or line break inside the key.
- Release check every 24 h (before: 7 days). `UPDATE_CHECK_DAYS` in `.env` still overrides it.
- E2E: check 12 covers keys with whitespace around and inside, cut, wrong, empty and not a string. `deposits_server_e2e.py` 177/177.

## 1.6.0

Run `upgrade` (the update does): it fills radii and removes duplicates once. [docs/MIGRATION.md](docs/MIGRATION.md#d-from-150-to-160), [docs/DEDUPE.md](docs/DEDUPE.md).

- One body, one radius: a deposit uploaded without `planet_radius` takes the radius of another deposit on its body; an upload with one fills every deposit of the body that has none (new rev each, downloaded). 100 m matching uses the body's radius when the upload has none (before: only the same lat/lon to 4 decimals, so uploads from bookmarks without a radius stored duplicates). `upgrade` fills existing rows once.
- `deposits_cli.py dedupe [--apply]`: deposits of one body + material within 100 m listed (kept / deleted, distance) on screen and in `dedupe-<UTC time>.log` beside the db. Kept: active over depleted, then most fields set, then oldest. `--apply` (server stopped): backup, the others marked deleted with a new rev, then the kept one a new rev; clients get `deleted: true` and remove them with Settings > Remove bookmarks deleted on server.
- `upgrade` runs `dedupe --apply` once (`setting` `dedupe_done`) after the radius fill; removed again in a later release. Its hard merge of duplicates now only takes rows without `rev` (data from before 1.0.0, never downloaded).
- `db_version` `1.6.0`: the server refuses to start until `upgrade` ran. `upgrade` refuses while the server answers on `PORT` (it now writes revs).
- E2E: `e2e/dedupe_e2e.py` (premise `e2e/dedupe.md`): a server filled with the plugin's live bookmarks, dry run, backup, apply, client download and removal, full download again, re-import. `deposits_server_e2e.py` 171/172 (check 27 expected `upload_data.json` version 2; plugin 8.2.0 writes 3, expectation fixed after the run), new check 22c (body radius); checks 7 and 10 allow a new rev on rows 2+ of one commander's bookmarks map to and wait until every bookmark is sent (idle checks every 0.5 s hit the 120/min limit); check 9 premise linear in the bookmarks (hung at 2571). `dedupe_e2e.py` 26/26.

## 1.5.0

Run `upgrade` (the update does): it moves data between tables. Step by step: [docs/MIGRATION.md](docs/MIGRATION.md).

- Lookup tables `role` and `terrain`: `commander.role` -> `role_id`, `deposit.terrain` -> `terrain_id` (#12).
- `system_address` on `system.address` (UNIQUE), no longer on every deposit (#13). `system.name` is not unique any more: same-named systems with different addresses get one row each (before: told apart per deposit). `upgrade` splits a name whose deposits carry 2+ addresses.
- `body_id` (journal BodyID, RhinoSpotter 8.1.1+): stored on `body.journal_id`, 0..10000; `body` gets `system_id`, UNIQUE(system_id, journal_id), name not unique. A body is found by system + body_id when sent, by name otherwise; a missing body_id or address is filled by the first upload that has one and raises rev. The download carries `body_id`. RhinoSpotter 8.1.2 uploads every bookmark once more (body_id joined its checksum): each known deposit gets its body_id and a new rev, so teammates download the team once more; no duplicates.
- An upload without `system_address` (plugins before 8.0.0, imports) matches a deposit on any same-named system's body.
- `setting` `db_version` (`1.5.0`): written by `init` and `upgrade`; the server refuses to start while `upgrade` has work and lists it.
- `upgrade` runs its schema changes in one transaction (explicit BEGIN; pysqlite committed before each DDL).
- README: the URL ends in `/submit` (`"POST / HTTP/1.1" 404` without it); `https://` straight to uvicorn logs `Invalid HTTP request received`; schema and SQL route for 1.5.0. `docs/MIGRATION.md`: from the old example, 1.0-1.3, 1.4.
- E2E `deposits_server_e2e.py` exits with the right command when imported (`uvicorn deposits_server_e2e:app`); check 0 names how to make the venv. New checks 3b (real 1.4.0 db upgraded, download equal before and after), 22 (address-less upload on a split name), 22b (body_id), 27 (plugin 8.1.2 takes body_id). `deposits_server_e2e.py` 169/169, `requests_e2e.py` 32/32, `import_e2e.py` 10/10.

## 1.4.0

- Migration: `deposits_cli.py import FILE [--check]` takes a JSON list of deposits (the `/submit` entry format, `commander` = spotter) through the upload's checks and 100 m matching, in one transaction. Missing commanders are added and their keys printed; a disabled or deleted spotter stays so, with a note; upload limits (250 a day, 120 a minute) do not apply; bad entries are skipped with their number and reason; counts at the end; the same file again changes nothing. `--check` writes nothing. Backs up first; refuses while the server answers on `PORT`.
- Backups start with uvicorn, not when `deposits_server` is imported (a CLI import made a backup before).
- README: Porting your own data (import, `/submit`, SQL + `upgrade`) and the database schema.
- E2E: `e2e/import_e2e.py` 10/10 (premise `e2e/import.md`).

## 1.3.0

- Admin UI redesigned (dark "control room"): side bar (Control room, Commanders, Deposits, Backups), status cards, one card per commander, systems as folding lines with their materials, delete confirmations behind "Delete...". Still server-rendered, no script, no fonts or files from outside (CSP unchanged); works at phone width.
- Trial, upload only: when adding a commander, "Team download" now, after 3 / 7 / 14 / 30 / 90 days, or when I allow it. During the trial their uploads are stored and go to the team; answers carry no `rev`, so RhinoSpotter 8.0.0+ asks for no download. The date passing or "Allow download now" ends it; the plugin then downloads from rev 0 by itself. `commander.trial_until` (`upgrade` adds it); `deposits_cli.py list` shows the trial end.
- README rewritten: quick start, the admin page with pictures (`docs/`), reference below. `e2e/make_docs_images.py` remakes the pictures from a scratch server.
- E2E: `e2e/requests_e2e.py` 32/32 (trial 25-28, rendered pages 29); `e2e/deposits_server_e2e.py` 155/155 (check 28: plugin 8.1.0 on trial, downloads after Allow at its next start).

## 1.2.0

- Terrain (`flat` / `hills`) stored from the spotter's upload, sent in the download; a teammate's is ignored; an upload without it (plugin before 8.1.0) keeps the stored one; another value is stored as none. #2
- `depleted_by`: the commander who set the Depleted mark; cleared with the mark; sent while the mark is on. #2
- Download entries carry `id`. A request with `"features": ["deleted"]` gets deleted deposits with `"deleted": true` and their fields; without it they stay out. #1
- Admin UI: delete a commander (type the name). Key and tokens stop working, the row stays hidden so their deposits keep `spotted_by`; adding the name again brings them back with a new key. `deposits_cli.py list` shows `deleted`.
- `upgrade` adds `deposit.terrain`, `deposit.depleted_by_id`, `commander.deleted_time`.
- Admin UI: enable/disable and role refuse a deleted commander (404).
- Works with RhinoSpotter 8.1.0 (team flag, deleted flag, hide list) and with older plugins (no `features`: deleted deposits left out; no `terrain`: stored one kept).
- E2E `e2e/requests_e2e.py` 27/27; `e2e/deposits_server_e2e.py` 153/153 (check 27: plugin 8.1.0).

## 1.1.0

- Admin UI on its own port (127.0.0.1:9001 by default, `ADMIN_HOST`, `ADMIN_PORT`), password `ADMIN_PASSWORD` (12+ characters; off without one; `install` sets one in a new `.env`): commanders (add with key shown once, disable, enable), status, back up now, find and delete deposits (one, or all of a commander after typing the name). Basic auth; 10 wrong passwords per address lock it for 10 min; POSTs only from its own page (Sec-Fetch-Site, else Origin); not frameable. A short password, an `ADMIN_HOST` that is not loopback/LAN (0.0.0.0 included) or a taken port keep only the admin UI off, with an ERROR line.
- Deleted deposits (`deleted_time`; `upgrade` adds the column): out of the team download; a resend counts as `same` and does not bring them back; a live deposit within 100 m wins over a deleted one. Teammates' copies stay until the plugin learns "deleted on server" (EDRhinoSpotter #51).
- Commander role `user` or `admin` (`role`; `upgrade` adds it, existing ones `user`; `deposits_cli.py add --admin`, admin UI button). Uploads and downloads are the same for both; kept for a later hosted admin login.
- Upload token signed: base64url JSON `name`, `role`, `exp` + HMAC-SHA256 (secret in the new `setting` table, made on first use), about 150 characters. Uploads still look the token up in the db (disable acts at once); `deposits_util.read_token()` reads name and role for a later admin login. Plugin 8.0.0 stores it as before.
- First start without a database creates it (tables, lookups, owner-only); before, the server stopped and left an empty file. A db of another program is left alone; a missing `DEPOSITS_DB` folder stops the start with one line.
- Update (`update.sh` / `update.bat`): downloads before it stops the server (a failed download changes nothing); stops only a server that answers `/health` (a stale `server.pid` naming another process stops the update instead); backs up the db before copying; zip entries with `..`, `\` or a drive letter skipped; the server is started again when the install fails; `update.bat` on one line.
- `server.pid`, release check and admin UI start with uvicorn, not on import; `server.pid` is removed on a clean stop; the release check survives any error.
- `python-multipart` in requirements.txt (admin forms).
- E2E moved into this repo: `e2e/deposits_server_e2e.py` drives the RhinoSpotter plugin (`PLUGIN_DIR`); not in a release download. 141/141.

## 1.0.0

First release as its own repository. Until now it was `examples/deposits_server` in
[EDRhinoSpotter](https://github.com/Fumlop/EDRhinoSpotter); the history came along.
Works with RhinoSpotter 8.0.0 and with older plugins (access key on every upload).

- One row per deposit (same body + material within 100 m, same `system_address` when both have one); the first uploader is the spotter.
- Upload tokens: the access key gets a token valid 42 days; disable stops key and tokens.
- Team download: `after` / `rev`, 200 deposits per answer, gzip.
- Depleted: set by anyone; cleared when a commander sends `mined_again_at` newer than the mark.
- Limits: 50 entries and 256 KB per request, 120 requests per minute per key, 250 fresh new deposits per commander per 24 h; plausibility (surface materials, dates 2014-12-16 to 24 h ahead UTC, ranges, names up to 64 characters).
- Backups into `backups/` at start and every 24 h, 14 kept; `deposits_cli.py backup`.
- Settings in `example.env` / `.env`; `install.sh` / `install.bat`; `run_server.sh` / `run_server.bat`.
- Access keys 256 bit; db and backups owner-only on Linux.
- Release check at start and every 7 days (log WARNING); `update.sh` / `update.bat` stop, update, install, start. E2E (plugin repo, check 25) with a local fake release: Windows; Linux not run. `deposits_server_e2e.py` 186/186, `import_e2e.py` 10/10.
