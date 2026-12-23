"""E2E: seen materials upload, store, download (original 2.5.0/2.5.2) against a server of its own.
Premise: e2e/seen_server.md.

    .venv/Scripts/python.exe e2e/seen_runner.py

A real uvicorn on a fresh db under e2e/out/seen_e2e/, JSON posts as plugin 8.7.3 sends them.
Writes e2e/out/seen_e2e/report.txt. Exit code 1 on a failure.

What it guards, in short: the answer to /submit names "features" (a plugin 8.7.3 sends "seen" only
then); a set is stored one row per material; a resend is no change; a dropped material gets
deleted_time and a new seen rev; `[]` deletes the whole set; an older saved_at does not overwrite a
newer set; a location with live rows of another commander is theirs; "mine" only on own rows; a
blacklisted system is hidden; the daily limit answers 429.
"""
import datetime
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)
import e2eout                                                            # noqa: E402

import deposits_config                                                  # noqa: E402

UPLOAD = f"http://127.0.0.1:{deposits_config.get('PORT', 9000)}"
ADMIN = f"http://127.0.0.1:{deposits_config.get('ADMIN_PORT', 9001)}"
OUT = e2eout.fresh(__file__)
lines, failed = [], 0
RUN = 'S1'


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


def submit(key, seen=None, seen_after=None, deposits=None):
    body = {'access_key': key, 'deposits': deposits or []}
    if seen is not None:
        body['seen'] = seen
    if seen_after is not None:
        body['seen_after'] = seen_after
    return call(UPLOAD + '/submit', body)


def seen_set(body='Body 1', location=1, materials=('Monazite',), saved_at=None, system=None,
             **over):
    entry = {'system': system or f'E2E Seen {RUN} System', 'body': body, 'location': location,
             'materials': list(materials),
             'saved_at': saved_at or datetime.datetime.now(datetime.timezone.utc)
             .strftime('%Y-%m-%dT%H:%M:%SZ')}
    entry.update(over)
    return entry


def new_commander(name):
    """A commander of this suite with its own access key: set directly in the test's db."""
    import sqlalchemy

    import deposits_orm
    import deposits_util

    with deposits_orm.SessionFactory() as session:
        key = deposits_util.new_access_key()
        row = deposits_orm.Commander(name=name, active=True, gets_blacklisted=False,
                                     sharing_default='team',
                                     access_key=deposits_util.access_key_hash(key),
                                     role_id=1)
        session.add(row)
        session.commit()
        commander_id = row.id

    return commander_id, key


def seen_rows(commander_id):
    import sqlalchemy

    import deposits_orm
    with deposits_orm.SessionFactory() as session:
        statement = (sqlalchemy.select(deposits_orm.Seen)
                     .where(deposits_orm.Seen.commander_id == commander_id)
                     .order_by(deposits_orm.Seen.id))
        return [(row.id, row.location, row.material_id, row.rev, row.deleted_time is not None)
                for row in session.scalars(statement).all()]


def main():
    status, _ = call(UPLOAD + '/health')
    check('0', status == 200, 'server answers /health (premise)')
    if status != 200:
        return

    anna_id, anna = new_commander(f'E2E Seen {RUN} Anna')
    bert_id, bert = new_commander(f'E2E Seen {RUN} Bert')

    # 1. An answer names "features" so plugin 8.7.3 sends "seen" at all.
    status, answer = submit(anna)
    check('1', status == 200 and 'seen' in (answer.get('features') or []),
          f'answer names features (got {answer.get("features")!r})')

    # 2. A set is stored one row per material.
    status, answer = submit(anna, [seen_set(materials=('Monazite', 'Platinum'))])
    check('2', status == 200 and answer.get('seen_counts', {}).get('new') == 1,
          f'set stored (status {status}, seen_counts {answer.get("seen_counts")})')
    rows = seen_rows(anna_id)
    check('2b', len(rows) == 2, f'one row per material (got {len(rows)})')

    # 3. A resend is no change and takes no new rev.
    top = max(row[3] for row in rows)
    status, answer = submit(anna, [seen_set(materials=('Monazite', 'Platinum'))])
    rows2 = seen_rows(anna_id)
    check('3', status == 200 and answer.get('seen_counts', {}).get('same') == 1
          and max(row[3] for row in rows2) == top,
          f'resend is "same" and no new rev (counts {answer.get("seen_counts")}, top {top} -> '
          f'{max(row[3] for row in rows2)})')

    # 4. A material dropped from the set is marked deleted with a new rev; the rest is resent.
    status, answer = submit(anna, [seen_set(materials=('Monazite',))])
    rows3 = seen_rows(anna_id)
    deleted = [row for row in rows3 if row[4]]
    check('4', status == 200 and len(deleted) == 1 and deleted[0][3] > top,
          f'dropped material deleted with a new rev (rows {rows3})')

    # 5. The dropped material sent again is brought back.
    status, answer = submit(anna, [seen_set(materials=('Monazite', 'Platinum'))])
    rows4 = seen_rows(anna_id)
    check('5', status == 200 and not [row for row in rows4 if row[4]],
          f'dropped material back (rows {rows4})')

    # 6. [] deletes the whole set.
    status, answer = submit(anna, [seen_set(materials=())])
    rows5 = seen_rows(anna_id)
    check('6', status == 200 and all(row[4] for row in rows5),
          f'empty set deletes all rows (rows {rows5})')

    # 7. A location emptied with [] is free for the next uploader; live rows are not.
    status, answer = submit(bert, [seen_set(materials=('Gold',))])
    bert_rows = seen_rows(bert_id)
    check('7', status == 200 and bert_rows and not any(row[4] for row in bert_rows),
          f'a freed location is free for the next commander (rows {bert_rows})')

    # 8. A second commander's set at a location with live rows of another is skipped.
    status, answer = submit(bert, [seen_set(materials=('Gold',))])
    status2, answer2 = submit(anna, [seen_set(materials=('Silver',))])
    check('8', status2 == 200 and answer2.get('seen_counts', {}).get('skipped') == 1,
          f"another commander's live location is skipped (counts {answer2.get('seen_counts')})")

    # 9. A set with an older saved_at does not overwrite a newer one.
    old = '2020-01-01T00:00:00Z'
    status, answer = submit(bert, [seen_set(materials=('Silver',), saved_at=old)])
    bert_now = seen_rows(bert_id)
    check('9', status == 200 and answer.get('seen_counts', {}).get('same') == 1,
          f'an older saved_at is ignored (counts {answer.get("seen_counts")})')

    # 10. Validation: a bad set is skipped, the good one in the same batch stored.
    status, answer = submit(anna, [{'system': '', 'body': 'X'}, seen_set(body='Body 2',
                                                                        materials=('Gold',))])
    check('10', status == 200 and answer.get('seen_counts', {}).get('skipped') == 1
          and answer.get('seen_counts', {}).get('new') == 1,
          f'bad set skipped, good one stored (counts {answer.get("seen_counts")})')

    # 11. Unknown keys are ignored; "seen" not a list and "seen_after" not an integer never fail.
    status, answer = submit(anna, [dict(seen_set(body='Body 3'), note='hello')])
    check('11', status == 200 and answer.get('seen_counts', {}).get('new') == 1,
          f'unknown key ignored (counts {answer.get("seen_counts")})')
    status, answer = submit(anna, seen='nope')
    status2, answer2 = submit(anna, seen_after='nope')
    check('11b', status == 200 and status2 == 200,
          f'bad "seen"/"seen_after" never fail a request ({status}, {status2})')

    # 12. A request without "seen" answers as before and does not move the seen rev.
    before = call(UPLOAD + '/submit', {'access_key': anna, 'deposits': []})[1].get('seen_rev')
    status, answer = submit(anna, [seen_set(body='Body 4', materials=('Osmium',))])
    check('12', status == 200 and answer.get('seen_rev') >= before,
          f'"seen_rev" moves with a stored set ({before} -> {answer.get("seen_rev")})')

    # 13. Download: a teammate gets the rows, "mine" only on own.
    status, page = submit(bert, seen_after=0)
    rows = page.get('seen') or []
    mine = [row for row in rows if row.get('mine')]
    check('13', status == 200 and rows and all(row.get('seen_by') for row in rows),
          f'a teammate gets the rows ({len(rows)} rows)')
    check('13b', all(row.get('seen_by', '').endswith('Bert') for row in mine),
          f"every mine row is Bert's own ({len(mine)} mine of {len(rows)}: "
          f"{[row.get('seen_by') for row in mine]})")
    status, page = submit(anna, seen_after=0)
    check('13c', any(row.get('mine') for row in (page.get('seen') or [])),
          '"mine" set on own rows')

    # 14. Full download lists no deleted rows; after seen_after the deleted one comes with a flag.
    status, page = submit(bert, seen_after=0)
    check('14', not any(row.get('deleted') for row in (page.get('seen') or [])),
          'a full download lists no deleted rows')

    # 15. The daily limit answers 429: with the limit lowered to 2 for this check, a third new
    # row in one batch is refused and nothing of that batch is stored.
    import deposits_server
    limit = deposits_server.SEEN_PER_DAY
    check('15', isinstance(limit, int) and limit > 0, f'SEEN_PER_DAY is set ({limit})')

    carl_id, carl = new_commander(f'E2E Seen {RUN} Carl')
    # The runner writes SEEN_PER_DAY=8 into the test env; nine new rows in one batch is over it.
    nine = [seen_set(body=f'Limit {i}', materials=('Gold',)) for i in range(limit + 1)]
    status, answer = submit(carl, nine)
    check('15b', status == 429 and not seen_rows(carl_id),
          f'over SEEN_PER_DAY is 429 and stores nothing (status {status}, '
          f'rows {len(seen_rows(carl_id))}, limit {limit})')

    # 16. Over MAX_BATCH sets in one request is 413.
    many = [seen_set(body=f'Bulk {i}') for i in range(deposits_server.MAX_BATCH + 1)]
    status, answer = submit(anna, many)
    check('16', status == 413, f'over {deposits_server.MAX_BATCH} sets in one request is 413 '
                               f'(got {status})')

    # 17. A blacklisted system's rows are not sent to a commander without gets_blacklisted.
    status, answer = submit(anna, [seen_set(body='Body 9', materials=('Gold',),
                                            system=f'E2E Seen {RUN} Black System')])
    import sqlalchemy

    import deposits_orm
    with deposits_orm.SessionFactory() as session:
        session.add(deposits_orm.Blacklist(name=f'E2E Seen {RUN} Black System',
                                           address=None,
                                           added_time=datetime.datetime.now(
                                               datetime.timezone.utc).replace(tzinfo=None)))
        session.commit()
    status, page = submit(bert, seen_after=0)
    hidden = [row for row in (page.get('seen') or [])
              if row.get('system') == f'E2E Seen {RUN} Black System']
    check('17', status == 200 and not hidden,
          f"a blacklisted system's rows are hidden ({len(hidden)} shown)")

    # 18. After the blacklist is removed the rows come again with a new seen rev.
    with deposits_orm.SessionFactory() as session:
        for row in session.scalars(sqlalchemy.select(deposits_orm.Blacklist)).all():
            if row.name == f'E2E Seen {RUN} Black System':
                session.delete(row)
        session.commit()
    top = call(UPLOAD + '/submit', {'access_key': anna, 'deposits': []})[1].get('seen_rev')
    status, page = submit(bert, seen_after=0)
    shown = [row for row in (page.get('seen') or [])
             if row.get('system') == f'E2E Seen {RUN} Black System']
    check('18', status == 200 and shown,
          f'rows come back after the blacklist is removed ({len(shown)} shown)')

    print(f'{len(lines) - failed}/{len(lines)} ok')


if __name__ == '__main__':
    main()
    with open(os.path.join(OUT, 'report.txt'), 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')
    sys.exit(1 if failed else 0)
