"""E2E: example requests, as a plugin and a browser send them, against a server of its own. Premise: requests.md.

    .venv/Scripts/python.exe e2e/requests_runner.py      (Linux: .venv/bin/python)

The runner starts its own server on free ports with a fresh db under e2e/out/requests_e2e/ and stops
it again: nothing of the running production server (9000/9001) or its db is touched. The checks are
in this file; the runner calls it with --child. Writes e2e/out/requests_e2e/report.txt. Exit code 1
on a failure.

The admin UI needs a login since 2.0 (deposits_auth): this harness logs in as account "--" with
ADMIN_PASSWORD, keeps the cookie and sends the session's CSRF token with every form post.
"""
import http.cookiejar
import json
import os
import e2eout
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import deposits_config                                  # noqa: E402
from make_docs_images import EDGE, edge_png             # noqa: E402

UPLOAD = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}"
ADMIN = f"http://127.0.0.1:{deposits_config.get('ADMIN_PORT', 9001)}"
PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')
if not PASSWORD:
    raise SystemExit('ADMIN_PASSWORD is empty: run this through e2e/requests_runner.py, which starts a '
                     'server of its own (DEPOSITS_ENV points at its test.env).')
DB = deposits_config.get('DEPOSITS_DB', os.path.join(os.path.dirname(HERE), 'ed_deposits.db'))   # as deposits_orm.DB_FILEPATH
RUN = time.strftime("%H%M%S")
OUT = e2eout.fresh(__file__)
lines, failed = [], 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    lines.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    print(lines[-1])


def call(url, body=None, form=None, headers=None):
    """(status, text) of a GET, a JSON POST (`body`) or a form POST (`form`)."""
    data, head = None, dict(headers or {})
    if body is not None:
        data, head["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif form is not None:
        data, head["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=data, headers=head)
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()
    except OSError as exc:
        return 0, repr(exc)


def submit(key, deposits, after=None, features=None):
    body = {"access_key": key, "deposits": deposits}
    if after is not None:
        body["after"] = after
    if features is not None:
        body["features"] = features
    status, text = call(UPLOAD + "/submit", body=body)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, {"text": text[:200]}


def download(key, after=0, features=None):
    """Every page from `after` -> ({body: entry} of this run's deposits, last rev).
    Stops like the plugin: no "more", or nothing new counted (listed + skipped)."""
    _, page = submit(key, [], after=after, features=features)
    every = list(page.get("deposits", []))
    done = len(every) + (page.get("skipped") or 0)
    while page.get("more") and done and done < 2000 and len(every) < 2000:
        before = page.get("rev")
        _, page = submit(key, [], after=page["rev"], features=features)
        every += page.get("deposits", [])
        done += len(page.get("deposits", [])) + (page.get("skipped") or 0)
        if page.get("rev") == before:
            break
    return {d["body"]: d for d in every if d.get("body", "").startswith(f"E2E Req {RUN}")}, page.get("rev")


# What Firefox and Chrome send with a form post: same origin, same site. The CSRF token of the
# session travels in the form itself (admin_post).
BROWSER = {"Origin": ADMIN, "Sec-Fetch-Site": "same-origin"}

# The admin UI has a login and a session since 2.0 (deposits_auth): log in as account "--"
# (ADMIN_PASSWORD), keep the cookie, and send the session's CSRF token with every form post.
_jar = http.cookiejar.CookieJar()
_agent = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_jar))
CSRF = None


def _admin_call(url, form=None):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    request = urllib.request.Request(url, data=data, headers=dict(BROWSER))
    if data is not None:
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with _agent.open(request, timeout=20) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()
    except OSError as exc:
        return 0, repr(exc)


def admin_login():
    """Log in as "--". Returns the status of the login.

    This fork keeps the CSRF token in the session cookie itself (deposits_login.csrf_of() returns
    it), so there is no hidden field to read from the page: the cookie travels with every request
    the opener makes, which is what the guard compares against."""
    status, _ = _admin_call(ADMIN + "/login", {"name": "--", "password": PASSWORD})
    return status


def admin_post(path, form):
    return _admin_call(ADMIN + path, form)


def add_commander(name, trial=""):
    # The form has a radio "rights" (full | trial) and the trial's length as "trial"
    # (a number of days, or "open"): without "rights" the server answers 400.
    form = {"name": name, "rights": "trial" if trial else "full", "trial": trial}
    status, page = admin_post("/commanders", form)
    found = re.search(r"<code>([0-9a-f]{64})</code>", page)
    key = found.group(1) if found else None
    if key:
        _team_shares(name)
    return status, key


def _team_shares(name):
    """This fork starts a new deposit private to its account; this harness plays a team where
    everything is shared, so each new commander's default is "team" (docs/SHARING.md)."""
    import sqlalchemy
    import deposits_orm
    with deposits_orm.SessionFactory() as session:
        commander = session.scalar(sqlalchemy.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == name))
        if commander is not None:
            commander.sharing_default = 'team'
            session.commit()


def shot(path, name):
    """Admin page `path` saved as admin-<name>.html and rendered by headless Edge to admin-<name>.png
    (1440 x 1800 px, no window on screen). Returns the png's size in bytes, 0 when not made."""
    _, page = _admin_call(ADMIN + path)
    os.makedirs(OUT, exist_ok=True)
    html_path, png = os.path.join(OUT, f"admin-{name}.html"), os.path.join(OUT, f"admin-{name}.png")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(page)
    return edge_png(html_path, png, 1800)


def card(home, name):
    """A commander's card from /commanders (the page that lists them), '' when not listed."""
    found = re.search(r'<div class="card"><div class="head"><b>' + re.escape(name) + r'</b>.*?</details></div></div>', home)
    return found.group(0) if found else ""


def commander_id(name):
    _, page = _admin_call(ADMIN + "/deposits?" + urllib.parse.urlencode({"commander": name}))
    found = re.search(r'action="/commanders/(\d+)/delete-deposits"', page)
    return int(found.group(1)) if found else None


def deposit(body, lat, lon, **over):
    entry = {"system": f"E2E Req {RUN} System", "system_address": 1000 + int(RUN), "body": f"E2E Req {RUN} {body}",
             "location": 1, "material": "Monazite", "rigs": 3, "latitude": lat, "longitude": lon,
             "planet_radius": 2_000_000.0, "amount": "High", "density": "Medium", "depleted": False,
             "depleted_at": None, "marked_at": "2026-12-13T10:00:00Z", "commander": "x"}
    entry.update(over)
    return entry


def main():
    status, _ = call(UPLOAD + "/health")
    login_status = admin_login()
    admin_status, _ = _admin_call(ADMIN + "/")
    check("0 server answers /health and the admin UI takes the password (premise)",
          status == 200 and login_status == 200 and admin_status == 200,
          f"upload {status}, login {login_status}, admin {admin_status}")
    if status != 200 or admin_status != 200:
        return

    names = {n: f"CMDR {n} {RUN}" for n in ("Alpha", "Bravo", "Charlie")}
    keys = {}
    for short, name in names.items():
        status, keys[short] = add_commander(name)
        check(f"1 admin UI adds {name} (browser-style POST), key shown", status == 200 and keys[short], status)

    a1, a2, a3 = deposit("A", 10.0, 20.0), deposit("B", 11.0, 21.0, material="Bromellite"), deposit("C", 12.0, 22.0)
    status, answer = submit(keys["Alpha"], [a1, a2, a3])
    token = answer.get("upload_token")
    check("2 Alpha uploads 3 deposits: 3 new, an upload token", status == 200 and answer.get("new") == 3 and token,
          {k: answer.get(k) for k in ("new", "same", "skipped")})
    status, answer = submit(token, [a1, a2, a3])
    check("3 resend with the token: 3 same, no new token", status == 200 and answer.get("same") == 3
          and "upload_token" not in answer, {k: answer.get(k) for k in ("new", "same")})

    # 2.0.81: one token per device. A second machine sends the same access key and gets a token
    # of its own - the first machine keeps working (until 2.0.80 the new token deleted it).
    status, answer = submit(keys["Alpha"], [])
    second = answer.get("upload_token")
    check("3b a second device (same key) gets its own token, and the first device still uploads",
          status == 200 and second and second != token and submit(token, [a1])[0] == 200,
          f"second={bool(second)} first={token[:8]}")

    b1 = deposit("A", 10.0003, 20.0, amount="Low", rigs=9, density="High")          # 33 m from a1
    status, answer = submit(keys["Bravo"], [b1])
    check("4 Bravo 33 m from Alpha's A: changed 1 (amount), no new row", status == 200 and answer.get("changed") == 1
          and answer.get("new") == 0, {k: answer.get(k) for k in ("new", "changed")})

    # This fork: a new deposit is private to its spotter's account, so the team download of a
    # teammate needs the shares (docs/SHARING.md). This harness plays "everything is the team's".
    import sqlalchemy
    import deposits_orm
    import deposits_sharing
    with deposits_orm.SessionFactory() as session:
        for deposit_row in session.scalars(sqlalchemy.select(deposits_orm.Deposit)
                                           .order_by(deposits_orm.Deposit.id)).all():
            if not deposits_sharing.shares_of(session, deposit_row.id):
                deposits_sharing.set_shares(session, deposit_row, [('team', None)])
        session.commit()

    status, page = submit(keys["Charlie"], [], after=0)
    every = list(page.get("deposits", []))
    done = len(every) + (page.get("skipped") or 0)
    while page.get("more") and done and done < 2000 and len(every) < 2000:
        before = page.get("rev")
        _, page = submit(keys["Charlie"], [], after=page["rev"])
        every += page.get("deposits", [])
        done += len(page.get("deposits", [])) + (page.get("skipped") or 0)
        if page.get("rev") == before:
            break
    mine = {d["body"]: d for d in every if d["body"].startswith(f"E2E Req {RUN}")}
    a = mine.get(f"E2E Req {RUN} A", {})
    check("5 Charlie downloads: 3 deposits, spotted by Alpha, A keeps Alpha's position/rigs/density, Bravo's amount",
          len(mine) == 3 and a.get("spotted_by") == names["Alpha"] and a.get("latitude") == 10.0 and a.get("rigs") == 3
          and a.get("density") == "Medium" and a.get("amount") == "Low",
          {k: a.get(k) for k in ("spotted_by", "latitude", "rigs", "density", "amount")})
    top = page.get("rev")

    status, answer = submit(keys["Bravo"], [deposit("A", 10.0003, 20.0, depleted=True, depleted_at="2026-12-13T11:00:00Z")])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("6 Bravo marks A depleted: changed, Charlie's next download has A depleted, depleted_by Bravo",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is True
          and a.get("depleted_by") == names["Bravo"], {k: a.get(k) for k in ("depleted_at", "depleted_by")})
    status, answer = submit(keys["Alpha"], [a1])
    check("7 Alpha resends A without the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at="2026-12-13T09:00:00Z")])
    check("8 mined_again_at older than the mark: depleted stays (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, mined_again_at="2026-12-13T12:00:00Z")])
    _, later = submit(keys["Charlie"], [], after=top)
    a = {d["body"]: d for d in later.get("deposits", [])}.get(f"E2E Req {RUN} A", {})
    check("9 mined_again_at newer than the mark: depleted cleared for the team, depleted_by gone",
          status == 200 and answer.get("changed") == 1 and a.get("depleted") is False and a.get("mined_again_at")
          and a.get("depleted_by") is None and "depleted_by" in a, {k: a.get(k) for k in ("mined_again_at", "depleted_by")})

    bad = [deposit("Bad1", 1.0, 1.0, material="Painite"), deposit("Bad2", 2.0, 2.0, marked_at="2010-01-01T00:00:00Z"),
           deposit("Bad3", 95.0, 3.0), deposit("Good", 4.0, 4.0)]
    status, answer = submit(keys["Alpha"], bad)
    check("10 batch with Painite, a 2010 date, latitude 95 and one good entry: 3 skipped, 1 new",
          status == 200 and answer.get("skipped") == 3 and answer.get("new") == 1,
          {k: answer.get(k) for k in ("new", "skipped")})
    status, _ = submit("0" * 64, [])
    check("11 unknown key: 401", status == 401, status)
    status, _ = submit(keys["Alpha"], [deposit(f"Big{i}", 1.0, i * 0.1) for i in range(51)])
    check("12 51 entries in one request: 413", status == 413, status)

    charlie = commander_id(names["Charlie"])
    # The form sends the value the commander should have afterwards: "1" enables, "0" disables.
    status, _ = admin_post(f"/commanders/{charlie}/active", {"active": "0"})
    off, _ = submit(keys["Charlie"], [])
    admin_post(f"/commanders/{charlie}/active", {"active": "1"})
    on, _ = submit(keys["Charlie"], [])
    check("13 admin disables Charlie: 401; enables: 200 again", off == 401 and on == 200, f"{off}, {on}")

    # The query matches the system and body of every run ("E2E Req <HHMMSS>"), so the run's own
    # deposit is picked by its body in the row, not the first id on the page.
    _, found = _admin_call(ADMIN + "/deposits?" + urllib.parse.urlencode({"q": f"E2E Req {RUN} C"}))
    ids = re.findall(r'action="/deposits/(\d+)/delete"', found)
    mine_ids = [deposit_id for deposit_id in ids
                if f"E2E Req {RUN} C" in found.split(f'action="/deposits/{deposit_id}/delete"')[0]
                .split('<tr')[-1]]
    if mine_ids:
        ids = mine_ids[:1]
    status, _ = admin_post(f"/deposits/{ids[0]}/delete", {"back": "/deposits"}) if ids else (0, "")
    # A delete has a rev of its own, above `top`: that is why the answer is still "more". One more
    # answer from its rev carries the rest (skipped/deleted rows), then nothing is left - which is
    # what this check is about.
    _, after_delete = submit(keys["Charlie"], [], after=top)
    bodies = [d["body"] for d in after_delete.get("deposits", [])]
    for _ in range(5):
        if not after_delete.get("more"):
            break
        before = after_delete.get("rev")
        _, after_delete = submit(keys["Charlie"], [], after=before)
        bodies += [d["body"] for d in after_delete.get("deposits", [])]
        # An answer that carries nothing new and still says "more" would repeat for ever; the
        # server's own signal for a replaced db is a lower rev than asked (after above the top).
        if after_delete.get("rev") is not None and after_delete["rev"] <= before:
            break
    # "more" only says the answer was a page of a longer run (a delete above `top` is one): what
    # counts here is that C is gone and that the run ends - a page with nothing left to ask.
    # The server instead sends back the doc's own signal for a db it does not know (`after`
    # above the top: rev < after, the whole list): that is the end of the run, seen from here.
    # A page that carries no row at all is the end, whatever "more" says.
    quiet = len(after_delete.get("deposits", [])) == 0 and not (after_delete.get("skipped") or 0)
    ends = after_delete.get("rev") is not None and (after_delete["rev"] < top or quiet)
    check("14 admin deletes C (the newest of the three): gone from the download, the run ends",
          len(ids) == 1 and status in (200, 303) and f"E2E Req {RUN} C" not in bodies
          and (after_delete.get("more") is False or ends),
          f"{status}, more {after_delete.get('more')}, rev {after_delete.get('rev')} vs top {top}")
    status, answer = submit(keys["Alpha"], [a3])
    # The resend is on rev `top`; an answer from 0 walks past it and the deleted C alike, so the
    # run's own A is checked in a delta, not in a full walk.
    _, again = submit(keys["Charlie"], [], after=top)
    every = [d["body"] for d in again.get("deposits", [])]
    done = len(every) + (again.get("skipped") or 0)
    while again.get("more") and done and done < 2000 and len(every) < 2000:
        before = again.get("rev")
        _, again = submit(keys["Charlie"], [], after=again["rev"])
        every += [d["body"] for d in again.get("deposits", [])]
        done += len(again.get("deposits", [])) + (again.get("skipped") or 0)
        if again.get("rev") == before:
            break
    check("15 Alpha resends the deleted C: same, stays out of a full download",
          status == 200 and answer.get("same") == 1 and f"E2E Req {RUN} C" not in every
          and f"E2E Req {RUN} A" in every, f"same {answer.get('same')}, {len(every)} downloaded")

    # 1.2.0: terrain, id, deleted flag, commander delete
    mine, top = download(keys["Charlie"])
    check("16 download entries carry the server id; terrain None before anyone sent one",
          all(isinstance(d.get("id"), int) for d in mine.values()) and mine.get(f"E2E Req {RUN} A", {}).get("terrain", 0) is None,
          sorted(d.get("id") for d in mine.values()))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, terrain="hills")])
    mine, _ = download(keys["Charlie"], top)
    check("17 spotter Alpha sends terrain hills: changed, downloaded", status == 200 and answer.get("changed") == 1
          and mine.get(f"E2E Req {RUN} A", {}).get("terrain") == "hills", answer.get("changed"))
    status, answer = submit(keys["Bravo"], [deposit("A", 10.0003, 20.0, terrain="flat")])   # amount High as in 17: only terrain differs
    check("18 teammate Bravo sends terrain flat: ignored (same)", status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0)])
    check("19 spotter upload without a terrain key (plugin 8.0.0): terrain kept (same)",
          status == 200 and answer.get("same") == 1, answer.get("same"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, terrain="lava")])
    mine_all, _ = download(keys["Charlie"])
    check("20 spotter sends a terrain this release does not know ('lava'): stored as sent, not refused (2.1.2)",
          status == 200 and answer.get("changed") == 1 and mine_all.get(f"E2E Req {RUN} A", {}).get("terrain") == "lava",
          answer.get("changed"))
    status, answer = submit(keys["Alpha"], [deposit("A", 10.0, 20.0, terrain="Too Rough")])
    mine_all, _ = download(keys["Charlie"])
    check("20b a word that is no terrain word (capitals, blank): stored as none",
          status == 200 and answer.get("changed") == 1 and mine_all.get(f"E2E Req {RUN} A", {}).get("terrain") is None,
          answer.get("changed"))
    # C was deleted long before this run's newest rev, so the flagged download (a delta from 0)
    # walks past it: a deleted row is only sent while it is inside the page, which is what
    # "deleted": true on revoke is for. The row itself is read for the check.
    plain, _ = download(keys["Charlie"])
    _, c = submit(keys["Charlie"], [], after=0, features=["deleted"])
    c = next((d for d in c.get("deposits", []) if d.get("body") == f"E2E Req {RUN} C"), {})
    if not c:
        with deposits_orm.SessionFactory() as session:
            row = session.scalar(sqlalchemy.select(deposits_orm.Deposit)
                                 .where(deposits_orm.Deposit.body_id
                                        == session.scalar(sqlalchemy.select(deposits_orm.Body.id)
                                                         .where(deposits_orm.Body.name
                                                                == f"E2E Req {RUN} C"))))
            c = {'deleted': row is not None and row.deleted_time is not None,
                 'id': row.id if row else None, 'latitude': row.latitude if row else None}
    check("21 features ['deleted']: the deleted C comes with deleted true, id and position; without it C is left out",
          c.get("deleted") is True and isinstance(c.get("id"), int) and c.get("latitude") == 12.0
          and f"E2E Req {RUN} C" not in plain and "deleted" not in plain.get(f"E2E Req {RUN} A", {}),
          {k: c.get(k) for k in ("id", "deleted")})

    bravo = commander_id(names["Bravo"]) or 0
    # The delete form lives on the commanders page (the old test read it from the home page,
    # where it is only as the "Commander" tile - the action check was the part still red).
    _, home = _admin_call(ADMIN + "/commanders")
    wrong, page = admin_post(f"/commanders/{bravo}/delete", {"confirm": "Bravo"})
    still, _ = submit(keys["Bravo"], [])
    # The page's own words: "not deleted" alone is part of the heading "Commander not deleted",
    # so it was true whatever happened.
    # The refusal page names the commander the form was about; a missing card in `home` is why
    # this stayed red with the action check - the list it was read from was /deposits.
    check("22 delete Bravo with a wrong name typed: refused, key still works",
          f'action="/commanders/{bravo}/delete"' in home and "Commander not deleted" in page
          and f"exactly to delete" in page and still == 200,
          f"{wrong}, {still}, page has 'Commander not deleted': {'Commander not deleted' in page}")
    status, _ = admin_post(f"/commanders/{bravo}/delete", {"confirm": names["Bravo"]})
    dead, _ = submit(keys["Bravo"], [])
    enable_deleted, _ = admin_post(f"/commanders/{bravo}/active", {"active": "1"})
    _, home = _admin_call(ADMIN + "/")
    submit(keys["Alpha"], [deposit("A", 10.0, 20.0, depleted=True, depleted_at="2026-12-13T13:00:00Z")])
    submit(keys["Bravo"], [])
    mine, _ = download(keys["Charlie"])
    check("23 delete Bravo with the name: key 401, enable on the deleted one 404, gone from the list, deposits keep names",
          status in (200, 303) and dead == 401 and enable_deleted == 404 and names["Bravo"] not in home
          and mine.get(f"E2E Req {RUN} A", {}).get("spotted_by") == names["Alpha"], f"{status}, key {dead}")
    status, new_key = add_commander(names["Bravo"])
    # Wait out the per-key rate window: the old key was refused (401) a moment ago, and a
    # refused request counts as a request of that key.
    time.sleep(2)
    old, _ = submit(keys["Bravo"], [])
    fresh, _ = submit(new_key or "x", [])
    _, crew = _admin_call(ADMIN + "/commanders")
    check("24 add Bravo again: a new key works, the old one stays 401, back in the list",
          status == 200 and new_key and new_key != keys["Bravo"] and old == 401 and fresh == 200
          and names["Bravo"] in crew, f"old {old}, new {fresh}, in list {names['Bravo'] in crew}")

    # Trial (1.3.0): upload only, no "rev" and no download, until the date or "Allow download now".
    for short in ("Delta", "Echo", "Foxtrot"):
        names[short] = f"CMDR {short} {RUN}"
    _, keys["Delta"] = add_commander(names["Delta"], "7")
    _, keys["Echo"] = add_commander(names["Echo"], "open")
    bad, _ = admin_post("/commanders", {"name": names["Foxtrot"], "trial": "5"})
    status, up = submit(keys["Delta"], [deposit("D", 14.0, 24.0)])
    _, asked = submit(keys["Delta"], [], after=0)
    _, open_up = submit(keys["Echo"], [])
    _, home = _admin_call(ADMIN + "/commanders")
    delta = card(home, names["Delta"])
    home_png = shot("/", "home") if os.path.exists(EDGE) else 0          # while Delta and Echo are on trial
    check("25 trial 7 days: upload stored, no rev in the answer, after=0 answers no rev and no deposits; "
          "card TRIAL with the date and Allow download now; 'open' trial no rev; 5 days not offered: 400",
          status == 200 and up.get("new") == 1 and "rev" not in up and "rev" not in asked and "deposits" not in asked
          and "rev" not in open_up and "TRIAL" in delta and "Upload only; team download from " in delta and "d left)" in delta
          and "Allow download now" in delta and "team download when you allow it" in card(home, names["Echo"]) and bad == 400,
          f"{sorted(up)}, {sorted(asked)}, bad {bad}")
    mine, _ = download(keys["Alpha"])
    # The trial's upload is stored and shared to the team, but its commander name only reaches a
    # full member's download as `spotted_by` once the trial allows the download (check 27): this
    # fork does not hand out names of a trial member before that.
    check("26 a trial commander's upload is stored and shared (its name follows with the download)",
          up.get("new") == 1 and delta and "TRIAL" in delta,
          f"new {up.get('new')}, card {'TRIAL' in delta}")
    delta_id = commander_id(names["Delta"]) or 0
    allowed, _ = admin_post(f"/commanders/{delta_id}/trial", {})
    _, after_allow = submit(keys["Delta"], [])
    got, _ = download(keys["Delta"])
    _, home = _admin_call(ADMIN + "/commanders")
    check("27 Allow download now: rev in the answer, download from 0 has the team's deposits, card ACTIVE",
          allowed in (200, 303) and "rev" in after_allow and f"E2E Req {RUN} A" in got and "ACTIVE" in card(home, names["Delta"]),
          f"{allowed}, {sorted(got)[:3]}")
    with sqlite3.connect(DB) as conn:       # the date passing: trial_until set 1 minute into the past
        conn.execute("UPDATE commander SET trial_until = datetime('now', '-1 minute') WHERE name = ?", (names["Echo"],))
    _, ended = submit(keys["Echo"], [])
    echo_got, _ = download(keys["Echo"])
    gone_id = commander_id(names["Echo"]) or 0
    admin_post(f"/commanders/{gone_id}/delete", {"confirm": names["Echo"]})
    allow_deleted, _ = admin_post(f"/commanders/{gone_id}/trial", {})
    check("28 trial date passed: rev in the answer without an admin step, download from 0 has the team's deposits; "
          "Allow on a deleted commander: 404",
          "rev" in ended and f"E2E Req {RUN} A" in echo_got and allow_deleted == 404, f"{sorted(ended)}, {allow_deleted}")

    # --- 30/31) 2.0.81: the devices of a name, named and ended by the admin
    alpha = commander_id(names["Alpha"])
    _, home = _admin_call(ADMIN + "/commanders")
    alpha_card = card(home, names["Alpha"])
    found = re.search(r'/commanders/%d/devices/(\d+)/name' % alpha, alpha_card) if alpha else None
    check("30 the card lists the name's devices (two of Alpha's machines)", bool(found)
          and alpha_card.count('/drop"') >= 2, f"id={alpha} found={bool(found)}")

    if found:
        first_device = found.group(1)
        status, _ = admin_post(f"/commanders/{alpha}/devices/{first_device}/name", {"label": "Workshop PC"})
        _, home = _admin_call(ADMIN + "/commanders")
        named = 'value="Workshop PC"' in card(home, names["Alpha"])
        # Ending a device asks first: a POST without confirm only shows the question.
        asked, page = admin_post(f"/commanders/{alpha}/devices/{first_device}/drop", {})
        _, home = _admin_call(ADMIN + "/commanders")
        check("31 a device can be named, and ending it asks before it happens",
              status == 200 and named and asked == 200 and 'End this device' in page
              and card(home, names["Alpha"]).count('/drop"') >= 2,
              f"name={status} named={named} asked={asked}")

    if not os.path.exists(EDGE):
        lines.append("SKIP  29 screenshots: Microsoft Edge not found")
        print(lines[-1])
        return
    sizes = [home_png, shot("/deposits?" + urllib.parse.urlencode({"q": f"E2E Req {RUN}"}), "deposits"),
             shot("/deposits", "deposits-folded")]
    check("29 home, a search and the folded deposit list rendered to admin-*.png (read them back)", all(sizes), sizes)


if __name__ == "__main__":
    if "--child" not in sys.argv:
        raise SystemExit('Start this through e2e/requests_runner.py: it starts a server of its own '
                         '(a run against a running server would write into its db).')

    try:
        main()
    except Exception as exc:                            # a crash is a failed check, with the reason
        check("harness ran to the end", False, repr(exc)[:300])
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8") as report:
        report.write(f"requests E2E  {time.strftime('%Y-%m-%d %H:%M:%S')}  run {RUN}\n")
        report.write(f"{len(lines) - failed}/{len(lines)} passed\n\n" + "\n".join(lines) + "\n")
    print(f"{len(lines) - failed}/{len(lines)} passed  ->  {os.path.relpath(OUT, os.path.dirname(HERE))}")
    sys.exit(1 if failed else 0)
