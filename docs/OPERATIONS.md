# Operations

Everything someone needs to keep this team server running for good: setting it up, running it as a
service, making it reachable, backups, updates, finding faults. The Discord part is in
[DISCORD.md](DISCORD.md), the sharing rules in [SHARING.md](SHARING.md).

Paths are relative to the installation folder (where `deposits_server.py` lies).

---

## 1. Setting it up

**Linux (VPS, Raspberry Pi, container)**

```
sudo apt install python3 python3-venv git
git clone https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2.git
cd RhinoSpotter-TeamServer-2
./install.sh
```

`install.sh` makes `.venv`, installs `requirements.txt`, writes `.env` from `example.env` and
**makes a random `ADMIN_PASSWORD`**, which it prints at the end. It also creates the database (or
brings it up to date) and makes `run_server.sh` executable. Over SSH it also prints the tunnel
command for the admin page.

**Windows**

```
git clone https://github.com/MarcusFKA/RhinoSpotter-TeamServer-2.git
cd RhinoSpotter-TeamServer-2
install.bat
```

**What is really needed:** Python **3.13 or newer** (`install.sh` checks it and stops with a clear
message). Everything else comes into `.venv`.

**What you have afterwards**

| File / folder | Contents |
|---|---|
| `.env` | settings (section 8). Mode 600, holds the admin password |
| `ed_deposits.db` | the database: every find, key and account |
| `.venv/` | the dependencies |
| `backups/` | copies of the database |
| `logs/` | server log, a new file each day |

`.env`, `ed_deposits.db`, `backups/` and `logs/` survive every update. They are the data.

---

## 2. Running it as a service

Without a service the server ends when the session ends - on a VPS that is practically at once.
The server has to start at boot, without anyone logging in.

The admin page shows everything for this installation under **Control room → Service → "Set up as
a service"**: the state, the unit file or the nssm steps, and the commands. It writes nothing
itself (the file belongs to root), you copy it.

**Linux with systemd**

The page shows the unit for your installation. Save it as
`/etc/systemd/system/rhinospotter.service`, then:

```
sudo systemctl daemon-reload
sudo systemctl enable --now rhinospotter
sudo systemctl status rhinospotter --no-pager
```

Important, and already in the unit: `ExecStart` calls **`run_server.sh`**, not `uvicorn` directly.
Only that script reads `HOST`, `PORT` and `.env` - a service that starts `uvicorn` itself ignores
these settings silently.

**Windows with nssm**

Windows cannot start a `.bat` as a service; nssm is the small helper in between (free, one `.exe`).
The page shows the five commands with your path filled in. Check with `nssm status rhinospotter`.

**Stopping and starting, separately**

```
nssm stop rhinospotter
nssm status rhinospotter     # wait until SERVICE_STOPPED shows
nssm start rhinospotter
```

`nssm restart` alone is no good idea: it gives up with
`Unexpected status SERVICE_STOP_PENDING` while the server is still shutting down (it writes a
backup on the way out). `deposits_update.py` therefore does it in two steps and waits up to 90
seconds.

**`SERVICE_STOP_PENDING` is normal.** It is Windows saying "the service is still stopping" and
lasts about three minutes on a large database. Nothing is broken: wait, do not run `nssm restart`,
and do not stop it a second time.

---

## 3. Making it reachable

Two doors, two addresses:

| Port | For | Who |
|---|---|---|
| `9000` (`HOST`, `PORT`) | the upload API that RhinoSpotter in the game talks to | every commander, has to be reachable from the internet |
| `9001` (`ADMIN_HOST`, `ADMIN_PORT`) | the admin UI | the admins in the team |

**Important:** RhinoSpotter only sends to `https://` addresses (plain `http://` only to localhost).
Uvicorn itself speaks http only. An `https://` straight on port 9000 gives
`WARNING: Invalid HTTP request received.` in the log. So an https proxy **must** sit in front.

### Why the admin page belongs on the internet here

In the original server the admin page is meant for one person - hence the advice to use an SSH
tunnel. **Not in this fork:** sharing, groups, requests, commanders and webhooks are handled by the
admins of the team, and they sit at different computers. The page therefore has to be reachable -
but only over **https and with a second login step**.

Two addresses, two rules:

| | upload API (port 9000) | admin page (port 9001) |
|---|---|---|
| who | all commanders | the team (admins, commander logins) |
| address | `https://deposits.example.org/submit` | a name of its own, e.g. `https://admin.example.org` |
| `ADMIN_PROXY` | - | **required**, otherwise the server refuses every proxy request |
| `ADMIN_TOTP` | - | **required**, otherwise the admin page stays off |

The server checks this itself: a request with `X-Forwarded-For` while `ADMIN_PROXY` is empty is
answered with `Came through a proxy: set ADMIN_PROXY in .env`. With `ADMIN_PROXY` set,
`X-Forwarded-For` has to come along and the way has to be https, otherwise `Only over https.` or
`The proxy does not send X-Forwarded-For`.

**The proxy must set three headers:** `Host`, `X-Forwarded-For` (the visitor's address, not the
proxy's) and `X-Forwarded-Proto` (`https`). Without them the server takes every visitor for
"on the machine itself" and they all share the limit of 10 failed attempts.

**No WebSocket, no streaming:** the UI is plain HTML with forms. Any proxy that can `proxy_pass`
will do.

---

### Nginx (Linux)

The usual way on a VPS. Certificates with certbot:

```
sudo apt install nginx certbot python3-certbot-nginx
sudo certbot --nginx -d deposits.example.org -d admin.example.org
```

Two server blocks (certbot fills in the certificate paths when you use `--nginx`).

**Upload API** - `/etc/nginx/sites-available/deposits`:

```
server {
    listen 443 ssl http2;
    server_name deposits.example.org;

    ssl_certificate     /etc/letsencrypt/live/deposits.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/deposits.example.org/privkey.pem;

    client_max_body_size 1m;          # uploads are small; 1 MB is generous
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

**Admin page** - a name of its own, same structure:

```
server {
    listen 443 ssl http2;
    server_name admin.example.org;

    ssl_certificate     /etc/letsencrypt/live/admin.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/admin.example.org/privkey.pem;

    # Only the team: either this way (VPN/home network), or without these lines for everyone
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

Enable, check, reload:

```
sudo ln -s /etc/nginx/sites-available/deposits /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

---

### Apache (Linux)

Modules: `sudo a2enmod ssl proxy proxy_http headers`, then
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
        # Apache sets X-Forwarded-For itself (mod_proxy); nothing more needed
    </Location>
</VirtualHost>

<VirtualHost *:80>
    ServerName deposits.example.org
    Redirect permanent / https://deposits.example.org/
</VirtualHost>
```

For the admin page a second block with `ServerName admin.example.org` and port `9001`. To keep the
page to certain networks:

```
    <Location />
        Require ip 10.0.0.0/8 192.168.0.0/16
    </Location>
```

`sudo a2ensite deposits && sudo apache2ctl configtest && sudo systemctl reload apache2`.

---

### Caddy (least work)

Caddy fetches the certificates itself. `/etc/caddy/Caddyfile`:

```
deposits.example.org {
    reverse_proxy 127.0.0.1:9000
}

admin.example.org {
    reverse_proxy 127.0.0.1:9001
}
```

Caddy sets `Host`, `X-Forwarded-For` and `X-Forwarded-Proto` correctly by itself - nothing more to
do. To keep the admin page to certain networks:

```
admin.example.org {
    @fremd not remote_ip 10.0.0.0/8 192.168.0.0/16
    respond @fremd 403

    reverse_proxy 127.0.0.1:9001
}
```

---

### Windows Server: IIS as reverse proxy

IIS can do it, but needs two extensions: **URL Rewrite** and **Application Request Routing (ARR)**.
Both from Microsoft (Web Platform Installer or as MSI), then restart IIS.

1. **Switch ARR on:** IIS Manager → server node → *Application Request Routing Cache* → *Server
   Proxy Settings* → tick **Enable proxy** → *Apply*. Without that tick IIS answers 404.
2. **Two websites** (or one with bindings): `deposits.example.org` and `admin.example.org`, both
   with a certificate (Let's Encrypt through win-acme, or one of your own).
3. **`web.config`** in the root folder of the site:

   Upload API (`deposits.example.org`):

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

   Admin page (`admin.example.org`): the same with `http://127.0.0.1:9001/{R:1}`.

4. **Allow the header.** IIS forbids setting server variables until they are allowed: IIS Manager →
   site → *URL Rewrite* → *View Server Variables* → **Add** → `HTTP_X_FORWARDED_PROTO` (and
   `HTTP_X_FORWARDED_FOR` if you set one yourself). ARR sets `X-Forwarded-For` by itself, `Host`
   survives the rewrite rule.

   **Or without URL Rewrite, directly in `web.config`** (to allow the variables centrally, that
   belongs into `applicationHost.config`, section `<rewrite><allowedServerVariables>`):

   ```xml
   <rewrite>
     <allowedServerVariables>
       <add name="HTTP_X_FORWARDED_PROTO" />
     </allowedServerVariables>
   </rewrite>
   ```

5. **The site must not try to force https itself.** *Require SSL* or an *HTTP Redirect* rule on the
   backend site makes a loop - IIS asks the backend over http and gets a redirect to https back.
   Only the front site gets https; the rule to `http://127.0.0.1:9001` stays http.
6. **`ADMIN_PROXY` in `.env`:** IIS runs on the same machine, so the server sees `127.0.0.1`. With
   a firewall in between, its address instead.
7. **Let redirects to the outside through** - the step most easily forgotten, see below.

**The catch that breaks the Discord login (and every other way out)**

By default ARR rewrites **every `Location` header in the answer** to its own host name: what was
`https://discord.com/oauth2/authorize?…` becomes `https://admin.example.org/oauth2/authorize?…`.
The browser follows that address, lands in the rewrite rule, is not logged in there - and the
server sends it to `/login`. It looks like a broken login, while the browser was never at Discord.

Two places, **both** have to be right:

1. **IIS Manager → server node → *Application Request Routing Cache* → *Server Proxy Settings* →
   "Reverse rewrite host in response headers" → tick off → *Apply*.**
2. The line `<proxy … reverseRewriteHostInResponseHeaders="false" />` in the `web.config` above.

Check: F12 → Network → `/discord/login` → *Response headers*. There has to be
`location: https://discord.com/oauth2/authorize?…`. Your own host name there means the tick is
still in.

**Why that shows up late:** internal redirects (`303 → /login`) point at the same host and work
even with the tick. Only the Discord login leads to a foreign host - which is why it is the first
to break.

**Two more pitfalls under IIS:**

- **The way to the backend may be http.** The server checks `X-Forwarded-Proto`, not its own
  scheme; the rewrite to `http://127.0.0.1:…` is therefore right.
- **No ARR caching** for the admin page - otherwise IIS serves an old login page.
  *Application Request Routing Cache* → *Cache configuration* → disk cache off.

**What is different under IIS than under nginx:**

- **The service runs as its own Windows user** (through nssm). The rewrite rule only connects to
  `127.0.0.1` - so the server has to listen on `127.0.0.1:9001`, not on a LAN address.
  `ADMIN_HOST=127.0.0.1` is the right setting for that.
- **`ADMIN_PROXY=127.0.0.1`** applies here too: IIS runs on the same machine.
- **Time limits:** IIS drops requests after 120 seconds (*Limits → Time-out*). That is enough for
  the UI and for the upload API too, an upload is a single POST.
- **The server sees IIS as `127.0.0.1`.** Without `X-Forwarded-For` (which ARR sets) all admins
  would look alike - hence the check below after setting it up.

---

### Checking that it really is safe

Test from outside (not from the server itself):

```
curl -sI https://admin.example.org/login | head -3      # 200, HSTS/redirect fine
curl -s  https://admin.example.org/login | grep -c 'https://'   # forms point at https
curl -s  http://admin.example.org/login                  # has to be 301/308 to https
curl -s  https://deposits.example.org/submit             # upload API answers (405/401 etc.)
```

And check in the server log that the **real visitor address** arrives, not `127.0.0.1` for
everyone: after a deliberately wrong login the log shows the address of the test machine.

**If `127.0.0.1` is there, `X-Forwarded-For` is missing** - then all visitors share the limit of 10
failed attempts, and the admin page takes everyone for "on the machine itself".

### What the SSH tunnel is still worth

For the emergency and for you alone: it stays the quietest way, without a public login page. It is
just **no longer the recommended** one - the team needs the page over https.

```
ssh -L 9001:127.0.0.1:9001 user@your-server
```

### Firewall

Only 80 and 443 open (and 22 for SSH). **9000 and 9001 do not belong on the internet** - the proxy
reaches them over 127.0.0.1.

```
sudo ufw allow 22,80,443/tcp
sudo ufw enable
```

**`TEAM_URL`** in `.env` is the address your commanders enter in the game, e.g.
`https://deposits.example.org/submit`. It appears with a copy button on the page that shows a new
commander's key.

---

### The maintenance page while the server is updated

An update stops the server for a moment; while it is away IIS (or nginx) would answer with 502.
The repository ships a page for exactly that moment: `maintenance.html` with `maintenance.json`
beside it, and a marker file `maintenance.on` that switches it on.

1. **Put both files where the site is served from** - the site root of the website that faces the
   internet, next to `web.config`. The repository folder is **not** the site root under IIS (only
   the reverse proxy lives there), so copying them into the site root is a step of its own. The
   server itself does not read these files.
2. **Fill in `maintenance.json`** (the shipped one is a template):

   ```json
   {
     "reason": "The team server is being updated.",
     "started": "2026-12-17T16:00:00+01:00",
     "until": "2026-12-17T16:15:00+01:00",
     "by": "MarcusFKA"
   }
   ```

   Empty fields are simply not shown. `until` drives the "back in about N minutes" line; the page
   reloads itself every 60 seconds and is gone as soon as the server answers again. The times are
   ISO 8601 and shown in the reader's own time zone.
3. **The rules, before the proxy rule** - in the `web.config` of that site:

   ```xml
   <rule name="Maintenance" stopProcessing="true">
     <match url="^(?!maintenance\.(html|json|on)$|favicon\.(ico|svg)$|maintenance/off$).*" ignoreCase="false" />
     <conditions>
       <add input="{DOCUMENT_ROOT}\maintenance.on" matchType="IsFile" />
       <add input="{REQUEST_URI}" pattern="^/health/?$" negate="true" />
       <add input="{REQUEST_URI}" pattern="^/maintenance/off$" negate="true" />
     </conditions>
     <action type="Rewrite" url="/maintenance.html" appendQueryString="false" />
     <serverVariables>
       <set name="RESPONSE_Cache-Control" value="no-store, must-revalidate" />
     </serverVariables>
   </rule>
   ```

   No marker file = no rewrite, everything runs as usual. What each line is for, and the mistakes
   that cost an afternoon (2.0.67, tried on a live IIS):

   - **`{DOCUMENT_ROOT}\maintenance.on`** - IIS does not add the backslash itself; without it the
     rule never fires.
   - **`type="Rewrite"`, not `Redirect`** - the browser stays on the address it asked for and gets
     the page as the answer. A redirect would send the visitor to `/maintenance.html`, and that
     address then has to be served by IIS instead of the team server: under this site's setup it
     ends at the backend and answers `/login`.
   - **`matchType="IsFile"`** is checked on every request; the page is gone the moment the marker
     is. A rewrite also lets IIS look at the whole rule set again for the *next* request, which is
     why the site is normal again immediately - with a redirect the browser keeps its address.
   - **`ignoreCase="false"`** - the regex is case sensitive, otherwise `/Login` (a case-insensitive
     IIS lookup) could end up in the exclusion.
   - **`maintenance\.(html|json|on)`** stay reachable, or the rewrite would loop; the page and its
     json have to be readable.
   - **`{REQUEST_URI}` `negate="true"` for `/health`** - the health check has to stay honest while
     the server is away. IIS answers it with 502 then, which is what a monitor should see.
   - **`RESPONSE_Cache-Control: no-store` on the maintenance answer (2.0.68).** Without it IIS
     kept the maintenance page for the address it last answered with, and `/` still showed the
     maintenance page for minutes after the marker was gone - the request never reached the team
     server, so its own `no-store` could not help. With the header the browser reloads, and the
     site is back the moment the marker is. It needs the server variable to be allowed: in IIS
     Manager, *URL Rewrite -> View Server Variables -> Add* `RESPONSE_Cache-Control` (or
     `appcmd set config -section:system.webServer/rewrite/allowedServerVariables
     /+"[name='RESPONSE_Cache-Control']"`), otherwise the rule is refused with HTTP 500.52.
     `/health` is not touched: the rule's second condition keeps it out.
   - **After editing `web.config`, touch it once** (`touch web.config`, or save it in an editor):
     the running site kept the old rule set in the test on 2026-12-17 and only read the file again
     when its timestamp changed - `iisreset` was not needed.
   - **The start page (`/`) needs no rule of its own since 2.0.68.** `/` is a page of the server
     that answers without a session (the way in, the status, the newest upload); a signed-in
     visitor is sent on from there to the control room or to the deposits. So the one rule above
     covers it like every other address, and no second rule is needed: `^/?$` also matched other
     addresses on the live site (IIS tests only part of the path), `^$` alone never fired, and a
     pattern ending in `.*$` matched everything, marker or not. Do not add one.

4. **`update.bat` / `update.sh` switch it on and off themselves** (2.0.66): `deposits_update.py`
   writes `maintenance.on` before it stops the server and removes it once `/health` answers again.
   A restart that goes wrong leaves the marker in place - then the page keeps telling every
   visitor what is going on instead of a 502, and the next run of the update removes it first.

   **Where the marker goes:** the folder of the site's `maintenance.json`, which is the site root
   from step 1 - not necessarily the repository (2.0.67; before that the marker was written into
   the repository and the site never saw it). Name the folder yourself when it is somewhere else,
   in `.env` or in the service's environment. **`.env` is enough since 2.0.70:** before that the
   update read only the process environment, which a `cmd` window does not fill from `.env`, so
   the marker landed in the repository again and the site answered 502 instead of the page during
   the update (seen live on 2026-12-17 - the line was in `.env` and still ignored):

   ```
   MAINTENANCE_MARKER=C:\inetpub\rhino
   ```

   A folder or the file itself both work. The update prints the path it used
   (`Maintenance page is on (<path>)`), and the message that asks you to delete the marker names it
   too. `maintenance.on` is never overwritten by an update and never deleted by one that did not
   write it.
5. **Planned maintenance without an update - the switch in the app (2.0.73).** The main login
   has a page of its own under **Maintenance** in the side bar: a reason, optionally "back at",
   and one button. Switching it on writes `maintenance.on` and `"away": true` into
   `maintenance.json`; from then on the team server answers only `/health` (everything else 503),
   so an operating system update can stop and start the service without the health check arguing
   with it. Switching it off removes the marker and sets `"away": false`. The mode stays on until
   it is switched off - an update of the team server does **not** end it (the update only removes
   a marker it wrote itself). While it is on, the admin UI serves the page itself
   (`/maintenance.html`, `/maintenance.json`, `/maintenance.on`, without a login), so the main
   login still sees what visitors see.

   `"away"` and the marker are two different things: the marker says "show the page" and is also
   set for a few seconds during an update; `"away"` says "the server is meant to be away". Only
   `"away"` makes the team server step aside.

6. **Never locked in (2.0.76).** While the mode is on, `/maintenance/off` stays open - in the
   admin UI, in the team server and in the web server's rule. Without a session it says that the
   mode is on and names both ways out: the switch (main login) and the two files by hand. That
   matters because the admin UI sits behind the same web server: without this page, switching the
   mode on would hide the page that switches it off.

7. **"new" on the Deposits page (2.0.77).** A find carries the picture `/new.gif` when it
   arrived after the account last had the page open (`account.deposits_seen`). A login counts as
   a visit only when it is older than the account's threshold (default 18 hours, set on the
   profile); a login a few hours ago means the login before it decides - otherwise nothing would
   ever look new to someone who logs in daily. The moment is read before the visit is marked, so
   the page and the count in the side bar agree. The main login is left out. The picture sits
   beside `deposits_admin.py` as `new.gif` and can be replaced without a code change.

8. **What a body carries (2.0.78).** The Spansh lookup already fetched the whole dump; since
   2.0.78 `fill()` keeps more of it: `body.volcanism`, `body.ground`, `body.locations`
   (Spansh's `$PlanetaryMiningLocation_Name;` count), `body.gravity` (g -> m/s2) and
   `body.distance`. The ground is computed by `deposits_grounds.classify()`, which must stay
   identical to `rs_core/grounds.py` in Fumlop/EDRhinoSpotter - the percentages in
   `mining_sheet.json` were measured with that rule. The sheet ships with the module (GPL-3.0,
   its origin is noted inside the file); a missing or broken one only empties the material line.
   **A body filled before 2.0.14** has a type but no ground, so its system is asked once more:
   delete the `spansh_done` setting row to have old systems re-asked, or wait for
   `GOOD_DAYS` (30).

   Since **2.0.84** the memory `spansh_done` names the bodies it covers
   (`{"<address>": {"day": "YYYY-MM-DD", "bodies": [journal ids]}}`): a body that turns up
   later in a system Spansh already answered is asked on the next run instead of waiting 30
   days. An old date-only entry counts for the bodies that already carry a type or a ground;
   the empty ones are asked at once. The body's line on the Deposits page shows the volcanism
   ("Major Silicate Vapour Geysers"; Spansh's "No volcanism" stays out).
   The **reserve level** is not in Spansh (no such field in the dump); it is asked from EDSM
   (`api-v1/system?systemName=...&showInformation=1`, field `reserve`: Low / Common / Major /
   Depleted) by the same thread, once per system - it is a property of the system, so all its
   bodies get the same text. `body.reserve` (DB 2.0.17), memory `edsm_reserve_done` (a system
   asked today is not asked again, also when EDSM has no reserve for it), the same pause on
   failure. The page shows "Common reserve" beside the volcanism.

   Since **2.0.85** the same Spansh answer also says which bodies are landable (`isLandable`):
   `fill_system()` writes every landable body of the system as a row of its own
   (`body.landable`, DB 2.0.18), so a planet nobody has mined yet is on the Deposits page with
   its type, volcanism, reserve and yield - marked "no deposit", without a table. A star, a gas
   giant or a barycentre gets no row. Systems already in the database are asked once more (the
   memory `spansh_landable_done` keeps it to one question per system); a body that arrives
   later takes the reserve level its system's other bodies carry, no second EDSM question.
   The list of bodies without a deposit is shown in the plain list only, and a commander's
   login sees a system only when one of its own names has a find there.

9. **By hand, without the app:** create `maintenance.on` (`type NUL > maintenance.on` on Windows,
   `touch maintenance.on` on Linux), edit the json, and delete the marker when you are done. Set
   `"away": true` too if the team server itself should step aside; the marker alone only shows the
   page.

**nginx and Caddy** can do the same with `if (-f maintenance.on) { return 302 /maintenance.html; }`
(or `@maintenance` with `try_files`), `location = /health` excluded.

`python e2e/maintenance_probe.py` checks the page and the rule against a copy of the two files:
redirect with the marker, `/health` free, the json fields shown, everything normal again without
the marker, and the marker of a site copy going into the site's own folder.

---

## 4. First setup in the UI

1. Open the admin page (`/login`), account **`--`** and `ADMIN_PASSWORD` from `.env`.
2. Switch the second login step on under **My profile** (for the main login too).
3. **Commanders** → create names. Every commander gets an access key, shown once; the commander
   itself finds it under `/me`.
4. Whoever comes in through Discord needs no key: see [DISCORD.md](DISCORD.md).
5. Set `TEAM_URL` and restart the server once.

---

## 5. Backups

The server copies the database at start and every 24 hours into `backups/` and keeps the newest 14
(`BACKUP_HOURS`, `BACKUPS_KEPT` in `.env`). It only copies when the newest copy is that old, so a
restart loop does not fill the folder.

**Every copy holds all access keys, password hashes and authenticator secrets. Treat `backups/`
like the database itself.**

**Restoring:** stop the server, copy a file from `backups/` over `ed_deposits.db`, start the
server.

**Getting it off the machine.** A dead disk takes the database and `backups/` with it. Example,
every day at 03:30 through cron:

```
30 3 * * * cd /opt/RhinoSpotter-TeamServer-2 && .venv/bin/python deposits_cli.py backup && rsync -a backups/ backup@target:/backups/rhinospotter/
```

Windows: Task Scheduler with `.venv\Scripts\python.exe deposits_cli.py backup`, then copy the
`backups\` folder to another disk or into a cloud.

The backup is a **copy of the file, not a `VACUUM`**: the file is as large as the database, not
smaller.

---

## 6. Updating

The control room shows when a newer version is published (checked at start and every 24 hours, plus
a `WARNING` in the log). The server **never updates itself**.

```
./update.sh          # Linux
update.bat           # Windows
```

The script downloads the newest release, **stops the service**, backs up the database, copies the
new files (`.env`, database, `backups/`, `logs/`, `maintenance.json` stay), brings the schema up to
date and starts the service again. If the server runs as a service it recognises that and works
through the service instead of a process of its own.

**Windows needs administrator rights for that** - Windows only lets administrators control a
service. `update.bat` asks for them itself at start when a service points at the folder. Without
them the update stops with a message and changes nothing.

**A release has to be published as a release tag** in the repository, otherwise the update says
"Nothing to install".

**The server does not come up:** read `logs/server-<date>.<n>.log`. The first line is the version,
then the reasons if something is missing (`.env`, port taken, db).

**The maintenance page** (section 3) covers the moment the server is away. If it stays on after an
update, `/health` never answered: read the log, then delete `maintenance.on`.

---

## 7. When something does not work

| Symptom | Cause | What to do |
|---|---|---|
| `[Errno 10048]` / `address already in use` | another process holds the port | `netstat -ano \| findstr ":9000"` (Windows) or `ss -lptn 'sport = :9000'` (Linux), end the process |
| Service `SERVICE_STOP_PENDING`, does not start | the old process is still shutting down | wait up to ~3 minutes, then `nssm stop`, wait for `SERVICE_STOPPED`, `nssm start` |
| Admin page: "Not allowed" | role missing | check the role on `/commanders` |
| Admin page stays off | `ADMIN_PASSWORD` too short, or `ADMIN_PROXY` without `ADMIN_TOTP` | read the log, it names the key from `.env` |
| "Came through a proxy: set ADMIN_PROXY" | a proxy in front, but `ADMIN_PROXY` empty | section 3 |
| "Only over https." | the proxy speaks http | section 3 |
| Login page loads, login lands on `/login` again | cookie gone | clear cookies: `/clear-cookies` |
| Discord login ends on `/login` | ARR rewrites the `Location` header | section 3, "The catch" |
| Upload in the game: `WARNING: Invalid HTTP request` | `https://` straight on Uvicorn | put a proxy in front, section 3 |
| The site shows the maintenance page and stays | `maintenance.on` left behind | read the log, delete `maintenance.on` |

The log file is always the first place: `logs/server-<date>.<n>.log`. Every line has time, level
and module. Anything about a visitor is there with a shortened address.

---

## 8. The settings in `.env`

`example.env` explains every line. The ones that matter in operation:

| Key | Meaning |
|---|---|
| `ADMIN_PASSWORD` | admin login (account `--`), 12+ characters. Empty = admin page off |
| `ADMIN_HOST`, `ADMIN_PORT` | where the admin page listens (default `127.0.0.1:9001`) |
| `ADMIN_TOTP` | second login step for the main login; required with `ADMIN_PROXY` |
| `ADMIN_PROXY` | address of the https proxy when the admin page is on the internet |
| `HOST`, `PORT` | upload API (default `127.0.0.1:9000`) |
| `TEAM_URL` | the address commanders enter in the game |
| `DEPOSITS_DB` | path to the database (default `ed_deposits.db` beside it) |
| `BACKUP_HOURS`, `BACKUPS_KEPT` | back up every N hours, keep N copies |
| `LOG_DIR`, `LOG_DAYS`, `LOG_MB` | log folder, retention, file size |
| `PAGE` | finds per answer on a download (default 200) |
| `TOKEN_DAYS` | lifetime of an upload token in days |
| `UPDATE_CHECK_DAYS` | how often the release is checked |

Upload tokens (2.0.81): one per device, at most `TOKENS_PER_COMMANDER` = 5 per name (the oldest
falls out), and a token unused for `DEVICE_IDLE_DAYS` = 60 days is not accepted any more. Both
are constants in `deposits_util.py`; a **new access key ends no device**, because the token
belongs to the machine. The commander card lists the devices with the last time they were seen,
and can rename or end one.

The **environment beats `.env`**. For a second server on the same machine:
`DEPOSITS_ENV=/path/to/other/.env`, its own `LOG_DIR`, its own ports.

**`run_server.sh` reads `.env` as a shell script.** Values may therefore only hold letters,
digits, `-` and `_` - especially `ADMIN_PASSWORD`. A password with `$`, `!` or a space breaks the
start.
