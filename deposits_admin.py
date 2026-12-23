"""Admin web UI: commanders and keys, status, backups, find and delete deposits.

Runs in the server process (deposits_server lifespan) on ADMIN_HOST:ADMIN_PORT,
default 127.0.0.1:9001, only when ADMIN_PASSWORD (12+ characters) is set. Login and sessions:
deposits_login. Plain http: 127.0.0.1, a LAN address or an SSH tunnel; on the internet only behind
an https proxy named in ADMIN_PROXY, with ADMIN_TOTP.
"""
import asyncio
import base64
import collections
import contextvars
import bisect
import datetime
import hashlib
import html
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import threading
import unicodedata
import urllib.parse

import fastapi
import fastapi.responses
import sqlalchemy
import sqlalchemy as sa
import sqlalchemy.orm
import uvicorn

import deposits_config
import deposits_auth
import deposits_discord
import deposits_login
import deposits_migration
import deposits_grounds
import deposits_orm
import deposits_sharing
import deposits_stats
import deposits_update
import deposits_util

# Read by install.sh / install.bat.
PASSWORD = deposits_login.PASSWORD
HOST = deposits_config.get('ADMIN_HOST', '127.0.0.1')
PORT = deposits_config.get('ADMIN_PORT', 9001)

# What commanders enter as Server URL; shown behind a key link.
TEAM_URL = deposits_config.get('TEAM_URL', '')

# Bytes of a form; the longest is a commander name.
MAX_FORM = 16 * 1024

# Deposits on the Deposits page, newest uploads first; then grouped by system.
LIST_MAX = 2000

# As deposits_server.MAX_NAME.
MAX_NAME = 64

# As deposits_server.MAX_ADDRESS.
MAX_ADDRESS = 2 ** 62

# Rig count -> medal, more than the last: the last. As the plugin's rs_core/medal (4, 5, 6-7) with
# its colours (rs_core/palette) in STYLE.
MEDALS = {4: 'bronze', 5: 'silver', 6: 'gold'}

# Choices for "Team download" when adding a commander, d.
TRIAL_DAYS = (3, 7, 14, 30, 90)

# Statistics page (2.0.88, from the original 2.4.0): materials with fewer spots get no bar,
# shares of 4 spots say nothing.
BAR_MIN = 5

# Statistics page: what the parts of a bar stand for, by rig count - 1.
RIG_PARTS = ('1 rig', '2 rigs', '3 rigs', '4 rigs, bronze', '5 rigs, silver', '6+ rigs, gold')

# Ranges of the chart on the control room: (bars, width of one; None: calendar months, text).
SPOT_SPANS = {'12m': (12, None, '12 months'),
              '6m': (26, datetime.timedelta(days=7), '6 months'),
              '3m': (13, datetime.timedelta(days=7), '3 months'),
              '1m': (30, datetime.timedelta(days=1), '30 days'),
              '1d': (24, datetime.timedelta(hours=1), '24 hours')}

logger = logging.getLogger('deposits_server')
app = fastapi.FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# Who sends the request, set by guard: '' main login, else the commander's name.
_admin = contextvars.ContextVar('admin')

# The CSRF token of the request's session, for the views that print it into a form (read-only).
_CSRF = contextvars.ContextVar('csrf', default='')
# The open db session of the Deposits page: its rows read their own shares while it builds
# the table (read-only, one request).
_SHARE_SESSION = contextvars.ContextVar('share_session', default=None)
# Which deposits are the spotter's own, and what may be shared with (_mine_of, above).
_SHARE_MINE = contextvars.ContextVar('share_mine', default=None)
_SHARE_GROUPS = contextvars.ContextVar('share_groups', default=None)
_SHARE_OTHERS = contextvars.ContextVar('share_others', default=None)
# The table's sort of this request: key ('material', 'location', ...), 'asc'/'desc', and the
# search to keep in the heading links (read-only, one request).
_SORT = contextvars.ContextVar('spot_sort', default='')
_DIR = contextvars.ContextVar('spot_dir', default='asc')
_SORT_PARAMS = contextvars.ContextVar('spot_sort_params', default=None)

# One database upload at a time: each may take MAX_FILE in /tmp (memory on some systems) and on disk.
_upload_slot = asyncio.Lock()

# Copy button of _copy. execCommand: navigator.clipboard is missing on plain http (LAN address).
COPY_JS = """
document.currentScript.previousElementSibling.querySelector('.copy').addEventListener('click',
  event => {
    getSelection().selectAllChildren(event.target.previousElementSibling);
    if (document.execCommand('copy')) event.target.textContent = 'Copied';
  });
"""

# Key link: a browser uses it up on opening; the preview of a chat runs no script and does not.


def _script_hash(script):
    """CSP source of an inline script."""
    return f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'"


# Referrer-Policy: no-referrer makes browsers send Origin: null on POST.
HEADERS = {
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
    # img-src 'self': the tab icon is an image, and default-src 'none' alone kept the browser
    # from showing it (2.0.52). 'self' only: no picture from anywhere else.
    'Content-Security-Policy': ("default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                                f"script-src {_script_hash(COPY_JS)}; "
                                "form-action 'self'; frame-ancestors 'none'"),
}

STYLE = """
:root { color-scheme: dark; --bg: #0e1114; --panel: #161b21; --side: #12161b;
  --line: #232a33; --edge: #3a4654;
  --text: #e8e6e1; --soft: #c9ced6; --dim: #8c96a3; --accent: #f0a43a; --ok: #7fd9a0;
  --okbg: #1e3a2a; --warnbg: #3e2a1a; --bad: #ff8a7a; --badedge: #6b2f28;
  --mono: Consolas, "Cascadia Mono", monospace; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.45 "Segoe UI", system-ui, sans-serif; }
a { color: var(--accent); } a:hover { color: #ffc777; }
.shell { display: flex; flex-wrap: wrap; min-height: 100vh; }
.side { flex: 0 0 200px; max-width: 100%; background: var(--side);
  border-right: 1px solid var(--line); padding: 24px 16px;
  display: flex; flex-direction: column; gap: 24px;
  /* The side bar keeps its own strip and scrolls on its own: "Log out" and the links are
     reachable on a long page without scrolling to its end (2.0.73). No sticky here - the strip
     is as tall as the page, its background has to reach the bottom. */
  max-height: 100vh; overflow-y: auto; }
.brand { display: flex; align-items: center; gap: 10px; } .brand b { letter-spacing: .08em; }
.brand span { display: block; font: 11px var(--mono); color: var(--dim); }
nav { display: flex; flex-direction: column; gap: 4px; }
nav a { display: flex; align-items: center; min-height: 40px; padding: 0 12px;
  color: var(--soft); text-decoration: none; }
nav a:hover { color: var(--text); background: var(--panel); }
nav a.on { background: var(--accent); color: var(--bg); font-weight: 600; }
main { flex: 999 1 560px; min-width: 0; padding: 24px 32px;
  display: flex; flex-direction: column; gap: 24px; }
h1, h2 { margin: 0; letter-spacing: .08em; text-transform: uppercase; }
h1 { font-size: 20px; } h2 { font-size: 16px; }
section { display: flex; flex-direction: column; gap: 12px; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.bar form { margin-left: auto; }
.banner { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 10px 16px;
  border: 1px solid var(--edge); background: var(--panel); }
.lamp { width: 10px; height: 10px; border-radius: 50%; background: #5bc17f; }
.lamp.warn { background: var(--accent); } .lamp.off { background: var(--dim); }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }
.card { background: var(--panel); border: 1px solid var(--line); padding: 16px;
  display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.stat { border-top: 3px solid var(--edge); } .stat:first-child { border-top-color: var(--accent); }
.label { font-size: 12px; letter-spacing: .12em; text-transform: uppercase; color: var(--dim); }
.big { font: 600 32px/1.1 var(--mono); } .mono, code { font-family: var(--mono); }
.dim { color: var(--dim); }
.who { margin: 10px 0 0; font-size: 12px; line-height: 1.5; }
.who b { display: inline; }
.note { padding: 10px 16px; border: 1px solid var(--okbg); background: #16241c;
  color: var(--ok); font-weight: 600; }
.box { background: var(--panel); border: 1px solid var(--line); padding: 16px;
  display: flex; flex-direction: column; gap: 10px; }
.box label { display: flex; flex-direction: column; gap: 4px; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line);
  vertical-align: middle; }
th { font-size: 12px; letter-spacing: .1em; text-transform: uppercase; color: var(--dim); }
.bad { color: var(--bad); font-weight: 600; } .warn { color: var(--accent); font-weight: 600; }
.clip { overflow-wrap: anywhere; }
.crew { grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); }
.crew .head { display: flex; align-items: center; gap: 8px; }
.crew .head b { font-size: 16px; overflow-wrap: anywhere; }
.badge { margin-left: auto; font-size: 11px; font-weight: 600; padding: 2px 8px;
  letter-spacing: .06em; background: var(--okbg); color: var(--ok); }
.badge.off { background: var(--warnbg); color: var(--accent); }
.badge.trial { background: #1d3340; color: #7fc8e0; }
/* "new" beside a find (2.0.77): a small picture, so it reads at a glance and can be replaced
   without touching the code; it sits in the material cell, vertically centred. */
img.new { vertical-align: middle; margin-left: 4px; border: 0; image-rendering: pixelated; }
/* what the body itself says (2.0.78): the ground from its type and volcanism, and the
   materials the mining sheet measured for that ground - folded, so a long list stays short */
.body .ground { font-weight: 600; color: var(--soft); }
.yield { font-size: 13px; line-height: 1.6; }
.yield .row { display: flex; flex-wrap: wrap; gap: 4px 14px; }
.yield b { font-family: var(--mono); }
tr.new td { background: #16241c; }
.acts { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; } .acts form { margin: 0; }
/* 2.0.81: the devices of a commander on its card */
.devices { margin: 6px 0 10px; font-size: 12.5px; }
.devices ul { list-style: none; margin: 0; padding: 0; }
.devices li { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 3px 0;
  border-top: 1px solid var(--line); }
.devices li:first-child { border-top: 0; }
.devices input { min-height: 30px; width: 120px; font-size: 12.5px; }
.devices button { min-height: 30px; padding: 0 8px; font-size: 12px; }
button { font: 500 13px "Segoe UI", system-ui, sans-serif; min-height: 36px; padding: 0 12px;
  cursor: pointer; background: var(--bg); color: var(--soft); border: 1px solid var(--edge); }
button:hover { border-color: var(--soft); color: var(--text); }
button.primary { background: var(--accent); color: var(--bg); border-color: var(--accent);
  font-weight: 600; }
input[type=file] { padding: 6px 10px; }
.inline { display: inline; }
button.link { padding: 0; border: 0; background: none; color: var(--accent); font: inherit;
  text-decoration: underline; }
button.ghost { color: var(--accent); border-color: var(--accent); }
button.danger { color: var(--bad); border-color: var(--badedge); }
input, select { font: 14px "Segoe UI", system-ui, sans-serif; min-height: 36px; padding: 0 10px;
  background: var(--bg); color: var(--text); border: 1px solid var(--edge); max-width: 100%; }
input:focus, select:focus, button:focus-visible, summary:focus-visible {
  outline: 2px solid var(--accent); outline-offset: 1px; }
details.del summary { list-style: none; display: inline-flex; align-items: center;
  min-height: 36px; padding: 0 12px;
  color: var(--bad); border: 1px solid var(--badedge); cursor: pointer; }
details.del summary::-webkit-details-marker { display: none; }
details.del[open] { flex-basis: 100%; }
details.del form { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
details.del form p { flex-basis: 100%; }
.panel { background: var(--panel); border: 1px solid var(--line); }
.sys summary { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px;
  padding: 10px 16px; cursor: pointer;
  border-top: 1px solid var(--line); list-style: none; }
.sys:first-child summary { border-top: 0; }
.sys summary::-webkit-details-marker { display: none; }
.medal { display: inline-block; width: 20px; height: 20px; border-radius: 50%; text-align: center;
  font: 700 12px/20px var(--mono); color: var(--bg); }
.medal.gold { background: #f5c542; } .medal.silver { background: #c4ccd6; }
.medal.bronze { background: #cd7f32; }
b.gold { color: #f5c542; } b.silver { color: #c4ccd6; } b.bronze { color: #cd7f32; }
.sys summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--dim); }
.sys[open] summary { border-left: 3px solid var(--accent); }
.sys[open] summary::before { content: "\\25BE"; color: var(--accent); }
.sys summary > b { flex: 0 0 240px; overflow-wrap: anywhere; }
/* No medal: its 20px and the gap stay free. */
.sys summary > b + .mono { margin-left: 32px; }
.scroll { padding: 0 16px 12px 36px; }
/* No sideways scrolling (2.0.66): the table takes the width it has and long cells wrap. The
   columns still keep their share, so a body's name is as wide as it was. */
.spots { table-layout: fixed; font-size: 13px; }
.spots td, .spots th { overflow-wrap: anywhere; }
.spots th, .spots td { padding-right: 10px; }
.spots button { white-space: nowrap; }
/* A fold inside a fold: the body of a system. */
.body summary { display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px;
  padding: 8px 16px 8px 4px; cursor: pointer; list-style: none;
  border-top: 1px dashed var(--line); }
.body summary::-webkit-details-marker { display: none; }
.body summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--dim); }
.body[open] summary::before { content: "\\25BE"; color: var(--accent); }
.body summary > b { flex: 0 0 200px; overflow-wrap: anywhere; }
.body .scroll { padding-left: 20px; }
/* Sharing in the table (2.0.73): one short line, the choice in a fold - so the row keeps its
   height however many groups and commanders the server has. */
td .shares { display: block; }
.share summary { cursor: pointer; color: var(--accent); font-size: 12px; list-style: none; }
.share summary::-webkit-details-marker { display: none; }
.share summary::before { content: "\\25B8 "; font-family: var(--mono); }
.share[open] summary::before { content: "\\25BE "; }
.share-box { display: flex; flex-direction: column; gap: 6px; margin-top: 6px; padding: 8px 10px;
  border: 1px solid var(--edge); background: var(--bg); }
.share-box form { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.share-box select { min-height: 30px; padding: 0 6px; max-width: 100%; }
.share-box .inline { display: flex; }
.share-box button { min-height: 28px; }
/* Sortable column heads (server side, ?sort=...&dir=...). */
.spots th a { color: inherit; text-decoration: none; }
.spots th a:hover { color: var(--accent); }
.spots th .arrow { color: var(--accent); }
table { border-collapse: collapse; width: 100%; }
th, td { padding: 6px 12px 6px 0; text-align: left; border-bottom: 1px solid var(--line); }
th { font-size: 11px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase;
  color: var(--dim); }
tr.dim td { color: var(--dim); } td form { margin: 0; }
.key code { display: block; padding: 12px 16px; background: var(--panel);
  border: 1px solid var(--accent); font-size: 15px; overflow-wrap: anywhere; }
.copy { margin-top: 8px; }
.box { display: flex; flex-direction: column; gap: 16px; padding: 20px 24px;
  background: var(--panel); border: 1px solid var(--line); }
.box.hot { border-color: var(--accent); } .box > button { align-self: flex-start; }
.box .key { display: flex; flex-wrap: wrap; gap: 8px; } .box .copy { margin: 0; }
.box .key code { flex: 1 1 300px; min-width: 0; padding: 8px 12px; background: var(--bg); }
.box label > b, legend { display: block; margin-bottom: 6px; font-weight: 600; }
.box input[name=name] { width: 340px; }
.choice { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px;
  margin: 0; padding: 0; border: 0; }
.choice label { display: grid; grid-template-columns: 20px 1fr; gap: 0 10px; padding: 12px 14px;
  border: 1px solid var(--edge); background: var(--bg); cursor: pointer; }
.choice label:has(> input:checked) { border-color: var(--accent); }
.choice label:not(:has(> input:checked)) select { visibility: hidden; }
.choice input { min-height: 0; margin: 3px 0 0; align-self: start; accent-color: var(--accent); }
.choice span { grid-column: 2; color: var(--dim); }
.choice select { min-height: 30px; padding: 0 6px; }
.once { padding: 12px 16px; border: 1px solid var(--accent); background: var(--warnbg);
  color: var(--accent); font-size: 16px; font-weight: 600; }
p { margin: 0; }
.login { max-width: 360px; margin: 12vh auto; padding: 24px; }
.login.wide { max-width: 520px; margin-top: 4vh; display: block; }
.login.wide > * { margin-bottom: 16px; } .qr svg { display: block; max-width: 100%; }
.filter { display: flex; gap: 8px; margin: 0 0 16px; }
.filter a { padding: 6px 12px; border: 1px solid var(--edge); color: var(--soft);
  text-decoration: none; }
.filter a.on { background: var(--accent); border-color: var(--accent); color: #14181d; }
.more summary { cursor: pointer; color: var(--accent); padding: 8px 0; }
.more > * { margin-bottom: 12px; } .more input { width: 100%; }
.login > p { margin-top: 12px; } .login form { display: flex; flex-direction: column; gap: 8px; }
/* The maintenance page's details (2.0.73): what the page shows, one line per key. */
.facts { display: grid; grid-template-columns: 110px 1fr; gap: 4px 12px; margin: 0; }
.facts dt { color: var(--dim); } .facts dd { margin: 0; }
/* Log out sits right below the last link, not at the end of the page (2.0.73). */
.side .out { margin: 4px 0 0; padding: 0 12px; }
.side .out button { width: 100%; justify-content: flex-start; min-height: 40px; padding: 0;
  background: none; border: 0; color: var(--soft); font: inherit; text-align: left;
  cursor: pointer; }
.side .out button:hover { color: var(--accent); background: var(--panel); }
.side .up { display: inline-flex; align-items: center; gap: 6px; min-height: 32px;
  color: var(--dim); text-decoration: none; font-size: 13px; }
.side .up:hover { color: var(--accent); }

/* Statistics page and the chart on the control room (2.0.88, from the original 2.3.0/2.4.0). */
.filter { display: flex; gap: 8px; margin: 0 0 16px; }
.filter a { padding: 6px 12px; border: 1px solid var(--edge); color: var(--soft);
  text-decoration: none; }
.filter a.on { background: var(--accent); border-color: var(--accent); color: #14181d; }
.bar .filter { margin: 0 0 0 auto; }
/* Reversed: a chart wider than the window opens at its newest bar. */
.chart { display: flex; flex-direction: row-reverse; overflow-x: auto; padding: 40px 16px 8px; }
.plot { position: relative; flex: 1 0 auto; display: flex; height: 160px; margin-bottom: 28px;
  border-bottom: 1px solid var(--edge); }
.plot.many { min-width: 900px; }
.col { position: relative; flex: 1 1 0; display: flex; align-items: flex-end; padding: 0 1px; }
.col b { flex: 1; max-width: 48px; margin: 0 auto; min-height: 2px; background: var(--accent);
  border-radius: 3px 3px 0 0; }
.col:hover b { background: #ffc777; }
.col span { position: absolute; left: 50%; transform: translate(-50%, -3px);
  font: 600 13px/1 "Segoe UI", system-ui, sans-serif; }
.col small { position: absolute; top: calc(100% + 8px); left: 50%; transform: translateX(-50%);
  font: 11px/1 var(--mono); color: var(--dim); white-space: nowrap; }
.col:hover::after { content: attr(data-tip); position: absolute; z-index: 1;
  bottom: calc(100% + 8px); left: 0; padding: 4px 8px; background: var(--bg);
  border: 1px solid var(--edge); font-size: 12px; white-space: nowrap; pointer-events: none; }
.col.late::after { left: auto; right: 0; }
.fod { padding: 1px 8px; background: var(--accent); color: #14181d; font-weight: 700;
  letter-spacing: 0; }
.stat.day { border-color: var(--accent); } .day b { font-size: 22px; line-height: 1.2; }
.alarm { border: 2px solid var(--bad); } .alarm form { margin-left: auto; }
.alarm .lamp { background: var(--bad); border-radius: 0; }
.folded > summary { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline;
  padding: 12px 16px; cursor: pointer; list-style: none; }
.folded > summary::-webkit-details-marker { display: none; }
.folded > summary::before { content: "\\25B8"; font-family: var(--mono); color: var(--accent); }
.folded[open] > summary::before { content: "\\25BE"; }
.folded > div { display: grid; gap: 12px; justify-items: start; padding: 0 16px 16px;
  overflow-x: auto; }
.finds { list-style: none; margin: 0; padding: 4px 16px; }
.finds li { display: flex; flex-wrap: wrap; gap: 2px 16px; padding: 9px 0;
  border-top: 1px solid var(--line); overflow-wrap: anywhere; } .finds li:first-child { border: 0; }
.finds li > :first-child { flex: 2 1 250px; } .finds li > :nth-child(2) { flex: 2 1 220px; }
.finds li > :nth-child(3) { flex: 0 0 120px; } .finds li > :last-child { flex: 0 0 84px; }
/* 1 to 3 rigs: steps of one blue. 4, 5, 6 and more: bronze, silver, gold. */
.r1 { background: #31588f; color: #fff; } .r2 { background: #4a8ad0; color: var(--bg); }
.r3 { background: #8abff5; color: var(--bg); } .r4 { background: #d9722c; color: var(--bg); }
.r5 { background: #f4f4f2; color: var(--bg); } .r6 { background: #ffc61a; color: var(--bg); }
.dot { display: inline-block; width: 12px; height: 12px; margin-right: 8px; border-radius: 50%; }
.stats { gap: 24px; padding: 24px; font-size: 15px; }
.heads { display: flex; flex-wrap: wrap; gap: 12px 48px; } .heads p { display: grid; }
.heads b { font: 600 32px/1.1 var(--mono); }
.rigkey { display: flex; flex-wrap: wrap; gap: 6px 20px; color: var(--soft); font-size: 14px; }
.share { display: grid; gap: 10px; list-style: none; margin: 0; padding: 0; }
.share li { display: grid; grid-template-columns: 170px 48px minmax(0, 1fr); gap: 12px;
  align-items: center; }
.share li > b { text-align: right; } .parts { display: flex; gap: 2px; height: 28px; }
.parts i { position: relative; min-width: 24px; display: grid; place-items: center;
  font: 600 14px/1 "Segoe UI", system-ui, sans-serif; border-radius: 3px; }
.parts i:hover::after { content: attr(data-tip); position: absolute; z-index: 1;
  bottom: calc(100% + 6px); left: 0; padding: 4px 8px; background: var(--bg); color: var(--text);
  border: 1px solid var(--edge); font-size: 12px; white-space: nowrap; pointer-events: none; }
.parts i:nth-last-child(-n+2):not(:first-child):hover::after { left: auto; right: 0; }
@media (max-width: 600px) {
  main { padding: 24px 16px; } .stats { padding: 16px; } .heads { gap: 12px 28px; }
  .col small { display: none; } .many .col small,
  .col:nth-last-child(4n+1) small { display: block; }
  .share li { grid-template-columns: minmax(0, 1fr) auto; } .parts { grid-column: 1 / 3; }
  .parts i { min-width: 20px; } }
.more summary { cursor: pointer; color: var(--accent); padding: 8px 0; }
/* The start page (/): the same look without the side bar - it is the page the site is opened
   with, and during maintenance the one address that stays free (2.0.68). */
.start { max-width: 620px; margin: 0 auto; padding: 8vh 24px; display: flex;
  flex-direction: column; gap: 24px; }
.start .brand { gap: 14px; } .start .brand b { font-size: 22px; }
.start .brand span { font-size: 12px; }
.start p { color: var(--soft); }
.start .box { gap: 14px; }
.start .box a { min-height: 44px; display: flex; align-items: center; justify-content: center;
  padding: 0 16px; background: var(--accent); color: var(--bg); font-weight: 600;
  text-decoration: none; }
.start .box a.ghost { background: none; border: 1px solid var(--edge); color: var(--soft); }
.start .foot { font: 12px var(--mono); color: var(--dim); }
"""

LOGO = ('<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#f0a43a" '
        'stroke-width="1.8" stroke-linejoin="round" '
        'aria-hidden="true"><path d="M12 2l8 5v10l-8 5-8-5V7z"/>'
        '<path d="M12 2v20M4 7l16 10M20 7L4 17"/></svg>')

NAV = (('/home', 'Control room'), ('/maintenance', 'Maintenance'),
       ('/commanders', 'Commanders'), ('/accounts', 'Accounts'),
       ('/groups', 'Groups'), ('/deposits', 'Deposits'), ('/maps', 'Maps'),
       ('/statistics', 'Statistics'), ('/requests', 'Requests'),
       ('/invitations', 'Invitations'), ('/home#backups', 'Backups'), ('/audit', 'Audit log'),
       ('/blacklist', 'Blacklist'), ('/discord', 'Discord'), ('/me', 'My profile'))

# A commander's own pages (role 'user'): no accounts, no other names, no log.
NAV_COMMANDER = (('/deposits', 'My deposits'), ('/groups', 'Groups'),
                 ('/statistics', 'Statistics'), ('/maps', 'Maps'), ('/me', 'My profile'),
                 ('/groups/webhooks', 'Group webhooks'), ('/me/password', 'Password'))


def _local(host):
    """Whether `host` is a loopback or private (LAN) address; names other than localhost count
    as not."""
    if host == 'localhost':
        return True

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False

    # 0.0.0.0 / :: = every interface.
    return not address.is_unspecified and (address.is_loopback or address.is_private)


def include_discord():
    """Register the Discord pages (/discord, /me/discord, /groups/webhooks, ...) on this app.
    Imported here, at the end: deposits_discord_ui takes its helpers from this module."""
    import deposits_discord_ui       # noqa: F401  (registers its routes on `app`)


_STARTED = threading.Event()


def running():
    """True once start() has put the admin UI on its port in this process."""
    return _STARTED.is_set()


def start():
    """Admin UI in a daemon thread. Off, with an ERROR line, on a setting deposits_login
    refuses, when ADMIN_HOST is not a loopback/LAN address, or ADMIN_PORT is taken;
    the upload server runs on.

    Called once per process: deposits_server's lifespan calls it, and a test runner that wants
    the UI up before the upload server calls it too. A second call would put a second uvicorn on
    the same port, and that one dies with 10048 while the first answers the port with the wrong
    app.
    Details: docs/code.md#deposits_admin
    """
    if _STARTED.is_set():
        logger.info('admin UI already started in this process')
        return

    if not PASSWORD:
        logger.info('admin UI off: ADMIN_PASSWORD not set in .env')
        return

    error = deposits_login.settings_error()
    if error:
        logger.error(f'admin UI off: {error}')
        return

    if not _local(HOST):
        logger.error(f'admin UI off: ADMIN_HOST={HOST} is not 127.0.0.1 or a LAN address '
                     f'(plain http, no internet)')
        return

    # No bind test of its own before the server starts: a socket that was bound and closed again
    # stays in TIME_WAIT on Windows, and the server's own bind right after it fails with 10048 -
    # a false alarm about its own port. A port that is really taken shows in the server's log.
    # log_config None: the default one would reset the handlers of deposits_log.start().
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level='warning',
                                           log_config=None,
                                           proxy_headers=bool(deposits_login.PROXY),
                                           forwarded_allow_ips=deposits_login.PROXY))
    threading.Thread(target=server.run, name='admin', daemon=True).start()
    _STARTED.set()
    code = 'on' if deposits_login.TOTP_KEY else 'off'
    logger.info(f'admin UI on http://{HOST}:{PORT}/ (password: ADMIN_PASSWORD in .env, '
                f'authenticator code {code})')


def _now():
    """Naive UTC, as the server stores times."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _same_origin(request):
    """POST from a page of this UI: Sec-Fetch-Site same-origin (browsers set it, pages cannot),
    else Origin host:port equal to Host. Blocks forms posted from other sites."""
    site = request.headers.get('sec-fetch-site')
    if site is not None:
        return site == 'same-origin'

    try:
        origin = urllib.parse.urlsplit(request.headers.get('origin', '')).netloc
    except ValueError:
        return False

    return bool(origin) and origin == request.headers.get('host')


def _text(message, status):
    return fastapi.responses.PlainTextResponse(message, status)


def _is_upload(request):
    """Whether the request sends a database to /migration: only then a large body is read
    (2.0.66 - a plain form on the control room instead of the one-time upload link)."""
    return request.method == 'POST' and request.scope['path'] == '/migration'


def _refusal(request, upload):
    """(message, status) for a request that gets no page, None when it may go on."""
    error = deposits_login.proxy_error(request)
    if error:
        return f'Refused: {error}', 403

    if request.method != 'POST':
        return None

    length = request.headers.get('content-length', '')
    if not (length.isascii() and length.isdigit()) or 'transfer-encoding' in request.headers:
        return 'Content-Length required', 411

    if upload and _upload_slot.locked():
        return 'Another upload is running: try again in a minute.', 409

    most = deposits_migration.MAX_FILE if upload else MAX_FORM
    if int(length) > most:
        return f'Form over {most} bytes', 413

    if not upload and not _same_origin(request):
        return 'Refused: form not sent from this admin page.', 403

    return None


@app.middleware('http')
async def guard(request, call_next):
    """Proxy rules, form size, same-origin POSTs, session, security headers on every answer.
    Without a session only /login and one-time links (login, access key, database upload).
    Details: docs/code.md#deposits_admin
    """
    upload = _is_upload(request)
    refused = _refusal(request, upload)

    # Not request.url.path: that one is parsed from the Host header, too. Taken before the body
    # is read: starlette's body reader replaces the scope with the received message, which has no
    # 'path' - reading the form first made every such request look like an upload path.
    path = request.scope['path']

    # One read of the body per request; the views take their fields from here (never a second
    # `await request.form()`: starlette refuses it).
    request.state.form = {}
    if not refused and request.method == 'POST' and not upload:
        try:
            request.state.form = await request.form()
        except Exception:                       # a broken body: the view answers it
            request.state.form = {}
    links = ()     # no one-time links any more (2.0.66)
    # /join: registration without a session (it makes an account that waits for approval).
    # /discord/login and its callback: a visitor without a session comes in that way.
    # /discord/start: the page right after a Discord login. The browser that comes back has the
    # session and the pending cookie, but a member who opens it without one used to be sent to
    # /login - and that is the page with the name and password fields.
    # "/" is open too (2.0.68): it is the start page, and the one address the maintenance rule
    # keeps free - it answers without a session and leads on by itself.
    # The maintenance page itself (2.0.73): the web server sends visitors to /maintenance.html,
    # and whoever is redirected there - with or without a session - has to see it. It is the
    # page the main login switches on, so it answers without a login, like /health.
    if path.startswith('/maintenance.'):
        return await _maintenance_answer(path, request, call_next)

    # The way out of a maintenance mode (2.0.76): while it is on, the team server answers only
    # /health - and the admin UI is behind the same web server, so its own pages were gone too
    # and the main login could not switch it off. The switch is open without a session and
    # shows only what is needed to get out. The POSTs below ask for the main login themselves.
    # After switching off the view sends a 303 back here ("Maintenance mode is off.") - that
    # answer has to come through too, or the visitor sees the web server's page instead.
    # Pictures the page needs (2.0.78): /new.gif and the favicon are asked for by the browser
    # itself, before it has any cookie to send - a redirect to /login would leave a broken
    # picture. They carry nothing but the file, so they need no session.
    if path in ('/new.gif', '/favicon.ico', '/favicon.svg'):
        return await call_next(request)

    if path in ('/maintenance/off', '/maintenance/off/help'):
        # The views ask _is_main() and the form token; without these two the request would look
        # like one without a session and be refused.
        who = deposits_login.logged_in(request)
        _admin.set(who)
        request.state.account_id = deposits_orm.ACCOUNT_SYSTEM[0]
        _ACCOUNT_ID.set(request.state.account_id)
        request.state.admin = who == ''
        _CSRF.set(deposits_login.csrf_of(request))

        return await call_next(request)

    is_open = (path in ('/', '/login', '/login/code', '/join', '/favicon.svg', '/favicon.ico',
                        '/new.gif', '/robots.txt', '/discord/login', '/discord/callback',
                        '/discord/start', '/clear-cookies')
               or path.startswith(links))
    who = None

    if not refused and (not is_open or path == '/'):
        who = deposits_login.logged_in(request)
        _admin.set(who)

        # What the Discord pages read: the account behind this login, and whether it is an
        # admin one. Read once per request, in request.state (never a ContextVar for this).
        account = deposits_login.account_of(request) if who else None
        request.state.account_id = (account.id if account is not None
                                    else deposits_orm.ACCOUNT_SYSTEM[0])
        _ACCOUNT_ID.set(request.state.account_id)
        request.state.admin = who == ''
        _CSRF.set(deposits_login.csrf_of(request))
    else:
        request.state.account_id = deposits_orm.ACCOUNT_SYSTEM[0]
        request.state.admin = False

    # "/" is answered without a redirect (2.0.68) - that is the point of the start page: a visitor
    # without a session gets it, one with a session is sent on by the page itself, and a member
    # whose password an admin set lands on the password page. Every other page keeps its checks.
    if refused:
        response = _text(*refused)
    elif upload:
        async with _upload_slot:
            response = await call_next(request)
    elif who is not None and not _page_allowed(path):
        # The page's own rule (PAGE_NEEDS): the side bar never offered a way here, and now the
        # page says the same. The main login and a commander with role admin keep their pages;
        # a plain commander is kept off the admin ones, a commander with role admin off the
        # main login's.
        response = _not_allowed(who)
    elif who is not None or path in ('/login', '/login/code', '/join', '/discord/login',
                                     '/discord/callback', '/discord/start', '/'):
        # A password an admin set for the account has to be replaced first: only the password
        # page, the way out and the login stay open until then.
        if who and path not in ('/me/password', '/logout'):
            account = deposits_login.account_of(request)
            if account is not None and account.must_change_pw:
                response = _back('/me/password')
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
    else:
        response = _back('/login')

    response.headers.update(HEADERS)
    if request.url.scheme == 'https':
        response.headers['Strict-Transport-Security'] = 'max-age=31536000'

    return response


async def _maintenance_answer(path, request, call_next):
    """The maintenance page, its text and its marker, served by the admin UI itself (2.0.73).
    Only the three files of the page - nothing else is open without a session. A file that is
    not there (a site without the page installed) is answered by the normal routes."""
    found = deposits_update.site_file(path.rsplit('/', 1)[-1])
    if found is not None:
        data, kind = found
        response = fastapi.Response(data, media_type=kind, headers={'Cache-Control': 'no-store'})
        response.headers.update(HEADERS)

        return response

    response = await call_next(request)
    response.headers.update(HEADERS)

    return response


def _log(message):
    """INFO line of a change, with the name of the admin unless it is the main login."""
    who = _admin.get(None)
    logger.info(f'admin{f" {who!r}" if who else ""}: {message}')


def _main_login():
    """Dependency: 403 unless the main login sends the request."""
    if _admin.get(None) != '':
        raise fastapi.HTTPException(403, 'Only the main login (ADMIN_PASSWORD) can do this.')


def _may_change(commander):
    """403 when an invited admin changes another admin, or themselves."""
    if commander.role.name == 'admin':
        _main_login()


def _e(value):
    return html.escape('' if value is None else str(value))


def _when(moment):
    return '' if moment is None else f'{moment:%Y-%m-%d %H:%M} UTC'


NEWEST = 20      # Maps page without a search: the newest uploads (original 3.0.1)


def _heads(*names):
    """Head row of a table. (Original 3.0.1.)"""
    return '<tr>' + ''.join(f'<th scope="col">{name}</th>' for name in names) + '</tr>'


def _name_of(row):
    return row.name if row is not None else ''


def _plural(count, word):
    """'1 deposit', '2 deposits'."""
    return f'{count} {word}{"s" if count != 1 else ""}'


FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="32" height="32">'
           '<rect width="24" height="24" rx="5" fill="#0e1114"/>'
           '<g fill="none" stroke="#f0a43a" stroke-width="1.8" stroke-linejoin="round">'
           '<path d="M12 2l8 5v10l-8 5-8-5V7z"/><path d="M12 2v20M4 7l16 10M20 7L4 17"/></g></svg>')
FAVICON_LINK = ('<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
                '<link rel="alternate icon" href="/favicon.ico" sizes="32x32">')


def _html(title, inner, status=200):
    """Whole HTML document around `inner`."""
    return fastapi.responses.HTMLResponse(
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{_e(title)} · RhinoSpotter team server</title>{FAVICON_LINK}'
        f'<style>{STYLE}</style>'
        f'</head><body>{inner}</body></html>', status)


# What a page needs of the login that opens it. Each link of NAV carries the rule that decides
# whether it may be shown; the guard of the page itself asks the same rule, so the side bar never
# offers a way to a page that would answer "Not allowed".
NEEDS_MAIN = 'main'          # only the main login (ADMIN_PASSWORD, account "--")
NEEDS_ADMIN = 'admin'        # the main login or a commander with role admin
NEEDS_COMMANDER = 'commander'  # any account with a live commander name
NEEDS_SPOTTER = 'spotter'    # the main login or any account with a live commander name
NEEDS_ANY = 'any'            # everyone with a session

# href -> rule. NAV_NEEDS holds the admin side bar; NAV_COMMANDER is the commander's own.
NAV_NEEDS = {'/home': NEEDS_MAIN, '/maintenance': NEEDS_MAIN,
             '/commanders': NEEDS_ADMIN, '/accounts': NEEDS_ADMIN,
             '/groups': NEEDS_ADMIN, '/deposits': NEEDS_SPOTTER,
             '/statistics': NEEDS_SPOTTER, '/maps': NEEDS_SPOTTER,
             '/requests': NEEDS_ADMIN, '/invitations': NEEDS_ADMIN, '/home#backups': NEEDS_MAIN,
             '/audit': NEEDS_ADMIN, '/blacklist': NEEDS_MAIN, '/discord': NEEDS_MAIN,
             '/me': NEEDS_ANY}


# Which rule each page asks for itself. The side bar has always filtered by these rules
# (_nav/NAV_NEEDS); the pages did not - until 2.0.83 a commander with role admin opened every
# page that was not explicitly locked (the groups page, the commanders page, the audit log).
# A route that is not listed here is a page for every login (the start page, /me, the profile's
# own pages); an admin page has to be listed.
PAGE_NEEDS = {
    '/home': NEEDS_MAIN, '/home/backups': NEEDS_MAIN, '/home/restore': NEEDS_MAIN,
    '/maintenance': NEEDS_MAIN,
    '/blacklist': NEEDS_MAIN,
    # /discord/start, /discord/link and /discord/login belong to a member's own way in (2.0.83):
    # they ask their own questions and have never needed an admin role. /discord itself (the
    # server's settings) stays the main login's.
    '/discord': NEEDS_MAIN, '/discord/login': NEEDS_ANY, '/discord/start': NEEDS_ANY,
    '/discord/link': NEEDS_ANY,
    '/commanders': NEEDS_ADMIN, '/accounts': NEEDS_ADMIN, '/requests': NEEDS_ADMIN,
    '/invitations': NEEDS_ADMIN, '/audit': NEEDS_ADMIN,
    # A group is an audience and its owner adds Discord webhooks for it: every login may make
    # and run groups of its own names (2.0.83, the user's wish) - the page shows only those.
    '/groups': NEEDS_ANY,
    '/deposits': NEEDS_SPOTTER,
    # Statistics shows the team's spots (numbers only, no locations). Since 2.0.91 every
    # commander may see it (the user's wish); 2.0.88 had it admin-only.
    '/statistics': NEEDS_SPOTTER,
    # Maps shows the shared ground of every commander (3.0.0/3.0.1). Since 2.0.91 every
    # commander may see it too - but the Delete stays the admin's (_may_delete_map).
    '/maps': NEEDS_SPOTTER,
    '/groups/webhooks': NEEDS_COMMANDER,
}


def _page_allowed(path):
    """Whether the login of this request may open `path` (PAGE_NEEDS, longest prefix first, so
    /groups/webhooks is not judged by /groups)."""
    for prefix in sorted(PAGE_NEEDS, key=len, reverse=True):
        if path == prefix or path.startswith(prefix + '/'):
            return _allowed(PAGE_NEEDS[prefix])

    return True


def _allowed(need):
    """Whether the login of this request passes the rule `need` (the guard's own checks)."""
    who = _admin.get(None)
    if who is None:
        return False

    if need == NEEDS_ANY:
        return True
    if need == NEEDS_MAIN:
        return who == ''
    if need == NEEDS_ADMIN:
        return _may_admin()

    # NEEDS_SPOTTER: the Deposits page. The main login owns every name on the server, so it may
    # open the page like a commander does - it just has no commander name of its own (2.0.73).
    if need == NEEDS_SPOTTER:
        return who == '' or deposits_login.commander_of_by_name(who) is not None

    # NEEDS_COMMANDER: the session has a live commander name (the main login has none).
    return who != '' and deposits_login.commander_of_by_name(who) is not None


def _nav(admin=True):
    """The side bar's links, filtered by what the login of this request may open: the main
    login sees everything, a commander with role admin the admin pages, a plain commander only
    its own pages (`NAV_COMMANDER`)."""
    if not admin:
        return _marked_off(NAV_COMMANDER)

    # Every entry stands or falls with its own rule - the control room's included: it belongs
    # to the main login alone (the user's decision 2026-12-17). Until 2.0.82 this line let
    # '/home' through for everyone ("so the first link never vanishes from under the cursor"),
    # and _page's regex meant to remove it again - it never matched, because the nav prints
    # `class=on` unquoted and the pattern wanted a quote after the href. So a commander with
    # role admin kept the link all along.
    links = tuple((href, label) for href, label in NAV
                  if _allowed(NAV_NEEDS.get(href, NEEDS_ADMIN)))

    return _marked_off(links)


def _new_count(since=None):
    """How many finds are new for the login of this request (0 when it may not see the page or
    the question cannot be answered) - the number behind "Deposits" in the side bar (2.0.77).
    `since`: the moment find() read for the page it is drawing; without it, read now."""
    try:
        with deposits_orm.SessionFactory() as session:
            account = session.get(deposits_orm.Account, _ACCOUNT_ID.get())
            if account is None:
                return 0
            names = _my_names(session, _ACCOUNT_ID.get(), main=_is_main())

            return deposits_sharing.new_count(session, account, names, since=since)
    except Exception:
        return 0


def _waiting_requests():
    """How many registrations wait for an admin's approval - the number behind "Requests" in
    the side bar (2.0.85). 0 when the question cannot be answered or the page is not there."""
    try:
        with deposits_orm.SessionFactory() as session:
            return session.scalar(
                sa.select(sa.func.count(deposits_orm.Account.id))
                .where(deposits_orm.Account.approved_time.is_(None),
                       deposits_orm.Account.name != deposits_orm.ACCOUNT_SYSTEM[1])) or 0
    except Exception:
        return 0


def _marked_off(links):
    """The side bar with `(off)` behind Discord while its integration is switched off, so the way
    back to the switch stays visible (2.0.66), the count of new finds behind "Deposits"
    (2.0.77) and the count of waiting registrations behind "Requests" (2.0.85)."""
    import deposits_discord

    # The moment comes from _NEW_SINCE while find() draws the page (set before it marks the
    # visit as seen); on every other page it is read now. Without this, the page itself would
    # already have cleared the count it is about to show (2.0.77).
    count = _new_count(_NEW_SINCE.get()) if any(href == '/deposits' for href, _ in links) else 0
    if count:
        links = tuple((href, f'{label} ({count})' if href == '/deposits' else label)
                      for href, label in links)

    waiting = _waiting_requests() if any(href == '/requests' for href, _ in links) else 0
    if waiting:
        links = tuple((href, f'{label} ({waiting})' if href == '/requests' else label)
                      for href, label in links)

    try:
        with deposits_orm.SessionFactory() as session:
            if deposits_discord.switched_on(session):
                return links
    except Exception:
        return links

    return tuple((href, label + ' (off)' if href == '/discord' else label)
                 for href, label in links)


def _who_box():
    """The side bar's "Logged in as" line: who sends this page, and with which rights."""
    who = _admin.get(None)
    if who is None:
        return ''

    if who == '':
        name, rights = deposits_orm.ACCOUNT_SYSTEM[1], 'main admin'

        return (f'<div class="who"><span class="dim">Logged in as</span> <b>{_e(name)}</b> '
                f'<span class="dim">{_e(rights)}</span></div>')

    commander = deposits_login.commander_of_by_name(who)
    rights = 'admin' if commander is not None and commander.role is not None \
        and commander.role.name == 'admin' else 'commander'

    return (f'<div class="who"><span class="dim">Logged in as</span> <b>{_e(who)}</b> '
            f'<span class="dim">{_e(rights)}</span></div>')


def _up_line(admin, here):
    """The way back above the side bar's links: a commander's own pages are a branch off the
    overview, so they get "Back to my deposits"; the main login gets nothing (its first link is
    the control room already), and no page links back to itself."""
    # /deposits IS the overview, so it must not link back to itself: there the way up is the
    # profile. Every other commander page leads back to the deposits.
    if admin or here in ('/deposits', '/deposits/'):
        return ''

    return '<a class="up" href="/deposits">&larr; Back to my deposits</a>'


def _back_to_profile(here):
    """A page one step deeper than the profile (/me/two-step, /me/discord): the way back to the
    profile above the side bar's links, since the profile itself is the hub."""
    # /me is the hub itself, /groups/webhooks has its own entry in the side bar.
    if here in ('/me', '/groups/webhooks'):
        return ''

    return '<a class="up" href="/me">&larr; Back to my profile</a>'


def _page(title, body, here='', admin=None, message='', status_code=200):
    """Whole page: side bar with `_nav(admin)` (`here` = the href marked current), `title` as h1,
    `message` above the body, then `body`. `admin` None: the side bar decides by the rights of the
    login that opens the page (a commander without a role gets its own short list)."""
    if admin is None:
        admin = _allowed(NEEDS_ADMIN)

    # The list itself decides by the login's rights (_nav), so no entry has to be removed here:
    # the control room's link and the Backups link are the main login's alone.
    links = ''.join(f'<a href="{href}"{" class=on" if href == here else ""}>{label}</a>'
                    for href, label in _nav(admin))
    who = _who_box()
    if not message:
        message = _pending_message()
    said = f'<p class="note">{_e(message)}</p>' if message else ''

    return _html(title, (
        f'<div class="shell"><aside class="side"><div class="brand">{LOGO}'
        f'<div><b>RHINOSPOTTER</b>'
        f'<span>team server {_e(deposits_update.VERSION)}</span></div></div>'
        f'{_up_line(admin, here)}{_back_to_profile(here) if not admin else ""}'
        f'<nav aria-label="Sections">{links}'
        f'<form class="out" method="post" action="/logout"><button>Log out</button></form></nav>'
        f'{who}</aside>'
        f'<main><h1>{_e(title)}</h1>{said}{body}</main></div>'), status_code)


# --- "new" auf der Deposits-Seite (2.0.77): der Zeitpunkt, ab dem ein Fund neu ist, und ob diese
# Anfrage die Liste mit dem Filter "Only new" zeigt. Wie _SORT: gesetzt, solange find() läuft.
_NEW_SINCE = contextvars.ContextVar('deposits_new_since', default=None)
# Das Konto dieser Anfrage - wie die Discord-UI es braucht (request.state.account_id ist im
# Rendern der Leiste nicht mehr zur Hand).
_ACCOUNT_ID = contextvars.ContextVar('deposits_account_id', default=deposits_orm.ACCOUNT_SYSTEM[0])
_NEW_ONLY = contextvars.ContextVar('deposits_new_only', default=False)


# --- Bausteine, die die Discord-UI mitbringt: hier auf das abgebildet, was diese Fassung hat.
def _csrf(view):
    """Marker für die Views der Discord-UI: der guard prüft jeden POST dieses Servers
    (same-origin, Formgröße, Sitzung), ein eigener Token-Durchgriff ist hier nicht nötig."""
    return view


def _not_allowed(who=None):
    """403 in the page's own design: someone is logged in but this account may not go there."""
    home, label = ('/home', 'Back to the control room') if who else ('/login', 'Log in')

    return _html('Not allowed', (
        '<div class="shell"><main><h1>Not allowed</h1>'
        '<p>Not allowed for this account: ask an admin of this team server.</p>'
        f'<p><a class="button" href="{home}">{label}</a></p>'
        '</main></div>'), 403)


def _text_page(title, body):
    """A page without a session (a refusal shown to someone not logged in)."""
    return _html(title, f'<main><h1>{_e(title)}</h1>{body}</main>')


def _locked(client, failed=False, name=None):
    """Guess limit hook of the newer Discord code; this release keeps the limit in
    deposits_login (per address), so nothing to do here."""
    return None


def _back(to='/'):
    return fastapi.responses.RedirectResponse(to, status_code=303)


def _name_ok(name):
    if not 0 < len(name) <= MAX_NAME or name in ('.', '..'):
        return False

    return not any(unicodedata.category(c) in ('Cc', 'Cf') for c in name)


def _confirm(action, summary, name, button):
    """Folded delete form: POST `action` with `confirm` = `name` typed. `summary` is HTML,
    escaped by the caller."""
    return (f'<details class="del"><summary>{summary}</summary>'
            f'<form method="post" action="{action}">'
            f'<input name="confirm" placeholder="type the name to delete" '
            f'aria-label="Type {_e(name)} to confirm" required>'
            f'<button class="danger">{button}</button></form></details>')


def _backups():
    """(name, bytes) of the copies in backups/ beside the db, newest first."""
    folder = os.path.join(os.path.dirname(os.path.abspath(deposits_orm.DB_FILEPATH)), 'backups')
    if not os.path.isdir(folder):
        return []

    names = sorted((n for n in os.listdir(folder) if n.endswith('.db')), reverse=True)

    return [(n, os.path.getsize(os.path.join(folder, n))) for n in names]


def _release_line():
    """(lamp class, HTML line) of the release check for the banner. Asks GitHub when the last
    answer is over an hour old: the thread in deposits_server only asks once a day, so a release
    published while the server runs stayed unseen (2.0.54)."""
    found = deposits_update.refresh()

    if found and deposits_update.newer(found):
        return 'warn', (f'<span class="warn">Release {_e(found)} available</span>: '
                        f'run update.sh / update.bat')

    if found:
        return '', 'Server running · release current'

    return 'off', 'Server running · release not checked yet, or no network (retried hourly)'


def _login_state(login, now):
    """What the card of a commander with role admin says about their admin login. In this fork the
    login belongs to the account behind the name, so the card names that account."""
    if login is None:
        return 'no account yet'

    return f'account {login.name} · {"password set" if login.password_hash else "no password yet"}'


def _commander_card(c, spotted, now, login, link_end, here_only, devices=(), own=False):
    """One commander card on the commanders page: badge, role, actions. `link_end`: end of a key
    link nobody opened yet, or None. `here_only`: admin page open on this PC only (_hand_over).
    `devices`: the commander's upload tokens, one per plugin (2.0.81)."""
    on = c.active
    trial = deposits_util.on_trial(c, now)

    if not on:
        badge = ('DISABLED', ' off')
    elif trial:
        badge = ('TRIAL', ' trial')
    else:
        badge = ('ACTIVE', '')

    until = ''
    allow = ''
    if trial:
        left = ''
        if c.trial_until != deposits_orm.TRIAL_OPEN:
            days = math.ceil((c.trial_until - now).total_seconds() / 86400)
            left = f' ({days} d left)'

        until = (f'<div class="warn">Upload only; team download '
                 f'{deposits_util.trial_end(c.trial_until)}{left}</div>')
        allow = (f'<form method="post" action="/commanders/{c.id}/trial">'
                 f'<button class="ghost">Allow download now</button></form>')

    # `own` (2.0.83): this name belongs to the login looking at the page. An invited admin sees
    # its own cards (that is where its key and its devices are), but changes nothing on them -
    # roles, keys and the delete stay with the main login.
    is_admin = c.role.name == 'admin'
    other_role = 'user' if is_admin else 'admin'
    role_button = 'Make user' if is_admin else 'Make admin'
    main = _admin.get(None) == ''
    state = f'<div class="dim">{_login_state(login, now)}</div>' if is_admin else ''

    waiting = ''

    link = ''

    role = (f'<form method="post" action="/commanders/{c.id}/role">'
            f'<input type="hidden" name="role" value="{other_role}">'
            f'<button>{role_button}</button></form>')

    # Only the main login changes admins and roles, and sees admins' keys.
    change = ''
    key = ''
    key_link = ''
    if own:
        pass
    elif main or not is_admin:
        # 2.0.80 (upstream 2.2.0): a key is not shown any more, not even in part - a lost one is
        # replaced. The card offers the replacement.
        key = ''
        key_link = (f'<form method="post" action="/commanders/{c.id}/key">'
                    f'<button>New key...</button></form>')

        change = (f'<form method="post" action="/commanders/{c.id}/active">'
                  f'<input type="hidden" name="active" value="{0 if on else 1}">'
                  f'<button>{"Disable" if on else "Enable"}</button></form>'
                  f'{role if main else ""}'
                  + _confirm(f'/commanders/{c.id}/delete', 'Delete...', c.name, 'Delete'))
    deposits_link = f'/deposits?commander={urllib.parse.quote(c.name)}'
    exempt = _blacklist_switch(c)

    return (f'<div class="card"><div class="head"><b>{_e(c.name)}</b>'
            f'<span class="badge{badge[1]}">{badge[0]}</span></div>'
            f'<div class="mono dim">{key}{_e(c.role.name)} · '
            f'<a href="{deposits_link}">{spotted.get(c.id, 0)} spotted</a></div>{waiting}{until}'
            f'{state}{exempt}{_device_list(c, devices, now)}'
            f'<div class="acts">{allow}{link}{key_link}{change}</div></div>')


def _blacklist_switch(commander):
    """The card's switch for `commander.gets_blacklisted` (2.0.80, upstream 2.2.0): a name that
    is exempt still receives the spots of a blacklisted system. Off is the default."""
    on = bool(commander.gets_blacklisted)

    return (f'<form method="post" action="/commanders/{commander.id}/blacklist" class="inline">'
            f'<input type="hidden" name="on" value="{0 if on else 1}">'
            f'<label class="dim"><input type="checkbox" disabled{"" if not on else " checked"}> '
            f'blacklisted systems</label> '
            f'<button class="ghost">{"Turn off" if on else "Exempt"}</button></form>')


def _device_list(commander, devices, now):
    """The card's "Devices" line: one row per plugin that has a token, with the name the admin
    gave it, when it was last heard of, and a way to rename or end it (2.0.81). A machine whose
    plugin has no token yet is the hint underneath."""
    if not devices:
        return ('<div class="devices dim">No device yet: the plugin sends its access key once '
                'and gets a token of its own.</div>')

    rows = ''
    for token in devices:
        works = deposits_util.device_works(token, now)
        seen = (f'seen {_stamp(token.seen_time)}' if token.seen_time
                else 'never used yet')
        ip = f' from {_e(token.seen_ip)}' if token.seen_ip else ''
        ends = '' if works else ' · <span class="warn">not working</span>'
        rows += (f'<li><form method="post" action="/commanders/{commander.id}/devices/'
                 f'{token.id}/name" class="inline">'
                 f'<input name="label" value="{_e(token.label or "")}" maxlength="60" '
                 f'aria-label="Name of the device">'
                 f'<button class="ghost">Rename</button></form> '
                 f'<span class="dim">{seen}{ip}{ends}</span> '
                 f'<form method="post" action="/commanders/{commander.id}/devices/'
                 f'{token.id}/drop" class="inline">'
                 f'<input type="hidden" name="confirm" value="drop">'
                 f'<button class="ghost">End this device</button></form></li>')

    more = ''
    if len(devices) >= deposits_util.TOKENS_PER_COMMANDER:
        more = (f'<div class="dim">{len(devices)} devices: the oldest one ends when another '
                f'plugin sends its key.</div>')

    return f'<div class="devices"><ul>{rows}</ul>{more}</div>'


def _stamp(moment):
    """A moment for the device list (naive UTC); `_when` above is the same, kept short for
    tables. A row without a time says so instead of a blank."""
    if moment is None:
        return '?'

    return moment.strftime('%Y-%m-%d %H:%M UTC')


def _home_counts(session):
    """(live deposits, deleted ones, newest upload time, bodies with a live deposit, live map
    sets) for the control room. The last two: original 3.0.1."""
    Deposit = deposits_orm.Deposit
    count = sa.func.count(Deposit.id)

    statement = sa.select(count).where(Deposit.deleted_time.is_(None))
    live = session.scalar(statement)

    statement = sa.select(count).where(Deposit.deleted_time.is_not(None))
    deleted = session.scalar(statement)

    statement = sa.select(sa.func.max(Deposit.uploaded_time))
    newest = session.scalar(statement)

    statement = (sa.select(sa.func.count(sa.distinct(Deposit.body_id)))
                 .where(Deposit.deleted_time.is_(None)))
    bodies = session.scalar(statement)

    MapSet = deposits_orm.MapSet
    statement = sa.select(sa.func.count(MapSet.id)).where(MapSet.deleted_time.is_(None))
    maps = session.scalar(statement)

    return live, deleted, newest, bodies, maps


def _crew(session):
    """(commanders not deleted, by name; deleted commanders; {commander id: live deposits
    spotted})."""
    Deposit = deposits_orm.Deposit
    Commander = deposits_orm.Commander

    statement = (sa.select(Deposit.commander_id, sa.func.count(Deposit.id))
                 .where(Deposit.deleted_time.is_(None))
                 .group_by(Deposit.commander_id))
    spotted = dict(session.execute(statement).all())

    statement = (sa.select(Commander)
                 .where(Commander.deleted_time.is_(None))
                 .order_by(Commander.name))
    commanders = session.scalars(statement).all()

    statement = sa.select(sa.func.count(Commander.id)).where(Commander.deleted_time.is_not(None))
    gone = session.scalar(statement)

    return commanders, gone, spotted


def deposits_discord_login_on():
    """Whether the Discord login can be offered: the switch is on and the settings are complete
    (deposits_discord.enabled; a half-filled configuration keeps it off)."""
    import deposits_discord

    with deposits_orm.SessionFactory() as session:
        return deposits_discord.enabled(session)


def _login_page(message='', status=200):
    named = deposits_login.has_named()
    name = ''
    if named:
        name = ('<label for="name">Commander name</label>'
                '<input id="name" name="name" autocomplete="username" autofocus>'
                '<p class="dim">Main admin: leave this empty.</p>')
    whose = '' if named else '<p class="dim">ADMIN_PASSWORD in .env on the server.</p>'
    # While the team takes registrations, the way in for a new commander is on the page.
    # Once the Discord login is on (settings page), a member may come in with Discord: the
    # switch is read here, so the page tells the truth about what works.
    discord = ''
    if deposits_discord_login_on():
        discord = ('<p class="dim"><a class="button" href="/discord/login">Log in with '
                   'Discord</a></p>')
    join = ''
    if deposits_auth.registration_mode() in ('invite', 'open'):
        join = ('<p class="dim">No login yet? <a href="/join">Join the team</a> - a code from '
                'an admin, or a name of your own.</p>')

    return _html('Admin login', (
        f'<main class="panel login"><h1>Admin login</h1>'
        f'<p><b>Players need no login.</b> They only enter their access key in EDMC, in the '
        f'RhinoSpotter settings.</p><p class="bad">{_e(message)}</p>'
        f'<form method="post" action="/login">{name}<label for="password">Password</label>'
        f'<input id="password" name="password" type="password" '
        f'autocomplete="current-password" required{"" if named else " autofocus"}>{whose}'
        f'<button class="primary">Log in</button></form>'
        f'<p class="dim">You stay logged in for {deposits_login.SESSION_S // 3600} hours on this '
        f'device. New admin: ask the main admin for a login link.</p>{discord}{join}</main>'),
        status)


def _code_page(message='', status=200):
    """Second page, after the right password of a login with an authenticator key."""
    return _html('Code', (
        f'<main class="panel login"><h1>Code</h1>'
        f'<p>The 6 digits your authenticator app shows now.</p><p class="bad">{_e(message)}</p>'
        f'<form method="post" action="/login/code">'
        f'<input name="code" inputmode="numeric" maxlength="7" autocomplete="one-time-code" '
        f'aria-label="Code" required autofocus><button class="primary">Log in</button></form>'
        f'<p class="dim"><a href="/login">Back</a></p></main>'), status)


def _with_cookie(request, response, name, token, seconds):
    # secure only when the browser really came over https: behind a proxy the request's own
    # scheme says http, and a cookie marked secure would never be sent back.
    scheme = request.headers.get('x-forwarded-proto') or request.url.scheme
    # Lax, not Strict: after the Discord round trip the browser comes from discord.com and is
    # sent on with a 303 to this server - Edge then did not send a Strict cookie along and
    # landed on /login (a reload of / was logged in). Lax still keeps the cookie off foreign
    # POSTs, and the form guard compares the session itself, not the site.
    response.set_cookie(name, token, max_age=seconds, httponly=True, samesite='lax', path='/',
                        secure=scheme == 'https')

    return response


# Cookie names an earlier build of this UI set: a browser may still carry them, and a stale one
# was sent along with the session (the live report: rhino_session, rs_admin, rs_auth at once).
OLD_COOKIES = ('rhino_session', 'rs_auth')
# Everything this UI has ever set, for /clear-cookies (the Discord cookies included).
_OLD_ALL = ('rhino_session', 'rs_auth', 'rs_discord_state', 'rs_discord_tie',
            'rs_discord_ticket', 'rs_discord_pending')


def _drop_old_cookies(response):
    """Expire the session cookies of earlier builds, so only deposits_login.COOKIE is left."""
    for name in OLD_COOKIES:
        response.delete_cookie(name, path='/')

    return response


def _logged_in(request, token):
    """To the control room, with the session cookie. An account whose password an admin set goes
    to the password page first: nothing else of the UI opens for it."""
    account = deposits_login.account_of(request)
    if account is None:
        account = deposits_login.account_by_token(token)
    target = '/me/password' if account is not None and account.must_change_pw else '/'

    response = _with_cookie(request, _back(target), deposits_login.COOKIE, token,
                            deposits_login.SESSION_S)
    response.delete_cookie(deposits_login.CODE_COOKIE)
    _drop_old_cookies(response)

    return response


@app.get('/favicon.svg')
def favicon_svg():
    """The tab icon: the side bar's mark, public like the login page."""
    return fastapi.responses.Response(FAVICON, media_type='image/svg+xml',
                                      headers={'Cache-Control': 'public, max-age=86400'})


@app.get('/new.gif')
def new_gif():
    """The small "new" picture beside a find that arrived since the last visit (2.0.77), kept
    as a file beside this module so it can be replaced without touching the code."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'new.gif')
    try:
        with open(path, 'rb') as handle:
            data = handle.read()
    except OSError:
        return fastapi.responses.Response(status_code=404)

    return fastapi.responses.Response(data, media_type='image/gif',
                                      headers={'Cache-Control': 'public, max-age=86400'})


@app.get('/robots.txt')
def robots():
    """No crawler anywhere (2.4.2, from the original); open without a login (guard)."""
    return _text(deposits_util.ROBOTS, 200)


@app.get('/favicon.ico')
def favicon_ico():
    """The same mark as an .ico beside this module, read once and kept."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'favicon.ico')
    try:
        with open(path, 'rb') as handle:
            data = handle.read()
    except OSError:
        return fastapi.responses.Response(status_code=404)

    return fastapi.responses.Response(data, media_type='image/vnd.microsoft.icon',
                                      headers={'Cache-Control': 'public, max-age=86400'})


@app.get('/login')
def login_page(error: str = '', done: str = ''):
    """The login page. `error` is the reason a way in did not work (the Discord callback sends
    the browser here with it); `done` what just happened."""
    return _login_page(done or error)


@app.post('/login')
async def login(request: fastapi.Request):
    # Fields from the body the guard read once (a second `await request.form()` is refused).
    form = request.state.form
    # The form sends the name only when someone may log in with one; a name in the body still
    # counts (a script, an old page).
    try:
        cookie, token = deposits_login.log_in(request, form.get('name', ''),
                                             form.get('password', ''))
    except deposits_login.Refused as exc:
        return _login_page(*exc.args)

    if cookie == deposits_login.CODE_COOKIE:
        return _with_cookie(request, _code_page(), cookie, token, deposits_login.CODE_S)

    return _logged_in(request, token)


@app.post('/login/code')
async def login_code(request: fastapi.Request):
    try:
        token = deposits_login.enter_code(request, request.state.form.get('code', ''))
    except deposits_login.Refused as exc:
        return _code_page(*exc.args)

    if token is None:
        return _login_page('Please enter the password again.', 401)

    return _logged_in(request, token)


@app.get('/login/code')
def code_page_again():
    return _back('/login')


@app.post('/logout')
def logout(request: fastapi.Request):
    deposits_login.log_out(request)

    response = _back('/login')
    response.delete_cookie(deposits_login.COOKIE)

    return response


@app.get('/clear-cookies')
def clear_cookies():
    """Expire every cookie this UI ever set and go back to the login page. Needed after an
    update that renamed the session cookie: a browser that still carries the old one sends it
    along, and the guard sees no live session (it landed on /login although the new cookie was
    right). Reachable without a session, like /login."""
    response = _back('/login?done=' + urllib.parse.quote(
        'Cookies cleared. Please log in again.'))
    for name in (deposits_login.COOKIE, deposits_login.CODE_COOKIE, *_OLD_ALL):
        response.delete_cookie(name, path='/')

    return response


def _migration_section():
    """Control room, main login: upload another server's database here, and the databases
    received (2.0.66: a plain upload form - the one-time upload link is gone)."""
    rows = ''.join(f'<tr><td class="mono">{_e(n)}</td><td class="mono">{b / 1e6:.1f} MB</td></tr>'
                   for n, b in deposits_migration.files())
    table = ''
    if rows:
        table = ('<div class="panel scroll" style="padding:8px 16px"><table>'
                 f'<tr><th>File</th><th>Size</th></tr>{rows}</table></div>')

    return ('<section id="migration"><div class="bar"><h2>Migration</h2>'
            '<span class="dim">Take over another team server\'s database.</span></div>'
            f'<form method="post" action="/migration" enctype="multipart/form-data" class="box">'
            f'<label><b>Database file</b>'
            f'<input type="file" name="file" accept=".db,.sqlite,.sqlite3" required></label>'
            f'<p class="dim">The file is checked first and nothing changes until you confirm. '
            f'Only the admin login can do this.</p>'
            f'<button class="primary">Upload and check</button></form>{table}</section>')


# --- the service page: a systemd unit for this installation, shown, not written ---------------
# The admin UI runs as an ordinary user; /etc/systemd/system needs root. So the page works out the
# unit file for THIS installation (folder, user, run_server.sh) and the four commands, and the
# admin runs them. No sudo rule, nothing the web page can change in the system.
SERVICE_NAME = 'rhinospotter'


def _service_state():
    """(unit dir, unit path, running, enabled, error) for this machine: systemd here, and whether
    the unit exists. `error` says why the page cannot help on this system, '' when it can."""
    if os.name == 'nt':
        return '', '', False, False, 'Windows: no systemd here; the steps below use nssm'
    if not os.path.isdir('/run/systemd/system'):
        return '', '', False, False, 'no systemd on this machine: run_server.sh under your own supervisor'

    unit_dir = '/etc/systemd/system'
    path = f'{unit_dir}/{SERVICE_NAME}.service'
    running = enabled = False
    if os.path.exists(path):
        running = os.path.exists(f'/run/systemd/system/{SERVICE_NAME}.service') or os.path.exists(
            f'/proc/1/root/run/systemd/system/{SERVICE_NAME}.service')
        # enabled = a symlink in the wants folder
        for wants in ('/etc/systemd/system/multi-user.target.wants',
                      '/etc/systemd/system/default.target.wants'):
            if os.path.exists(f'{wants}/{SERVICE_NAME}.service'):
                enabled = True
                break

    return unit_dir, path, running, enabled, ''


def _service_folder():
    """The installation folder: this file's folder, where run_server.sh and .env live."""
    return os.path.dirname(os.path.abspath(__file__))


def _service_unit():
    """The unit file for this installation, as text."""
    folder = _service_folder()
    if os.name == 'nt':
        # systemd only exists on Linux; a Windows path in a unit file would be nonsense. Windows
        # needs a program that keeps a plain console program running as a service: nssm.
        return (f'# Windows: no systemd here. Windows itself starts a service by calling an .exe;\n'
                f'# a batch file like run_server.bat cannot be one. nssm is the small helper that\n'
                f'# does it (free, no installer, one .exe).\n'
                f'#\n'
                f'# 1. Download nssm from https://nssm.cc/download and unpack it, e.g. to\n'
                f'#    C:\\Program Files\\nssm-2.24.\n'
                f'# 2. Put that win64 folder on the PATH, in an admin command prompt:\n'
                f'setx /M PATH "%PATH%;C:\\Program Files\\nssm-2.24\\win64"\n'
                f'#    (setx reads %PATH% of that window: open a NEW admin window first, so it holds\n'
                f'#    the system PATH and not your own. A new window is needed after it anyway.)\n'
                f'# 3. Then, from any folder:\n'
                f'nssm install rhinospotter "{folder}\\run_server.bat"\n'
                f'nssm set rhinospotter AppDirectory "{folder}"\n'
                f'nssm set rhinospotter Start SERVICE_AUTO_START\n'
                f'# run_server.bat starts uvicorn as a child process. Without this nssm stops only the\n'
                f'# batch file and uvicorn keeps running: the service then hangs in STOP_PENDING and\n'
                f'# the port stays taken. nssm kills the whole tree; 30 s to stop on its own first.\n'
                f'nssm set rhinospotter AppStopMethodConsole 30000\n'
                f'nssm set rhinospotter AppStopMethodSkip 0\n'
                f'nssm set rhinospotter AppStopMethodWindow 30000\n'
                f'nssm set rhinospotter AppStopMethodThreads 30000\n'
                f'nssm start rhinospotter\n'
                f'#\n'
                f'# Check: nssm status rhinospotter   |   Remove: nssm remove rhinospotter confirm\n')
    try:
        import pwd

        user = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError, AttributeError):
        user = os.environ.get('USER') or os.environ.get('LOGNAME') or 'rhinospotter'

    return f"""[Unit]
Description=RhinoSpotter team server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
Group={user}
WorkingDirectory={folder}
# run_server.sh reads .env (as a shell script) and starts uvicorn on HOST:PORT.
ExecStart={folder}/run_server.sh
Restart=always
RestartSec=5
# The server stops cleanly on SIGTERM (uvicorn); give it a moment for the last write.
TimeoutStopSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""


def _service_commands(unit_dir):
    """The commands, one per line, to install and start the service."""
    return [f'sudo tee {unit_dir}/{SERVICE_NAME}.service > /dev/null   # then paste the text above',
            'sudo systemctl daemon-reload',
            f'sudo systemctl enable --now {SERVICE_NAME}',
            f'sudo systemctl status {SERVICE_NAME} --no-pager',
            f'journalctl -u {SERVICE_NAME} -n 50 --no-pager']


def _service_line():
    """The line on the control room: whether this installation runs as a service, and the way to
    the page that shows the unit for it."""
    unit_dir, path, running, enabled, error = _service_state()
    if error:
        state = f'<span class="dim">{_e(error)}</span>'
    elif not os.path.exists(path):
        state = '<span class="warn">not set up: the server stops when the session or the machine ends</span>'
    elif running:
        state = f'<span class="dim">running · enabled at boot: {"yes" if enabled else "no"}</span>'
    else:
        state = '<span class="warn">installed, but not running</span>'

    return ('<section id="service"><div class="bar"><h2>Service</h2>'
            f'{state}<a class="button" href="/service" style="margin-left:auto">Set up as a service</a>'
            '</div></section>')


def _service_check():
    """The block under the steps: what to type to see whether it worked, per system."""
    if os.name == 'nt':
        # stop and start apart, not `nssm restart`: restart gives up with
        # "Unexpected status SERVICE_STOP_PENDING" while the server is still stopping.
        return ('nssm status rhinospotter\n'
                'sc query rhinospotter\n'
                'nssm stop rhinospotter           # after an update: wait until status says\n'
                'nssm start rhinospotter          # SERVICE_STOPPED, then start it again\n'
                'nssm remove rhinospotter confirm # removes the service again')

    return '\n'.join(_service_commands('/etc/systemd/system'))


def _service_foot():
    """The last line of the service page: what to do before the service starts, per system."""
    if os.name == 'nt':
        return ('Close the window with the server you started by hand first, or the service finds '
                'port 9000 taken. The service then starts at boot, without anyone logging in; '
                '<span class="mono">nssm status rhinospotter</span> shows whether it runs. After an '
                'update, stop and start it apart - <span class="mono">nssm stop rhinospotter</span>, '
                'wait until <span class="mono">nssm status</span> says SERVICE_STOPPED, then '
                '<span class="mono">nssm start rhinospotter</span>: '
                '<span class="mono">nssm restart</span> gives up with "Unexpected status '
                'SERVICE_STOP_PENDING" while the server is still stopping. And a server started by '
                'hand in a window has to be closed first, or the service waits for a port that '
                'stays taken.')

    return ('After <span class="mono">enable --now</span> the server starts at boot without a '
            'login. Stop the one started by hand first, or it holds the port: '
            f'<span class="mono">systemctl stop {_e(SERVICE_NAME)}</span> is the service, the '
            'manual one ends with Ctrl+C in its window.')


def _service_page(request: fastapi.Request):
    """`/service`: the unit file of this installation and the commands, for the main login."""
    unit_dir, path, running, enabled, error = _service_state()
    folder = _service_folder()
    unit = _service_unit()
    commands = '\n'.join(_service_commands(unit_dir or '/etc/systemd/system'))

    if error:
        head = f'<p class="bad">{_e(error)}</p>'
        if os.name == 'nt':
            tail = ('<p class="dim">On Windows there is no systemd and no unit file. A batch file '
                    'cannot be a service by itself, so the steps below use nssm, a small free '
                    'helper that keeps <span class="mono">run_server.bat</span> running as a '
                    'service and starts it at boot.</p>')
        else:
            tail = ('<p class="dim">This machine has no systemd: run '
                    '<span class="mono">run_server.sh</span> under the supervisor you use '
                    '(s6, runit, supervisord, or a container entrypoint).</p>')
    else:
        if not os.path.exists(path):
            head = (f'<p>This installation is not a service yet. A reboot or a closed session ends '
                    f'the server, and the team cannot upload.</p>')
        else:
            head = (f'<p>The service <span class="mono">{_e(SERVICE_NAME)}.service</span> exists: '
                    f'{"running" if running else "not running"}, '
                    f'{"enabled" if enabled else "not enabled"} at boot.</p>')
        tail = (f'<p class="dim">The page cannot write it: {_e(unit_dir)} belongs to root, and this '
                f'admin page runs as an ordinary user. The commands below do it.</p>'
                f'<p class="dim">The unit runs <span class="mono">run_server.sh</span> in '
                f'<span class="mono">{_e(folder)}</span>, so <span class="mono">.env</span> with '
                f'HOST, PORT, ADMIN_HOST and the database path is read as before. A service that '
                f'started uvicorn itself would ignore HOST and PORT in .env.</p>')

    return _page('Service', f"""
<section class="box"><h2>Run as a service</h2>{head}{tail}</section>
<section class="box"><h2>{'The steps' if os.name == 'nt' else 'The unit file'}</h2>
<p class="dim">Written for this installation: folder and user are taken from the running server.</p>
<pre class="mono">{_e(unit)}</pre></section>
<section class="box"><h2>{'Check it' if os.name == 'nt' else 'The commands'}</h2>
<pre class="mono">{_service_check()}</pre>
<p class="dim">{_service_foot()}</p></section>""", '/service', admin=True)


@app.get('/service')
def service_page(request: fastapi.Request):
    if not _is_main():
        return _not_allowed()

    return _service_page(request)


def _start_page():
    """The page under the site's own address: what this server is, and the way in. It is the one
    address the web server keeps free while the maintenance page is up (`maintenance.on` next to
    the site files) - a visitor without a session must find a page here, never a redirect to the
    login (2.0.68)."""
    with deposits_orm.SessionFactory() as session:
        _, _, newest, _, _ = _home_counts(session)

    if newest:
        fresh = f'<p class="foot">Newest upload: {newest:%Y-%m-%d %H:%M} UTC</p>'
    else:
        fresh = ''

    return _html('Start', (
        f'<div class="start"><div class="brand">{LOGO}'
        f'<div><b>RHINOSPOTTER</b><span>team server {_e(deposits_update.VERSION)}</span></div></div>'
        '<p>Spots from RhinoSpotter, kept on a team server: every find stays here once it is '
        'uploaded, and the team decides who may see it.</p>'
        '<div class="box"><a href="/login">Log in</a>'
        '<a class="ghost" href="/health">Status</a></div>'
        f'{fresh}</div>'))


@app.get('/')
def start_page():
    """The start page - the address the site is opened with, and the one the maintenance rule
    keeps free. A visitor without a session gets the page with the way in (2.0.68); a commander
    is sent on to its deposits, the main login to the control room."""
    who = _admin.get(None)
    if who == '':
        return _back('/home')

    if who:
        return _back('/deposits')

    return _start_page()


@app.get('/home')
def control_room(spots: str = ''):
    """Control room (the admin's overview), at /home since 2.0.68: the start page / stays free
    for the maintenance page. 2.0.88: Find of the day, Latest finds and Spots scouted."""
    # A commander's own page is /deposits; the control room belongs to the admins.
    if _admin.get(None) not in ('', None):
        return _back('/deposits')

    span = spots if spots in SPOT_SPANS else '3m'
    now = _now()
    edges = _spot_edges(span, now)

    with deposits_orm.SessionFactory() as session:
        live, deleted, newest, bodies, maps = _home_counts(session)
        commanders, _, _ = _crew(session)
        spot_counts = _spot_counts(session, edges)
        finds = deposits_stats.latest(session, now)
        best = deposits_stats.find_of_the_day(session, now)

    size_mb = os.path.getsize(deposits_orm.DB_FILEPATH) / 1e6
    copies = _backups()
    lamp, release = _release_line()
    active = sum(1 for c in commanders if c.active)

    backup_rows = ''.join(f'<tr><td class="mono">{_e(n)}</td><td class="mono">{b / 1e6:.1f} MB'
                          f'</td></tr>' for n, b in copies)

    if newest:
        when = (f'<span class="big">{newest:%H:%M}</span>'
                f'<span class="dim">{newest:%Y-%m-%d} UTC</span>')
    else:
        when = '<span class="big">-</span><span class="dim">none yet</span>'

    if copies:
        last = f'<span class="mono clip">{_e(copies[0][0])}</span>'
    else:
        last = '<span class="bad">none yet</span>'

    backup_now = ''
    if _admin.get(None) == '':
        backup_now = ('<form method="post" action="/backup">'
                      '<button class="ghost">Back up now</button></form>')

    migration = _migration_section() if _admin.get(None) == '' else ''
    service = _service_line() if _admin.get(None) == '' else ''
    deposit_counts = (f'<span class="big" id="live">{live}</span>'
                      f'<span class="dim" id="deleted">{deleted} deleted</span>')

    return _page('Control room', f"""
<div class="banner"><span class="lamp {lamp}" aria-hidden="true"></span><span>{release}</span>
<span class="mono dim" style="margin-left:auto">version {_e(deposits_update.VERSION)}</span></div>
<div class="cards" aria-label="Status">
<div class="card stat"><span class="label">Deposits</span>
{deposit_counts}</div>
<div class="card stat" title="Number of bodies we have spots on"><span class="label">Bodies</span>
<span class="big" id="bodies">{bodies}</span></div>
<div class="card stat"><span class="label">PML Maps</span>
<a class="big" id="maps" href="/maps">{maps}</a></div>
<div class="card stat"><span class="label">Commanders</span>
<a class="big" href="/commanders">{active}</a>
<span class="dim">active · {len(commanders) - active} disabled</span></div>
<div class="card stat"><span class="label">Newest upload</span>{when}</div>
<div class="card stat"><span class="label">Database</span>
<span class="big">{size_mb:.1f}<small class="dim"> MB</small></span>
<span class="dim">{len(copies)} backups kept</span></div>
<div class="card stat"><span class="label">Last backup</span><span id="last-backup">{last}</span>
{backup_now}</div>
{_find_card(best, now)}
</div>
{_latest_section(finds, best, now)}
{_spots_section(span, edges, spot_counts)}
<section id="backups"><div class="bar"><h2>Backups</h2>
<span class="dim">The server backs up at start and every 24 h; 14 are kept.
Undo a delete: restore one.</span></div>
<div class="panel scroll" style="padding:8px 16px"><table><tr><th>File</th><th>Size</th></tr>
{backup_rows}</table></div>
</section>
{migration}
{service} """, '/home')


def _share_row(spots):
    """Statistics page: one material as a bar, its parts the spots with 1 to 6 and more rigs."""
    parts = ''
    said = []
    for rigs, count in enumerate(spots.rigs):
        if rigs and count:
            text = f'{count} with {RIG_PARTS[rigs - 1]}'
            said.append(text)
            parts += f'<i class="r{rigs}" style="flex:{count}" data-tip="{text}">{count}</i>'

    return (f'<li><span>{_e(spots.material)}</span><b>{sum(spots.rigs[1:])}</b>'
            f'<span class="parts" role="img" aria-label="{", ".join(said)}">{parts}</span></li>')


def _maps_statement(q, commander, limit):
    """Map sets whose system or body name holds `q`, shared by `commander` (name part), newest
    upload first, at most `limit`. (Original 3.0.1.)"""
    MapSet, Body = deposits_orm.MapSet, deposits_orm.Body
    statement = (sa.select(MapSet).join(MapSet.body).outerjoin(MapSet.system)
                 .outerjoin(MapSet.commander).order_by(MapSet.uploaded_time.desc())
                 .limit(limit))
    if q:
        like = f'%{q}%'
        statement = statement.where(sa.or_(Body.name.ilike(like),
                                           deposits_orm.System.name.ilike(like)))
    if commander:
        statement = statement.where(deposits_orm.Commander.name.ilike(f'%{commander}%'))

    return statement


def _map_row(row, back):
    """One table row of the Maps page; a Delete form unless already deleted - and only for a
    login that may delete (admin role; 2.0.91: a plain commander sees the Maps page too)."""
    if row.deleted_time:
        action = f'deleted {_e(_when(row.deleted_time))}'
    elif not _allowed(NEEDS_ADMIN):
        action = ''
    else:
        action = (f'<form method="post" action="/maps/{row.id}/delete">'
                  f'<input type="hidden" name="back" value="{_e(back)}">'
                  f'<button class="danger">Delete</button></form>')

    points = len(json.loads(row.points))

    return (f'<tr{" class=dim" if row.deleted_time else ""}>'
            f'<td>{_e(_name_of(row.body))}</td><td>{_e(_name_of(row.commander))}</td>'
            f'<td class="mono">{points}</td>'
            f'<td class="mono">{_e(_when(row.saved_time))}</td>'
            f'<td class="mono">{_e(_when(row.uploaded_time))}</td><td>{action}</td></tr>')


def _map_block(name, rows, back, open_all):
    """A folded system on the Maps page: count of live sets and drive points, their table.
    (Original 3.0.1.)"""
    rows.sort(key=lambda r: (_name_of(r.body), _name_of(r.commander)))
    live = [r for r in rows if r.deleted_time is None]
    summary = (f'{_plural(len(live), "map")} · '
               f'{_plural(sum(len(json.loads(r.points)) for r in live), "point")}')
    if len(rows) > len(live):
        summary += f' · {len(rows) - len(live)} deleted'
    header = _heads('Body', 'Shared by', 'Points', 'Saved', 'Uploaded', '')
    lines = ''.join(_map_row(r, back) for r in rows)

    return (f'<details class="sys"{" open" if open_all else ""}>'
            f'<summary><b>{_e(name)}</b><span class="mono dim">{summary}</span></summary>'
            f'<div class="scroll"><table class="spots">{header}{lines}</table></div></details>')


@app.get('/maps')
def maps_page(q: str = '', commander: str = ''):
    """The Maps page (original 3.0.0/3.0.1): what each commander shares per body, the newest 20
    without a search, a Delete per set. Rule: NEEDS_ADMIN (PAGE_NEEDS and NAV_NEEDS)."""
    with deposits_orm.SessionFactory() as session:
        limit = LIST_MAX if q or commander else NEWEST
        statement = _maps_statement(q, commander, limit)
        rows = session.scalars(statement).all()
        systems = {}
        for row in rows:
            systems.setdefault(_name_of(row.system) or '(no system)', []).append(row)
        back = '/maps?' + urllib.parse.urlencode({'q': q, 'commander': commander})
        blocks = ''.join(_map_block(name, systems[name], back, bool(q or commander))
                         for name in sorted(systems, key=str.lower))

    blocks = blocks or '<p class="dim" style="padding:12px 16px">Nothing found.</p>'
    capped = ''
    if len(rows) == limit == NEWEST:
        capped = (f'<p class="dim" id="capped">The newest {NEWEST} shown: search by system, '
                  f'body or commander for the rest.</p>')
    elif len(rows) == limit:
        capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>'

    return _page('Maps', f"""
<form method="get" action="/maps" class="acts">
<label for="q" class="dim">System or body</label><input id="q" name="q" value="{_e(q)}">
<label for="by" class="dim">Shared by</label>
<input id="by" name="commander" value="{_e(commander)}"><button class="primary">Find</button>
</form>
<p class="dim">{_plural(len(systems), "system")}, {_plural(len(rows), "map")}: the driven ground
each commander shares per body (plugin 9.0.0). A deleted map leaves every teammate's next download
and a resend from that commander does not bring it back. Undo: restore a backup.</p>{capped}
<div class="panel">{blocks}</div>""", '/maps')


@app.post('/maps/{map_id}/delete')
def delete_map(request: fastapi.Request, map_id: int, back: str = fastapi.Form('/maps')):
    """Delete a map set. The Maps page is open to every commander since 2.0.91; deleting is not:
    only a login with the admin role (`NEEDS_ADMIN`)."""
    if not _allowed(NEEDS_ADMIN):
        return _not_allowed(_admin.get(None))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.MapSet, map_id)
        if row is None:
            raise fastapi.HTTPException(404)

        if row.deleted_time is None:
            row.deleted_time = _now()
            row.points = row.centres = '[]'
            row.rev = deposits_util.top_map_rev(session) + 1
            session.commit()
            _log(f'map {map_id} deleted')

    return _back(back if back.startswith('/maps') else '/maps')


@app.get('/statistics')
def statistics():
    """Spots found so far (2.0.88, from the original 2.4.0): totals, and per material how many
    have 1 to 6 and more rigs."""
    with deposits_orm.SessionFactory() as session:
        materials, depleted = deposits_stats.by_material(session)

    found = sum(spots.total for spots in materials)
    medals = sum(sum(spots.rigs[min(MEDALS):]) for spots in materials)
    no_rigs = sum(spots.rigs[0] for spots in materials)
    names = {spots.material for spots in materials}
    missing = [name for name in deposits_stats.WORTH if name not in names]
    known = len(deposits_stats.WORTH)

    heads = ((found, 'spots found so far'), (found - depleted, 'not depleted'),
             (medals, f'with {min(MEDALS)} rigs or more'),
             (f'{known - len(missing)} of {known}', 'materials'))
    totals = ''.join(f'<p><b>{number}</b>{text}</p>' for number, text in heads)
    key = ''.join(f'<span><i class="dot r{n}" aria-hidden="true"></i>{text}</span>'
                  for n, text in enumerate(RIG_PARTS, 1))

    rows = ''.join(_share_row(s) for s in materials if sum(s.rigs[1:]) >= BAR_MIN)
    few = ', '.join(f'{_e(s.material)} {sum(s.rigs[1:])}'
                    for s in materials if sum(s.rigs[1:]) < BAR_MIN)
    notes = ''
    if few:
        notes += f'<p class="dim" id="few">Under {BAR_MIN} spots, too few for a bar: {few}.</p>'
    if no_rigs:
        notes += (f'<p class="dim" id="no-rigs">{_plural(no_rigs, "spot")} without a rig count: '
                  f'only in the total.</p>')
    if missing:
        notes += (f'<details class="more" id="missing"><summary>'
                  f'{_plural(len(missing), "material")} not found yet</summary>'
                  f'<p>{", ".join(missing)}</p></details>')

    return _page('Statistics', f"""<section class="panel stats"><div class="heads">{totals}</div>
<div class="rigkey">{key}</div><ul class="share">{rows}</ul>{notes}</section>""", '/statistics')


def _day(moment, now):
    """Day of `moment` (UTC): Today, Yesterday or the date."""
    days = (now.date() - moment.date()).days

    return {0: 'Today', 1: 'Yesterday'}.get(days, f'{moment:%Y-%m-%d}')


def _rigs_text(rigs):
    """'3 rigs'; from 4 on with the medal as a dot and a word."""
    if not rigs:
        return 'rigs unknown'

    medal = _medal(rigs)
    if not medal:
        return _plural(rigs, 'rig')

    return f'<i class="dot r{min(rigs, 6)}" aria-hidden="true"></i>{rigs} rigs, {medal}'


def _find_card(find, now):
    """Status card of the find of the day; `find` None: no find yet."""
    head = ('<div class="card stat day" id="fod"><span class="label">Find of the day '
            '<span class="fod">FOD</span></span>')
    if find is None:
        return f'{head}<b>-</b><span class="dim">none yet</span></div>'

    worth = f'{deposits_stats.WORTH[find.material]:,}'

    return (f'{head}<b>{_e(find.material)}</b>'
            f'<span class="dim">{_plural(find.rigs, "rig")} × {worth} Cr/t<br>'
            f'<span class="clip">{_e(find.commander or "?")}, {_e(find.body or "?")}</span><br>'
            f'{_day(find.found, now)}</span></div>')


def _latest_section(finds, best, now):
    """Control room: the newest finds; `best`, the find of the day, with its badge."""
    if not finds:
        return ''

    rows = ''
    for find in finds:
        badge = ' <span class="fod">FOD</span>' if best and find.id == best.id else ''
        rows += (f'<li><span><b>{_e(find.commander or "?")}</b> spotted '
                 f'<b>{_e(find.material or "?")}</b>{badge}</span>'
                 f'<span class="dim">{_e(find.body or "?")}</span>'
                 f'<span>{_rigs_text(find.rigs)}</span>'
                 f'<span class="dim">{_day(find.found, now)}</span></li>')

    return ('<section id="latest"><h2>Latest finds</h2>'
            f'<ul class="panel finds">{rows}</ul></section>')


def _spot_edges(span, now):
    """Start of every bar of a SPOT_SPANS range, oldest first, then the end of the newest (UTC).
    The newest bar holds `now`."""
    bars, width, _ = SPOT_SPANS[span]
    if width is None:
        month = now.year * 12 + now.month
        return [datetime.datetime((m - 1) // 12, (m - 1) % 12 + 1, 1)
                for m in range(month - bars + 1, month + 2)]

    hour = now.replace(minute=0, second=0, microsecond=0)
    if width < datetime.timedelta(days=1):
        end = hour + width
    else:
        end = hour.replace(hour=0) + datetime.timedelta(days=1)

    return [end - width * n for n in range(bars, -1, -1)]


def _spot_counts(session, edges):
    """Live deposits per bar, by the time they were marked (None: uploaded)."""
    Deposit = deposits_orm.Deposit
    scouted = sa.func.coalesce(Deposit.marked_time, Deposit.uploaded_time)
    statement = (sa.select(scouted)
                 .where(Deposit.deleted_time.is_(None))
                 .where(scouted >= edges[0])
                 .where(scouted < edges[-1]))

    counts = [0] * (len(edges) - 1)
    for moment in session.scalars(statement):
        counts[bisect.bisect_right(edges, moment) - 1] += 1

    return counts


def _spots_section(span, edges, counts):
    """Control room: bars of the spots scouted, each with its number, and filter links."""
    width = SPOT_SPANS[span][1]
    names, ticks = [], []
    for start, end in zip(edges, edges[1:]):
        if width is None:
            names.append(f'{start:%Y-%m}')
            ticks.append(f'{start:%Y-%m}')
        elif width < datetime.timedelta(days=1):
            names.append(f'{start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC')
            ticks.append(f'{start:%H:%M}')
        else:
            last = end - datetime.timedelta(days=1)
            names.append(f'{start:%Y-%m-%d}' + (f' to {last:%Y-%m-%d}' if last > start else ''))
            ticks.append(f'{start:%m-%d}')

    # 86 %: the rest is for the number above the highest bar.
    scale = 86 / max(1, *counts)
    every = math.ceil(len(counts) / 12)
    columns = ''
    for n, count in enumerate(counts):
        height = f'{count * scale:.1f}%'
        bar = f'<b style="height:{height}"></b>' if count else ''
        tick = f'<small>{ticks[n]}</small>' if (len(counts) - 1 - n) % every == 0 else ''
        late = ' late' if n >= len(counts) / 2 else ''
        tip = f'{_plural(count, "spot")} · {names[n]}'
        columns += (f'<div class="col{late}" role="img" aria-label="{tip}" data-tip="{tip}">{bar}'
                    f'<span style="bottom:{height}">{count}</span>{tick}</div>')

    links = ''
    for value in SPOT_SPANS:
        here = ' class="on" aria-current="true"' if value == span else ''
        # 2.0.91: the control room is /home since 2.0.68 - "/?spots=" only sent the admin on to
        # the start page, so the range could not be switched.
        links += f'<a href="/home?spots={value}#spots"{here}>{value}</a>'

    many = ' many' if len(counts) > 13 else ''

    return f"""<section id="spots"><div class="bar"><h2>Spots scouted</h2>
<span class="dim"><b id="spots-total">{sum(counts)}</b> in the last {SPOT_SPANS[span][2]},
by the time they were marked (UTC)</span>
<div class="filter" aria-label="Range">{links}</div></div>
<div class="panel chart"><div class="plot{many}">{columns}</div></div></section>"""

def _role_filter(commanders, waiting, role):
    """Links All / Admins / Users with their numbers; `role` ('', 'admin', 'user', 'waiting')
    marked. Link not opened (`waiting`: commander ids) only when there are any."""
    links = []
    for value, label in (('', 'All'), ('admin', 'Admins'), ('user', 'Users')):
        count = sum(1 for c in commanders if value in ('', c.role.name))
        here = ' class="on" aria-current="page"' if value == role else ''
        query = f'?role={value}' if value else ''
        links.append(f'<a href="/commanders{query}"{here}>{label} {count}</a>')

    if waiting or role == 'waiting':
        here = ' class="on" aria-current="page"' if role == 'waiting' else ''
        links.append(f'<a href="/commanders?role=waiting"{here}>Link not opened {len(waiting)}</a>')

    return f'<div class="filter" aria-label="Show">{"".join(links)}</div>'


def _invite_box(here_only, name='', error=''):
    """The form for a new commander; `name` and `error` after a refused one. It always shows the
    access key at once (2.0.66): the one-time link is gone, it was only a detour to the same key -
    a link that works once, runs out, and that a mail scanner can burn."""
    trial_options = ''.join(f'<option value="{d}">after {d} days</option>' for d in TRIAL_DAYS)
    if error:
        error = f'<p class="bad">{_e(error)}</p>'
    remote = ('' if here_only else
              '<p class="dim">The key is shown here once. Copy it and send it to them - by mail, '
              'in Discord, however you like; it is a secret.</p>')

    return f"""
<form method="post" action="/commanders" class="box"><h2>Invite a commander</h2>{error}{remote}
<label><b>CMDR name</b>
<input id="new-name" name="name" maxlength="{MAX_NAME}" value="{_e(name)}" required></label>
<fieldset class="choice"><legend>What may they do?</legend>
<label><input type="radio" name="rights" value="full" checked><b>Full member</b>
<span>Uploads their spots and receives the team's spots.</span></label>
<label><input type="radio" name="rights" value="trial"><b>Trial: upload only</b>
<span>Receives the team's spots later. <select name="trial" aria-label="Team's spots">
{trial_options}<option value="open">when I allow it</option></select></span></label></fieldset>
<button class="primary">Add and show the key</button></form>"""


def _crew_page(here_only, box, role=''):
    """The commanders page with `box` on top of the list. An invited admin gets its own names
    only (2.0.83); the main login gets every name."""
    with deposits_orm.SessionFactory() as session:
        commanders, gone, spotted = _crew(session)
        if not _is_main():
            own = {c.id for c in _own_names()}
            commanders = [c for c in commanders if c.id in own]
        accounts = {a.id: a for a in session.scalars(sa.select(deposits_orm.Account))}
        logins = {c.id: accounts.get(c.account_id) for c in commanders}
        links = {}      # no one-time links any more (2.0.66); the cards show the key instead
        # 2.0.81: the devices (upload tokens) of every name, for the card's list
        devices = {c.id: deposits_util.devices(session, c, _now()) for c in commanders}

    active = sum(1 for c in commanders if c.active)
    waiting = [c.id for c in commanders if c.active and c.id in links]
    now = _now()

    listed = [c for c in commanders
              if role in ('', c.role.name) or (role == 'waiting' and c.id in waiting)]
    # 2.0.83: an invited admin sees its own names; the main login sees the whole server.
    own_ids = set() if _is_main() else {c.id for c in _own_names()}
    cards = ''.join(_commander_card(c, spotted, now, logins.get(c.id), links.get(c.id), here_only,
                                    devices.get(c.id, ()), own=c.id in own_ids)
                    for c in listed)
    if not cards:
        none = {'admin': 'No admins yet: Make admin on a card.',
                'waiting': 'Every link was opened.'}.get(role, 'None yet: invite one above.')
        cards = f'<p class="dim">{none}</p>'
    gone_text = f' · {gone} deleted' if gone else ''

    return _page('Commanders', f"""{box}
<p class="dim">{active} active · {len(commanders) - active} disabled{gone_text}</p>
{_role_filter(commanders, waiting, role)}
<div class="cards crew">{cards}</div>""", '/commanders')


@app.get('/commanders')
def commanders_page(request: fastapi.Request, role: str = ''):
    role = role if role in ('admin', 'user', 'waiting') else ''
    here_only = _here_only(request)

    return _crew_page(here_only, _invite_box(here_only), role)


def _hand_over(request, session, commander, note='', key=None):
    """Box with a new access key, shown once (2.0.66 - the one-time link is gone). Since 2.0.80
    the key is not stored, only its hash, so this box is the only place it appears. The caller
    makes the key (deposits_util.set_access_key) and commits."""
    name = _e(commander.name)
    another = '<p><a href="/commanders">Invite another</a></p></section>'
    where = (f' The server URL goes in as {_e(TEAM_URL)}.' if TEAM_URL else '')

    return f"""<section class="box hot"><h2>Access key of {name}</h2>{note}
<p>Send it to them privately; it goes into RhinoSpotter's Settings, Access Key.{where}</p>
{_copy(key or '')}
<p class="dim">Shown only now: the database keeps a hash of it, not the key. The same key goes
into every machine's plugin - each one gets a device of its own, and a new key ends none of
them. A key that is lost is replaced on the commander's card.</p>{another}"""


def _trial_until(trial):
    """`trial` form value -> Commander.trial_until. Raises HTTPException 400."""
    if trial == 'open':
        return deposits_orm.TRIAL_OPEN

    if trial in [str(d) for d in TRIAL_DAYS]:
        return _now() + datetime.timedelta(days=int(trial))

    if trial == '':
        return None

    raise fastapi.HTTPException(400)


@app.post('/commanders')
async def add_commander(request: fastapi.Request):
    name = request.state.form.get('name', '')
    trial = request.state.form.get('trial', '')
    rights = request.state.form.get('rights', '')
    here_only = _here_only(request)
    name = name.strip()
    if not _name_ok(name):
        error = f'Name: 1 to {MAX_NAME} characters, no control characters.'
        return _crew_page(here_only, _invite_box(here_only, name[:MAX_NAME], error))

    # The form sends the trial's date with Full member, too.
    if rights not in ('', 'full', 'trial') or (rights == 'trial' and not trial):
        raise fastapi.HTTPException(400)

    until = None if rights == 'full' else _trial_until(trial)
    note = ''
    if until:
        note = (f'<p class="warn">Upload only for now; team download '
                f'{deposits_util.trial_end(until)}.</p>')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        try:
            commander = deposits_util.add_commander(session, name, trial_until=until)
        except ValueError:
            error = f'{name} exists already.'
            return _crew_page(here_only, _invite_box(here_only, name, error))

        # 2.0.80: the key is shown once and never again (upstream 2.2.0). The database keeps a
        # hash of it, so this page is the only copy - until the card's "New key" replaces it.
        box = _hand_over(request, session, commander, note,
                         key=deposits_util.set_access_key(session, commander))
        session.commit()

    _log(f'commander {name!r} added{", upload only for now" if until else ""}')

    return _crew_page(here_only, box)


def _copy(text):
    """`text` with a copy button."""
    return (f'<p class="key"><code>{_e(text)}</code>'
            f'<button type="button" class="primary copy">Copy</button></p>'
            f'<script>{COPY_JS}</script>')


def _once(who, more=''):
    """Warning above a new one-time link: `who` is to open it, not the admin."""
    return f'<p class="once">One-time link: only {_e(who)} should open it.{more}</p>'


def _live_commander(session, commander_id):
    """The commander row, not deleted. Raises HTTPException 404."""
    commander = session.get(deposits_orm.Commander, commander_id)
    if commander is None or commander.deleted_time is not None:
        raise fastapi.HTTPException(404)

    return commander


@app.post('/commanders/{commander_id}/active')
async def set_active(request: fastapi.Request, commander_id: int):
    # The form sends the value the commander should have afterwards: "1" enables, "0" disables.
    # bool("0") is True, so the text has to be compared, not the string's truthiness (every click
    # on "Disable" enabled the commander instead - e2e/requests check 13 caught it).
    active = request.state.form.get('active', '') == '1'
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)
        commander.active = active
        session.commit()

    _log(f'commander {commander.name!r} {"enabled" if active else "disabled"}')

    return _back('/commanders')


# POST: the key stays out of the browser history and of links from other sites.
@app.post('/commanders/{commander_id}/key')
def show_key(request: fastapi.Request, commander_id: int):
    here_only = _here_only(request)
    with deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

    # 2.0.80 (upstream 2.2.0): no key is shown any more, not even in part. A key that is lost or
    # was seen by someone else is replaced; this page only asks before that.
    name = _e(commander.name)

    return _page(f'New key for {commander.name}', f"""<p>Keys are not shown: the database
keeps a hash of a key, not the key itself. A lost key is replaced.</p>
<p class="warn">The key {name} has now stops working at once. A plugin that has not sent its
key yet gets nothing until the new one is in its RhinoSpotter. The devices already on the list
keep working - their tokens do not belong to the key.</p>
<form method="post" action="/commanders/{commander_id}/new-key">
<button class="danger">Replace the key</button></form>
<p><a href="/commanders">Back to the commanders</a></p>""", '/commanders')


# One POST replaces the key. A double click makes a second key, and the first one is then the
# lost one - the page shows only the newest (2.0.80).
@app.post('/commanders/{commander_id}/new-key')
async def new_key(request: fastapi.Request, commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        key = deposits_util.set_access_key(session, commander)
        box = _hand_over(request, session, commander,
                         '<p>The old key no longer works.</p>', key=key)
        session.commit()

    here_only = _here_only(request)
    _log(f'new access key for commander {commander.name!r}, shown')

    return _crew_page(here_only, box)


@app.post('/commanders/{commander_id}/blacklist')
async def blacklist_switch(request: fastapi.Request, commander_id: int):
    """Exempt a name from the blacklist, or stop the exemption (2.0.80, upstream 2.2.0). The
    admin's own switch: the spots of a blacklisted system are hidden from everyone else."""
    on = request.state.form.get('on', '') == '1'
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)
        commander.gets_blacklisted = on
        deposits_util.audit(session, 'commander.blacklist',
                            actor=_admin.get(None) or 'main',
                            subject=commander.name, commander_id=commander.id,
                            detail='exempt' if on else 'not exempt')
        session.commit()

    _log(f'{commander.name!r} {"exempt from" if on else "not exempt from"} the blacklist')

    return _crew_page(_here_only(request), '')


@app.post('/commanders/{commander_id}/devices/{token_id}/name')
async def name_device(request: fastapi.Request, commander_id: int, token_id: int):
    """Give one of a commander's devices the name the admin wants to see in the list (2.0.81)."""
    label = request.state.form.get('label', '')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)
        token = session.get(deposits_orm.UploadToken, token_id)
        if token is None or token.commander_id != commander.id:
            raise fastapi.HTTPException(404)

        deposits_util.rename_device(session, token, label)
        deposits_util.audit(session, 'device.name', actor=_admin.get(None) or 'main',
                            subject=commander.name, commander_id=commander.id,
                            detail=label.strip())
        session.commit()

    _log(f'device {token_id} of {commander.name!r} named {label.strip()!r}')

    return _crew_page(_here_only(request), '')


@app.post('/commanders/{commander_id}/devices/{token_id}/drop')
async def drop_device(request: fastapi.Request, commander_id: int, token_id: int):
    """End one device's token: that plugin has to send its access key again (2.0.81). The page
    that asks first carries confirm=drop - a bare POST without it only asks."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)
        token = session.get(deposits_orm.UploadToken, token_id)
        if token is None or token.commander_id != commander.id:
            raise fastapi.HTTPException(404)

        label = token.label or f'token {token.id}'
        if request.state.form.get('confirm', '') != 'drop':
            return _page(f'End {label}?', f"""<p>The device {_e(label)} of
{_e(commander.name)} then gets nothing more through: its plugin has to send the access key
once again. Nothing else changes - the name, its spots and its other devices stay.</p>
<form method="post" action="/commanders/{commander_id}/devices/{token_id}/drop">
<input type="hidden" name="confirm" value="drop">
<button class="danger">End this device</button></form>
<p><a href="/commanders">Back to the commanders</a></p>""", '/commanders')

        deposits_util.drop_device(session, token)
        deposits_util.audit(session, 'device.drop', actor=_admin.get(None) or 'main',
                            subject=commander.name, commander_id=commander.id, detail=label)
        session.commit()

    _log(f'device {label!r} of {commander.name!r} ended')

    return _crew_page(_here_only(request), '')


@app.post('/commanders/{commander_id}/delete')
async def delete_commander(request: fastapi.Request, commander_id: int):
    confirm = request.state.form.get('confirm', '')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        _may_change(commander)

        if confirm.strip() != commander.name:
            message = f'Type the name {_e(commander.name)} exactly to delete.'
            return _page('Commander not deleted', f'<p class="bad">{message}</p>')

        deposits_util.delete_commander(session, commander, _now())
        session.commit()

    _log(f'commander {commander.name!r} deleted')

    return _back('/commanders')


@app.post('/commanders/{commander_id}/trial')
def end_trial(commander_id: int):
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.trial_until = None
        session.commit()

    _log(f'commander {commander.name!r} team download allowed')

    return _back('/commanders')


@app.post('/commanders/{commander_id}/role', dependencies=[fastapi.Depends(_main_login)])
async def set_role(request: fastapi.Request, commander_id: int):
    role = request.state.form.get('role', '')
    if role not in deposits_orm.ROLES:
        raise fastapi.HTTPException(400)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = _live_commander(session, commander_id)
        commander.role = deposits_util.lookup(session, deposits_orm.Role, role)

        session.commit()

    _log(f'commander {commander.name!r} role {role}')

    return _back('/commanders')


def _here_only(request):
    """Whether the admin page is open under an address of this PC: a link made there opens for
    nobody else."""
    return request.url.hostname in ('127.0.0.1', 'localhost', '::1')


def _link(request, path):
    """(whole address of `path` as this admin page is open, HTML warning when that address works
    only on this PC)."""
    here_only = ''
    if _here_only(request):
        here_only = ('<p class="warn">This address works only on this PC. For someone else: '
                     'open the admin page at its own address and make the link there.</p>')

    return f'{request.url.scheme}://{request.headers.get("host")}{path}', here_only



# --- Accounts and the commander's own pages ------------------------------------------------
def _may_admin():
    """Whether this request may open the admin pages: the main login, or a commander whose
    role is admin."""
    who = _admin.get(None)
    if who is None:
        return False
    if who == '':
        return True

    commander = deposits_login.commander_of_by_name(who)

    return commander is not None and commander.role is not None and commander.role.name == 'admin'


def _is_main():
    """Whether the request comes from the main login (ADMIN_PASSWORD, the account "--")."""
    return _admin.get(None) == ''


def _flash(text, bad=False):
    """A sentence for the page the next redirect lands on."""
    if text:
        _MESSAGES.set(text)


def _pending_message():
    """The sentence a view left for this request with _flash(), or ''."""
    return _MESSAGES.get()


_MESSAGES = contextvars.ContextVar('messages', default='')


def _note_box(request, text, bad=False):
    """Message above a page's body from `?done=`/`?error=` (the words are fixed, not echoed).
    A sentence the view set with _flash() counts when the URL names no message."""
    if text:
        return text

    said, is_bad = _MESSAGES.get()

    return said if said and (is_bad == bool(bad)) else ''


def _account_rows(session):
    """(account, its commanders, live deposits) for every account, the main login first."""
    commanders = session.scalars(sa.select(deposits_orm.Commander)
                                 .where(deposits_orm.Commander.deleted_time.is_(None))
                                 .order_by(deposits_orm.Commander.name)).all()
    spotted = dict(session.execute(
        sa.select(deposits_orm.Deposit.commander_id, sa.func.count(deposits_orm.Deposit.id))
        .where(deposits_orm.Deposit.deleted_time.is_(None))
        .group_by(deposits_orm.Deposit.commander_id)).all())

    names = {}
    for commander in commanders:
        names.setdefault(commander.account_id, []).append(commander)

    accounts = session.scalars(sa.select(deposits_orm.Account)
                               .order_by(deposits_orm.Account.id)).all()

    return [(account, names.get(account.id, []), spotted) for account in accounts]


def _account_state(account):
    """What this account may do now, as a badge."""
    if account.password_hash is None:
        return '<span class="badge off">no password yet</span>'

    if account.must_change_pw:
        return '<span class="badge off">must set a password</span>'

    if account.approved_time is None:
        return '<span class="badge trial">waiting for approval</span>'

    return '<span class="badge">ready</span>'


@app.get('/accounts')
def accounts_page(done: str = '', error: str = ''):
    """Every login of this server: its names, its state, and the way to delete it."""
    if not _may_admin():
        return _not_allowed(_admin.get(None))

    with deposits_orm.SessionFactory() as session:
        rows = _account_rows(session)
        loose = session.scalars(sa.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.deleted_time.is_(None),
                                       sa.or_(deposits_orm.Commander.account_id.is_(None),
                                              deposits_orm.Commander.account_id
                                              == deposits_orm.ACCOUNT_SYSTEM[0]))
                                .order_by(deposits_orm.Commander.name)).all()

    cards = []
    for account, names, spotted in rows:
        main = account.id == deposits_orm.ACCOUNT_SYSTEM[0]
        who = ', '.join(f'{_e(c.name)} <span class="dim">({_plural(spotted.get(c.id, 0), "spot")})'
                        f'</span>' for c in names) or '<span class="dim">no name</span>'
        # A name without an account of its own can be given to this one (an alt of the player),
        # and a name that is in this account can be given back its own. The name is chosen from a
        # list: a button per name on every card said "Take in <name>" on each of them, so the
        # card it belonged to was not visible.
        move = ''
        if loose and not main:
            options = ''.join(f'<option value="{_e(c.name)}">{_e(c.name)}</option>'
                              for c in loose)
            move += (f'<form method="post" action="/accounts/{account.id}/link" class="inline">'
                     f'<select name="commander" aria-label="Commander name">{options}</select>'
                     f'<button>Take in this name</button></form>')
        move += ''.join(
            f'<form method="post" action="/accounts/{account.id}/unlink" class="inline">'
            f'<input type="hidden" name="commander" value="{_e(c.name)}">'
            f'<button>Give {_e(c.name)} its own login</button></form>'
            for c in names if not main and not c.is_main)

        delete = ''
        if not main:
            delete = (
                f'<details class="del"><summary>Delete</summary>'
                f'<form method="post" action="/accounts/{account.id}/delete">'
                f'<p class="dim">This ends the login and every session of the account. '
                f'The commander names stay, with their spots.</p>'
                f'<input name="confirm" aria-label="Account name" '
                f'placeholder="type {_e(account.name)}" required>'
                f'<button class="danger">Delete the account</button></form></details>')

        reset = ''
        if not main:
            reset = (f'<form method="post" action="/accounts/{account.id}/password" '
                     f'class="inline"><button>New password</button></form>')

        cards.append(
            f'<div class="card"><div class="head"><b>{_e(account.name)}</b>'
            f'{_account_state(account)}</div>'
            f'<p class="dim">Names: {who}</p>'
            f'<p class="dim">Created {_when(account.created_time) or "-"} · '
            f'last login {_when(account.last_login) or "never"}</p>'
            f'<p class="dim">{"Admin login: ADMIN_PASSWORD in .env on the server." if main else ""}'
            f'{"Discord: linked" if account.discord_id else ""}'
            f'{" · two-step: on" if account.totp_secret else ""}</p>'
            f'{move}{reset}{delete}</div>')

    message = ''
    if done == 'delete':
        message = 'The account is deleted.'
    elif done == 'link':
        message = 'The name is in this login now.'
    elif done == 'unlink':
        message = 'The name has its own login now: it sets a password on its next login.'

    make = ''
    if _is_main():
        make = (f'<form method="post" action="/accounts/new" class="box">'
                f'<h2>New account</h2>'
                f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                f'<label><b>Commander name</b><input name="name" maxlength="{MAX_NAME}" '
                f'placeholder="the name they upload with" required></label>'
                f'<p class="dim">The password is made at random and shown once. The person has '
                f'to set its own password on the first login; the access key is made fresh.</p>'
                f'<button class="primary">Make the account</button></form>')

    return _page('Accounts', (
        make +
        f'<p class="dim">One login per player, with one or more commander names. '
        f'A new name is made on <a href="/commanders">Commanders</a>.</p>'
        f'<div class="cards crew">{"".join(cards)}</div>'),
        '/accounts', message=message or error or _pending_message())


@app.post('/accounts/new')
async def new_account(request: fastapi.Request):
    """A new login with a random password (shown once), a commander name with a fresh access key
    and `must_change_pw`: the person replaces the password on its first login."""
    form = request.state.form
    name = _form_get(form, 'name').strip()

    if not _is_main():
        return _not_allowed(_admin.get(None))

    if not _name_ok(name):
        return _back('/accounts?error=' + urllib.parse.quote('That name cannot be used.'))

    password = deposits_auth.random_password()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        taken = session.scalar(sa.select(deposits_orm.Commander)
                               .where(deposits_orm.Commander.name == name,
                                      deposits_orm.Commander.deleted_time.is_(None)))
        if taken is not None:
            return _back('/accounts?error=' + urllib.parse.quote(
                f'"{name}" exists already.'))

        account = deposits_orm.Account(name=name,
                                       created_time=datetime.datetime.now(),
                                       password_hash=deposits_auth.hash_password(password),
                                       approved_time=datetime.datetime.now(),
                                       must_change_pw=True)
        session.add(account)
        session.flush()

        role = deposits_util.lookup(session, deposits_orm.Role, 'user')
        commander = deposits_orm.Commander(
            name=name, access_key=deposits_util.access_key_hash(deposits_util.new_access_key()),
            active=True, role=role, account_id=account.id, is_main=True,
            added_time=datetime.datetime.now())
        session.add(commander)
        session.flush()

        deposits_util.audit(session, 'account.new', actor=_admin.get(None) or 'main',
                            subject=name, account_id=account.id,
                            detail={'name': name, 'commander_id': commander.id})
        session.commit()
        account_id, commander_id = account.id, commander.id

    _log(f'account {name!r} made, commander {commander_id}')

    # The password is in this page and nowhere else: not in the log, not in the db in clear.
    body = (f'<h2>Account made: {_e(name)}</h2>'
            f'<p class="bad">This password is shown once. Copy it now and hand it over; '
            f'it cannot be shown again.</p>'
            f'<p class="mono" style="font-size:18px;padding:10px;background:#111;'
            f'border-radius:6px;display:inline-block">{_e(password)}</p>'
            f'<p class="dim">The person logs in with this name and password and has to set '
            f'a new password right away. The access key is on the profile under '
            f'&quot;My profile&quot; after that.</p>'
            f'<p><a class="button" href="/accounts">Back to Accounts</a></p>')

    return _page('Account made', body, '/accounts', admin=True)


@app.post('/accounts/{account_id}/password')
async def reset_password(request: fastapi.Request, account_id: int):
    """Set a new random password for a login (shown once) and make it change it: `must_change_pw`
    is set again, so the old password cannot be used after this."""
    if not _is_main():
        return _not_allowed(_admin.get(None))

    if account_id == deposits_orm.ACCOUNT_SYSTEM[0]:
        return _not_allowed(_admin.get(None))

    password = deposits_auth.random_password()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        if account is None:
            raise fastapi.HTTPException(404)

        account.password_hash = deposits_auth.hash_password(password)
        account.must_change_pw = True
        # Every other session of that login ends: the password changed.
        session.execute(sa.delete(deposits_orm.Session)
                        .where(deposits_orm.Session.account_id == account.id))
        deposits_util.audit(session, 'password.reset', actor=_admin.get(None) or 'main',
                            subject=account.name, account_id=account.id)
        name = account.name
        session.commit()

    _log(f'password of account {name!r} reset')

    body = (f'<h2>New password for {_e(name)}</h2>'
            f'<p class="bad">Shown once. Copy it now and hand it over; it cannot be shown '
            f'again.</p>'
            f'<p class="mono" style="font-size:18px;padding:10px;background:#111;'
            f'border-radius:6px;display:inline-block">{_e(password)}</p>'
            f'<p class="dim">The login ends its other sessions, and the person has to set '
            f'a new password right after signing in.</p>'
            f'<p><a class="button" href="/accounts">Back to Accounts</a></p>')

    return _page('Password set', body, '/accounts', admin=True)


@app.post('/accounts/{account_id}/delete')
async def delete_account(request: fastapi.Request, account_id: int):
    """Delete a login: its sessions end, the names stay (with their spots)."""
    confirm = request.state.form.get('confirm', '')
    if not _is_main():
        return _not_allowed(_admin.get(None))

    if account_id == deposits_orm.ACCOUNT_SYSTEM[0]:
        return _not_allowed(_admin.get(None))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        if account is None:
            raise fastapi.HTTPException(404)

        if confirm.strip() != account.name:
            return _page('Account not deleted', (
                f'<p class="bad">Type the name {_e(account.name)} exactly to delete the '
                f'account.</p><p><a class="button" href="/accounts">Back</a></p>'), '/accounts')

        name = account.name
        session.execute(sa.update(deposits_orm.Commander)
                        .where(deposits_orm.Commander.account_id == account.id)
                        .values(account_id=None))
        session.execute(sa.delete(deposits_orm.Session)
                        .where(deposits_orm.Session.account_id == account.id))
        deposits_util.audit(session, 'account.delete', actor=_admin.get(None) or 'main',
                            subject=name, account_id=account.id)
        session.delete(account)
        session.commit()

    _log(f'account {name!r} deleted')

    return _back('/accounts?done=delete')


def _link_question(account, commander, owner, spots):
    """The page that asks before a name that already has a login of its own is moved to another
    account: with its password that login would keep, but without any name."""
    here = f'<a href="/accounts">{_e(account.name)}</a>'
    there = f'<b>{_e(owner.name)}</b>' if owner is not None else 'no account'
    body = (f'<h2>{_e(commander.name)} has a login of its own</h2>'
            f'<p>The name <b>{_e(commander.name)}</b> belongs to the login {there}'
            + (f', with a password' if owner is not None and owner.password_hash else '')
            + f'. It has {_plural(spots, "spot")}.</p>'
            f'<p>Taking it into {here} moves the name and its spots. The other login stays, but '
            f'<b>with no commander name left</b> - whoever uses it cannot log in any more.</p>'
            f'<form method="post" action="/accounts/{account.id}/link" class="box">'
            f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
            f'<input type="hidden" name="commander" value="{_e(commander.name)}">'
            f'<input type="hidden" name="yes" value="1">'
            f'<button class="danger">Yes, take it into {_e(account.name)}</button></form>'
            f'<p><a class="button" href="/accounts">No, leave it as it is</a></p>')

    return _page('Take in a name?', body, '/accounts', admin=True)


@app.post('/accounts/{account_id}/link')
async def link_name(request: fastapi.Request, account_id: int):
    """Give a commander name to this login (an alt of the player): its spots come along.

    A name whose account has a password of its own is asked about first (`yes=1`): moving it
    would leave that login without a name, and it could not log in any more. That is how
    "Lea McKelly" lost her login on 2026-12-16.
    """
    if not _is_main():
        return _not_allowed(_admin.get(None))

    form = request.state.form
    name = _form_get(form, 'commander').strip()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        commander = session.scalar(sa.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == name,
                                          deposits_orm.Commander.deleted_time.is_(None)))
        if account is None or commander is None:
            return _back('/accounts?error=' + urllib.parse.quote('No commander of that name.'))

        if account.id == deposits_orm.ACCOUNT_SYSTEM[0]:
            return _back('/accounts?error=' + urllib.parse.quote(
                'The admin login takes no commander name.'))

        owner = (session.get(deposits_orm.Account, commander.account_id)
                 if commander.account_id is not None else None)
        owner_name = owner.name if owner is not None else None
        owner_has_password = bool(owner.password_hash) if owner is not None else False
        # Its own login, with a password, and not this one: that one would be left behind.
        alone = bool(owner is not None and owner.id != account.id
                     and owner.id != deposits_orm.ACCOUNT_SYSTEM[0] and owner_has_password)
        if alone and _form_get(form, 'yes') != '1':
            spots = session.scalar(sa.select(sa.func.count(deposits_orm.Deposit.id))
                                   .where(deposits_orm.Deposit.commander_id == commander.id,
                                          deposits_orm.Deposit.deleted_time.is_(None)))
            return _link_question(account, commander, owner, spots)

        was = owner_name
        commander.account_id, commander.is_main = account.id, False
        deposits_util.audit(session, 'account.link', actor=_admin.get(None) or 'main',
                            subject=commander.name, account_id=account.id,
                            detail={'name': commander.name, 'was': was, 'confirmed': alone})
        session.commit()

    _log(f'commander {name!r} given to account {account_id}')

    return _back('/accounts?done=link')


@app.post('/accounts/{account_id}/unlink')
async def unlink_name(request: fastapi.Request, account_id: int):
    """Give one of the login's names its own login again: the spots stay with the name."""
    if not _is_main():
        return _not_allowed(_admin.get(None))

    if account_id == deposits_orm.ACCOUNT_SYSTEM[0]:
        return _not_allowed(_admin.get(None))

    name = request.state.form.get('commander', '').strip()
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.scalar(sa.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == name,
                                          deposits_orm.Commander.account_id == account_id))
        if commander is None:
            return _back('/accounts?error=' + urllib.parse.quote('That name is not in this '
                                                                'login.'))

        # The login gets the name the commander has (its commander name is one of the login's
        # names, as the login of a new name is called after it). The commander name itself is the
        # player's and stays: a taken login name gets a number.
        login_name, number = commander.name, 2
        while session.scalar(sa.select(deposits_orm.Account)
                             .where(deposits_orm.Account.name == login_name)) is not None:
            login_name = f'{commander.name} {number}'
            number += 1

        own = deposits_orm.Account(name=login_name, created_time=_now(),
                                   approved_time=_now(), must_change_pw=True)
        session.add(own)
        session.flush()
        commander.account_id, commander.is_main = own.id, True
        deposits_util.audit(session, 'account.unlink', actor=_admin.get(None) or 'main',
                            subject=commander.name, account_id=own.id,
                            detail={'name': commander.name})
        session.commit()

    _log(f'commander {name!r} got its own login (account {own.id})')

    return _back('/accounts?done=unlink')


# --- Groups ------------------------------------------------------------------------------
def _groups_of(session):
    """[(group, [members])] for every group, by name; each member with its commander."""
    members = session.scalars(sa.select(deposits_orm.GroupMember)).all()
    by_group = {}
    for member in members:
        by_group.setdefault(member.group_id, []).append(member)

    commanders = {c.id: c for c in session.scalars(
        sa.select(deposits_orm.Commander).where(deposits_orm.Commander.deleted_time.is_(None)))}

    groups = session.scalars(sa.select(deposits_orm.Group)
                             .order_by(deposits_orm.Group.name)).all()

    out = []
    for group in groups:
        rows = sorted((m for m in by_group.get(group.id, []) if m.commander_id in commanders),
                      key=lambda m: (m.role != 'owner', m.role != 'admin',
                                     commanders[m.commander_id].name))
        out.append((group, rows, commanders))

    return out


def _group_card(group, rows, commanders, hooks):
    """One group: its members with their role, the forms to change them, the webhooks."""
    members = ''.join(
        f'<tr><td class="mono">{_e(commanders[m.commander_id].name)}</td>'
        f'<td class="dim">{_e(m.role)}</td><td><div class="acts">'
        f'<form method="post" action="/groups/{group.id}/role">'
        f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
        f'<input type="hidden" name="commander" value="{_e(commanders[m.commander_id].name)}">'
        f'<select name="role" aria-label="Role">'
        + ''.join(f'<option{" selected" if m.role == r else ""}>{r}</option>'
                  for r in deposits_discord.GROUP_ROLES)
        + f'</select><button>Save the role</button></form>'
        f'<form method="post" action="/groups/{group.id}/remove">'
        f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
        f'<input type="hidden" name="commander" value="{_e(commanders[m.commander_id].name)}">'
        f'<button class="danger">Remove</button></form></div></td></tr>'
        for m in rows)

    hook_lines = ''.join(
        f'<tr><td class="mono">{_e(h.where_text or h.label or "webhook")}</td>'
        f'<td class="dim">{_e(_kinds_text(h))}</td>'
        f'<td><form method="post" action="/discord/webhooks" class="inline">'
        f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
        f'<input type="hidden" name="hook_id" value="{h.id}">'
        f'<input type="hidden" name="delete" value="1">'
        f'<button class="danger">Remove</button></form></td></tr>'
        for h in hooks)

    webhooks = (f'<table><thead><tr><th>Server and channel</th><th>Send</th><th></th></tr>'
                f'</thead><tbody>{hook_lines}</tbody></table>' if hooks else
                '<p class="dim">No webhook yet: the group owner adds one under '
                '<a href="/groups/webhooks">Group webhooks</a>.</p>')

    return f"""
<section class="box"><div class="head"><h2>{_e(group.name)}</h2>
<span class="dim">{len(rows)} member{"s" if len(rows) != 1 else ""}</span></div>
{f'<p class="dim">{_e(group.description)}</p>' if group.description else ''}
<table><tbody>{members or '<tr><td class="dim">No member yet.</td></tr>'}</tbody></table>
<form method="post" action="/groups/{group.id}/add" class="acts">
<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">
<label for="add-{group.id}" class="dim">Add a commander</label>
<input id="add-{group.id}" name="commander" placeholder="CMDR name" required>
<select name="role" aria-label="Role">
{''.join(f'<option>{r}</option>' for r in deposits_discord.GROUP_ROLES)}
</select><button>Add</button></form>
<h2>Discord webhooks of this group</h2>{webhooks}
<details class="del"><summary>Delete this group</summary>
<form method="post" action="/groups/{group.id}/delete">
<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">
<p class="dim">The spots keep their sharing; only the group and its members go.</p>
<input name="confirm" placeholder="type {_e(group.name)}" required>
<button class="danger">Delete the group</button></form></details></section>"""


def _kinds_text(hook):
    """What a webhook sends, as one line."""
    titles = dict(deposits_discord.WEBHOOK_KINDS)

    return ', '.join(titles[kind] for kind, _ in deposits_discord.WEBHOOK_KINDS
                     if getattr(hook, kind, False)) or 'nothing'


def _may_run_group(session, group_id):
    """Whether the login of this request may change this group: the main login and an admin
    commander every group, a plain commander only the groups its own names own or administer
    (2.0.86) - the same rule that /groups shows it and that /groups/webhooks uses."""
    if _allowed(NEEDS_ADMIN):
        return True

    mine = {c.id for c in _my_names(session, _ACCOUNT_ID.get(), main=False)}
    if not mine:
        return False

    return session.scalar(
        sa.select(deposits_orm.GroupMember)
        .where(deposits_orm.GroupMember.group_id == group_id,
               deposits_orm.GroupMember.commander_id.in_(mine),
               deposits_orm.GroupMember.role.in_(('owner', 'admin')))) is not None


@app.get('/groups')
def groups_page(done: str = '', error: str = ''):
    """Groups of commanders: who is in them, with which role, and their Discord webhooks.
    2.0.86: a plain commander sees only the groups its own names run (owner/admin) - the same
    rule as /groups/webhooks; the main login and an admin see every group."""
    with deposits_orm.SessionFactory() as session:
        groups = _groups_of(session)
        if not _allowed(NEEDS_ADMIN):
            mine = {c.id for c in _my_names(session, _ACCOUNT_ID.get(), main=False)}
            managed = {m.group_id for m in session.scalars(
                sa.select(deposits_orm.GroupMember)
                .where(deposits_orm.GroupMember.commander_id.in_(mine),
                       deposits_orm.GroupMember.role.in_(('owner', 'admin')))).all()}
            groups = [g for g in groups if g[0].id in managed]
        hooks = {}
        for hook in session.scalars(sa.select(deposits_orm.GroupWebhook)).all():
            hooks.setdefault(hook.group_id, []).append(hook)

        # 2.0.83: an invited admin only makes groups of its own names - the server's other
        # names are not its business. The main login offers every live name.
        names = [c.name for c in _my_names(session, _ACCOUNT_ID.get(), main=_is_main())]

    owners = ''.join(f'<option>{_e(n)}</option>' for n in names)
    cards = ''.join(_group_card(group, rows, commanders, hooks.get(group.id, []))
                    for group, rows, commanders in groups)

    message = {'new': 'The group is made.', 'delete': 'The group is deleted.',
               'add': 'The commander is in the group.',
               'role': 'The role is saved.'}.get(done, '') or error
    if done:
        _flash(message)
    elif error:
        _flash(error, bad=True)

    return _page('Groups', (
        f'<p class="dim">A group is an audience for spots: a spot shared with a group is seen by '
        f'every member. A group owner adds Discord webhooks for it.</p>'
        f'<form method="post" action="/groups" class="box"><h2>New group</h2>'
        f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
        f'<label><b>Name</b><input name="name" maxlength="100" required></label>'
        f'<label><b>Owner</b><select name="owner" aria-label="Owner">{owners}</select></label>'
        f'<label><b>Description</b><input name="description" maxlength="255"></label>'
        f'<button class="primary">Make the group</button></form>'
        f'{cards or "<p class=\'dim\'>No group yet.</p>"}'), '/groups', message=message or _pending_message())


@app.post('/groups')
async def add_group(request: fastapi.Request):
    """A new group with its owner (role 'owner')."""
    form = request.state.form
    name = form.get('name', '').strip()
    owner = form.get('owner', '')
    description = form.get('description', '')
    if not _name_ok(name):
        return _page('Groups', '<p class="bad">That group name cannot be used.</p>', '/groups')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if session.scalar(sa.select(deposits_orm.Group)
                          .where(deposits_orm.Group.name == name)) is not None:
            return _page('Groups', '<p class="bad">A group of that name exists already.</p>',
                         '/groups')

        group = deposits_orm.Group(name=name, description=description.strip() or None,
                                   created_time=_now())
        session.add(group)
        session.flush()

        commander = session.scalar(sa.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == owner.strip(),
                                          deposits_orm.Commander.deleted_time.is_(None)))
        if commander is None or not _may_see(session, _ACCOUNT_ID.get(), owner.strip()):
            session.rollback()
            return _page('Groups', '<p class="bad">Pick one of your own names as the owner.</p>',
                         '/groups')

        group.owner_id = commander.id
        session.add(deposits_orm.GroupMember(group_id=group.id, commander_id=commander.id,
                                            role='owner', added_time=_now()))
        deposits_util.audit(session, 'group.add', actor=_admin.get(None) or 'main', subject=name,
                            detail={'owner': commander.name})
        session.commit()

    _log(f'group {name!r} made, owner {owner!r}')
    _flash('The group is made.')

    return _back('/groups?done=new')


@app.post('/groups/{group_id}/add')
async def add_member(request: fastapi.Request, group_id: int):
    """Put a commander into the group."""
    form = request.state.form
    commander = form.get('commander', '')
    role = form.get('role', 'member')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        group = session.get(deposits_orm.Group, group_id)
        if group is None:
            raise fastapi.HTTPException(404)
        if not _may_run_group(session, group.id):
            raise fastapi.HTTPException(403)

        row = session.scalar(sa.select(deposits_orm.Commander)
                             .where(deposits_orm.Commander.name == commander.strip(),
                                    deposits_orm.Commander.deleted_time.is_(None)))
        if row is None:
            return _back('/groups?error=' + urllib.parse.quote('No commander of that name.'))

        known = session.scalar(sa.select(deposits_orm.GroupMember)
                               .where(deposits_orm.GroupMember.group_id == group.id,
                                      deposits_orm.GroupMember.commander_id == row.id))
        if known is not None:
            return _back('/groups?error=' + urllib.parse.quote(
                'That commander is in the group already.'))

        session.add(deposits_orm.GroupMember(group_id=group.id, commander_id=row.id,
                                            role=role if role in deposits_discord.GROUP_ROLES
                                            else 'member', added_time=_now()))
        deposits_util.audit(session, 'group.member', actor=_admin.get(None) or 'main',
                            subject=row.name, detail={'group': group.name, 'role': role})
        session.commit()

    _log(f'{commander!r} added to group {group_id}')

    return _back('/groups?done=add')


@app.post('/groups/{group_id}/role')
async def set_member_role(request: fastapi.Request, group_id: int):
    """Change one member's role in the group."""
    form = request.state.form
    commander = form.get('commander', '')
    role = form.get('role', 'member')
    if role not in deposits_discord.GROUP_ROLES:
        return _back('/groups?error=' + urllib.parse.quote('That is not a group role.'))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if not _may_run_group(session, group_id):
            raise fastapi.HTTPException(403)
        member = session.scalar(
            sa.select(deposits_orm.GroupMember)
            .join(deposits_orm.Commander,
                  deposits_orm.GroupMember.commander_id == deposits_orm.Commander.id)
            .where(deposits_orm.GroupMember.group_id == group_id,
                   deposits_orm.Commander.name == commander.strip()))
        if member is None:
            return _back('/groups?error=' + urllib.parse.quote('That commander is not in the '
                                                              'group.'))

        member.role = role
        deposits_util.audit(session, 'group.role', actor=_admin.get(None) or 'main',
                            subject=commander.strip(), detail={'group': group_id, 'role': role})
        session.commit()

    return _back('/groups?done=role')


@app.post('/groups/{group_id}/remove')
async def remove_member(request: fastapi.Request, group_id: int):
    """Take a commander out of the group."""
    commander = request.state.form.get('commander', '')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if not _may_run_group(session, group_id):
            raise fastapi.HTTPException(403)
        member = session.scalar(
            sa.select(deposits_orm.GroupMember)
            .join(deposits_orm.Commander,
                  deposits_orm.GroupMember.commander_id == deposits_orm.Commander.id)
            .where(deposits_orm.GroupMember.group_id == group_id,
                   deposits_orm.Commander.name == commander.strip()))
        if member is None:
            return _back('/groups?error=' + urllib.parse.quote('That commander is not in the '
                                                              'group.'))

        session.delete(member)
        deposits_util.audit(session, 'group.remove', actor=_admin.get(None) or 'main',
                            subject=commander.strip(), detail={'group': group_id})
        session.commit()

    return _back('/groups')


@app.post('/groups/{group_id}/delete')
async def delete_group(request: fastapi.Request, group_id: int):
    """Delete the group: its members and webhooks go with it, the spots keep their sharing."""
    confirm = request.state.form.get('confirm', '')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        group = session.get(deposits_orm.Group, group_id)
        if group is None:
            raise fastapi.HTTPException(404)
        if not _may_run_group(session, group.id):
            raise fastapi.HTTPException(403)

        if confirm.strip() != group.name:
            return _page('Groups', f'<p class="bad">Type the name {_e(group.name)} exactly to '
                         f'delete the group.</p>', '/groups')

        name = group.name
        session.execute(sa.delete(deposits_orm.GroupMember)
                        .where(deposits_orm.GroupMember.group_id == group.id))
        session.execute(sa.delete(deposits_orm.GroupWebhook)
                        .where(deposits_orm.GroupWebhook.group_id == group.id))
        deposits_util.audit(session, 'group.delete', actor=_admin.get(None) or 'main', subject=name)
        session.delete(group)
        session.commit()

    _log(f'group {name!r} deleted')

    return _back('/groups?done=delete')

# --- Registration: /join and the invitation codes -----------------------------------------
def _code_box(code, note=''):
    """A freshly made code, once: only its hash is stored."""
    return (f'<div class="box"><h2>Invitation code</h2>'
            f'<p class="key"><code>{_e(code)}</code></p>'
            f'<p class="dim">Show it once: only its hash is stored. It works once and '
            f'expires after {deposits_auth.INVITE_DAYS} days.</p>'
            f'{f"<p class=dim>{_e(note)}</p>" if note else ""}</div>')


def _name_taken(session, name):
    """Whether a commander name or a login of that name exists already (deleted names count)."""
    return (session.scalar(sa.select(deposits_orm.Commander)
                           .where(deposits_orm.Commander.name == name)) is not None
            or session.scalar(sa.select(deposits_orm.Account)
                              .where(deposits_orm.Account.name == name)) is not None)


@app.get('/invitations')
def invitations_page(done: str = '', error: str = ''):
    """The invitation codes: what is open, used or expired, and the form for a new one."""
    with deposits_orm.SessionFactory() as session:
        rows = session.scalars(sa.select(deposits_orm.Invitation)
                               .order_by(deposits_orm.Invitation.id.desc())).all()
        groups = session.scalars(sa.select(deposits_orm.Group)
                                 .order_by(deposits_orm.Group.name)).all()

    lines = ''
    for row in rows:
        state = deposits_auth.invitation_state(row)
        lines += (f'<tr><td class="mono">{row.id}</td>'
                  f'<td>{"<b>" + _e(state) + "</b>" if state == "open" else _e(state)}</td>'
                  f'<td>{_e(row.commander_name or "any name")}</td>'
                  f'<td class="dim">{_e(row.note or "")}</td>'
                  f'<td class="dim">{row.created_time.strftime("%Y-%m-%d %H:%M") if row.created_time else ""}</td>'
                  f'<td>{_e(row.expires_time.strftime("%Y-%m-%d") if row.expires_time else "never")}</td>'
                  f'<td><form method="post" action="/invitations/{row.id}/delete" class="inline">'
                  f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                  f'<button class="danger">Delete</button></form></td></tr>')

    options = ''.join(f'<option value="{g.id}">{_e(g.name)}</option>' for g in groups)
    mode = deposits_auth.registration_mode()
    said = {'new': 'The code is made: show it now, it is not stored.',
            'delete': 'The code is deleted.'}.get(done, '') or error
    if done:
        _flash(said)
    elif error:
        _flash(error, bad=True)

    return _page('Invitations', (
        f'<p class="dim">Registration mode: <b>{_e(mode)}</b>. A code lets one person register; '
        f'their account waits for approval on the Requests page.</p>'
        f'<form method="post" action="/invitations" class="box"><h2>New code</h2>'
        f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
        f'<label><b>Note</b><input name="note" maxlength="200" placeholder="who is it for"></label>'
        f'<label><b>Name</b><input name="name" maxlength="{MAX_NAME}" '
        f'placeholder="only this commander name (optional)"></label>'
        f'<label><b>Group</b><select name="group_id" aria-label="Group">'
        f'<option value="">no group</option>{options}</select></label>'
        f'<button class="primary">Make a code</button></form>'
        f'<div class="scroll"><table><thead><tr><th>#</th><th>State</th><th>Name</th>'
        f'<th>Note</th><th>Made</th><th>Expires</th><th></th></tr></thead>'
        f'<tbody>{lines or "<tr><td class=dim colspan=7>No code yet.</td></tr>"}'
        f'</tbody></table></div>'), '/invitations', message=said or _pending_message())


@app.post('/invitations')
async def make_invitation(request: fastapi.Request):
    """Make a code. A code for a name that exists already is refused (400)."""
    form = request.state.form
    note = (form.get('note') or '').strip() or None
    name = (form.get('name') or '').strip() or None
    group_id = (form.get('group_id') or '').strip()

    if name is not None:
        if not _name_ok(name):
            return _page('Invitations', '<p class="bad">That name cannot be used.</p>',
                         '/invitations')
        with deposits_orm.SessionFactory() as session:
            if _name_taken(session, name):
                return _page('Invitations', (
                    '<section class="box"><p class="bad">There is already a name of that name '
                    '(a commander or a login): a code is for a new commander name.</p>'
                    '<p><a class="button" href="/invitations">Back</a></p></section>'),
                    '/invitations', status_code=400)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:

        group = session.get(deposits_orm.Group, int(group_id)) if group_id.isdigit() else None
        row, code = deposits_auth.new_invitation(
            session, group_id=group.id if group is not None else None, note=note,
            created_by=_admin.get(None) or 'main', commander_name=name)
        deposits_util.audit(session, 'invitation.make', actor=_admin.get(None) or 'main',
                            subject=name, detail={'note': note, 'id': row.id})
        session.commit()

    _log(f'invitation code {row.id} made')

    return _page('Invitations', _code_box(code, note or ''), '/invitations',
                 message='The code is made: show it now, it is not stored.')


@app.post('/invitations/{invite_id}/delete')
async def delete_invitation(request: fastapi.Request, invite_id: int):
    """Delete a code: it reads like an unknown one from then on."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.Invitation, invite_id)
        if row is None:
            raise fastapi.HTTPException(404)
        session.delete(row)
        deposits_util.audit(session, 'invitation.delete', actor=_admin.get(None) or 'main',
                            subject=row.commander_name, detail={'id': invite_id})
        session.commit()

    return _back('/invitations?done=delete')


@app.get('/join')
def join_page(code: str = '', error: str = '', done: str = ''):
    """Registration without a session: a code, a commander name and a password. The account
    waits for approval afterwards."""
    mode = deposits_auth.registration_mode()
    if done:
        return _text_page('Request sent', (
            '<p class="good">Request sent.</p>'
            '<p>An admin of this team server has to approve it before you can log in.</p>'
            '<p><a class="button" href="/login">Back to the log in</a></p>'))

    if mode == 'closed':
        return _text_page('Registration is closed',
                          '<p>Registration is closed: ask an admin of this team server.</p>')

    fixed = ''
    if code:
        with deposits_orm.SessionFactory() as session:
            row = deposits_auth.find_invitation(session, code)
            if row is not None and row.commander_name:
                fixed = row.commander_name

    said = f'<p class="bad">{_e(error)}</p>' if error else ''
    name_input = (f'<input name="name" value="{_e(fixed)}" readonly required>'
                  if fixed else f'<input name="name" maxlength="{MAX_NAME}" required>')
    code_input = (f'<input name="code" value="{_e(code)}" readonly>'
                  if code else '<input name="code" autocomplete="off" placeholder="32 characters">')
    hint = ('<p class="dim">An invitation code is needed: ask an admin of this team server.</p>'
            if mode == 'invite' else '')

    return _text_page('Join', (
        f'{said}{hint}<div class="panel" style="max-width:460px;padding:16px">'
        f'<form method="post" action="/join" class="acts">'
        f'<label>Invitation code{code_input}</label>'
        f'<label>Commander name{name_input}</label>'
        f'<label>Password<input type="password" name="password" required></label>'
        f'<label>Password again<input type="password" name="again" required></label>'
        f'<button class="primary">Send the request</button></form></div>'))


@app.post('/join')
async def do_join(request: fastapi.Request):
    """A registration: makes a waiting account (approved_time NULL) and uses up the code."""
    form = request.state.form
    code = (form.get('code') or '').strip()
    name = (form.get('name') or '').strip()
    password = form.get('password') or ''
    again = form.get('again') or ''

    problem = deposits_auth.registration_problem(name, password, again, code)
    if problem:
        return _text_page('Join', f'<p class="bad">{_e(problem)}</p>'
                         f'<p><a class="button" href="/join">Back</a></p>')

    if not _name_ok(name):
        return _text_page('Join', f'<p class="bad">Name: 1 to {MAX_NAME} characters, no control '
                         f'characters.</p><p><a class="button" href="/join">Back</a></p>')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        invite = deposits_auth.find_invitation(session, code) if code else None
        if deposits_auth.registration_mode() == 'invite' and (
                invite is None or deposits_auth.invitation_state(invite) != 'open'):
            return _text_page('Join', '<p class="bad">That code cannot be used.</p>'
                             '<p><a class="button" href="/join">Back</a></p>')

        if invite is not None and invite.commander_name \
                and invite.commander_name != name:
            return _text_page('Join', '<p class="bad">That code is for another commander '
                             'name.</p><p><a class="button" href="/join">Back</a></p>')

        if _name_taken(session, name):
            return _text_page('Join', '<p class="bad">That name is taken.</p>'
                             '<p><a class="button" href="/join">Back</a></p>')

        account = deposits_orm.Account(name=name, created_time=_now(),
                                       password_hash=deposits_auth.hash_password(password),
                                       approved_time=None, must_change_pw=False)
        session.add(account)
        session.flush()

        if code:
            deposits_auth.use_invitation(session, code, account.id)

        deposits_util.audit(session, 'request.make', actor=name, subject=name,
                            detail={'code': invite.id if invite is not None else None},
                            client=request.client.host if request.client else None)
        session.commit()

    _log(f'registration of {name!r} waits for approval')

    # The answer itself, not a redirect: the form was filled in here, the person sees the result.
    return _text_page('Request sent', (
        '<p class="good">Request sent.</p>'
        '<p>An admin of this team server has to approve it before you can log in.</p>'
        '<p><a class="button" href="/login">Back to the log in</a></p>'))


# --- Requests: the registrations waiting for an admin --------------------------------------
@app.get('/requests')
def requests_page(done: str = '', error: str = ''):
    """The registrations waiting for approval, oldest first."""
    if not _may_admin():
        return _not_allowed(_admin.get(None))
    with deposits_orm.SessionFactory() as session:
        waiting = session.scalars(sa.select(deposits_orm.Account)
                                  .where(deposits_orm.Account.approved_time.is_(None),
                                         deposits_orm.Account.name != deposits_orm.ACCOUNT_SYSTEM[1])
                                  .order_by(deposits_orm.Account.id)).all()
        codes = session.scalars(sa.select(deposits_orm.Invitation)
                                .order_by(deposits_orm.Invitation.id.desc())).all()

    lines = ''
    for account in waiting:
        lines += (f'<div class="box"><div class="head"><h2>{_e(account.name)}</h2>'
                  f'<span class="dim">WAITING</span></div>'
                  f'<p class="dim">Asked {account.created_time.strftime("%Y-%m-%d %H:%M") if account.created_time else ""}</p>'
                  f'<div class="acts">'
                  f'<form method="post" action="/requests/{account.id}/approve">'
                  f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                  f'<button class="primary">Approve</button></form>'
                  f'<form method="post" action="/requests/{account.id}/reject">'
                  f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                  f'<button class="danger">Reject</button></form></div></div>')

    code_lines = ''
    for row in codes:
        state = deposits_auth.invitation_state(row)
        if state != 'open':
            continue
        code_lines += (f'<tr><td class="mono">{row.id}</td>'
                       f'<td>{_e(row.commander_name or "any name")}</td>'
                       f'<td class="dim">{_e(row.note or "")}</td>'
                       f'<td><form method="post" action="/invitations/{row.id}/delete" class="inline">'
                       f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                       f'<button class="danger">Delete</button></form></td></tr>')

    said = {'approve': 'The account is in: it can log in now.',
            'reject': 'The request is gone.'}.get(done, '') or error
    if done:
        _flash(said)
    elif error:
        _flash(error, bad=True)
    open_codes = (f'<div class="scroll"><table><thead><tr><th>#</th><th>Name</th><th>Note</th>'
                  f'<th></th></tr></thead><tbody>{code_lines}</tbody></table></div>'
                  if code_lines else
                  '<p class="dim">No open invitation code.</p>')

    return _page('Requests', (
        f'<h2>Waiting for approval</h2>'
        f'{lines or "<p class=dim>Nobody is waiting.</p>"}'
        f'<h2>Open invitation codes</h2>{open_codes}'
        f'<p><a class="button" href="/invitations">Make a code</a></p>'), '/requests',
        message=said or _pending_message())


@app.post('/requests/{account_id}/approve')
async def approve_request(request: fastapi.Request, account_id: int):
    """Let the account in: it gets a commander name of its own and can log in."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        if account is None:
            raise fastapi.HTTPException(404)

        account.approved_time = _now()
        commander = session.scalar(sa.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == account.name))
        if commander is None:
            commander = deposits_util.add_commander(session, account.name)
            commander.account_id, commander.is_main = account.id, True
            commander.sharing_default = 'private'
        else:
            commander.account_id, commander.is_main = account.id, True
            commander.deleted_time = None

        deposits_util.audit(session, 'request.approve', actor=_admin.get(None) or 'main',
                            subject=account.name, account_id=account.id)
        session.commit()

    _log(f'request of {account.name!r} approved')

    return _back('/requests?done=approve')


@app.post('/requests/{account_id}/reject')
async def reject_request(request: fastapi.Request, account_id: int):
    """Throw the request away: the login is deleted, the name stays free."""
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        account = session.get(deposits_orm.Account, account_id)
        if account is None:
            raise fastapi.HTTPException(404)

        name = account.name
        deposits_util.audit(session, 'request.reject', actor=_admin.get(None) or 'main',
                            subject=name, account_id=account.id)
        session.delete(account)
        session.commit()

    _log(f'request of {name!r} rejected')

    return _back('/requests?done=reject')


# --- Audit log ---------------------------------------------------------------------------
# The actions this code writes (the audit log's filter offers them all).
AUDIT_ACTIONS = ('account.delete', 'commander.add', 'commander.delete', 'commander.rename',
                 'commander.role', 'group.add', 'group.delete', 'group.member', 'group.remove',
                 'group.role', 'invitation.delete', 'invitation.make', 'key.new', 'key.show',
                 'login', 'logout', 'password.change', 'request.approve', 'request.make',
                 'request.reject', 'blacklist.add', 'blacklist.remove', 'webhook.add',
                 'webhook.remove', 'commander.blacklist', 'device.name', 'device.drop')
def _audit_lines(session, action='', who='', limit=300):
    """The newest log lines, narrowed by `action` (exact) and `who` (the actor)."""
    query = sa.select(deposits_orm.Audit).order_by(deposits_orm.Audit.id.desc()).limit(limit)
    if action:
        query = query.where(deposits_orm.Audit.action == action)
    if who:
        query = query.where(deposits_orm.Audit.actor == who)

    return session.scalars(query).all()


@app.get('/audit')
def audit_page(action: str = '', who: str = ''):
    """The admin log: newest first, filtered by action or by actor. Append-only: the db itself
    refuses to change or delete a line."""
    if not _may_admin():
        return _not_allowed(_admin.get(None))

    action = action.strip()
    who = who.strip()
    with deposits_orm.SessionFactory() as session:
        rows = _audit_lines(session, action, who)
        actions = [name for (name,) in session.execute(
            sa.select(deposits_orm.Audit.action).distinct()
            .order_by(deposits_orm.Audit.action)).all()]
        actors = [name for (name,) in session.execute(
            sa.select(deposits_orm.Audit.actor).distinct()
            .order_by(deposits_orm.Audit.actor)).all() if name]

    lines = ''
    for row in rows:
        detail = row.detail or ''
        if len(detail) > 80:
            detail = detail[:77] + '...'
        lines += (f'<tr><td class="dim">{row.time.strftime("%Y-%m-%d %H:%M:%S") if row.time else ""}</td>'
                  f'<td><span class="mono">{_e(row.action)}</span></td>'
                  f'<td>{_e(row.actor or "")}</td>'
                  f'<td>{_e(row.subject or "")}</td>'
                  f'<td class="dim">{_e(detail)}</td>'
                  f'<td class="dim">{_e(row.client or "")}</td></tr>')

    # Every action the code writes, whether this log has a line of it yet or not: the list is the
    # one to filter by.
    for known in AUDIT_ACTIONS:
        if known not in actions:
            actions.append(known)
    actions.sort()
    action_options = ''.join(
        f'<option value="{_e(a)}"{" selected" if a == action else ""}>{_e(a)}</option>'
        for a in actions)
    actor_options = ''.join(
        f'<option value="{_e(a)}"{" selected" if a == who else ""}>{_e(a)}</option>'
        for a in actors)

    return _page('Audit log', (
        f'<p class="dim">The log is append-only: the database refuses to change or delete a line, '
        f'also from outside this page. Newest first, {len(rows)} lines.</p>'
        f'<form method="get" action="/audit" class="acts">'
        f'<label class="dim" for="f-action">Action</label>'
        f'<select id="f-action" name="action"><option value="">all</option>{action_options}</select>'
        f'<label class="dim" for="f-who">Actor</label>'
        f'<select id="f-who" name="who"><option value="">all</option>{actor_options}</select>'
        f'<button>Filter</button>'
        f'<a class="button" href="/audit">Clear</a></form>'
        f'<div class="scroll"><table><thead><tr><th>Time (UTC)</th><th>Action</th><th>Actor</th>'
        f'<th>Subject</th><th>Detail</th><th>From</th></tr></thead>'
        f'<tbody>{lines or "<tr><td class=dim colspan=6>No line yet.</td></tr>"}'
        f'</tbody></table></div>'), '/audit')

# --- the commander's own pages ------------------------------------------------------------
def _mine(request):
    """(account, commander id) of this request's session, or (None, None) for the main login."""
    account = deposits_login.account_of(request)
    commander = deposits_login.commander_of(request)

    return account, commander


def _main_page(request):
    """The main login's own page: the admin password is in .env, there is no profile - but the
    two-step login belongs to it as well (it is the key to everything)."""
    return _page('My profile', (
        '<section class="box"><h2>The main login</h2>'
        '<p>The admin password (ADMIN_PASSWORD) lives in .env on the server; this login has no '
        'profile of its own.</p>'
        '<p class="dim">Every account of the team is on <a href="/accounts">Accounts</a>.</p>'
        '</section>'
        f'{_two_step_box_main()}'), '/me', admin=True)


def _two_step_box_main():
    """The main login's two-step section: on or off, and the way to `/me/two-step`. The secret is
    kept in the `setting` table (the main login has no account row)."""
    with deposits_orm.SessionFactory() as session:
        on = bool(deposits_login.main_totp(session))

    if on:
        state = ('<p>Two-step login: <b>on</b>. After the admin password the server asks for the '
                 '6 digits of your authenticator app.</p>'
                 '<p><a class="button" href="/me/two-step">Manage the two-step login</a></p>')
    else:
        state = ('<p>Two-step login: <b>off</b>. A code from an authenticator app can be asked '
                 'for after the admin password.</p>'
                 '<p><a class="button" href="/me/two-step">Set up the two-step login</a></p>')

    return (f'<section class="box"><h2>Two-step login</h2>{state}'
            f'<p class="dim">Turning it off asks for the admin password.</p></section>')


@app.get('/me')
def my_profile(request: fastapi.Request, done: str = '', error: str = ''):
    """The account's own page: its names, the access key, the password, the ways on."""
    account, commander = _mine(request)
    if account is None or commander is None:
        return _main_page(request)

    with deposits_orm.SessionFactory() as session:
        names = session.scalars(sa.select(deposits_orm.Commander)
                                .where(deposits_orm.Commander.account_id == account.id,
                                       deposits_orm.Commander.deleted_time.is_(None))
                                .order_by(deposits_orm.Commander.name)).all()

    rows = ''.join(
        f'<tr><td class="mono">{_e(c.name)}</td>'
        f'<td class="dim">{_e(c.role.name)}{" · main name" if c.is_main else ""}</td>'
        # 2.0.80: no key is shown any more (only its hash is kept) - a lost one is replaced.
        f'<td><form method="post" action="/me/key" class="inline">'
        f'<input type="hidden" name="csrf" value="{_e(deposits_login.csrf_of(request))}">'
        f'<input type="hidden" name="commander" value="{_e(c.name)}">'
        f'<button class="ghost">New key...</button></form></td></tr>'
        for c in names)

    rename = ''.join(
        f'<option value="{_e(c.name)}">{_e(c.name)}</option>' for c in names)

    message = {'first': 'Your own password is set.',
               'sharing': 'Saved: new finds follow the setting you picked.',
               'rename': 'Renamed: the key and the spots stay with the name.',
               'key': 'A new access key is made: the old one stops working at once.'}.get(done, '')
    if error:
        message = error

    return _page('My profile', (
        f'<section class="box"><h2>Your names</h2>'
        f'<table><tbody>{rows}</tbody></table>'
        f'<p class="dim">The access key goes into EDMC, in the RhinoSpotter settings.</p></section>'
        f'<section class="box"><h2>Password and key</h2>'
        f'<p class="dim">Password set: {"yes" if account.password_hash else "no"}. '
        f'<a href="/me/password">Change the password</a></p>'
        f'<form method="post" action="/me/rename"><h2>Rename a name</h2>'
        f'<input type="hidden" name="csrf" value="{_e(deposits_login.csrf_of(request))}">'
        f'<label><b>Name</b><select name="commander" aria-label="Name to rename">{rename}</select>'
        f'</label><label><b>New name</b>'
        f'<input name="to" maxlength="{MAX_NAME}" required></label>'
        f'<button class="primary">Rename</button></form>'
        f'<form method="post" action="/me/key"><h2>A new access key</h2>'
        f'<input type="hidden" name="csrf" value="{_e(deposits_login.csrf_of(request))}">'
        f'<label><b>Name</b><select name="commander" aria-label="Name for the new key">'
        f'{rename}</select></label>'
        f'<p class="dim">The old key stops working at once: put the new one into EDMC.</p>'
        f'<button class="primary">Make a new key</button></form></section>'
        f'{_new_finds_box(request, account)}{_two_step_box(account)}'
        f'{_discord_box(request, account)}'),
        # No `admin=False`: the side bar decides by the rights of this login (a commander with
        # role admin keeps the admin links, a plain commander gets its own short list).
        '/me', message=message or _pending_message())


def _new_finds_box(request, account):
    """What happens to a new find of this account (2.0.66): private (the default, shared by
    hand afterwards), the whole team, or one of the account's groups. The main name carries the
    setting, so it holds for every name of the account."""
    with deposits_orm.SessionFactory() as session:
        current = deposits_sharing.default_of(session, account.id)
        # The groups this account leads (commander_group.owner_id is a commander, not an account).
        my_names = sa.select(deposits_orm.Commander.id).where(
            deposits_orm.Commander.account_id == account.id)
        groups = session.scalars(sa.select(deposits_orm.Group)
                                 .where(deposits_orm.Group.owner_id.in_(my_names))
                                 .order_by(deposits_orm.Group.name)).all()
        group_names = {g.id: g.name for g in groups}

    def chosen(value):
        return ' selected' if current == value else ''

    options = [f'<option value="private"{chosen("private")}>Private: I share them myself'
               f'</option>',
               f'<option value="team"{chosen("team")}>The whole team sees them at once'
               f'</option>']
    options += [f'<option value="group:{g.id}"{chosen(f"group:{g.id}")}>'
                f'Group: {_e(g.name)}</option>' for g in groups]

    said = {
        'private': 'New finds stay private: you share them when you want to.',
        'team': 'New finds go to the whole team at once.',
    }.get(current)
    if said is None and current.startswith('group:'):
        said = (f'New finds go to the group {group_names.get(int(current[6:]), "?")} at once; '
                f'you can add more to each find.')

    return (f'<section class="box"><h2>New finds</h2>'
            f'<form method="post" action="/me/sharing-default">'
            f'<input type="hidden" name="csrf" value="{_e(deposits_login.csrf_of(request))}">'
            f'<label><b>What happens to a new find</b>'
            f'<select name="target" aria-label="What happens to a new find">'
            f'{"".join(options)}</select></label>'
            f'<button class="primary">Save</button></form>'
            f'<p class="dim">This holds for all names of this account. A find is private until '
            f'somebody shares it: the whole team, one of your groups, or single commanders. '
            f'You can still add shares to a find one by one.</p>'
            f'{_new_setting(account)}</section>')


def _new_setting(account):
    """The "new" setting on the profile (2.0.77): from when a find counts as new. The rule is
    the user's: since the last visit - unless the last login is younger than this many hours,
    then the login before it counts."""
    hours = deposits_sharing.new_after_hours(account)
    labels = {18: '18 hours', 12: '12 hours', 24: '24 hours', 48: '48 hours',
              0: 'no wait (every login counts)'}
    options = ''.join(
        f'<option value="{value}"{" selected" if value == hours else ""}>{text}</option>'
        for value, text in labels.items())

    return (f'<form method="post" action="/me/new-hours" class="acts" style="margin-top:8px">'
            f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
            f'<label class="dim" for="new-hours">A login counts as a visit when it is older '
            f'than</label>'
            f'<select id="new-hours" name="hours" aria-label="Hours before a login counts as a '
            f'visit">{options}</select><button>Save</button></form>'
            f'<p class="dim">A find is marked "new" when it arrived after you last looked at the '
            f'Deposits page. Log in more often than that, and the login before still counts - '
            f'otherwise nothing would ever look new to you. Last visit: '
            f'{_when(account.deposits_seen) or "never"}.</p>')


@app.post('/me/new-hours')
async def my_new_hours(request: fastapi.Request):
    """How many hours a login has to be old before it counts as a visit for "new" (2.0.77)."""
    account, commander = _mine(request)
    if account is None:
        return _back('/login')
    if not deposits_login.csrf_ok(request, request.state.form.get('csrf', '')):
        return _page('My profile', '<p class="bad">The form was too old. Try again.</p>', '/me')

    try:
        hours = int(request.state.form.get('hours', ''))
    except ValueError:
        return _back('/me?error=' + urllib.parse.quote('That is not a number of hours.'))
    if hours < 0 or hours > 24 * 14:
        return _back('/me?error=' + urllib.parse.quote('Pick a value between 0 and 336 hours.'))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.Account, account.id)
        if row is not None:
            row.new_after_hours = hours
            session.commit()

    return _back('/me')


@app.post('/me/sharing-default')
async def my_sharing_default(request: fastapi.Request):
    """The commander's own choice for new finds: private, team, or one of their groups."""
    account, commander = _mine(request)
    if account is None:
        return _back('/login')
    if not deposits_login.csrf_ok(request, request.state.form.get('csrf', '')):
        return _page('My profile', '<p class="bad">The form was too old. Try again.</p>', '/me')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        target = deposits_sharing.parse_default(request.state.form.get('target', ''))
        if target is None:
            return _back('/me?error=' + urllib.parse.quote('That is not a choice of the list.'))

        if target.startswith('group:'):
            group = session.get(deposits_orm.Group, int(target[6:]))
            mine_ids = set(session.scalars(sa.select(deposits_orm.Commander.id)
                                           .where(deposits_orm.Commander.account_id
                                                  == account.id)).all())
            if group is None or group.owner_id not in mine_ids:
                return _back('/me?error=' + urllib.parse.quote(
                    'That group is not one of yours.'))

        deposits_sharing.set_default(session, account.id, target)
        deposits_util.audit(session, 'account.sharing_default', account_id=account.id,
                            actor=account.name, subject=account.name,
                            commander_id=commander.id, detail={'default': target},
                            client=deposits_login.address(request))
        session.commit()

    _log(f'{account.name!r} put new finds on {target!r}')

    return _back('/me?done=sharing')


def _two_step_box(account):
    """The two-step login part of the profile: where it stands, and the way to set it up or
    turn it off. The page itself is the Discord UI's `/me/two-step` (it brings the QR code)."""
    if account.totp_secret:
        state = ('<p>Two-step login: <b>on</b>. After the password the server asks for the 6 '
                 'digits of your authenticator app.</p>'
                 '<p><a class="button" href="/me/two-step">Manage the two-step login</a></p>')
    elif account.password_hash:
        state = ('<p>Two-step login: <b>off</b>. A code from an authenticator app can be asked '
                 'for after the password.</p>'
                 '<p><a class="button" href="/me/two-step">Set up the two-step login</a></p>')
    else:
        state = ('<p>Two-step login: <b>off</b>. Set your own password first: the two-step '
                 'login is a second lock on it.</p>'
                 '<p><a class="button" href="/me/password">Set a password</a></p>')

    return (f'<section class="box"><h2>Two-step login</h2>{state}'
            f'<p class="dim">Optional. The password keeps working without it.</p></section>')


def _discord_box(request, account):
    """The Discord part of the profile: the state of the tie and the way to it. It shows while the
    app, the guild and the role list are set up - the main switch does not matter (2.0.66): tying
    is something a commander does for their own account."""
    import deposits_discord

    with deposits_orm.SessionFactory() as session:
        if not deposits_discord.tie_ready(session):
            return ''

    linked = account.discord_id or ''
    if linked:
        state = (f'<p>This account logs in with Discord user <code>{_e(linked)}</code>.</p>'
                 f'<p><a class="button" href="/me/discord">Manage the Discord login</a></p>')
    else:
        state = ('<p>No Discord login is tied to this account yet.</p>'
                 '<p><a class="button" href="/me/discord">'
                 'Tie a Discord login to this account</a></p>')

    return (f'<section class="box"><h2>Discord login</h2>{state}'
            f'<p class="dim">The Discord login is a second way in: your name and password keep '
            f'working.</p></section>')


@app.post('/me/key')
async def my_key_new(request: fastapi.Request):
    """A new access key for one of the account's own names: the old one stops working at once."""
    commander = request.state.form.get('commander', '')
    account, mine = _mine(request)
    if account is None or not deposits_login.csrf_ok(request, request.state.form.get('csrf', '')):
        return _back('/login')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Commander)
                             .where(deposits_orm.Commander.name == commander.strip(),
                                    deposits_orm.Commander.account_id == account.id,
                                    deposits_orm.Commander.deleted_time.is_(None)))
        if row is None:
            return _page('My profile', '<p class="bad">That is not one of your names.</p>',
                         '/me', admin=False)

        # 2.0.80: only the hash goes into the db; the key is shown on this one page.
        key = deposits_util.set_access_key(session, row)
        deposits_util.audit(session, 'key.new', account_id=account.id, actor=account.name,
                            subject=row.name, commander_id=row.id,
                            client=deposits_login.address(request))
        session.commit()

    _log(f'new access key for {commander.strip()!r}')

    return _page('My profile', (
        f'<section class="box"><h2>New access key of {_e(commander.strip())}</h2>'
        f'<p class="key"><code>{_e(key)}</code></p>'
        f'<p class="dim">The old key stopped working. Put this one into EDMC.</p>'
        f'<p><a class="button" href="/me">Back</a></p></section>'), '/me', admin=False,
        message='A new access key is made: the old one stops working at once.')


@app.post('/me/key/show')
async def my_key_show(request: fastapi.Request):
    """The whole access key of one of the account's own names (counted in the audit log)."""
    commander = request.state.form.get('commander', '')
    account, mine = _mine(request)
    # The main login has no account and no CSRF token of its own: it is an admin's page.
    if not _admin.get(None) == '' and (account is None or not deposits_login.csrf_ok(
            request, request.state.form.get('csrf', ''))):
        return _back('/login')

    with deposits_orm.SessionFactory() as session:
        statement = sa.select(deposits_orm.Commander).where(
            deposits_orm.Commander.name == commander.strip(),
            deposits_orm.Commander.deleted_time.is_(None))
        # A profile shows its own names only; the main login has none of its own (it names no
        # account, so nothing is its to show).
        statement = statement.where(deposits_orm.Commander.account_id ==
                                    (account.id if account is not None else -1))
        row = session.scalar(statement)
        if row is None:
            return _page('My profile', '<p class="bad">That is not one of your names.</p>',
                         '/me', admin=False)

        # 2.0.80 (upstream 2.2.0): the key is not shown any more, not even in part - the profile
        # makes a new one instead. This page only points at that button.
        deposits_util.audit(session, 'key.show',
                            account_id=account.id if account is not None else None,
                            actor=account.name if account is not None
                            else deposits_orm.ACCOUNT_SYSTEM[1],
                            subject=row.name, commander_id=row.id,
                            client=deposits_login.address(request))
        session.commit()

    return _page('Access key', (
        f'<section class="box"><h2>Access key of {_e(commander.strip())}</h2>'
        f'<p>Keys are not shown: the database keeps a hash of a key, not the key itself. '
        f'A lost key is replaced.</p>'
        f'<p><a class="button" href="/me">Back to the profile</a></p></section>'),
        '/me', admin=False)


@app.get('/me/password')
def my_password(request: fastapi.Request, error: str = ''):
    """Set a new password; without one set yet (or with must_change_pw) no old one is asked."""
    account, commander = _mine(request)
    if account is None or commander is None:
        return _main_page(request)

    first = account.must_change_pw or not account.password_hash
    old = '' if first else (
        '<label><b>Current password</b>'
        '<input name="old" type="password" autocomplete="current-password" required></label>')
    title = 'Set your password' if first else 'Change the password'
    why = ('<p class="warn">Set your own password before you go on.</p>' if first else '')

    return _page(title, (
        f'<section class="box">{why}<p class="bad">{_e(error)}</p>'
        f'<form method="post" action="/me/password">'
        f'<input type="hidden" name="csrf" value="{_e(deposits_login.csrf_of(request))}">{old}'
        f'<label><b>New password</b><input name="new" type="password" '
        f'autocomplete="new-password" minlength="{deposits_auth.MIN_PASSWORD}" required></label>'
        f'<label><b>New password again</b><input name="again" type="password" '
        f'autocomplete="new-password" required></label>'
        f'<p class="dim">At least {deposits_auth.MIN_PASSWORD} characters.</p>'
        f'<button class="primary">Save</button></form></section>'), '/me/password', admin=False)


@app.post('/me/password')
async def my_password_save(request: fastapi.Request):
    """Store the new password; every other session of the account ends."""
    account, commander = _mine(request)
    if account is None or commander is None:
        return _back('/login')

    form = request.state.form
    if not deposits_login.csrf_ok(request, form.get('csrf', '')):
        return _page('Change the password', '<p class="bad">Refused: the form is stale or not '
                     'from this session. Reload the page.</p>', '/me/password', admin=False)

    first = account.must_change_pw or not account.password_hash
    old = form.get('old', '')
    new = form.get('new', '')
    again = form.get('again', '')

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.get(deposits_orm.Account, account.id)

        if not first and not (row.password_hash
                              and deposits_auth.verify_password(row.password_hash, old)):
            return _page('Change the password', '<p class="bad">That password is not right.</p>',
                         '/me/password', admin=False)

        problem = deposits_auth.password_problem(new, admin=False)
        if problem:
            return _page('Change the password', f'<p class="bad">{_e(problem)}</p>',
                         '/me/password', admin=False)

        if new != again:
            return _page('Change the password', '<p class="bad">The two passwords are not the '
                         'same.</p>', '/me/password', admin=False)

        row.password_hash = deposits_auth.hash_password(new)
        row.must_change_pw = False
        if row.approved_time is None:
            row.approved_time = _now()

        deposits_util.audit(session, 'password.change', account_id=row.id, actor=row.name,
                            subject=row.name, client=deposits_login.address(request))
        session.commit()

    deposits_login.end_other_sessions(request, account.id)
    _log(f'password changed for {account.name!r}')

    return _back('/me?done=first' if first else '/me/password?done=1')


@app.post('/me/rename')
def my_rename(request: fastapi.Request):
    """Rename one of the account's own names: key, spots and sharing stay."""
    account, commander = _mine(request)
    if account is None or commander is None:
        return _back('/login')

    form = request.state.form
    if not deposits_login.csrf_ok(request, form.get('csrf', '')):
        return _page('My profile', '<p class="bad">Refused: the form is stale or not from this '
                     'session. Reload the page.</p>', '/me', admin=False)

    old = (form.get('commander') or form.get('from') or '').strip()
    new = form.get('to', '').strip()

    if not _name_ok(new):
        return _page('My profile', '<p class="bad">That commander name cannot be used.</p>',
                     '/me', admin=False)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        row = session.scalar(sa.select(deposits_orm.Commander)
                             .where(deposits_orm.Commander.name == old,
                                    deposits_orm.Commander.account_id == account.id,
                                    deposits_orm.Commander.deleted_time.is_(None)))
        if row is None:
            return _page('My profile', '<p class="bad">That is not one of your names.</p>',
                         '/me', admin=False)

        taken = session.scalar(sa.select(deposits_orm.Commander)
                               .where(deposits_orm.Commander.name == new))
        if taken is not None:
            return _page('My profile', '<p class="bad">That commander name cannot be used.</p>',
                         '/me', admin=False)

        row.name = new
        deposits_util.audit(session, 'commander.rename', account_id=account.id,
                            actor=account.name, subject=new, commander_id=row.id,
                            detail={'from': old, 'to': new},
                            client=deposits_login.address(request))
        session.commit()

    _log(f'{account.name!r} renamed {old!r} to {new!r}')

    return _back('/me?done=rename')

# Main login only: each copy pushes the oldest of 14 out, 14 clicks would end every undo.
@app.post('/backup', dependencies=[fastapi.Depends(_main_login)])
def backup_now():
    _log(f'backup {os.path.basename(deposits_util.backup())}')

    return _back()


@app.post('/migration', dependencies=[fastapi.Depends(_main_login)])
def upload_database(request: fastapi.Request, file: fastapi.UploadFile | None = None):
    """Take another server's database here (2.0.66: a plain upload form on the control room, no
    one-time link - the file goes straight into `migration/` and is only read for its counts)."""
    if file is None:
        return _back('/?error=' + urllib.parse.quote('Choose the database file first.'))

    visitor = deposits_login.address(request)
    try:
        received = deposits_migration.receive_file(file.file)
    except ValueError as exc:
        logger.warning(f'migration: file from {visitor} refused: {exc}')

        return _back('/?error=' + urllib.parse.quote(
            'This is not a team server database, or it is damaged. Choose ed_deposits.db.'))
    except OSError as exc:
        logger.error(f'migration: file from {visitor} not stored: {exc.strerror}')

        return _back('/?error=' + urllib.parse.quote('The server could not store the file.'))

    name, commanders, deposits = received
    logger.info(f'migration: {name} received from {visitor}: {commanders} commanders, '
                f'{deposits} deposits')
    _log(f'database {name} uploaded ({commanders} commanders, {deposits} deposits)')

    return _back('/?done=' + urllib.parse.quote(
        f'{name}: {_plural(commanders, "commander")}, {_plural(deposits, "deposit")}. '
        f'The file is in the migration folder.'))


def _may_delete_name(session, request, commander):
    """Whether this login may delete finds of `commander`: the main login, or the account the
    name belongs to (2.0.92)."""
    if _is_main():
        return True

    return commander.account_id is not None and commander.account_id == request.state.account_id


def _may_delete_deposit(session, request, deposit):
    """Whether this login may delete `deposit`: the main login, or the account of the commander
    who spotted it (2.0.92)."""
    if _is_main():
        return True

    if deposit.commander_id is None:
        return False

    commander = session.get(deposits_orm.Commander, deposit.commander_id)

    return commander is not None and _may_delete_name(session, request, commander)


def _delete(session, deposits):
    """Mark `deposits` deleted with a new rev each; caller holds WRITE_LOCK and commits."""
    now = _now()
    rev = deposits_util.next_rev(session)

    for deposit in deposits:
        deposit.deleted_time = now
        deposit.rev = rev
        rev += 1


def _medal(rigs):
    """Medal name of a rig count, '' under 4 or unknown."""
    return MEDALS.get(min(rigs or 0, max(MEDALS)), '')


def _best_rigs(session):
    """{(system id, body id, location): most rigs of a deposit not depleted and not deleted}. From
    the whole db: a filter or LIST_MAX does not change a medal."""
    Deposit = deposits_orm.Deposit
    place = (Deposit.system_id, Deposit.body_id, Deposit.location)
    statement = (sa.select(*place, sa.func.max(Deposit.rigs))
                 .where(Deposit.deleted_time.is_(None), Deposit.depleted.is_not(True))
                 .group_by(*place))

    return {(system, body, location): rigs or 0
            for system, body, location, rigs in session.execute(statement)}


def _rigs(rigs):
    """The rig count, in a medal from 4 on."""
    medal = _medal(rigs)

    return f'<span class="medal {medal}" title="{rigs} rigs">{rigs}</span>' if medal else _e(rigs)


def _share_targets(session, deposit_id):
    """(scope, scope_id, name) of every share of a deposit, read fresh: the Deposits page shows
    what a deposit is shared with, and only the spots themselves tell it (deposit.sharing is
    'shared' or 'private' and nothing more)."""
    return deposits_sharing.shares_of(session, deposit_id)


def _share_text(targets):
    """'Team' / 'Group: Miner, CMDR Foo' / 'Private' for a deposit's shares, in words."""
    if not targets:
        return 'Private'

    if any(scope == 'team' for scope, _, _ in targets):
        return 'Team'

    parts = []
    for scope, _, name in targets:
        if scope == 'group':
            parts.append(f'Group: {name or "?"}')
        elif scope == 'commander':
            parts.append(name or '?')

    return ', '.join(parts) or 'Private'


def _own_names():
    """The commander names of the login of this request (its own, not the whole server's).
    Every logged-in login has an account; the main login's is the system account "--"."""
    with deposits_orm.SessionFactory() as session:
        return _my_names(session, _ACCOUNT_ID.get(), main=False)


def _may_see(session, account_id, name):
    """Whether a name may be handed on as a group's owner by this login (2.0.83): the main login
    every live name, everyone else only its own."""
    if _is_main():
        return session.scalar(sa.select(deposits_orm.Commander)
                              .where(deposits_orm.Commander.name == name,
                                     deposits_orm.Commander.deleted_time.is_(None))) is not None

    return any(c.name == name for c in _my_names(session, account_id, main=False))


def _my_names(session, account_id, main=False):
    """Commander rows of the account behind this login: the spots the person may share and
    delete. `main`: the main login (ADMIN_PASSWORD, account "--") - it owns every spot of the
    server, so it gets every name."""
    Commander = deposits_orm.Commander
    statement = sa.select(Commander).where(Commander.deleted_time.is_(None))
    if not main:
        statement = statement.where(Commander.account_id == account_id)

    return session.scalars(statement.order_by(Commander.name)).all()


def _groups_of_names(session, names):
    """[(group, role)] of the groups these commander names are in, by group name: what a spotter
    may share a find with."""
    if not names:
        return []

    Member = deposits_orm.GroupMember
    rows = session.scalars(sa.select(Member).where(Member.commander_id.in_([c.id for c in names]))
                           ).all()
    role_of = {row.group_id: row.role for row in rows}
    groups = session.scalars(sa.select(deposits_orm.Group)
                             .where(deposits_orm.Group.id.in_(list(role_of)))
                             .order_by(deposits_orm.Group.name)).all()

    return [(group, role_of[group.id]) for group in groups]


def _others(session, names):
    """Commanders a spotter may share with one by one: every live name that is not their own."""
    mine = {c.id for c in names}
    Commander = deposits_orm.Commander

    return [c for c in session.scalars(sa.select(Commander)
                                       .where(Commander.deleted_time.is_(None))
                                       .order_by(Commander.name)).all()
            if c.id not in mine]


def _share_short(targets):
    """What a deposit is shared with, short enough for one line: "Team", "Private",
    "Group: Miners +2", "CMDR Foo +1". The row must not grow with the number of groups and
    commanders (2.0.73) - the full list is in the fold that changes it."""
    if not targets:
        return 'Private'

    if any(scope == 'team' for scope, _, _ in targets):
        return 'Team'

    names = []
    for scope, _, name in targets:
        if scope == 'group':
            names.append(f'Group: {name or "?"}')
        elif scope == 'commander':
            names.append(name or '?')

    if not names:
        return 'Private'
    if len(names) == 1:
        return names[0]

    return f'{names[0]} +{len(names) - 1}'


def _share_targets_list(targets, groups, others):
    """(value, label) for the one picker: private, team, then a group and a commander each.
    A target that is already shared is marked, so the picker tells what is on."""
    there = {(scope, scope_id) for scope, scope_id, _ in targets}
    out = [('private', 'Private'), ('team', 'Team')]
    for group, _ in groups:
        mark = ' (shared)' if ('group', group.id) in there else ''
        out.append((f'group:{group.id}', f'Group: {group.name}{mark}'))
    for commander in others:
        mark = ' (shared)' if ('commander', commander.id) in there else ''
        out.append((f'commander:{commander.id}', f'CMDR {commander.name}{mark}'))

    return out


def _share_form(deposit_id, back, targets, groups, others):
    """The Sharing cell: one short line saying what the find is shared with, and a fold that
    changes it. Inside the fold: the picker (Private, Team, a group, a commander) with Set, and
    every target already shared with its own "Take back".

    Team covers everything, so it replaces every other share; a group or a commander adds to what
    is there; Private takes everything back. The server decides that (share_one), the cell only
    shows the choice."""
    team = any(scope == 'team' for scope, _, _ in targets)
    current = _share_short(targets)

    csrf = f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
    where = f'<input type="hidden" name="back" value="{_e(back)}">'

    # What is already shared, with a way to take it back one by one - each its own form, since a
    # form cannot hold another one.
    taken = ''.join(
        f'<form method="post" action="/deposits/{deposit_id}/sharing" class="inline">'
        f'{csrf}{where}<input type="hidden" name="untake" value="{_e(scope)}:{_e(scope_id)}">'
        f'<span>{_e("Group: " if scope == "group" else "CMDR ")}{_e(name or "?")}</span>'
        f'<button class="ghost">Take back</button></form>'
        for scope, scope_id, name in targets if scope in ('group', 'commander'))

    # The one picker. With Team on, the only way back is Private, so the picker would be a
    # single choice and the cell says it in the fold instead.
    picker = ''
    if not team:
        options = ''.join(f'<option value="{_e(value)}">{_e(label)}</option>'
                          for value, label in _share_targets_list(targets, groups, others))
        picker = (f'<form method="post" action="/deposits/{deposit_id}/sharing" class="acts">'
                  f'{csrf}{where}<select name="target" aria-label="Share with">{options}</select>'
                  f'<button>Set</button></form>')

    back_out = ''
    if team:
        back_out = (f'<form method="post" action="/deposits/{deposit_id}/sharing" class="inline">'
                    f'{csrf}{where}<input type="hidden" name="scope" value="private">'
                    f'<button>Make private</button></form>')

    inner = f'{taken}{picker}{back_out}' or '<p class="dim">Nothing to change.</p>'

    return (f'<span class="shares">{_e(current)}</span>'
            f'<details class="share"><summary>Change</summary>'
            f'<div class="share-box">{inner}</div></details>')


def _form_get(form, name, default=''):
    """One field of a POST (`request.state.form`). A form with several values per name stays a
    starlette form (its getlist), so a plain .get does not exist on it."""
    value = form.get(name, default)

    return value if isinstance(value, str) else default


def _form_list(form, name):
    """Every value of a field that may repeat (the ticked deposits of the bulk form)."""
    if hasattr(form, 'getlist'):
        return list(form.getlist(name))

    value = form.get(name)
    if value is None:
        return []

    return [value] if isinstance(value, str) else list(value)


def _note_line(text, bad=''):
    """The sentence a POST left in the URL, as a line above the table ('' when there is none)."""
    if not text:
        return ''

    return f'<p class="{"bad" if bad else ""}">{_e(text)}</p>'


def _with_note(back, text, bad=False):
    """`back` with the sentence a POST wants to show on the Deposits page. The page reads it from
    the URL (no ContextVar over a redirect: that never worked)."""
    url = back if back.startswith('/deposits') else '/deposits'
    query = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)
    query = [(k, v) for k, v in query if k not in ('note', 'bad')]
    query.append(('note', text))
    if bad:
        query.append(('bad', '1'))

    path = urllib.parse.urlsplit(url).path
    return f'{path}?{urllib.parse.urlencode(query)}'


def _share_wanted_of(target, groups, others):
    """`target` from a form as the share it asks for, or None when it is not one this spotter may
    give. Several may be picked at once: "group:3,group:4,commander:7" (2.0.66). The Private
    button of a Team row sends "private" instead (that form has no select)."""
    text = (target or '').strip()
    if not text:
        return None

    wanted = []
    for part in text.split(','):
        part = part.strip()
        if not part:
            continue

        scope, _, value = part.partition(':')
        one = _share_wanted(scope, value, groups, others)
        if one is None:
            return None
        for share in one:
            if share not in wanted:
                wanted.append(share)

    return wanted


def _share_wanted(scope, target, groups, others):
    """The share a form asks for as [(scope, scope_id)], or None when the form is not understood.
    'team' replaces every other share (it covers them), 'group' and 'commander' add to what is
    there, 'private' takes everything back."""
    if scope == 'private':
        return []

    if scope == 'team':
        # Team needs no list to pick from: it covers everyone, so it is always the spotter's to
        # give. (It used to return [] here, so every Team change did nothing.)
        return [('team', None)]

    if scope == 'group':
        group_ids = {str(g.id) for g, _ in groups}
        if target in group_ids:
            return [('group', int(target))]
        return None

    if scope == 'commander':
        commander_ids = {str(c.id) for c in others}
        if target in commander_ids:
            return [('commander', int(target))]
        # The main admin may change every share, so it may name a commander who is one of its
        # own names (its `others` list is empty otherwise).
        if target.isdigit() and _is_main():
            return [('commander', int(target))]

        return None

    return None


def _shares_after(session, deposit, wanted):
    """The full share list a change leaves: Team and Private stand alone, group and commander
    shares add to the others. Since 2.0.66 a change may pick several at once (ticked boxes), and
    taking one back is its own button (_share_form)."""
    if not wanted:
        return []

    if any(scope == 'team' for scope, _ in wanted):
        return [('team', None)]

    # The current shares have to be read before the caller writes: reading them after
    # set_shares() flushes its deletes returns the new list only, and Team came out empty.
    current = [(scope, scope_id) for scope, scope_id, _ in _share_targets(session, deposit.id)]

    return current + [share for share in wanted if share not in current]


def _deposit_row(d, back, place, mine=False, groups=(), others=(), may_delete=False):
    """One table row of the Deposits page; a Delete form unless already deleted. `place`: most
    rigs at its location (_best_rigs). `mine`: the deposit is the spotter's own, so its sharing is
    changeable here; `groups` and `others`: what it may be shared with (_groups_of_names,
    _others). `may_delete`: this login may delete the find - its own name's, or the main login
    (2.0.92: a commander with the admin role saw the Delete button on other people's finds, and
    the route deleted them)."""
    if d.deleted_time:
        action = f'deleted {_e(_when(d.deleted_time))}'
    elif not may_delete:
        action = ''
    else:
        action = (f'<form method="post" action="/deposits/{d.id}/delete">'
                  f'<input type="hidden" name="back" value="{_e(back)}">'
                  f'<button class="danger">Delete</button></form>')

    depleted = ''
    if d.depleted:
        since = f'{d.depleted_time:%Y-%m-%d}' if d.depleted_time else 'yes'
        depleted = f'<span class=warn>{since}</span>'

    # The spotter marks their own find depleted, or takes the mark back. A depleted deposit is
    # not deleted: it stays in the list with its date.
    if mine and not d.deleted_time:
        if d.depleted:
            depleted += (f'<form method="post" action="/deposits/{d.id}/depleted" '
                         f'class="inline"><input type="hidden" name="csrf" '
                         f'value="{_e(_CSRF.get())}">'
                         f'<input type="hidden" name="back" value="{_e(back)}">'
                         f'<input type="hidden" name="depleted" value="0">'
                         f'<button>Mined again</button></form>')
        else:
            depleted += (f'<form method="post" action="/deposits/{d.id}/depleted" '
                         f'class="inline"><input type="hidden" name="csrf" '
                         f'value="{_e(_CSRF.get())}">'
                         f'<input type="hidden" name="back" value="{_e(back)}">'
                         f'<input type="hidden" name="depleted" value="1">'
                         f'<button>Depleted</button></form>')
    spotter = d.commander.name if d.commander else ''
    where = ''
    if d.latitude is not None and d.longitude is not None:
        where = f'{d.latitude:.4f}, {d.longitude:.4f}'

    # Who may see it: the team, a few, or nobody but its spotter (a new find starts private).
    targets = deposits_sharing.shares_of(_SHARE_SESSION.get(), d.id)
    if mine and not d.deleted_time:
        sharing = _share_form(d.id, back, targets, groups, others)
    else:
        sharing = _e(_share_text(targets))

    # Several at once: the box is ticked in the bulk form above the table.
    pick = (f'<input type="checkbox" name="deposit" value="{d.id}" form="share-bulk" '
            f'aria-label="Select this deposit">' if mine and not d.deleted_time else '')

    # Density and amount as words, the tonnes as the plugin estimates them (deposits_util).
    density = d.density.name if d.density else ''
    amount = d.amount.name if d.amount else ''
    tons = '' if d.deleted_time else deposits_util.describe_tons(
        d.rigs, amount, density)

    # "new" beside the material: the find arrived after the account last looked (2.0.77).
    since = _NEW_SINCE.get()
    fresh = (since is not None and not d.deleted_time and d.uploaded_time is not None
             and d.uploaded_time > since)
    tag = ('<img class="new" src="/new.gif" width="40" height="18" alt="new" '
           'title="arrived since your last visit">' if fresh else '')

    return (f'<tr{" class=dim" if d.deleted_time else ""}{" class=new" if fresh else ""}>'
            f'<td>{pick}</td><td>{_e(d.material.name)} {tag}</td>'
            f'<td class="mono"><b class="{_medal(place)}">{_e(d.location)}</b></td>'
            f'<td class="mono">{_e(d.rigs) if d.depleted or d.deleted_time else _rigs(d.rigs)}</td>'
            f'<td>{_e(density)}</td><td>{_e(amount)}</td>'
            f'<td class="mono" title="estimate from rigs, density and amount">{_e(tons)}</td>'
            f'<td class="mono">{where}</td><td>{_e(spotter)}</td>'
            f'<td class="mono">{_e(_when(d.uploaded_time))}</td><td>{depleted}</td>'
            f'<td>{sharing}</td><td>{action}</td></tr>')


# Widths in px, the same in every body's table: pick, material, location, rigs, density, amount,
# tonnes, lat/lon, spotter, uploaded, depleted; the last column (sharing and delete) takes the
# rest. Longer names wrap instead of pushing the table sideways (2.0.66).
SPOT_COLUMNS = '<colgroup>' + ''.join(
    f'<col style="width:{width}px">' for width in (26, 130, 130, 38, 62, 72, 108, 132, 140, 140,
                                                  82, 78)
) + '<col></colgroup>'


# What the table can be sorted by: key -> (heading, value of a deposit). The first four are the
# ones a spotter wants most; every other heading sorts too, so the table is never half sorted.
SORT_KEYS = collections.OrderedDict((
    ('material', ('Material', lambda d: d.material.name.lower())),
    ('location', ('Loc', lambda d: d.location or 0)),
    ('rigs', ('Rigs', lambda d: d.rigs or 0)),
    ('density', ('Density', lambda d: d.density.name if d.density else '')),
    ('amount', ('Amount', lambda d: d.amount.name if d.amount else '')),
    ('tons', ('Est. t', lambda d: (deposits_util.tons_left(
        d.rigs, d.amount.name if d.amount else '', d.density.name if d.density else '')
        or (0, 0))[1])),
    ('body', ('Body', lambda d: d.body.name.lower())),
    ('where', ('Lat, Lon', lambda d: (d.latitude or 0, d.longitude or 0))),
    ('spotter', ('Spotted by', lambda d: (d.commander.name.lower() if d.commander else ''))),
    ('uploaded', ('Uploaded', lambda d: d.uploaded_time)),
    ('depleted', ('Depleted', lambda d: d.depleted_time or datetime.datetime.min)),
    ('sharing', ('Sharing', lambda d: _share_text(
        deposits_sharing.shares_of(_SHARE_SESSION.get(), d.id)))),
))


# The headings a click sorts by (the other SORT_KEYS are for sorting the whole page, not shown
# as a link of their own: Lat/Lon, spotter and dates have their own column already).
SORTABLE = ('material', 'location', 'rigs', 'density', 'amount', 'tons')


def _sort_head(sort, direction):
    """The table's heading row: the six sortable ones carry a link, a click on the sorted one
    turns the direction around."""
    cells = []
    for key in SORTABLE:
        title = SORT_KEYS[key][0]
        if key == sort:
            arrow = ' \u25b2' if direction == 'asc' else ' \u25bc'
            cells.append(f'<th><a href="{_e(_sort_link(key, "desc" if direction == "asc" else "asc"))}">'
                         f'{title}<span class="arrow">{arrow}</span></a></th>')
        else:
            cells.append(f'<th><a href="{_e(_sort_link(key, "asc"))}">{title}</a></th>')

    return ('<tr><th></th>' + ''.join(cells) + '<th>Lat, Lon</th><th>Spotted by</th>'
            '<th>Uploaded</th><th>Depleted</th><th>Sharing</th><th></th></tr>')


def _sort_link(key, direction):
    """The page URL with this sort, keeping the search (`_SORT_BACK`). The other direction is
    used when the same heading is clicked again."""
    params = dict(_SORT_PARAMS.get() or {})
    params['sort'] = key
    params['dir'] = direction

    return '/deposits?' + urllib.parse.urlencode({k: v for k, v in params.items() if v})


def _yield_block(body):
    """What the mining sheet measured for this body's ground (2.0.78): its best materials
    with the share of mining locations that carried them and the median price. Empty when
    the ground is unknown or the sheet is not there."""
    ground = deposits_grounds.ground_of(body)
    if not ground:
        return ''

    rows = deposits_grounds.sheet().best(ground, limit=6)
    if not rows:
        return ''

    cells = ''.join(f'<span>{_e(row["material"])} <b>{row["pct"]:.0f}%</b>'
                    f'<span class="dim"> · {row.get("median") or 0:,} Cr/t</span></span>'
                    for row in rows)
    sample = deposits_grounds.sheet().sample(ground)

    return (f'<div class="yield"><span class="label">Usually on {_e(deposits_grounds.label(ground))}'
            f'{f" · measured over {sample:,} mining locations" if sample else ""}</span>'
            f'<div class="row">{cells}</div></div>')


def _body_facts(body):
    """Volcanism, reserve level, gravity and distance to arrival, as far as they are known
    (2.0.78: gravity and distance; 2.0.84: volcanism and reserve)."""
    facts = []
    if body is not None and body.volcanism:
        # "No volcanism" is Spansh's way of saying there is none: nothing to show.
        if body.volcanism.strip().lower() != 'no volcanism':
            facts.append(body.volcanism)
    if body is not None and getattr(body, 'reserve', None):
        facts.append(f'{body.reserve} reserve')
    if body is not None and body.gravity:
        facts.append(f'{body.gravity:.2f} g')
    if body is not None and body.distance:
        facts.append(f'{body.distance:,.0f} ls')

    return ''.join(f'<span class="dim">{_e(fact)}</span>' for fact in facts)


def _body_block(system_name, body, deposits, back, open_all, best, hidden):
    """One body of a system: its type and ground (from Spansh, when known), how many mining
    locations it has, count, its table, and what the sheet says the ground yields."""
    gone = sum(1 for d in deposits if d.deleted_time)
    summary = _plural(len(deposits) - gone, 'deposit')
    if gone:
        summary += f' · {gone} deleted'
    kind = body.planet_class if body is not None else None
    ground = deposits_grounds.ground_of(body)
    ground_text = deposits_grounds.label(ground)
    if ground_text and ground_text != kind:
        kind = f'{kind} · {ground_text}' if kind else ground_text
    spots = (f'{body.locations:,} mining location'
             f'{"" if body.locations == 1 else "s"}' if body is not None and body.locations else '')
    badge = '<span class="badge off">BLACKLISTED</span>' if (hidden and body is not None
                                                             and body.system_id in hidden) else ''

    header = SPOT_COLUMNS + _sort_head(_SORT.get() or '', _DIR.get() or 'asc')
    mine_ids = _SHARE_MINE.get() or set()
    groups = _SHARE_GROUPS.get() or ()
    others = _SHARE_OTHERS.get() or ()
    main = _is_main()
    rows = ''.join(_deposit_row(d, back, best.get((d.system_id, d.body_id, d.location), 0),
                                mine=d.id in mine_ids, groups=groups, others=others,
                                may_delete=main or d.id in mine_ids)
                   for d in deposits)

    return (f'<details class="body"{" open" if open_all else ""}>'
            f'<summary><b>{_e(body.name if body is not None else "(no body)")}</b>'
            f'{f"<span class=\'ground\'>{_e(kind)}</span>" if kind else ""}'
            f'{f"<span class=\'dim\'>{_e(spots)}</span>" if spots else ""}'
            f'{_body_facts(body)}'
            f'<span class="mono dim">{summary}</span>{badge}</summary>'
            f'{_yield_block(body)}'
            f'<div class="scroll"><table class="spots">{header}{rows}</table></div></details>')


def _empty_bodies(session, hidden, main):
    """{system name: [Body, ...]} - the landable bodies with no deposit on them at all (2.0.85).

    A deposit in a blacklisted system is not shown, so a body whose only deposits sit in such
    a system would look empty; the system's badge keeps it apart. The main login sees every
    body; everybody else sees a body only when the account has a name on the system: a body
    with no deposit has no sharing to ask, and a system nobody of the account has ever found
    anything in is none of its business.
    """
    Body, Deposit = deposits_orm.Body, deposits_orm.Deposit

    taken = {body_id for (body_id,) in session.execute(
        sa.select(Deposit.body_id).distinct()).all()}

    statement = (sa.select(Body).join(deposits_orm.System, Body.system_id == deposits_orm.System.id)
                 .where(Body.landable.is_(True)))
    if not main:
        names = _my_names(session, _ACCOUNT_ID.get(), main=False)
        if not names:
            return {}
        mine = (sa.select(deposits_orm.System.name)
                .join(Deposit, Deposit.system_id == deposits_orm.System.id)
                .where(Deposit.commander_id.in_([c.id for c in names])).distinct())
        statement = statement.where(deposits_orm.System.name.in_(mine))

    out = {}
    for body in session.scalars(statement.order_by(Body.name)).all():
        if body.id in taken:
            continue
        system = session.get(deposits_orm.System, body.system_id)
        if system is None or not system.name:
            continue
        out.setdefault(system.name, []).append(body)

    return out


def _empty_body_block(body, open_all, hidden):
    """A landable body with no deposit at all (2.0.85): its type, ground, volcanism, reserve,
    gravity and distance, how many mining locations it has, and what the sheet says the ground
    yields - the same head as _body_block, only without a table underneath."""
    kind = body.planet_class
    ground = deposits_grounds.ground_of(body)
    ground_text = deposits_grounds.label(ground)
    if ground_text and ground_text != kind:
        kind = f'{kind} · {ground_text}' if kind else ground_text
    spots = (f'{body.locations:,} mining location'
             f'{"" if body.locations == 1 else "s"}' if body.locations else '')
    badge = '<span class="badge off">BLACKLISTED</span>' if (hidden
                                                             and body.system_id in hidden) else ''

    return (f'<details class="body"{" open" if open_all else ""}>'
            f'<summary><b>{_e(body.name)}</b>'
            f'{f"<span class=\'ground\'>{_e(kind)}</span>" if kind else ""}'
            f'{f"<span class=\'dim\'>{_e(spots)}</span>" if spots else ""}'
            f'{_body_facts(body)}'
            f'<span class="mono dim">no deposit</span>{badge}</summary>'
            f'{_yield_block(body)}'
            f'<p class="dim" style="padding:6px 16px">No deposit spotted on this body yet.</p>'
            f'</details>')


def _system_block(name, deposits, back, open_all, best, hidden, empty=()):
    """A folded system on the Deposits page: medal of its best spot (`best`: _best_rigs),
    count, first 4 materials, and one fold per body with its own table. `hidden`: ids of
    blacklisted systems. `empty`: the system's landable bodies nobody has a deposit on yet
    (2.0.85) - they get a fold of their own, without a table."""
    key, direction = _SORT.get(), (_DIR.get() or 'asc')
    sort_value = SORT_KEYS[key][1] if key else None
    deposits.sort(key=lambda d: ((sort_value(d) if sort_value else 0), d.body.name,
                                 d.location or 0, d.material.name),
                  reverse=direction == 'desc' and bool(sort_value))

    gone = sum(1 for d in deposits if d.deleted_time)
    materials = sorted({d.material.name for d in deposits if not d.deleted_time})

    summary = _plural(len(deposits) - gone, 'deposit')
    if gone:
        summary += f' · {gone} deleted'
    summary += ''.join(f' · {_e(m)}' for m in materials[:4])
    if len(materials) > 4:
        summary += ' · ...'
    if empty:
        summary += f' · {len(empty)} without a deposit'

    # System -> body -> its deposits: a second fold, so a system with many bodies stays short.
    bodies = {}
    for d in deposits:
        bodies.setdefault(d.body_id, []).append(d)

    inner = ''.join(_body_block(name, rows[0].body, rows, back, open_all, best, hidden)
                    for _, rows in sorted(bodies.items(),
                                          key=lambda item: item[1][0].body.name.lower()))
    # the bodies of the system that have no deposit at all: listed, so a planet nobody has
    # mined yet is visible with its type, volcanism and reserve (2.0.85)
    inner += ''.join(_empty_body_block(body, open_all, hidden)
                     for body in sorted(empty, key=lambda b: b.name.lower()))

    ids = {d.system_id for d in deposits}
    most = max((rigs for place, rigs in best.items() if place[0] in ids), default=0)
    medal = _rigs(most) if _medal(most) else ''
    badge = '<span class="badge off">BLACKLISTED</span>' if ids & hidden else ''

    return (f'<details class="sys"{" open" if open_all else ""}>'
            f'<summary><b>{_e(name)}</b>{medal}'
            f'<span class="mono dim">{summary}</span>{badge}</summary>'
            f'{inner}</details>')


def _find_statement(q, commander, state, since, medal, visible=None):
    """Deposits matching `q` (system, body or material name), spotter `commander` and `state`
    ('active', 'depleted': without deleted ones; 'deleted'; '': all), from the day `since` on (date
    or None: of the Depleted mark, the delete, else the upload), newest upload first,
    at most LIST_MAX. `medal`: a name of MEDALS, or ''. `visible`: a condition from
    deposits_sharing.visible_condition (the main login passes None and sees everything)."""
    Deposit = deposits_orm.Deposit

    statement = (sa.select(Deposit)
                 .join(Deposit.body)
                 .join(Deposit.material)
                 .outerjoin(Deposit.system)
                 .outerjoin(Deposit.commander))

    if visible is not None:
        statement = statement.where(visible)

    if q:
        like = f'%{q}%'
        statement = statement.where(sa.or_(deposits_orm.System.name.ilike(like),
                                           deposits_orm.Body.name.ilike(like),
                                           deposits_orm.Material.name.ilike(like)))

    if commander:
        # A part of the name, any case: "alexis" finds "ALEXIS STARBRIGHT" (it was an exact match,
        # so only the name as typed found anything).
        statement = statement.where(
            deposits_orm.Commander.name.ilike(f'%{commander.strip()}%'))

    day = Deposit.uploaded_time
    if state == 'active':
        statement = statement.where(Deposit.deleted_time.is_(None), Deposit.depleted.is_not(True))
    elif state == 'depleted':
        statement = statement.where(Deposit.deleted_time.is_(None), Deposit.depleted.is_(True))
        day = sa.func.coalesce(Deposit.depleted_time, Deposit.marked_time)
    elif state == 'deleted':
        statement = statement.where(Deposit.deleted_time.is_not(None))
        day = Deposit.deleted_time

    if medal == MEDALS[max(MEDALS)]:
        statement = statement.where(Deposit.rigs >= max(MEDALS))
    elif medal:
        rigs = next(count for count, name in MEDALS.items() if name == medal)
        statement = statement.where(Deposit.rigs == rigs)

    if since:
        statement = statement.where(day >= datetime.datetime.combine(since, datetime.time()))

    relations = (Deposit.system, Deposit.body, Deposit.material, Deposit.commander)
    load = [sqlalchemy.orm.selectinload(r) for r in relations]

    return statement.options(*load).order_by(Deposit.uploaded_time.desc()).limit(LIST_MAX)


def _options(chosen, choices):
    """<option>s of (value, label), `chosen` selected."""
    return ''.join(f'<option value="{value}"{" selected" if value == chosen else ""}>'
                   f'{label}</option>' for value, label in choices)


@app.get('/maintenance')
def maintenance_page(request: fastapi.Request, note: str = '', bad: str = ''):
    """The maintenance page by hand (2.0.73): the main login switches it on for work on the
    machine - an operating system update - and the team server steps aside while it is on. The
    web server shows the page to every visitor; the team server answers only /health, so the
    update can stop and start it without fighting the health check."""
    if not _is_main():
        return _not_allowed(_admin.get(None))

    on = deposits_update.site_wants()
    details = deposits_update.site_details()
    folder = deposits_update._site_folder()
    marker = deposits_update._site_marker()
    html_file = os.path.join(folder, 'maintenance.html')

    # The page cannot work without the two files: the web server's rule rewrites to
    # maintenance.html, and the page reads maintenance.json.
    missing = [name for name in ('maintenance.html', 'maintenance.json')
               if not os.path.isfile(os.path.join(folder, name))]
    if missing:
        ready = (f'<p class="bad">The page is not installed in {_e(folder)}: '
                 f'{_e(", ".join(missing))} missing. Copy the two files from the repo into the '
                 f'website\'s folder first.</p>')
    else:
        ready = (f'<p class="dim">Page and text are in <span class="mono">{_e(folder)}</span>'
                 f'{"; marker set" if os.path.isfile(marker) else ""}.</p>')

    if on:
        state = (f'<p class="once">Maintenance mode is ON: visitors see the maintenance page, '
                 f'the team server answers only /health.</p>'
                 f'<dl class="facts"><dt>Reason</dt><dd>{_e(details.get("reason", ""))}</dd>'
                 f'<dt>Started</dt><dd>{_e(details.get("started", ""))}</dd>'
                 f'<dt>Back at</dt><dd>{_e(details.get("until", "") or "-")}</dd>'
                 f'<dt>Done by</dt><dd>{_e(details.get("by", ""))}</dd></dl>')
        form = (f'<form method="post" action="/maintenance/off" class="acts">'
                f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                f'<button class="primary">Switch maintenance off</button></form>')
    else:
        state = '<p class="dim">Maintenance mode is off: the site answers normally.</p>'
        form = (f'<form method="post" action="/maintenance/on">'
                f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                f'<label for="reason" class="dim">Reason (shown on the page)</label>'
                f'<input id="reason" name="reason" value="{_e(details.get("reason", ""))}" '
                f'placeholder="The team server is being updated." required>'
                f'<label for="until" class="dim">Back at (optional, the page counts down)</label>'
                f'<input id="until" name="until" type="datetime-local">'
                f'<button class="primary">Switch maintenance on</button></form>')

    return _page('Maintenance', f"""
<p class="dim">For work on this machine - an operating system update, a restart - switch the
maintenance page on here. Visitors then see the page instead of an error, and the team server
answers only <span class="mono">/health</span>, so an update can stop and start it. Updates of
the team server itself set the same page for a few seconds; a mode you switch on here stays
until you switch it off.</p>{_note_line(note, bad)}{ready}{state}{form}""",
                 '/maintenance', admin=True)


@app.post('/maintenance/on')
async def maintenance_on(request: fastapi.Request):
    """Switch the page on: the marker, and the text the page shows. Main login only."""
    form = request.state.form
    if not _is_main():
        return _not_allowed(_admin.get(None))
    if not deposits_login.csrf_ok(request, _form_get(form, 'csrf')):
        raise fastapi.HTTPException(403)

    reason = _form_get(form, 'reason').strip() or 'The team server is being updated.'
    until = _form_get(form, 'until').strip()
    started = datetime.datetime.now().astimezone().isoformat(timespec='minutes')
    # The page reads ISO 8601; the browser sends "2026-12-17T22:00" (local time).
    if until:
        try:
            until = datetime.datetime.fromisoformat(until).astimezone().isoformat(timespec='minutes')
        except ValueError:
            until = ''

    problem = deposits_update.site_on(reason, started, until, _admin.get(None) or 'main login')
    if problem:
        return _back(_with_note('/maintenance', f'Not switched on: {problem}.', bad=True))

    _log('switched the maintenance page on by hand')

    return _back(_with_note('/maintenance', 'Maintenance mode is on.'))


@app.get('/maintenance/off')
def maintenance_way_out(note: str = '', bad: str = ''):
    """The way out while the maintenance mode is on (2.0.76): open without a session, because
    a mode that hides every page would hide the switch too. Names the two files by hand, and
    offers the switch to the main login."""
    folder = deposits_update._site_folder()
    marker = deposits_update._site_marker()
    shown = _e(folder)
    said = _note_line(note, bad)
    if deposits_update.site_wants():
        state = ('<p class="once">Maintenance mode is ON: visitors see the maintenance page, '
                 'the team server answers only <span class="mono">/health</span>.</p>')
        switch = (f'<form method="post" action="/maintenance/off">'
                  f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
                  f'<button class="primary">Switch maintenance off</button></form>'
                  f'<p class="dim">The switch needs the main login. Without it, two files in '
                  f'<span class="mono">{shown}</span> do the same: delete '
                  f'<span class="mono">{_e(os.path.basename(marker))}</span>, and set '
                  f'<span class="mono">"away": false</span> in '
                  f'<span class="mono">maintenance.json</span>.</p>')
    else:
        state = '<p class="dim">Maintenance mode is off: the site answers normally.</p>'
        switch = '<p><a class="button" href="/maintenance">Maintenance page</a></p>'

    return _html('Maintenance mode', (
        f'<div class="shell"><main><h1>Maintenance mode</h1>{said}{state}{switch}'
        f'<p class="dim"><a href="/login">Log in as the main admin</a> · <a href="/">Start page</a>'
        f'</p></main></div>'))


@app.post('/maintenance/off')
async def maintenance_off(request: fastapi.Request):
    """Switch the page off again: marker away, the page's text back to normal. Main login only."""
    form = request.state.form
    if not _is_main():
        return _not_allowed(_admin.get(None))
    if not deposits_login.csrf_ok(request, _form_get(form, 'csrf')):
        raise fastapi.HTTPException(403)

    problem = deposits_update.site_off()
    if problem:
        return _back(_with_note('/maintenance', f'Still on: {problem}.', bad=True))

    _log('switched the maintenance page off again')

    return _back(_with_note('/maintenance', 'Maintenance mode is off.'))


@app.get('/deposits')
def find(request: fastapi.Request, q: str = '', commander: str = '', state: str = '',
         since: str = '', medal: str = '', sort: str = '', dir: str = '', note: str = '',
         bad: str = '', new: str = ''):
    state = state if state in ('active', 'depleted', 'deleted') else ''
    medal = medal if medal in MEDALS.values() else ''
    sort = sort if sort in SORT_KEYS else ''
    dir = 'desc' if dir == 'desc' else 'asc'
    try:
        since = datetime.date.fromisoformat(since)
    except ValueError:
        since = None

    only_new = new == '1'

    with deposits_orm.SessionFactory() as session:
        # What this login may see at all (2.0.83). Until 2.0.82 the list was every deposit of the
        # server: a commander with role admin saw other people's private finds and finds shared
        # only with a group it is not in. The download (deposits_server.changes) always asked
        # deposits_sharing.visible_condition - the page did not. The main login keeps the whole
        # list: it owns every name on the server.
        visible = None
        if not _is_main():
            mine_now = _my_names(session, request.state.account_id, main=False)
            conditions = [deposits_sharing.visible_condition(c.id) for c in mine_now]
            # "any of my names may see it": visible_condition reads the blacklist per name too,
            # so the exception (gets_blacklisted) stays with the name it belongs to.
            visible = sa.or_(*conditions) if conditions else sa.false()
        rows = session.scalars(_find_statement(q, commander, state, since, medal, visible)).all()
        best = _best_rigs(session)
        hidden = deposits_util.blacklisted_systems(session)

        # "new" for this login (2.0.77): its own finds and the ones shared with it - the rows
        # this page shows anyway. The moment is read before the page is marked as seen.
        account = session.get(deposits_orm.Account, request.state.account_id)
        new_since = deposits_sharing.new_since(account) if account is not None else None
        _NEW_SINCE.set(new_since)
        _NEW_ONLY.set(only_new)
        if only_new:
            rows = [d for d in rows
                    if not d.deleted_time and d.uploaded_time is not None
                    and new_since is not None and d.uploaded_time > new_since]
        # Not for the main login (account "--"): it sees every find of the server, and counting
        # its own visits would put a number behind "Deposits" for it that has no meaning.
        if account is not None and not _is_main():
            deposits_sharing.seen_now(session, account)
            session.commit()

        owner = None
        if commander:
            owner = deposits_util.lookup(session, deposits_orm.Commander, commander)

        # Whose spots these are, and what they may be shared with: the account behind this login.
        names = _my_names(session, request.state.account_id, main=_is_main())
        mine_ids = {d.id for d in rows
                    if d.commander_id in {c.id for c in names} and not d.deleted_time}
        groups = _groups_of_names(session, names)
        others = _others(session, names)

        _SHARE_SESSION.set(session)
        _SHARE_MINE.set(mine_ids)
        _SHARE_GROUPS.set(groups)
        _SHARE_OTHERS.set(others)
        _SORT.set(sort)
        _DIR.set(dir)
        _SORT_PARAMS.set({'q': q, 'commander': commander, 'state': state,
                          'since': since.isoformat() if since else '', 'medal': medal})

        back = '/deposits?' + urllib.parse.urlencode({'q': q, 'commander': commander,
                                                     'state': state, 'since': since or '',
                                                     'medal': medal,
                                                     'sort': sort, 'dir': dir if sort else '',
                                                     'new': '1' if only_new else ''})

        systems = {}
        for d in rows:
            systems.setdefault(d.system.name if d.system else '(no system)', []).append(d)

        # Landable bodies nobody has a deposit on (2.0.85). Only with the plain list: a search,
        # a state, a spotter or a medal asks about deposits, and a body without one has none to
        # match. A body without a row of its own is a row, too - it just has nothing to show.
        empty = {}
        if not (q or commander or state or since or medal or only_new):
            empty = _empty_bodies(session, hidden, _is_main())

        open_all = bool(q or commander or since or medal or state in ('depleted', 'deleted'))
        lines = ''.join(_system_block(name, systems[name], back, open_all, best, hidden,
                                      empty.get(name, ()))
                        for name in sorted(systems, key=str.lower))
        # a system where nobody has a deposit yet: the bodies come first, the system with them
        lines += ''.join(_system_block(name, [], back, open_all, best, hidden, bodies)
                         for name, bodies in sorted(empty.items(), key=lambda item: item[0].lower())
                         if name not in systems)
        lines = lines or '<p class="dim" style="padding:12px 16px">Nothing found.</p>'

    capped = ''
    if len(rows) == LIST_MAX:
        capped = f'<p class="bad">Only the newest {LIST_MAX} shown: narrow the search.</p>'

    # Deletes every deposit of theirs: not offered beside a filtered list, and only to the login
    # that may delete them (2.0.92: the main login or the name's own account).
    bulk = ''
    if owner is not None and not (state or since or medal) and (
            _is_main() or owner.id in {c.id for c in names}):
        bulk = _confirm(f'/commanders/{owner.id}/delete-deposits',
                        f'Delete every deposit {_e(owner.name)} spotted...',
                        owner.name, 'Delete all')

    counts = f'{_plural(len(systems), "system")}, {_plural(len(rows), "deposit")}'
    if only_new:
        counts = (f'Only new since {_when(new_since) or "the start"}: {counts}. '
                  f'<a href="/deposits">Show all</a>')
    # The main login sees every name and may change any share (it holds the admin rights); the
    # note only says where its own list of names comes from. Without it, an admin wonders why
    # the page shows other people's names.
    main_note = ''
    if _is_main():
        main_note = ('<p class="dim">You are logged in as the main admin: the list shows every '
                     'commander\'s finds, and the sharing of each can be changed here.</p>')
    states = _options(state, (('', 'All'), ('active', 'Active'), ('depleted', 'Depleted'),
                              ('deleted', 'Deleted')))
    medals = _options(medal, (('', 'Any rigs'), ('gold', 'Gold (6+ rigs)'),
                              ('silver', 'Silver (5 rigs)'), ('bronze', 'Bronze (4 rigs)')))

    bulk_form = ''
    if mine_ids:
        bulk_options = ['<option value="private">Private</option>',
                        '<option value="team">Team</option>']
        bulk_options += [f'<option value="group:{_e(g.id)}">Group: {_e(g.name)}</option>'
                         for g, _ in groups]
        bulk_options += [f'<option value="commander:{_e(c.id)}">CMDR {_e(c.name)}</option>'
                         for c in others]
        bulk_form = (
            f'<form method="post" action="/deposits/sharing" id="share-bulk" class="acts" '
            f'style="margin:12px 0">'
            f'<input type="hidden" name="csrf" value="{_e(_CSRF.get())}">'
            f'<input type="hidden" name="back" value="{_e(back)}">'
            f'<span class="dim">Tick deposits above, then share them all at once:</span>'
            f'<select name="target" multiple size="4" aria-label="Share selected with">'
            f'{"".join(bulk_options)}</select>'
            f'<button>Set for selected</button></form>')

    try:
        return _page('Deposits', f"""
<form method="get" action="/deposits" class="acts">
<label for="q" class="dim">System, body or material</label>
<input id="q" name="q" value="{_e(q)}"><label for="by" class="dim">Spotted by</label>
<input id="by" name="commander" value="{_e(commander)}">
<select name="state" aria-label="State">{states}</select>
<select name="medal" aria-label="Medal">{medals}</select>
<label for="since" class="dim" title="Upload day; with Depleted or Deleted: that day">From</label>
<input id="since" name="since" type="date" value="{since or ''}">
<label class="dim" for="new"><input id="new" type="checkbox" name="new" value="1"{' checked' if only_new else ''}> Only new</label>
<button class="primary">Find</button></form>
<p class="dim">{counts}. Click a system, then a body, to open it; a search opens them all.
A deleted deposit leaves the team download and a resend does not bring it back; teammates who have
it keep it. Undo: restore a backup.</p>{main_note}{_note_line(note, bad)}{capped}{bulk}{bulk_form}<div class="panel">{lines}</div>""",
                 '/deposits', admin=_may_admin())
    finally:
        _SHARE_SESSION.set(None)
        _SHARE_MINE.set(None)
        _SHARE_GROUPS.set(None)
        _SHARE_OTHERS.set(None)
        _SORT.set('')
        _DIR.set('asc')
        _SORT_PARAMS.set(None)


@app.post('/deposits/{deposit_id}/sharing')
async def share_one(request: fastapi.Request, deposit_id: int):
    """Change one deposit's sharing. Team covers everything, so it replaces every other share;
    a group or a commander adds to what is there; Private takes everything back. Only the spotter
    changes their own find."""
    form = request.state.form
    back = _form_get(form, 'back', '/deposits')
    # Several boxes ticked arrive as several `target` fields; the Private button sends `scope`.
    target = ','.join(_form_list(form, 'target')) or _form_get(form, 'scope')
    untake = _form_get(form, 'untake')

    if not deposits_login.csrf_ok(request, _form_get(form, 'csrf')):
        raise fastapi.HTTPException(403)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposit = session.get(deposits_orm.Deposit, deposit_id)
        if deposit is None:
            raise fastapi.HTTPException(404)

        names = _my_names(session, request.state.account_id, main=_is_main())
        if deposit.commander_id not in {c.id for c in names}:
            return _back(_with_note(back, 'That is not one of your deposits.', bad=True))

        before = _share_text(_share_targets(session, deposit.id))

        if untake:
            # One share taken back: the rest stays as it is.
            scope, _, value = untake.partition(':')
            share = (scope, int(value) if value.isdigit() else None)
            after_list = [(s, i) for s, i, _ in _share_targets(session, deposit.id)
                          if (s, i) != share]
            _added, _removed, fresh = deposits_sharing.set_shares(session, deposit, after_list)
            session.commit()
            # The group's channel hears of it (2.0.80) - a share is news, taking one back is not.
            deposits_sharing.tell_webhooks(session, deposit, fresh)
            after = _share_text(_share_targets(session, deposit.id))
            _log(f'deposit {deposit_id} sharing {before} -> {after}')

            return _back(_with_note(back, f'Sharing set: {after}.'))

        wanted = _share_wanted_of(target, _groups_of_names(session, names), _others(session, names))
        if wanted is None:
            return _back(_with_note(back, 'That share is not one of yours to give.', bad=True))

        after_list = _shares_after(session, deposit, wanted)
        _added, _removed, fresh = deposits_sharing.set_shares(session, deposit, after_list)
        session.commit()
        deposits_sharing.tell_webhooks(session, deposit, fresh)
        after = _share_text(_share_targets(session, deposit.id))
        _log(f'deposit {deposit_id} sharing {before} -> {after}')

    return _back(_with_note(back, f'Sharing set: {after}.'))


@app.post('/deposits/sharing')
async def share_many(request: fastapi.Request):
    """The same for every ticked deposit. A deposit that already goes to the whole team is
    skipped: it is shared with everyone anyway."""
    form = request.state.form
    back = _form_get(form, 'back', '/deposits')
    target = ','.join(_form_list(form, 'target')) or _form_get(form, 'scope')
    picked = [int(v) for v in _form_list(form, 'deposit') if str(v).isdigit()]

    if not deposits_login.csrf_ok(request, _form_get(form, 'csrf')):
        raise fastapi.HTTPException(403)

    changed = skipped = foreign = 0
    told = []
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        names = _my_names(session, request.state.account_id, main=_is_main())
        mine = {c.id for c in names}
        groups = _groups_of_names(session, names)
        others = _others(session, names)

        wanted = _share_wanted_of(target, groups, others)
        if wanted is None:
            return _back(_with_note(back, 'That share is not one of yours to give.', bad=True))

        for deposit_id in picked:
            deposit = session.get(deposits_orm.Deposit, deposit_id)
            if deposit is None or deposit.commander_id not in mine:
                foreign += 1
                continue

            current = _share_targets(session, deposit.id)
            asks_team = any(scope == 'team' for scope, _ in wanted)
            if any(scope == 'team' for scope, _, _ in current) and not asks_team:
                skipped += 1
                continue

            after_list = _shares_after(session, deposit, wanted)
            _added, _removed, fresh = deposits_sharing.set_shares(session, deposit, after_list)
            if fresh:
                told.append((deposit, fresh))
            changed += 1

        session.commit()
        # One message per find, after the commit (2.0.80).
        for deposit, fresh in told:
            deposits_sharing.tell_webhooks(session, deposit, fresh)

    parts = [f'{changed} changed']
    if skipped:
        parts.append(f'{skipped} already shared with the team')
    if foreign:
        parts.append(f'{foreign} not yours')
    _log(f'sharing for {len(picked)} deposits: ' + ', '.join(parts))

    return _back(_with_note(back, 'Sharing set: ' + ', '.join(parts) + '.'))


@app.post('/deposits/{deposit_id}/depleted')
async def mark_depleted(request: fastapi.Request, deposit_id: int):
    """Set or clear the Depleted mark of a find: only its spotter, on a deposit that is not
    deleted. `depleted=1` marks it now, `depleted=0` takes the mark back ("mined again")."""
    form = request.state.form
    back = _form_get(form, 'back', '/deposits')
    wanted = _form_get(form, 'depleted') == '1'

    if not deposits_login.csrf_ok(request, _form_get(form, 'csrf')):
        raise fastapi.HTTPException(403)

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposit = session.get(deposits_orm.Deposit, deposit_id)
        if deposit is None:
            raise fastapi.HTTPException(404)

        names = _my_names(session, request.state.account_id, main=_is_main())
        if deposit.commander_id not in {c.id for c in names}:
            return _back(_with_note(back, 'That is not one of your deposits.', bad=True))

        if deposit.deleted_time is not None:
            return _back(_with_note(back, 'That deposit is deleted.', bad=True))

        if wanted and not deposit.depleted:
            deposit.depleted = True
            deposit.depleted_time = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            deposit.depleted_by = session.get(deposits_orm.Commander, deposit.commander_id)
            deposit.mined_again_time = None
        elif not wanted and deposit.depleted:
            deposit.depleted = False
            deposit.depleted_time = None
            deposit.depleted_by = None
            deposit.mined_again_time = datetime.datetime.now(
                datetime.timezone.utc).replace(tzinfo=None)

        deposit.rev = deposits_util.next_rev(session)
        deposits_util.audit(session, 'deposit.depleted', actor=_admin.get(None) or 'main',
                            subject=str(deposit_id), commander_id=deposit.commander_id,
                            detail={'depleted': deposit.depleted})
        session.commit()

    _log(f'deposit {deposit_id} depleted={wanted}')

    return _back(_with_note(back, 'Marked depleted.' if wanted else 'Marked mined again: '
                                                                  'active.'))


@app.post('/deposits/{deposit_id}/delete')
async def delete_one(request: fastapi.Request, deposit_id: int):
    """Delete one find: only the login that owns the name which spotted it, or the main login
    (2.0.92 - until then any login that could see a find could delete it)."""
    back = request.state.form.get('back', '/deposits')
    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        deposit = session.get(deposits_orm.Deposit, deposit_id)
        if deposit is None:
            raise fastapi.HTTPException(404)

        if not _may_delete_deposit(session, request, deposit):
            return _not_allowed(_admin.get(None))

        if deposit.deleted_time is None:
            _delete(session, [deposit])
            session.commit()
            _log(f'deposit {deposit_id} deleted')

    return _back(back if back.startswith('/deposits') else '/deposits')


@app.post('/commanders/{commander_id}/delete-deposits')
async def delete_all(request: fastapi.Request, commander_id: int):
    """Delete every find of one commander name: only that name's own login, or the main login
    (2.0.92)."""
    confirm = request.state.form.get('confirm', '')
    Deposit = deposits_orm.Deposit

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        commander = session.get(deposits_orm.Commander, commander_id)
        if commander is None:
            raise fastapi.HTTPException(404)

        if not _may_delete_name(session, request, commander):
            return _not_allowed(_admin.get(None))

        if confirm.strip() != commander.name:
            return _page('Nothing deleted',
                         f'<p class="bad">Type the name exactly: {_e(commander.name)}</p>')

        statement = (sa.select(Deposit)
                     .where(Deposit.commander_id == commander.id, Deposit.deleted_time.is_(None))
                     .order_by(Deposit.id))
        rows = session.scalars(statement).all()

        _delete(session, rows)
        session.commit()

    _log(f'{len(rows)} deposits of {commander.name!r} deleted')

    return _back('/deposits?' + urllib.parse.urlencode({'commander': commander.name}))


def _blacklist_row(session, entry):
    """One table row of the Blacklist page: what the entry hides, and its Remove form."""
    Deposit, System = deposits_orm.Deposit, deposits_orm.System
    systems = deposits_util.blacklisted_systems(session, entry.id)

    statement = sa.select(System.name).where(System.id.in_(systems)).order_by(System.id)
    known = session.scalars(statement).first()

    statement = (sa.select(sa.func.count(Deposit.id))
                 .where(Deposit.system_id.in_(systems), Deposit.deleted_time.is_(None)))
    count = session.scalar(statement)

    name = _e(entry.name) if entry.name else f'<span class="dim">{_e(known)}</span>'
    spots = '<span class="dim">none yet</span>'
    if count:
        link = '/deposits?' + urllib.parse.urlencode({'q': known})
        spots = f'<a href="{_e(link)}">{_plural(count, "deposit")}</a>'

    return (f'<tr><td>{name}</td><td class="mono">{_e(entry.address)}</td><td>{spots}</td>'
            f'<td class="mono">{_e(_when(entry.added_time))}</td>'
            f'<td><details class="del"><summary>Remove...</summary>'
            f'<form method="post" action="/blacklist/{entry.id}/remove">'
            f'<p>Every player gets its deposits ({count}) with their next download.</p>'
            f'<button class="danger">Remove and share</button></form></details></td></tr>')


def _blacklist_page(name='', address='', error=''):
    """The list and the form on top of it, filled with `name` and `address` after an `error`."""
    Blacklist = deposits_orm.Blacklist
    statement = sa.select(Blacklist).order_by(sa.func.lower(Blacklist.name), Blacklist.address)

    with deposits_orm.SessionFactory() as session:
        rows = ''.join(_blacklist_row(session, entry) for entry in session.scalars(statement))

    table = '<p class="dim" style="padding:12px 16px">No system on the list.</p>'
    if rows:
        table = ('<div class="scroll" style="padding:8px 16px"><table><tr><th>System</th>'
                 '<th>System address</th><th>Hidden</th><th>Added</th><th></th></tr>'
                 f'{rows}</table></div>')
    problem = f'<p class="bad">{_e(error)}</p>' if error else ''

    return _page('Blacklist', f"""
<form method="post" action="/blacklist" class="acts">
<label for="name" class="dim">System name</label>
<input id="name" name="name" maxlength="{MAX_NAME}" value="{_e(name)}">
<label for="address" class="dim">and/or system address</label>
<input id="address" name="address" inputmode="numeric" maxlength="19" value="{_e(address)}">
<button class="primary">Add</button></form>{problem}
<p class="dim">No player gets deposits in these systems; uploads are kept, for admins only. Who
already downloaded one keeps it.</p><div class="panel">{table}</div>""", '/blacklist')


@app.get('/blacklist')
def blacklist():
    # The blacklist hides finds from the whole team: only the main login may see and change it
    # (2026-12-17, asked by the operator) - a commander with role admin does not.
    if not _is_main():
        return _not_allowed(_admin.get(None))

    return _blacklist_page()


@app.post('/blacklist')
async def blacklist_add(request: fastapi.Request):
    if not _is_main():
        return _not_allowed(_admin.get(None))

    name = request.state.form.get('name', '')
    address = request.state.form.get('address', '')
    name, address = name.strip(), address.strip()
    Blacklist = deposits_orm.Blacklist

    if not name and not address:
        return _blacklist_page(error='Enter a system name, a system address, or both.')

    if name and not _name_ok(name):
        error = f'System name: 1 to {MAX_NAME} characters, no control characters.'
        return _blacklist_page(name[:MAX_NAME], address, error)

    digits = address.isascii() and address.isdigit()
    if address and not (digits and len(address) <= 19 and int(address) <= MAX_ADDRESS):
        return _blacklist_page(name, address, 'System address: the number from the journal.')

    number = int(address) if address else None
    statement = sa.select(Blacklist.id).where(
        sa.func.lower(Blacklist.name).is_not_distinct_from(sa.func.lower(name or None)),
        Blacklist.address.is_not_distinct_from(number))

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        if session.scalars(statement).first() is not None:
            return _blacklist_page(name, address, 'Already on the list.')

        session.add(Blacklist(name=name or None, address=number, added_time=_now()))
        session.commit()

    _log(f'blacklist: {name!r}, address {number} added')

    return _back('/blacklist')


@app.post('/blacklist/{entry_id}/remove')
def blacklist_remove(entry_id: int):
    """Off the list; deposits no other entry hides get a new rev each: the team downloads them."""
    if not _is_main():
        return _not_allowed(_admin.get(None))

    Deposit = deposits_orm.Deposit

    with deposits_util.WRITE_LOCK, deposits_orm.SessionFactory() as session:
        entry = session.get(deposits_orm.Blacklist, entry_id)
        if entry is None:
            return _back('/blacklist')

        before = deposits_util.blacklisted_systems(session)
        session.delete(entry)
        session.flush()
        shared = before - deposits_util.blacklisted_systems(session)

        # Deleted ones first, as dedupe: the plugin's bookmark follows the last one it gets.
        statement = (sa.select(Deposit).where(Deposit.system_id.in_(shared))
                     .order_by(Deposit.deleted_time.is_(None), Deposit.id))
        rows = session.scalars(statement).all()
        for rev, deposit in enumerate(rows, deposits_util.next_rev(session)):
            deposit.rev = rev
        session.commit()

    _log(f'blacklist: {entry.name!r}, address {entry.address} removed, '
         f'{len(rows)} deposits shared again')

    return _back('/blacklist')


include_discord()
