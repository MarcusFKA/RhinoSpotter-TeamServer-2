# Betrieb

Alles, was jemand braucht, der diesen Teamserver dauerhaft laufen lässt: einrichten, als Dienst
starten, erreichbar machen, sichern, aktualisieren, Fehler finden. Die Discord-Einrichtung steht
in [DISCORD.md](DISCORD.md), die Freigabe-Logik in [SHARING.md](SHARING.md).

Angaben zu Dateien und Verzeichnissen sind relativ zum Installationsordner (dort liegt
`deposits_server.py`).

---

## 1. Einrichten

**Linux (VPS, Raspberry Pi, Container)**

```
sudo apt install python3 python3-venv git
git clone https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2.git
cd RhinoSpotter-TeamServer-2
./install.sh
```

`install.sh` legt `.venv` an, installiert `requirements.txt`, schreibt `.env` aus `example.env`
und **erzeugt ein zufälliges `ADMIN_PASSWORD`**, das es am Ende anzeigt. Es legt außerdem die
Datenbank an (oder bringt sie auf den neuesten Stand) und macht `run_server.sh` ausführbar.
Läuft das Ganze über SSH, sagt es dir auch den Tunnel-Befehl für die Admin-Seite.

**Windows**

```
git clone https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2.git
cd RhinoSpotter-TeamServer-2
install.bat
```

**Nur was wirklich gebraucht wird:** Python **3.13 oder neuer** (install.sh prüft das und bricht
sonst mit einer klaren Meldung ab). Alles andere kommt in `.venv`.

**Was du danach hast**

| Datei / Ordner | Inhalt |
|---|---|
| `.env` | Einstellungen (siehe Abschnitt 8). Rechte 600, enthält das Admin-Passwort |
| `ed_deposits.db` | die Datenbank, alle Funde, Keys, Konten |
| `.venv/` | die Abhängigkeiten |
| `backups/` | Sicherungen der Datenbank, je eine Kopie |
| `logs/` | Server-Log, ein neues File je Tag |

`.env`, `ed_deposits.db`, `backups/` und `logs/` überleben jedes Update. Sie sind die Daten.

---

## 2. Als Dienst betreiben

Ohne Dienst endet der Server, sobald die Sitzung endet – auf einem VPS also praktisch sofort.
Der Server muss beim Booten von allein starten, ohne Anmeldung.

Die Admin-Seite zeigt dir unter **Control room → Service → „Set up as a service"** alles
fertige für diese Installation: den Zustand, die Unit-Datei bzw. die nssm-Schritte und die
Befehle. Sie schreibt nichts selbst (die Datei gehört root), du kopierst sie.

**Linux mit systemd**

Die Seite zeigt die Unit für deine Installation. Speichern als
`/etc/systemd/system/rhinospotter.service`, dann:

```
sudo systemctl daemon-reload
sudo systemctl enable --now rhinospotter
sudo systemctl status rhinospotter --no-pager
```

Wichtig, und in der Unit schon so eingetragen: `ExecStart` ruft **`run_server.sh`** auf, nicht
`uvicorn` direkt. Nur das Skript liest `HOST`, `PORT` und `.env` – ein Dienst, der `uvicorn`
selbst startet, ignoriert diese Einstellungen stillschweigend.

**Windows mit nssm**

Windows kann eine `.bat` nicht als Dienst starten; nssm ist der kleine Helfer dazwischen
(kostenlos, eine `.exe`). Die Seite zeigt die fünf Befehle mit deinem Pfad eingesetzt. Prüfen mit
`nssm status rhinospotter`.

**Beenden und Starten, getrennt**

```
nssm stop rhinospotter
nssm status rhinospotter     # warten, bis SERVICE_STOPPED kommt
nssm start rhinospotter
```

`nssm restart` allein ist keine gute Idee: Es gibt mit
`Unexpected status SERVICE_STOP_PENDING` auf, während der Server noch herunterfährt (er schreibt
beim Beenden noch eine Sicherung). `deposits_update.py` macht es deshalb selbst getrennt und
wartet bis zu 90 Sekunden.

---

## 3. Erreichbar machen

Zwei Türen, zwei Adressen:

| Port | Wofür | Wer |
|---|---|---|
| `9000` (`HOST`, `PORT`) | Upload-API, die RhinoSpotter im Spiel anspricht | alle Commander, muss aus dem Internet erreichbar sein |
| `9001` (`ADMIN_HOST`, `ADMIN_PORT`) | Admin-Oberfläche | nur du |

**Wichtig:** RhinoSpotter sendet nur an `https://`-Adressen (einfaches `http://` nur an
localhost). Uvicorn selbst spricht nur http. Ein `https://` direkt auf Port 9000 ergibt
`WARNING: Invalid HTTP request received.` im Log. Also **muss** ein https-Proxy davor.

### Caddy (empfohlen)

Caddy holt sich die Zertifikate selbst, sobald der Name auf deinen Server zeigt. `/etc/caddy/Caddyfile`:

```
deposits.example.org {
    reverse_proxy 127.0.0.1:9000
}
```

Das ist alles für die Upload-API. `reverse_proxy` setzt `X-Forwarded-For` und
`X-Forwarded-Proto` von sich aus richtig.

**Die Admin-Seite** kommt auf einen eigenen Namen, nie auf denselben wie die API:

```
admin.example.org {
    reverse_proxy 127.0.0.1:9001
}
```

Dann in `.env`:

```
ADMIN_PROXY=127.0.0.1
ADMIN_TOTP=<Schlüssel>
```

`ADMIN_PROXY` nennt die Adresse, von der aus **dieser** Server den Proxy sieht (`127.0.0.1`, wenn
Caddy auf derselben Maschine läuft). Steht noch ein CDN davor, kommen dessen Adressbereiche mit
Komma ohne Leerzeichen dazu – sonst zählen alle Besucher als diese eine Adresse für das Limit von
10 Fehlversuchen.

**`ADMIN_TOTP` ist Pflicht**, sobald `ADMIN_PROXY` gesetzt ist: ohne Zwei-Schritt-Login bleibt
die Admin-Seite aus. Einen Schlüssel erzeugst du mit

```
.venv/bin/python deposits_cli.py totp
```

Den Schlüssel trägst du in eine Authenticator-App ein (QR-Code unter `/me/two-step`), nicht nur
in die `.env`.

**Der Weg muss durchgehend https sein.** Ein CDN, das mit deinem Server nur http spricht, schickt
Passwort und Code ungeschützt über diesen Abschnitt.

### Ohne öffentliche Admin-Seite (oft besser)

Die Admin-Oberfläche braucht nicht ins Internet. Lass sie auf `127.0.0.1` und gehe per
SSH-Tunnel drauf, von deinem Rechner aus:

```
ssh -L 9001:127.0.0.1:9001 benutzer@dein-server
```

Fenster offen lassen, dann im Browser `http://127.0.0.1:9001/`. Das ist einfacher und sicherer
als jede öffentliche Login-Seite – kein `ADMIN_PROXY`, kein `ADMIN_TOTP` nötig.

### Firewall

Nur 80 und 443 (bzw. der Port, auf dem Caddy lauscht) dürfen offen sein, und 22 für SSH. **9000
und 9001 gehören nicht ins Internet** – Caddy erreicht sie über 127.0.0.1.

```
sudo ufw allow 22,80,443/tcp
sudo ufw enable
```

**`TEAM_URL`** in `.env` ist die Adresse, die deine Commander im Spiel eintragen, z. B.
`https://deposits.example.org/submit`. Sie steht dann mit Kopier-Knopf auf der Key-Seite, damit
niemand sie abtippen muss.

---

## 4. Erste Einrichtung in der Oberfläche

1. Admin-Seite öffnen (`/login`), Konto **`--`** und `ADMIN_PASSWORD` aus `.env`.
2. Unter **My profile** das Zwei-Schritt-Login einschalten (auch für den Haupt-Login).
3. **Commanders** → Namen anlegen. Jeder Commander bekommt einen Access-Key; der Commander
   selbst sieht ihn unter `/me`.
4. Wer über Discord hereinkommt, braucht keinen Key-Weg: siehe [DISCORD.md](DISCORD.md).
5. `TEAM_URL` setzen und den Server einmal neu starten.

---

## 5. Sichern

Der Server kopiert die Datenbank beim Start und alle 24 Stunden nach `backups/` und behält die
neuesten 14 (`BACKUP_HOURS`, `BACKUPS_KEPT` in `.env`).

**Jede Kopie enthält alle Access-Keys, Passwort-Hashes und die Authenticator-Schlüssel.
`backups/` so behandeln wie die Datenbank selbst.**

**Wiederherstellen:** Server stoppen, eine Datei aus `backups/` über `ed_deposits.db` kopieren,
Server starten.

**Von der Maschine wegbringen.** Eine tote Platte nimmt Datenbank und `backups/` zusammen mit.
Beispiel, jeden Tag um 03:30 per cron:

```
30 3 * * * cd /opt/RhinoSpotter-TeamServer-2 && .venv/bin/python deposits_cli.py backup && rsync -a backups/ backup@ziel:/sicherungen/rhinospotter/
```

Windows: Aufgabenplanung mit `.venv\Scripts\python.exe deposits_cli.py backup`, danach den Ordner
`backups\` auf ein anderes Laufwerk oder in eine Cloud kopieren.

Die Sicherung ist eine **Kopie der Datei, kein `VACUUM`**: die Datei ist damit so groß wie die
Datenbank, nicht kleiner.

---

## 6. Aktualisieren

Der Control room zeigt an, wenn eine neuere Version veröffentlicht ist (Prüfung beim Start und
alle 24 h, zusätzlich eine `WARNING` im Log). Der Server aktualisiert sich **nie selbst**.

```
./update.sh          # Linux
update.bat           # Windows
```

Das Skript lädt die neueste Veröffentlichung, **stoppt den Dienst**, sichert die Datenbank,
kopiert die neuen Dateien (`.env`, Datenbank, `backups/`, `logs/` bleiben), bringt das Schema auf
den neuen Stand und startet den Dienst wieder. Läuft der Server als Dienst, erkennt es das und
arbeitet über den Dienst statt an einem eigenen Prozess.

**Windows braucht dafür Administratorrechte** – Windows lässt nur Administratoren einen Dienst
steuern. `update.bat` fragt die Rechte beim Start selbst an, wenn ein Dienst auf den Ordner zeigt.
Ohne Rechte bricht das Update mit einer Meldung ab und ändert nichts.

**Kommt der Server nicht hoch:** `logs/server-<datum>.<n>.log` lesen. Beim Start steht dort als
erstes die Version, danach die Gründe, falls etwas fehlt (`.env`, Port belegt, DB).

Ein Release muss im Repo als **Release-Tag** veröffentlicht sein, sonst meldet das Update
„Nothing to install".

---

## 7. Wenn etwas nicht läuft

| Symptom | Ursache | Was tun |
|---|---|---|
| `[Errno 10048]` / `address already in use` | Ein anderer Prozess hält den Port | `netstat -ano \| findstr ":9000"` (Windows) bzw. `ss -lptn 'sport = :9000'` (Linux), Prozess beenden |
| Dienst `STOP_PENDING`, startet nicht | Der alte Prozess hängt noch | `nssm stop`, warten bis `SERVICE_STOPPED`, `nssm start` |
| Admin-Seite: „Not allowed" | Rolle fehlt | Rolle am Commander prüfen (`/commanders`) |
| Admin-Seite bleibt aus | `ADMIN_PASSWORD` zu kurz, oder `ADMIN_PROXY` ohne `ADMIN_TOTP` | Log lesen, es nennt den Schlüssel aus `.env` |
| „Came through a proxy: set ADMIN_PROXY" | Ein Proxy davor, aber `ADMIN_PROXY` leer | Abschnitt 3 |
| „Only over https." | Proxy spricht http | Abschnitt 3 |
| Login-Seite lädt, Anmeldung landet wieder auf `/login` | Cookie weg | Cookies löschen: `/clear-cookies` |
| Upload im Spiel: `WARNING: Invalid HTTP request` | `https://` direkt auf Uvicorn | Proxy davorschalten, Abschnitt 3 |

Die Log-Datei ist immer der erste Ort: `logs/server-<datum>.<n>.log`. Jede Zeile hat Zeitpunkt,
Stufe und Modul. Was einen Besucher betrifft, steht dort mit gekürzter Adresse.

---

## 8. Die Einstellungen in `.env`

`example.env` erklärt jede Zeile. Die, die im Betrieb zählen:

| Schlüssel | Bedeutung |
|---|---|
| `ADMIN_PASSWORD` | Admin-Login (Konto `--`), 12+ Zeichen. Leer = Admin-Seite aus |
| `ADMIN_HOST`, `ADMIN_PORT` | wo die Admin-Seite lauscht (Default `127.0.0.1:9001`) |
| `ADMIN_TOTP` | Zwei-Schritt-Login am Haupt-Login; Pflicht bei `ADMIN_PROXY` |
| `ADMIN_PROXY` | Adresse des https-Proxys, wenn die Admin-Seite im Internet steht |
| `HOST`, `PORT` | Upload-API (Default `127.0.0.1:9000`) |
| `TEAM_URL` | Adresse, die Commander im Spiel eintragen |
| `DEPOSITS_DB` | Pfad zur Datenbank (Default `ed_deposits.db` daneben) |
| `BACKUP_HOURS`, `BACKUPS_KEPT` | Sicherung alle N Stunden, N Kopien behalten |
| `LOG_DIR`, `LOG_DAYS`, `LOG_MB` | Log-Ordner, Aufbewahrung, Dateigröße |
| `PAGE` | Funde je Antwort beim Download (Default 200) |
| `TOKEN_DAYS` | Gültigkeit eines Upload-Tokens in Tagen |
| `UPDATE_CHECK_DAYS` | Abstand der Versionsprüfung |

Die **Umgebung** schlägt `.env`. Für einen zweiten Server auf derselben Maschine:
`DEPOSITS_ENV=/pfad/zur/anderen/.env`, eigener `LOG_DIR`, eigene Ports.

**`run_server.sh` liest `.env` als Shell-Skript.** Deshalb dürfen Werte nur aus Buchstaben,
Ziffern, `-` und `_` bestehen – das gilt besonders für `ADMIN_PASSWORD`. Ein Passwort mit `$`,
`!` oder Leerzeichen bricht den Start.
