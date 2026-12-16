"""Die Bilder der Discord-Anleitung (docs/DISCORD.md) aus einem Scratch-Server rendern.

    .venv/Scripts/python.exe e2e/make_discord_images.py

Startet diesen Server auf freien Ports mit eigener DB und eigener .env in
e2e/out/make_discord_images/, traegt erfundene Discord-Einstellungen, eine Rollen-Zuordnung und zwei
Webhooks ein (kein echter Discord-Zugriff: der Bot-Token ist erfunden, "Test connection" wird nicht
gedrueckt) und rendert die Seiten mit dem kopflosen Microsoft Edge.

Die .env, die DB und server.pid des echten Servers werden nicht gelesen und nicht geschrieben.
Die pngs danach ansehen, bevor sie committet werden.
"""
import http.cookiejar
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
OUT = os.path.join(HERE, "out", "make_discord_images")
VPY = os.path.join(REPO, ".venv", "Scripts", "python.exe")
EDGE = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_TRIES = 4
PASSWORD = "docs-images-Password-1"

# Erfundene, aber plausible Werte: Zahlen wie bei Discord, keine echten Kennungen.
ACCOUNT_NAME = "CMDR Kessa Voight"      # der Commander, der im Profil-Bild zu sehen ist
CLIENT_ID = "1348257690123456789"
GUILD_ID = "1204873120456789123"
ROLE_LEADER = "1204873400000000001"
ROLE_MEMBER = "1204873400000000002"
CLIENT_SECRET = "docsExampleSecretNotReal0aBcDeFgHiJkLmNoP"
BOT_TOKEN = "docsExampleBotTokenNotReal.Mf3Qk7-Lp0Zr8Xy2Vb6Nc4Td"
REDIRECT = "http://127.0.0.1:9001/discord/callback"
WEBHOOK_TEAM = "https://discord.com/api/webhooks/1204873999999999999/docsExampleTokenTeam"
WEBHOOK_GROUP = "https://discord.com/api/webhooks/1204873888888888888/docsExampleTokenGroup"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    """Eine Sitzung mit eigenem Cookie-Speicher: die Admin-UI dieser Version arbeitet mit einer
    angemeldeten Sitzung (`rs_admin`), nicht mehr mit Basic-Auth."""

    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, path, form=None):
        data = None
        head = {"Origin": self.base, "Sec-Fetch-Site": "same-origin"}
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            head["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(self.base + path, data=data, headers=head)
        with self.opener.open(request, timeout=20) as answer:
            return answer.read().decode()


EDGE_FLAGS = ("--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
              "--no-default-browser-check", "--disable-extensions",
              "--disable-background-networking", "--disable-sync")


def edge_png(html_path, png, height, width=1440):
    """`html_path` mit kopflosem Edge nach `png`, `width` x `height`. 0, wenn kein Bild entstand.

    Edge 140+ schreibt beim ersten Start mit neuem `--user-data-dir` still kein Bild; darum
    mehrfach versuchen."""
    if os.path.exists(png):
        os.remove(png)
    profile = os.path.join(OUT, "edge-profile")
    for attempt in range(EDGE_TRIES):
        subprocess.run([EDGE, *EDGE_FLAGS, f"--user-data-dir={profile}",
                        f"--window-size={width},{height}", f"--screenshot={png}",
                        pathlib.Path(html_path).as_uri()], capture_output=True, timeout=120)
        if os.path.exists(png):
            return os.path.getsize(png)
        if attempt + 1 < EDGE_TRIES:
            time.sleep(2)
    return 0


def render(ui, path, name, height=1000, opened=0):
    """Admin-Seite `path` nach docs/<name>.png; die ersten `opened` <details> aufgeklappt."""
    page = ui.call(path)
    page = page.replace('<details class="sys">', '<details class="sys" open>', opened)
    page = page.replace("<details>", "<details open>", opened)
    html_path = os.path.join(OUT, f"{name}.html")
    pathlib.Path(html_path).write_text(page, encoding="utf-8")
    png = os.path.join(REPO, "docs", f"{name}.png")
    print(png if edge_png(html_path, png, height) else f"FAILED {png}")


def add_account(name, password):
    """Ein Konto in der Scratch-DB, mit diesem Namen als seinem Commander-Namen.

    Derselbe Weg, den "New account" geht, nur ohne die Anzeige des Zufallspassworts: Konto mit
    Argon2id-Hash, Rolle `user` fuer den Commander. Nur fuer diese erfundene DB."""
    sys.path.insert(0, REPO)
    os.environ.setdefault("DEPOSITS_DB", os.path.join(OUT, "docs.db"))
    import datetime
    import sqlalchemy as sa
    import deposits_auth
    import deposits_orm
    import deposits_util

    with deposits_orm.SessionFactory() as session:
        account = deposits_orm.Account(name=name, created_time=datetime.datetime.now(),
                                       password_hash=deposits_auth.hash_password(password),
                                       approved_time=datetime.datetime.now())
        session.add(account)
        session.flush()
        commander = session.scalar(sa.select(deposits_orm.Commander)
                                   .where(deposits_orm.Commander.name == ACCOUNT_NAME,
                                          deposits_orm.Commander.deleted_time.is_(None)))
        commander.account_id, commander.is_main = account.id, False
        session.commit()

        return account.id


def render_tie_page(admin, png_name, height=760):
    """Die Seite, die nach dem Discord-Rueckweg kommt: "Discord has confirmed who you are", dann
    das eigene Passwort.

    Der Weg ueber Discord selbst braucht eine echte Anwendung. Darum hier der Code des Servers
    fuer diesen Schritt: dieselbe Seite, dasselbe Ticket-Cookie wie in /me/discord/done - nur
    ohne den Aufruf bei Discord."""
    import deposits_discord_ui

    browser = Browser(admin)
    browser.call("/login", {"name": ACCOUNT_NAME, "password": PASSWORD})
    if "rs_admin" not in [c.name for c in browser.jar]:
        raise SystemExit(f"login as {ACCOUNT_NAME} failed")

    sys.path.insert(0, REPO)
    import starlette.responses
    import deposits_discord

    response = deposits_discord.ticket_cookie(starlette.responses.Response(),
                                             "1204873120456789123", "kessa.voight",
                                             [ROLE_LEADER])
    value = response.headers["set-cookie"].split(";")[0].split("=", 1)[1]

    browser.jar.set_cookie(http.cookiejar.Cookie(
        0, deposits_discord.TICKET_COOKIE, value, None, False, "127.0.0.1", False, False,
        "/", True, False, None, False, None, None, {}))

    # Der letzte Schritt des Ties ist ein POST mit dem eigenen Passwort; die Seite, die er
    # zurueckgibt, ist die des Bildes. Ein falsches Passwort wuerde nur denselben Schritt mit
    # einer Fehlermeldung zeigen, darum hier das richtige.
    page = browser.call("/me/discord/done", {"password": PASSWORD})
    html_path = os.path.join(OUT, f"{png_name}.html")
    pathlib.Path(html_path).write_text(page, encoding="utf-8")
    png = os.path.join(REPO, "docs", f"{png_name}.png")
    print(png if edge_png(html_path, png, height) else f"FAILED {png}")


def render_as(admin, name, password, path, png_name, height=760):
    """Eine Seite als dieser Commander rendern (eigene Sitzung), nach docs/<png_name>.png."""
    browser = Browser(admin)
    browser.call("/login", {"name": name, "password": password})
    if "rs_admin" not in [c.name for c in browser.jar]:
        raise SystemExit(f"login as {name} failed")
    render(browser, path, png_name, height=height)


def main():
    os.makedirs(os.path.join(REPO, "docs"), exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    port, admin_port = free_port(), free_port()
    env_file = os.path.join(OUT, "docs.env")
    pathlib.Path(env_file).write_text(f"ADMIN_PASSWORD={PASSWORD}\nADMIN_PORT={admin_port}\n"
                                      f"PORT={port}\n", encoding="utf-8")
    for suffix in ("", "-wal", "-shm"):
        pathlib.Path(os.path.join(OUT, "docs.db") + suffix).unlink(missing_ok=True)
    env = {**os.environ, "DEPOSITS_ENV": env_file,
           "DEPOSITS_DB": os.path.join(OUT, "docs.db"),
           "PID_FILE": os.path.join(OUT, "server.pid"),
           "TEAMSERVER_RELEASES": "http://127.0.0.1:9"}
    log = open(os.path.join(OUT, "server.log"), "w", encoding="utf-8")
    server = subprocess.Popen([VPY, "-m", "uvicorn", "deposits_server:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=REPO, env=env, stdout=log,
                              stderr=subprocess.STDOUT)
    admin = f"http://127.0.0.1:{admin_port}"
    try:
        # Die Admin-UI startet erst im lifespan der App; bis sie ihren Port haelt, dauert es.
        ui = Browser(admin)
        for _ in range(240):
            try:
                ui.call("/login")
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit("admin UI did not come up, see e2e/out/make_discord_images/server.log")

        ui.call("/login", {"password": PASSWORD})
        if "rs_admin" not in [c.name for c in ui.jar]:
            raise SystemExit("the login did not set a session cookie")

        # Ein Commander, damit eine Gruppe einen Besitzer hat.
        ui.call("/commanders", {"name": ACCOUNT_NAME, "trial": ""})
        # Eine Gruppe, damit die Auswahl "ganze Gruppe" auf der Seite etwas zeigt.
        ui.call("/groups", {"name": "GPLS Archer Crew", "owner": ACCOUNT_NAME,
                            "description": "the crew's own group"})
        # Die Einstellungen: Discord-Login an, Rollen, Redirect.
        ui.call("/discord", {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                             "guild_id": GUILD_ID, "role_ids": f"{ROLE_LEADER}, {ROLE_MEMBER}",
                             "redirect_uri": REDIRECT, "bot_token": BOT_TOKEN})
        # Zwei Webhooks: das ganze Team und die Gruppe.
        ui.call("/discord/webhooks", {"group_id": "team", "url": WEBHOOK_TEAM,
                                      "label": "Team news", "on_new": "1",
                                      "on_depleted": "1", "on_member": "1", "on_digest": "1"})
        ui.call("/discord/webhooks", {"group_id": "1", "url": WEBHOOK_GROUP,
                                      "label": "Squadron channel", "on_new": "1"})
        # Eine Rollen-Zuordnung (Gruppe + Serverrolle).
        ui.call("/discord/roles", {"role_id": ROLE_LEADER, "role_name": "Crew Leader",
                                   "group_id": "1", "group_role": "admin",
                                   "server_role": "admin"})

        # Fuer das Profil-Bild: ein Konto mit Commander-Namen. Konto 0 ist der Haupt-Login und
        # nimmt keinen Namen an; "New account" scheitert am Namen, weil der Commander schon da
        # ist. Darum direkt in der Scratch-DB: das Konto, der Name daran, ein bekanntes Passwort.
        account_id = add_account(ACCOUNT_NAME, PASSWORD)

        render_tie_page(admin, "discord-linked", height=420)
        render(ui, "/discord", "discord-settings", height=1960)
        render(ui, "/login", "discord-login", height=780)
        render_as(admin, ACCOUNT_NAME, PASSWORD, "/me/discord", "discord-profile", height=460)
    finally:
        server.terminate()
        server.wait(10)
        log.close()


if __name__ == "__main__":
    sys.exit(main())
