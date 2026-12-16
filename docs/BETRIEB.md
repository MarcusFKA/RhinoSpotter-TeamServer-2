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
| `9001` (`ADMIN_HOST`, `ADMIN_PORT`) | Admin-Oberfläche | die Admins im Team |

**Wichtig:** RhinoSpotter sendet nur an `https://`-Adressen (einfaches `http://` nur an
localhost). Uvicorn selbst spricht nur http. Ein `https://` direkt auf Port 9000 ergibt
`WARNING: Invalid HTTP request received.` im Log. Also **muss** ein https-Proxy davor.

### Warum die Admin-Seite hier ins Internet gehört

Beim Original-Server ist die Admin-Seite nur für einen gedacht – deshalb der Rat zum SSH-Tunnel.
**Bei diesem Fork nicht:** Freigaben, Gruppen, Anträge, Commander und Webhooks werden von den
Admins im Team erledigt, und die sitzen an verschiedenen Rechnern. Die Seite muss also erreichbar
sein – aber nur über **https und mit Zwei-Schritt-Login**.

Zwei Adressen, zwei Regeln:

| | Upload-API (Port 9000) | Admin-Seite (Port 9001) |
|---|---|---|
| wer | alle Commander | das Team (Admins, Commander-Logins) |
| Adresse | `https://deposits.example.org/submit` | eigener Name, z. B. `https://admin.example.org` |
| `ADMIN_PROXY` | – | **Pflicht**, sonst verweigert der Server jeden Proxy-Zugriff |
| `ADMIN_TOTP` | – | **Pflicht**, sonst bleibt die Admin-Seite aus |

Der Server prüft das selbst: Kommt ein Request mit `X-Forwarded-For`, aber `ADMIN_PROXY` ist leer,
antwortet er mit `Came through a proxy: set ADMIN_PROXY in .env`. Ist `ADMIN_PROXY` gesetzt, muss
`X-Forwarded-For` mitkommen und der Weg https sein, sonst `Only over https.` bzw. `The proxy does
not send X-Forwarded-For`.

**Der Proxy muss drei Header setzen:** `Host`, `X-Forwarded-For` (Besucheradresse, nicht die des
Proxys) und `X-Forwarded-Proto` (`https`). Ohne sie hält der Server alle Besucher für „auf der
Maschine selbst" und alle teilen sich das Limit von 10 Fehlversuchen.

**WebSocket wird nicht gebraucht**, Streaming auch nicht: Die Oberfläche ist normales HTML mit
Formularen. Jeder Proxy, der `proxy_pass` kann, reicht.

---

### Nginx (Linux)

Der übliche Weg auf einem VPS. Zertifikate mit certbot:

```
sudo apt install nginx certbot python3-certbot-nginx
sudo certbot --nginx -d deposits.example.org -d admin.example.org
```

Zwei Server-Blöcke (certbot trägt die Zertifikatspfade ein, wenn du `--nginx` benutzt).

**Upload-API** – `/etc/nginx/sites-available/deposits`:

```
server {
    listen 443 ssl http2;
    server_name deposits.example.org;

    ssl_certificate     /etc/letsencrypt/live/deposits.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/deposits.example.org/privkey.pem;

    client_max_body_size 1m;          # Uploads sind klein; 1 MB ist großzügig
    proxy_read_timeout 60s;

    location / {
        proxy_pass http://127.0.0.1:9000;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

server {
    listen 80;
    server_name deposits.example.org;
    return 301 https://$host$request_uri;
}
```

**Admin-Seite** – eigener Name, dieselbe Struktur:

```
server {
    listen 443 ssl http2;
    server_name admin.example.org;

    ssl_certificate     /etc/letsencrypt/live/admin.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/admin.example.org/privkey.pem;

    # Nur das Team: entweder so (VPN/Heimnetz) oder ohne diese Zeilen für alle
    # allow 10.0.0.0/8;
    # deny all;

    location / {
        proxy_pass http://127.0.0.1:9001;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Aktivieren, prüfen, neu laden:

```
sudo ln -s /etc/nginx/sites-available/deposits /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

---

### Apache (Linux)

Module: `sudo a2enmod ssl proxy proxy_http headers`, dann
`/etc/apache2/sites-available/deposits.conf`:

```
<VirtualHost *:443>
    ServerName deposits.example.org

    SSLEngine on
    SSLCertificateFile    /etc/letsencrypt/live/deposits.example.org/fullchain.pem
    SSLCertificateKeyFile /etc/letsencrypt/live/deposits.example.org/privkey.pem

    ProxyPreserveHost On
    RequestHeader set X-Forwarded-Proto "https"

    <Location />
        ProxyPass        http://127.0.0.1:9000/
        ProxyPassReverse http://127.0.0.1:9000/
        # Apache setzt X-Forwarded-For selbst (mod_proxy); nichts weiter nötig
    </Location>
</VirtualHost>

<VirtualHost *:80>
    ServerName deposits.example.org
    Redirect permanent / https://deposits.example.org/
</VirtualHost>
```

Für die Admin-Seite ein zweiter Block mit `ServerName admin.example.org` und Port `9001`. Wer die
Seite einschränken will:

```
    <Location />
        Require ip 10.0.0.0/8 192.168.0.0/16
    </Location>
```

`sudo a2ensite deposits && sudo apache2ctl configtest && sudo systemctl reload apache2`.

---

### Caddy (am wenigsten Arbeit)

Caddy holt die Zertifikate selbst. `/etc/caddy/Caddyfile`:

```
deposits.example.org {
    reverse_proxy 127.0.0.1:9000
}

admin.example.org {
    reverse_proxy 127.0.0.1:9001
}
```

Caddy setzt `Host`, `X-Forwarded-For` und `X-Forwarded-Proto` von sich aus richtig – nichts weiter
zu tun. Wer die Admin-Seite nur für bestimmte Netze will:

```
admin.example.org {
    @fremd not remote_ip 10.0.0.0/8 192.168.0.0/16
    respond @fremd 403

    reverse_proxy 127.0.0.1:9001
}
```

---

### Windows Server: IIS als Reverse Proxy

IIS kann das, braucht aber zwei Erweiterungen: **URL Rewrite** und **Application Request Routing
(ARR)**. Beide von Microsoft (Web Platform Installer oder einzeln als MSI), danach IIS neu starten.

1. **ARR einschalten:** IIS-Manager → Serverknoten → *Application Request Routing Cache* →
   *Server Proxy Settings* → **Enable proxy** anhaken → *Apply*. Ohne diesen Haken antwortet IIS
   mit 404.
2. **Zwei Websites** anlegen (oder eine mit Bindungen): `deposits.example.org` und
   `admin.example.org`, beide mit Zertifikat (Let's Encrypt über win-acme, oder ein eigenes).
3. **`web.config`** im Stammverzeichnis der jeweiligen Website:

   Upload-API (`deposits.example.org`):

   ```xml
   <?xml version="1.0" encoding="utf-8"?>
   <configuration>
     <system.webServer>
       <rewrite>
         <rules>
           <rule name="Upload API" stopProcessing="true">
             <match url="(.*)" />
             <action type="Rewrite" url="http://127.0.0.1:9000/{R:1}" />
             <serverVariables>
               <set name="HTTP_X_FORWARDED_PROTO" value="https" />
             </serverVariables>
           </rule>
         </rules>
       </rewrite>
       <proxy preserveHostHeader="true" reverseRewriteHostInResponseHeaders="false" />
     </system.webServer>
   </configuration>
   ```

   Admin-Seite (`admin.example.org`): dasselbe mit `http://127.0.0.1:9001/{R:1}`.

4. **Header erlauben.** IIS verbietet das Setzen von Servervariablen, bis man sie freigibt:
   IIS-Manager → Website → *URL Rewrite* → *View Server Variables* → **Add** →
   `HTTP_X_FORWARDED_PROTO` (und, falls du eigene setzt, `HTTP_X_FORWARDED_FOR`).
   `X-Forwarded-For` setzt ARR von sich aus, `Host` bleibt durch die Rewrite-Regel erhalten.

   **Alternativ ohne URL Rewrite, direkt in der `web.config`** (wenn du die Variablen lieber
   zentral erlaubst, gehört das in die `applicationHost.config`, Abschnitt
   `<rewrite><allowedServerVariables>`):

   ```xml
   <rewrite>
     <allowedServerVariables>
       <add name="HTTP_X_FORWARDED_PROTO" />
     </allowedServerVariables>
   </rewrite>
   ```

5. **Die Seite darf nicht selbst versuchen, https zu erzwingen.** Wenn du in IIS *Require SSL*
   oder eine *HTTP Redirect*-Regel auf der Backend-Website setzt, entsteht eine Schleife – IIS
   fragt den Backend-Server nach http und bekommt eine Weiterleitung auf https zurück. Nur die
   vordere Website bekommt https, die Regel `http://127.0.0.1:9001` bleibt http.
6. **`ADMIN_PROXY` in `.env`:** IIS läuft auf derselben Maschine, der Server sieht also
   `127.0.0.1`. Mit einer Firewall dazwischen entsprechend deren Adresse.
7. **Weiterleitungen nach draußen durchlassen** – der Schritt, den man am ehesten vergisst, siehe
   unten.

**Der Haken, der den Discord-Login bricht (und jeden anderen Weg nach draußen)**

ARR schreibt von Haus aus **jeden `Location`-Header in der Antwort** auf den eigenen Hostnamen um:
aus `https://discord.com/oauth2/authorize?…` wird `https://admin.example.org/oauth2/authorize?…`.
Der Browser folgt dieser Adresse, landet in der Rewrite-Regel, ist dort nicht eingeloggt – und der
Server schickt ihn auf `/login`. Es sieht aus, als wäre der Login kaputt, dabei war der Browser
nie bei Discord.

Zwei Stellen, **beide** müssen stimmen:

1. **IIS-Manager → Serverknoten → *Application Request Routing Cache* → *Server Proxy Settings* →
   „Reverse rewrite host in response headers" → Haken weg → *Apply*.**
2. Die Zeile `<proxy … reverseRewriteHostInResponseHeaders="false" />` aus der `web.config` oben.

Prüfen: F12 → Netzwerk → `/discord/login` → *Antwort-Header*. Dort muss
`location: https://discord.com/oauth2/authorize?…` stehen. Steht dort der eigene Hostname, ist
der Haken noch drin.

**Warum das erst spät auffällt:** Interne Weiterleitungen (`303 → /login`) zeigen auf denselben
Host und funktionieren auch mit dem Haken. Nur der Discord-Login führt zu einem fremden Host –
deshalb ist er der erste, der bricht.

**Zwei Fallstricke unter IIS:**

- **Der Weg zum Backend muss http sein dürfen.** Der Server prüft `X-Forwarded-Proto`, nicht das
  eigene Schema; die Rewrite-Regel auf `http://127.0.0.1:…` ist also richtig.
- **Kein `ARR`-Caching** für die Admin-Seite einschalten – sonst liefert IIS eine veraltete
  Login-Seite aus. *Application Request Routing Cache* → *Cache configuration* → Disk cache off.

**Was unter IIS anders ist als unter nginx:**

- **Der Dienst läuft als eigener Windows-Benutzer** (über nssm). Die Rewrite-Regel verbindet nur
  zu `127.0.0.1` – der Server muss also auf `127.0.0.1:9001` lauschen, nicht auf einer
  LAN-Adresse. `ADMIN_HOST=127.0.0.1` ist dafür die richtige Einstellung.
- **`ADMIN_PROXY=127.0.0.1`** gilt auch hier: IIS läuft auf derselben Maschine.
- **Zeitlimits:** IIS bricht Anfragen nach 120 Sekunden ab (*Limits → Time-out*). Für die
  Oberfläche reicht das; für die Upload-API auch, ein Upload ist ein einzelner POST.
- **Der Server sieht IIS als `127.0.0.1`.** Ohne `X-Forwarded-For` (das ARR setzt) sähen alle
  Admins gleich aus – deshalb nach dem Aufsetzen die Prüfung unten.

---

### Prüfen, ob es wirklich sicher ist

Nach dem Aufsetzen von außen (nicht vom Server selbst) testen:

```
curl -sI https://admin.example.org/login | head -3      # 200 und HSTS/Redirect ok
curl -s  https://admin.example.org/login | grep -c 'https://'   # Formulare zeigen auf https
curl -s  http://admin.example.org/login                  # muss 301/308 auf https sein
curl -s  https://deposits.example.org/submit             # Upload-API antwortet (405/401 o. ä.)
```

Und im Server-Log prüfen, dass die **echte Besucheradresse** ankommt und nicht `127.0.0.1` für
alle: nach einem absichtlich falschen Login steht dort die Adresse des Testrechners.

**Wenn dort 127.0.0.1 steht, fehlt `X-Forwarded-For`** – dann teilen sich alle Besucher das Limit
von 10 Fehlversuchen, und die Admin-Seite hält jeden für „auf der Maschine selbst".

### Was der SSH-Tunnel noch wert ist

Für den Notfall und für dich allein: Er bleibt der ruhigste Weg, ohne öffentliche Login-Seite.
Er ist nur **nicht mehr der empfohlene** – das Team braucht die Seite über https.

```
ssh -L 9001:127.0.0.1:9001 benutzer@dein-server
```

### Firewall

Nur 80 und 443 offen (und 22 für SSH). **9000 und 9001 gehören nicht ins Internet** – der Proxy
erreicht sie über 127.0.0.1.

```
sudo ufw allow 22,80,443/tcp
sudo ufw enable
```

**`TEAM_URL`** in `.env` ist die Adresse, die deine Commander im Spiel eintragen, z. B.
`https://deposits.example.org/submit`. Sie steht dann mit Kopier-Knopf auf der Key-Seite.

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
