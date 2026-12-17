# Discord: what a new team server has to do

This page is for whoever sets up a **new** RhinoSpotter team server and wants the Discord part of
it: logging in with Discord, roles deciding groups and server roles, webhooks into channels, and
the daily summary. It is all optional - without it the server runs on passwords and invitation
codes alone.

Written for the browser version of Discord (the phone app names things differently). Budget 15 to
20 minutes. You need to be the **owner** of the Discord server, or at least to have *Manage
Server* there.

The pictures show a scratch server with made-up values: the IDs and the two secrets in them are
examples, not a working configuration.

---

## 0. What you end up with

| Value | What it is for | Where it comes from |
|---|---|---|
| **Client ID** | which application is asking | Developer portal → General Information → *Application ID* |
| **Client Secret** | the application proving itself (a secret) | Developer portal → OAuth2 |
| **Redirect URL** | where Discord sends the browser back to | Developer portal → OAuth2 → *Redirects* |
| **Guild ID** | whose membership and roles are checked | Discord → right-click the server → *Copy Server ID* |
| **Role IDs** | who may log in at all | Discord → Server Settings → Roles → right-click → *Copy Role ID* |
| **Bot token** (optional) | only "Test connection": asking Discord about the guild from the admin page | Developer portal → Bot → *Reset Token* |

The two secrets never go into an e-mail, a chat or a git repository: they go into the
`/discord` page of the admin UI, which stores them encrypted in the database and shows only their
last four characters.

**What the login needs, and what it does not.** The login, the roles and the role sync need the
**application** (client ID, client secret), the **guild ID** and the **role IDs** - nothing else.
No bot token, no bot in the server, no channel. A bot token is optional and only makes *Test
connection* able to list the guild's roles; without it that button checks the settings instead
(2.0.66).

---

## 1. Make the application

1. Open <https://discord.com/developers/applications> and sign in with the Discord account that
   owns the server.
2. **New Application** (top right), give it a name such as `RhinoSpotter`, accept the terms →
   **Create**.
3. On **General Information** copy the **Application ID** - that is the client ID. Optionally
   upload an *App Icon*: that picture is what a commander sees on the consent screen.

## 2. Get the client secret

1. Left: **OAuth2** → **Client Secret** → **Reset Secret** → **Yes, do it**.
2. Copy the secret **now** (password manager or clipboard): it is shown once. Lost it? *Reset
   Secret* again and put the new one on the `/discord` page.

## 3. Enter the redirect URL

Still on **OAuth2**, section **Redirects** → **Add Redirect**, exactly:

```
http://127.0.0.1:9001/discord/callback
```

Reached through a domain (for example `https://rhino.example.net`)? Add a second line:

```
https://rhino.example.net/discord/callback
```

The address must match **character for character** (http/https, port, no slash at the end); a
wrong one is the most common failure (`invalid redirect_uri`). Several lines are allowed - one per
address the server is opened under. Press **Save Changes**.

## 4. The bot (optional)

**You do not need a bot.** The login reads the member's own Discord roles (scope
`guilds.members.read`), and the role sync writes into *this* server's groups and roles - it never
writes a Discord role. That is why no bot has to be invited, and no bot token has to be stored.

A bot is only useful for one thing: *Test connection* on `/discord`, which asks Discord for the
guild's name and its roles. If you want that:

1. Left: **Bot**. **Reset Token** → **Yes, do it**, copy the token.
2. **Privileged Gateway Intents**: switch nothing on. It only reads membership and roles.
3. Left: **OAuth2** → **URL Generator**: scope `bot`, bot permission **View Channels**. Open the
   generated URL, pick your server, **Authorize**.

The bot then appears in the member list. It reads nothing anyone writes: no message content, no
presence. Its token can be removed again on `/discord` (*Remove the stored bot token*) without
switching anything off.

## 5. Find the guild ID and the role IDs

1. Discord → **User Settings → Advanced → Developer Mode** on.
2. **Guild ID**: right-click your server (the badge top left) → *Copy Server ID* - a long number.
3. **Role IDs**: **Server Settings → Roles** → right-click a role → *Copy Role ID*. Do it for every
   role that may log in (for example `Crew Leader`, `Crew Member`). Roles that must not log in
   (guests, bots) are simply left out.

   You do **not** need admin rights on the Discord server for this: *Server Settings → Roles* is
   open to every member (it only lists the roles there), and *Copy Role ID* is available with
   Developer Mode on. If a role list is hidden from you, ask the owner for the IDs - it is only
   numbers, no secret.

   **Never type `@Role` into a Discord channel to get an ID.** That pings everyone who has the
   role - one team server's admin was thrown out of his own server for it. Use *Copy Role ID*, or
   copy the ID from *Test connection* (step 6.4).

## 6. Fill in the `/discord` page

![The Discord page with all settings filled in: client ID, guild, allowed roles, redirect URL, bot token, a role line and two webhooks](discord-settings.png)

1. Open `http://127.0.0.1:9001` and log in as `--` (the admin login, `ADMIN_PASSWORD` in `.env`).
2. Open **Discord** (only the main admin sees the page).
3. Enter: **client ID**, **client secret**, **redirect URL** (`http://127.0.0.1:9001/discord/callback`
   or your domain's), **guild ID**, **bot token**, and the **allowed role IDs** (numbers, comma
   separated). *Save*.
4. **Test connection**: with a bot token, the server asks Discord for the guild's name and its
   roles and shows them - your server with its roles there means the settings are right. Without a
   bot token the button checks the settings instead and says what is still missing; that is enough
   for the login.
   - `401 Unauthorized` → the bot token is wrong or was reset. Copy it again from *Bot → Reset
     Token*, and without a `Bot ` in front.
   - `403 Forbidden` → the bot is not on the server yet. Use the invite URL from step 4.
   - `Unknown Guild` → the guild ID is wrong.
5. The **Log in with Discord** button appears on `/login` as soon as client ID, client secret,
   guild ID and at least one role ID are stored. Nothing else has to be switched on; password login
   keeps working beside it, so an account may have both.

   ![The login page with the "Log in with Discord" button under the password form](discord-login.png)

**Running behind a domain or a proxy?** Put the address you actually open in the browser into
**redirect URL** - it has to be one of the lines from step 3, unchanged.

## 7. Roles decide groups (optional)

On the same page, **What a Discord role does here**: one line per Discord role with

- the **role ID** (copy it from *Test connection*, it also shows the names),
- optionally a **group** the member joins, and the **role inside that group**
  (`member`, `admin`, `owner`),
- optionally a **server role** the member's commander name gets (`user`, `admin`).

What the sync does at every Discord login: it **gives** what the mapping says and **takes nothing
away**. A role an admin gave by hand stays until someone changes it. A role without a line here
does nothing - and a role that is not in the allowed list cannot log in at all.

A group **owner or admin** keeps its group's Discord webhooks itself on `/groups/webhooks` (in a
commander's menu). The whole team server's webhooks stay with the admin on `/discord`.

## 8. Webhooks: news into a channel

1. In Discord: **Channel → Edit Channel → Integrations → Webhooks → New Webhook** → *Copy Webhook
   URL*. The URL is a secret: whoever has it can post into that channel.
2. On `/discord`, section **Webhooks**: pick **Whole team server** or a group, paste the URL,
   optionally a name for the page, and tick what it should send:
   - **a new find** - a member's new deposit (a *private* one never reaches the team channel),
   - **a find is depleted**,
   - **a new member**,
   - **the daily summary** - at the time set below.
3. **Add this webhook**, then **Send a test message**: it should appear in the channel.
4. The table shows **server and channel** of each webhook, read once from Discord, so webhooks of
   several Discord servers are easy to tell apart. Discord gives the channel there as an ID
   (`#1582429441043468358`); the guild's name comes through the bot token.

Each webhook has its own switches, and a webhook is only a URL - several channels, in one Discord
server or in several, are all fine. On top of that, the whole **webhook messages** and the
**daily summary** have a switch of their own on `/discord` (2.0.66). They work while the Discord
login is off: a webhook is a plain POST to its URL, no bot and no app needed. One rule of the house: **every new find starts private**
(`sharing_default = 'private'` for a new commander name), so it reaches only its owner until it is
shared on purpose. The team webhook therefore hears nothing of a bookmark that is still private.

## 9. The daily summary

On `/discord`, **Time of the daily summary** (`HH:MM`, **18:00 unless changed**). The time is the
server's local time, Europe/Berlin at a fixed UTC+1 (no daylight saving). The summary lists the
day's finds that are not private, at most 25 lines; a day with no finds sends nothing, and a day
the server was off is not made up later.

## 10. What a commander sees

1. On `/login`, **Log in with Discord** (scopes `identify` and `guilds.members.read`; the second
   one is what lets the server read the member's roles in *your* guild, nothing else). Discord asks
   for consent **once** - after that the browser goes straight back. (`/discord/login?consent=1`
   asks again; that is needed only after a scope was added.)
2. The server checks: member of the guild? one of the allowed roles? Not on the server, or no
   allowed role → a page saying so.
3. First time: the member is asked whether it was on this team server before. *Yes* → it types the
   **commander name and password of that account**, and the Discord login is tied to it. *No* → a
   new account, which - with `REGISTRATION_MODE=invite` - needs an invitation code and waits for an
   admin's approval.
4. Later logins are one click. Consent can be withdrawn any time in Discord under **User Settings →
   Authorized Apps**; the server notices at the next login.

A commander ties a Discord login to an existing account itself, on **My profile → Discord login**
(`/me/discord`). That works even while the Discord login is switched off on `/discord` - it needs
the application, the guild and the role IDs, not the main switch. Password and name keep working
beside it:

![The profile page's Discord login: no Discord login tied to this account yet, and the button to tie one](discord-profile.png)

After the tie, the same page shows the Discord user and the way to take it off again:

![The same page with a Discord login tied: the Discord user ID and "Take the Discord login off"](discord-linked.png)

## 11. If something does not work

| What you see | What it is |
|---|---|
| No **Log in with Discord** button on `/login` | client ID, client secret, guild ID or the role IDs are missing on `/discord`; the page says which |
| `invalid redirect_uri` from Discord | the redirect URL on `/discord` is not one of the lines in step 3, character for character |
| `401 Unauthorized` on *Test connection* | the bot token is wrong or was reset |
| `403 Forbidden` on *Test connection* | the bot is not on the server, or lacks *View Channels* |
| *Not on the team server* after the login | the Discord user is not in the guild |
| *No access* after the login | the member has none of the allowed role IDs |
| A webhook stays quiet | its switches are off, or the find is still private; *Send a test message* proves the URL |
| `not looked up` in the webhook table | Discord could not be asked (no bot token, or the webhook was deleted in Discord) |

## Switching the whole integration off

The main admin finds the switch at the top of the Discord page. Off means: no Discord login and no
role sync. Nothing is deleted - the settings, the role lines and the webhooks stay, and switching
it on again brings them back as they were. The side bar shows `Discord (off)` meanwhile, so the way
back stays visible.

**Webhook messages and the daily summary keep going** unless their own switch is off (2.0.66): both
are plain POSTs to a URL and need neither the login nor a bot. A server that only wants to announce
finds into a channel therefore needs no Discord application at all - just a webhook URL and the two
switches.

---

The technical side - endpoints, scopes, tables - is in [code.md](code.md#deposits_discord--deposits_discord_ui).
