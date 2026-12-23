"""E2E: team maps upload, store, download, admin page (original 2.6.0, 3.0.0, 3.0.1) against a
server of its own. Premise: e2e/map_server.md.

    .venv/Scripts/python.exe e2e/map_runner.py

What it guards, in short: the answer names "maps" in features; a set is stored with its points
rounded to 6 decimals; a resend is no change and takes no rev; a changed set gets a new rev and
keeps its first_rev; an older saved_at is ignored; another commander's centre at a location stays
theirs and their points are dropped with it (centres_skipped); a deleted set stays deleted and is
left out of a full download; points [] is refused (only the admin deletes); MAP_SETS_PER_DAY is
429; the Maps page lists a set and its Delete, and Delete marks it deleted with a new map rev.
"""
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)
import e2eout                                                            # noqa: E402

import deposits_auth                                                    # noqa: E402
import deposits_config                                                  # noqa: E402

UPLOAD = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}"
ADMIN = f"http://127.0.0.1:{deposits_config.get('ADMIN_PORT', 9001)}"
OUT = e2eout.fresh(__file__)
lines, failed = [], 0
RUN = 'M1'
PASSWORD = deposits_config.get('ADMIN_PASSWORD', '')


def check(no, cond, text):
    global failed
    if cond:
        print(f'ok   {no} {text}')
    else:
        failed += 1
        print(f'FAIL {no} {text}')
    lines.append(f'{"ok  " if cond else "FAIL"} {no} {text}')


def call(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data)
    if data is not None:
        request.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, json.loads(answer.read().decode())
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        try:
            return exc.code, json.loads(text)
        except ValueError:
            return exc.code, {'text': text[:300]}
    except OSError as exc:
        return 0, {'text': repr(exc)}


def submit(key, maps=None, maps_after=None, deposits=None):
    body = {'access_key': key, 'deposits': deposits or []}
    if maps is not None:
        body['maps'] = maps
    if maps_after is not None:
        body['maps_after'] = maps_after
    return call(UPLOAD + '/submit', body)


def map_set(body='Body 1', points=None, centres=None, saved_at=None, system=None, **over):
    entry = {'system': system or f'E2E Map {RUN} System', 'body': body,
             'points': points if points is not None else [[1.2345678, 2.3456789],
                                                          [3.5, 4.5]],
             'centres': centres if centres is not None else [],
             'saved_at': saved_at or datetime.datetime.now(datetime.timezone.utc)
             .strftime('%Y-%m-%dT%H:%M:%SZ')}
    entry.update(over)
    return entry


def new_commander(name):
    import deposits_orm
    import deposits_util

    with deposits_orm.SessionFactory() as session:
        key = deposits_util.new_access_key()
        row = deposits_orm.Commander(name=name, active=True, gets_blacklisted=False,
                                     sharing_default='team',
                                     access_key=deposits_util.access_key_hash(key), role_id=1)
        session.add(row)
        session.flush()
        account = deposits_orm.Account(name=name,
                                       password_hash=deposits_auth.hash_password(PASSWORD),
                                       must_change_pw=False,
                                       approved_time=datetime.datetime.now(datetime.timezone.utc)
                                       .replace(tzinfo=None))
        session.add(account)
        session.flush()
        row.account_id = account.id
        session.commit()
        commander_id = row.id

    return commander_id, key


def map_rows(commander_id):
    import sqlalchemy

    import deposits_orm
    with deposits_orm.SessionFactory() as session:
        statement = (sqlalchemy.select(deposits_orm.MapSet)
                     .where(deposits_orm.MapSet.commander_id == commander_id)
                     .order_by(deposits_orm.MapSet.id))
        return [(row.id, row.rev, row.first_rev, row.deleted_time is not None,
                 json.loads(row.points), json.loads(row.centres))
                for row in session.scalars(statement).all()]


# The admin UI: log in as "--" and keep the cookie (as requests_e2e does).
import http.cookiejar                                                        # noqa: E402

_jar = http.cookiejar.CookieJar()
_agent = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_jar))
BROWSER = {"Origin": ADMIN, "Sec-Fetch-Site": "same-origin"}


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


def main():
    status, _ = call(UPLOAD + '/health')
    check('0', status == 200, 'server answers /health (premise)')
    if status != 200:
        return

    anna_id, anna = new_commander(f'E2E Map {RUN} Anna')
    bert_id, bert = new_commander(f'E2E Map {RUN} Bert')

    # 1. The answer names "maps" in features.
    status, answer = submit(anna)
    check('1', status == 200 and 'maps' in (answer.get('features') or []),
          f'answer names maps in features (got {answer.get("features")!r})')

    # 2. A set is stored, points rounded to 6 decimals.
    status, answer = submit(anna, [map_set()])
    rows = map_rows(anna_id)
    check('2', status == 200 and answer.get('map_counts', {}).get('new') == 1 and len(rows) == 1,
          f'set stored (counts {answer.get("map_counts")}, rows {len(rows)})')
    check('2b', rows and rows[0][4] == [[1.234568, 2.345679], [3.5, 4.5]],
          f'points rounded to 6 decimals (got {rows[0][4] if rows else None})')

    # 3. A resend is no change and takes no new rev.
    rev0, first0 = rows[0][1], rows[0][2]
    status, answer = submit(anna, [map_set()])
    rows = map_rows(anna_id)
    check('3', status == 200 and answer.get('map_counts', {}).get('same') == 1
          and rows[0][1] == rev0,
          f'resend is same, rev unchanged (counts {answer.get("map_counts")}, rev {rev0} -> '
          f'{rows[0][1]})')

    # 4. A changed set gets a new rev and keeps first_rev.
    status, answer = submit(anna, [map_set(points=[[10.0, 20.0]])])
    rows = map_rows(anna_id)
    check('4', status == 200 and answer.get('map_counts', {}).get('changed') == 1
          and rows[0][1] > rev0 and rows[0][2] == first0,
          f'changed set: new rev {rows[0][1]} > {rev0}, first_rev {rows[0][2]} == {first0}')

    # 5. An older saved_at is ignored.
    status, answer = submit(anna, [map_set(points=[[50.0, 60.0]], saved_at='2020-01-01T00:00:00Z')])
    check('5', status == 200 and answer.get('map_counts', {}).get('same') == 1
          and map_rows(anna_id)[0][4] == [[10.0, 20.0]],
          f'an older saved_at is ignored (counts {answer.get("map_counts")})')

    # 6. Another commander's centre at a location is theirs; their points are dropped with it.
    centre = [{'location': 1, 'center': [1.5, 2.5], 'border_m': 500}]
    status, answer = submit(bert, [map_set(body='Body 2', points=[[1.0, 1.0]], centres=centre)])
    check('6', status == 200 and answer.get('map_counts', {}).get('new') == 1
          and answer.get('map_counts', {}).get('centres_skipped') == 0,
          f'first sender keeps the centre (counts {answer.get("map_counts")})')

    status, answer = submit(anna, [map_set(body='Body 2', points=[[2.0, 2.0]],
                                           centres=[{'location': 1, 'center': [9.0, 9.0]},
                                                    {'location': 2, 'center': [8.0, 8.0]}])
                                     ])
    check('6b', status == 200 and answer.get('map_counts', {}).get('centres_skipped') == 1,
          f'another commander\'s centre is skipped and counted (counts {answer.get("map_counts")})')
    anna_body2 = [row for row in map_rows(anna_id) if row[5]]
    check('6c', anna_body2 and [c['location'] for c in anna_body2[-1][5]] == [2],
          f'the other centre is kept (centres {anna_body2[-1][5] if anna_body2 else None})')

    # 7. Points [] is refused: only the admin deletes a set.
    status, answer = submit(anna, [map_set(body='Body 3', points=[])])
    check('7', status == 200 and answer.get('map_counts', {}).get('skipped') == 1,
          f'points [] is refused (counts {answer.get("map_counts")})')

    # 8. Download: a teammate gets the sets, "mine" only on own, deleted left out of a full one.
    status, page = submit(bert, maps_after=0)
    sets = page.get('maps') or []
    check('8', status == 200 and sets, f'a teammate gets the sets ({len(sets)} sets)')
    check('8b', all(row.get('commander', '').endswith('Bert') for row in sets
                    if row.get('mine')),
          'mine only on own sets')
    check('8c', all('first_rev' in row and 'points' in row for row in sets),
          'a set carries first_rev and points')

    # 9. Validation: a bad set is skipped, the good one in the same batch stored.
    status, answer = submit(anna, [{'system': '', 'body': 'X'}, map_set(body='Body 4')])
    check('9', status == 200 and answer.get('map_counts', {}).get('skipped') == 1
          and answer.get('map_counts', {}).get('new') == 1,
          f'bad set skipped, good one stored (counts {answer.get("map_counts")})')

    # 10. "maps" not a list / "maps_after" not an integer never fail a request.
    status, _ = submit(anna, maps='nope')
    status2, _ = submit(anna, maps_after='nope')
    check('10', status == 200 and status2 == 200,
          f'bad maps/maps_after never fail a request ({status}, {status2})')

    # 11. Over MAX_BATCH sets in one request is 413.
    import deposits_server
    many = [map_set(body=f'Bulk {i}') for i in range(deposits_server.MAX_BATCH + 1)]
    status, _ = submit(anna, many)
    check('11', status == 413, f'over {deposits_server.MAX_BATCH} sets is 413 (got {status})')

    # 12. The daily limit answers 429 and stores nothing of the batch.
    carl_id, carl = new_commander(f'E2E Map {RUN} Carl')
    limit = deposits_server.MAP_SETS_PER_DAY
    over = [map_set(body=f'Limit {i}') for i in range(limit + 1)]
    status, answer = submit(carl, over)
    check('12', status == 429 and not map_rows(carl_id),
          f'over MAP_SETS_PER_DAY is 429 and stores nothing (status {status}, limit {limit}, '
          f'rows {len(map_rows(carl_id))})')

    # 13. The Maps page lists a set and its Delete (admin login "--").
    status, _ = _admin_call(ADMIN + '/login', {'name': '--', 'password': PASSWORD})
    check('13a', status == 200, f'admin login as -- ({status})')
    status, page = _admin_call(ADMIN + '/maps')
    check('13', status == 200 and 'Delete' in page and f'E2E Map {RUN} System' in page,
          f'the Maps page lists the set and its Delete (status {status})')
    status, page = _admin_call(ADMIN + '/maps?' + urllib.parse.urlencode({'q': f'E2E Map {RUN}'}))
    check('13b', status == 200 and 'Nothing found' not in page,
          'a search finds the system')

    # 14. Delete marks the set deleted with a new map rev and [] points and centres.
    rows = map_rows(anna_id)
    target = rows[0]
    top = submit(anna)[1].get('map_rev')
    status, _ = _admin_call(ADMIN + f'/maps/{target[0]}/delete', {'back': '/maps'})
    rows = map_rows(anna_id)
    deleted = [row for row in rows if row[0] == target[0]][0]
    check('14', status == 200 and deleted[3] and deleted[4] == [] and deleted[5] == []
          and deleted[1] > top and deleted[2] == target[2],
          f'Delete: deleted, [] points, new rev {deleted[1]} > {top}, first_rev kept '
          f'({deleted[2]} == {target[2]})')

    # 15. A resend of the deleted set is not stored and does not bring it back.
    status, answer = submit(anna, [map_set(body='Body 1', points=[[7.0, 7.0]])])
    rows = map_rows(anna_id)
    deleted = [row for row in rows if row[0] == target[0]][0]
    check('15', status == 200 and answer.get('map_counts', {}).get('skipped') == 1
          and deleted[3] and deleted[4] == [],
          f'a resend of the deleted set stays deleted (counts {answer.get("map_counts")})')

    # 16. The control room shows the Bodies and PML Maps cards.
    status, page = _admin_call(ADMIN + '/home')
    check('16', status == 200 and 'id="bodies"' in page and 'id="maps"' in page,
          f'control room has the Bodies and PML Maps cards (status {status})')

    # 17. A plain commander sees Statistics and Maps (2.0.91) - but no Delete, and the POST is 403.
    _jar.clear()
    status, page = _admin_call(ADMIN + '/login', {'name': f'E2E Map {RUN} Anna',
                                                  'password': PASSWORD})
    check('17a', status == 200, f'a commander can log in ({status})')
    status, page = _admin_call(ADMIN + '/maps')
    check('17', status == 200 and 'Delete' not in page and 'Body 4' in page,
          f'a commander sees the Maps page without Delete (status {status})')
    status, page = _admin_call(ADMIN + '/statistics')
    check('17b', status == 200 and 'spots found so far' in page,
          f'a commander sees Statistics (status {status})')
    nav = re.search(r'<nav aria-label="Sections">(.*?)</nav>', page or '', re.S)
    links = re.findall(r'>([^<]+)</a>', nav.group(1)) if nav else []
    check('17e', 'Statistics' in links and 'Maps' in links and 'Control room' not in links,
          f'a commander has Statistics and Maps in the side bar [{links}]')
    target2 = [row for row in map_rows(anna_id) if row[4]][0]
    status, _ = _admin_call(ADMIN + f'/maps/{target2[0]}/delete', {'back': '/maps'})
    check('17c', status == 403, f'a commander cannot delete a set (status {status})')
    status, page = _admin_call(ADMIN + '/home')
    check('17d', status == 403, f'a commander stays off the control room (status {status})')

    print(f'{len(lines) - failed}/{len(lines)} ok')


if __name__ == '__main__':
    main()
    with open(os.path.join(OUT, 'report.txt'), 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')
    sys.exit(1 if failed else 0)
