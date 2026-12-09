# Running the server

How to run, update, back up and debug the live system. Read [ARCHITECTURE.md](ARCHITECTURE.md) first.

In this guide, `$ROOT` is the folder on the home server that holds the container's three mounts. On our server it is
`/DATA/AppData/ot-live`, with:

```
$ROOT/src/    the patched Open Toontown code, otpy, astron/ (config, binary, databases)
$ROOT/web/    _play/ (the built page)  and  root/ (packs.json, manifest.json, _packs/*.zip, _ui/)
$ROOT/data/   users.json, backups/, logs/, phone_logs/
$ROOT/build/  the Dockerfile and the files it copies in (from the fork's `docker/` folder)
```

The container is called `ot-live`. On our server the Docker config folder is not readable by the normal user, so every
`docker` command is run with `DOCKER_CONFIG=/tmp/dc` (a writable empty folder). Leave that off elsewhere.

## The live server on ts1 (since 2026-12-02): read this before changing anything

Everything below was written for the old home server (the Zima). The live game now runs on **ts1** (Debian VM, `ssh ts1`, user
`admin`), and it is set up differently. The differences that matter:

| | Old (Zima) | Now (ts1) |
|---|---|---|
| **Where the game's code lives** | `$ROOT/src` is mounted into the container, so copying a file there and restarting changed the server | **Inside the image.** Only data folders are mounted (`src/estate_data`, `src/data`, `src/resources`, `src/astron/databases`, `ot/src/config`, `data`, `web`). Copying code into `/opt/ot-live/src/toontown` (etc.) does **nothing** |
| **Docker** | `DOCKER_CONFIG=/tmp/dc docker ...` | `sudo docker ...` (admin is not in the docker group) |
| **Root folder** | `/DATA/AppData/ot-live` | `/opt/ot-live` (web in `/opt/ot-live/web`, data in `/opt/ot-live/data`) |
| **Direct game connection** | `ot-direct` Caddy behind a router forward | `ot-direct` Caddy on the VM's own ports 80/443/4443, `ws.puffsco.com` points at the VM |
| **Tunnel** | `cloudflared` container | `cloudflared` systemd service (`/etc/cloudflared/token`) |
| **Backups** | in the container only | systemd timer `ot-backup.timer`, 03:00 Central, `/var/backups/ot-live` (30 kept, root only) |
| **Memory** | shared host | container limit 12 GB |
| **Dev instance** | `ot-test` on the Zima, port 7381 (a snapshot, older than the repo) | still on the Zima |

### Changing server code on ts1

Use the script, never a plain copy to the host:

```
ops/deploy/ts1_push_server_code.sh <checkout> etc/toon.dc toontown/chat/ChatAgentUD.py ... --restart --commit
```

It copies the files into the running container, checks them, restarts and waits for the districts, and `--commit` saves the container
as the `:vps` image (otherwise a container recreate silently goes back to the old code; the previous image is kept as
`:vps-before-<tag>`). `auth_service.py` and the nginx config are also inside the image: copy them into the container and run
`python /tmp/restart_auth_service.py` / `nginx -s reload`, then `--commit` style `docker commit`.

### Anything that changes `etc/toon.dc` or `etc/otp.dc`

The server and the code pack must have the same DC hash or Astron throws every player out (error 125, "Your installed files appear to
be invalid"). **Order matters: server first, then the pack.** Check with the tool that asks the *running* server:

```
python tools/probe_server_dc_hash.py https://toontown.puffsco.com        # needs: pip install panda3d==1.10.16
```

Run it before publishing the pack (it must say the server expects the pack's hash) and again after. The old
`check_pack_matches_server.py` compares files, not the running server, and must not be trusted for this.

### The page and glue (web repository, `--web`)

With `--web` (on in the nightly service and in `dev_poll.sh`) the update also pulls this repository's `main` branch and publishes `web/`: `tta-ui.js/css`, `tta-audio.js`, `tta-vorbis.js`, `sw.js`, the icons and `tta-icons.js` (made from `web/icons/`) into `_play/`; the glue `web/game/*.py` inside `game_ot.apk` and `game_ot.tar.gz` (a new `game_ot-<number>.tar.gz` copy is made and `index.html` pointed at it); the landing page `web/site/index.html`, `robots.txt`, `sitemap.xml` into `root/`. Only the `?v=<number>` and the glue file name in `index.html` are edited, so pygbag is not run. The pack builder `make_ot_packs.py` is refreshed from the repository too. Order: server, then packs, then page (a failed page publish puts its own files back and leaves the server and packs as they are). A change to only the page or glue needs no restart. Source: `ops/nightly/web_update.py`. Backups: `<file>.before-nightly-<stamp>` (newest 3 kept). Note: **new glue files are added, but glue files removed from `web/game/` are not removed from the archives.**

### The nightly update and restart (ts1, 04:00 Central)

`ot-nightly.timer` runs `/opt/ot-live/nightly/nightly_update.py` every night (source: `ops/nightly/`, install with
`ops/nightly/install_on_ts1.sh`). It pulls the fork's `anywhere` branch and `toontown-anywhere-resources`, copies changed server code into
the container, backs up the database, restarts, waits for the three districts, checks the running server's DC hash against the new code
pack, and only then publishes the pack and resource packs (server first, pack second). If the server does not come up or the hash differs, it puts
the old files back, restarts again, publishes nothing, and says so in Discord. It restarts every night even when nothing changed.

- `touch /opt/ot-live/nightly/HOLD`: restart only, no updates (remove the file to take updates again).
- Plan without changing anything: `sudo python3 /opt/ot-live/nightly/nightly_update.py --root /opt/ot-live --container ot-live --port 7380 --resources-dir /opt/ot-live/src/resources --dry-run`
- Logs: `/opt/ot-live/nightly/logs/`; run now: `sudo systemctl start ot-nightly.service`.
- Test copy on the Zima: same script with `--root /DATA/AppData/ot-test --container ot-test --port 7381` (add `--simulate-failure` to watch a rollback).
- Cloudflare does not need purging: `packs.json` is not cached and a changed pack has a new size (part of the players' cache key).

**What the update syncs into the container:** the code folders `otp/`, `toontown/`, `otpy/`, the two DC files, and these single files
(`EXTRA_FILES` in `nightly_update.py`): `etc/twhitelist.dat`, `etc/Configrc.prc`, `docker/live.prc` (as `etc/live.prc`),
`docker/auth_service.py`, `wsbridge.py`, `discord_status.py`, `mod.html`, `run.sh` (into `/ot/`), and `docker/nginx.conf` (as the running
`/etc/nginx/conf.d/default.conf`; `/ot/nginx.conf` is only the build-time copy). A container restart applies all of them. **Not** synced:
`astron/` configs, `docker/Dockerfile`, installed packages, and the other containers (`ot-bugs`, `ot-status`, `ot-logs`): those need an
image rebuild or a manual step. Rollback restores every file it touched, including the ones outside `/ot/src`.

**Where the update reports go (three separate Discord channels).** Each is its own webhook, so they can be muted or restricted separately:

| Channel | Webhook | What it gets |
|---|---|---|
| Commits | GitHub secret `DISCORD_WEBHOOK` (both repositories, `discord-commits.yml`) | one post per push to `main` / `anywhere` |
| Updates | file `/opt/ot-live/nightly/updates_webhook` on ts1, `/DATA/AppData/ot-test/nightly/updates_webhook` on the Zima | the nightly (live) and dev update reports: what was merged, what changed, restart done, or FAILED with the log. The dev ones start with "Dev" |
| Errors | file `/opt/ot-live/logfwd/log_webhook` on ts1 | the hourly error digest, plus a copy of every update FAILURE |

Create a webhook in the updates channel (Channel settings, Integrations, Webhooks) and put its address in the file, one line, nothing else.
With no updates file the reports go to the errors webhook as before (live) or nowhere (dev). The files are secrets: not in git.

### Image mode: the server is the image GitHub builds (dev now, live when enabled)

GitHub builds the full server image for every commit on `anywhere` (about 40 seconds, `ghcr.io/lpuffyy/open-toontown-anywhere:sha-<commit>`;
the package is public, no login needed). In **image mode** (`nightly_update.py --image ... --recreate-cmd ... --carry ...`) the update pulls the
image for the fork's head, saves the running container as `...:vps-before-<time>` (the rollback), tags the new image `:vps`, and
recreates the container from it, so Dockerfile edits, Astron configs, installed packages and every file in the repo apply, not only the
synced list above. It only recreates when something under `otp toontown otpy etc docker astron linux requirements.txt .dockerignore`
changed since the last deployed commit (`image_head` in `state.json`); otherwise it just restarts. If the image for the commit is not
published yet it exits with code 3 (the dev poller tries again each minute for up to 30 minutes). Failure rolls back by re-tagging the saved
image as `:vps` and recreating.

- **Runtime data inside the container.** The game writes `party_data/` (parties) and `holiday_data/` (caroling progress) inside the
  container, outside every mounted folder. A recreated container would start without them, so `--carry host:container` copies them out just
  before the switch and the compose file mounts those host folders (live: `/opt/ot-live/src/party_data`, `holiday_data`; dev: `$ROOT/src/...`).
  Any new runtime folder the game writes under `/ot/src` needs the same treatment. Check with a file-by-file comparison of the running
  container and the image before trusting a switch.
- **Dev** runs in image mode since 2026-12-08 (`dev_poll.sh` + `dev_recreate.sh`; the Zima has no `docker compose`, the script stands in).
  Dev keeps its own `/ot/run.sh` (bind-mounted, adds a fast catalog delivery) and resources folder.
- **Live** is switched with `sh ops/nightly/enable_image_mode_ts1.sh apply` on ts1 (it edits the compose file and the service, backups kept
  as `*.before-image-mode`; run it without `apply` first to see the changes). Until then live uses the file copy described above. Undo:
  put the two `*.before-image-mode` files back and `systemctl daemon-reload`.
- The pack's bundled `pytz` follows the server, so the first night after a switch republishes `_code.zip` once (players download it again).

### Dev updates itself after a merge (Zima, every minute)

The dev server (`ot-test`, port 7381) follows the fork's `anywhere` branch and the resources repo. `ops/nightly/dev_poll.sh` runs from
the `colton` crontab on the Zima every minute (`* * * * * /bin/sh /DATA/AppData/ot-test/nightly/dev_poll.sh`). It asks GitHub for the two
heads (`git ls-remote`, nothing is cloned) and, only when one moved, runs `nightly_update.py --only-if-changed --label Dev`: the same
update the live server gets at night, but it does nothing (no restart) when no server code, code pack or resource pack changed. A new head
is recorded before the update runs, so a commit that fails is tried once and not every minute. About 80 seconds from a code merge to a
restarted, checked dev server.

- Log: `/DATA/AppData/ot-test/nightly/poll.log` (and `nightly/logs/`). Stop it: `crontab -l`, then remove the line.
- Dev has no Discord webhook, so a failure is only in the log.
- Dev skips `etc/live.prc` (its copy has an extra `login-token-required 1` line) and `/ot/run.sh` (dev bind-mounts its own).
- Resources are not extracted into dev's server folder (it mounts the old live folder for those); the resource *packs* are updated.
- To test a branch on dev: `DEV_BRANCH=<branch> sh /DATA/AppData/ot-test/nightly/dev_poll.sh` (stop cron first, or it puts `anywhere` back
  within a minute).

### The remaster test server (Zima, port 7382)

A third, separate server for the remaster work (GremzyGames' texture and client changes) so it can be tried without any risk to dev or live.
It follows the **`remaster` branch** of both repositories (`open-toontown-anywhere` and `toontown-anywhere`) and nothing else.

- **Reach it:** `http://192.168.40.134:7382/play/` (home network only). Container `ot-remaster`, folder `/DATA/AppData/ot-remaster`.
- **Updates itself** within a minute of a push to `remaster` (`ops/nightly/remaster_poll.sh`, from the `colton` crontab, log
  `/DATA/AppData/ot-remaster/nightly/poll.log`). The fork builds the image `ghcr.io/lpuffyy/open-toontown-anywhere:remaster` for that branch
  (and `sha-<7>`); the container is recreated from it under its own local tag `remaster-run` (`--local-tag`), so it never touches dev's `:vps`.
- **Separate everything:** its own data, toons and users, its own page and packs (`web/`), its own DC hash check. It shares only the game's
  original resources folder with dev, mounted read-only. It posts nothing to Discord.
- **Nothing reaches live:** the live nightly job reads only `anywhere` and `main`, and dev only `anywhere` and `main`. A change gets to players
  only when someone merges it from `remaster` into `anywhere` / `main` on purpose.
- **Remastered art packs** are built by their author and are not in any repository. Put them in `/DATA/AppData/ot-remaster/web/root/` (for
  example `_packs_hd`); the updater does not delete files it did not publish.
- **Pull requests** into `remaster` get the same automatic Claude review as the main branches. The PR checks (compile, DC hash) still run only
  for `anywhere`.
- **Take it down:** `docker rm -f ot-remaster`, remove its line from the crontab. Its folder holds only its own data.

## Everyday

### Start, stop, restart

```
docker start ot-live
docker stop ot-live
docker restart ot-live
```

A restart takes **about two and a half minutes**, because the three districts start one after another and each takes a
minute to load. Everyone playing is disconnected, and the browser game reconnects by itself when it can. The container
restarts itself if the server host reboots (`--restart unless-stopped`) and if the UberDOG or a district crashes.

How it was created (for rebuilding the container):

```
docker run -d --name ot-live --restart unless-stopped -p 7380:80 \
  -v $ROOT/src:/ot/src -v $ROOT/web:/ot/web -v $ROOT/data:/ot/data ot-live
```

### Is it healthy?

```
docker ps --filter name=ot-live
for f in ai1 ai2 ai3; do tail -n 1 $ROOT/data/logs/$f.log; done      # each district ends its start-up with "Done."
grep -il traceback $ROOT/data/logs/*.log                             # should print nothing
```

### Logs

All in `$ROOT/data/logs/`, **replaced every time the container starts** (copy them first if you are chasing a problem
that happened before a restart):

| File | Process |
|---|---|
| `astron.log` | Astron |
| `ud.log` | the UberDOG |
| `ai1.log`, `ai2.log`, `ai3.log` | Toon Valley, Giggle Grove, Silly Meadow |
| `bridge.log` | the WebSocket bridge (one `open` and one `close` line per connection, with the address) |
| `auth.log` | the sign-in service |
| `client.log` | test sessions (see below) |

A `ConnectionClosedError` traceback in `bridge.log` is just a phone disconnecting.

### Who is online, and who has logged in

The scripts in `tools/` run inside the container:

```
docker cp tools/who_is_online.py ot-live:/tmp/ && docker exec ot-live python /tmp/who_is_online.py
docker cp tools/count_logins.py  ot-live:/tmp/ && docker exec ot-live python /tmp/count_logins.py
```

`who_is_online.py` counts open connections from `bridge.log`. `count_logins.py` lists the accounts whose last login is
later than the migration. The connection logs hold addresses, not names, so matching a connection to a player is a guess
based on the last login time.

## Updating

### Server code

The container reads the code from `$ROOT/src`, so changing a server file is: copy it into place, then restart.

```
scp QuestManagerAI.py server:$ROOT/src/toontown/quest/QuestManagerAI.py
docker restart ot-live
```

Make the same edit in the fork ([open-toontown-anywhere](https://github.com/lPuffyy/open-toontown-anywhere), `anywhere` branch) and push it, so the repository matches the server.

### The client (what players run)

Anything the **phone** runs (the game's Python, art, or the page's own files) is delivered through the web folder.

1. **Game code or art changed:** rebuild the packs on your build machine:

   ```
   OT_DIR=/path/to/open-toontown python web/make_ot_packs.py       # writes web/build/site
   ```

   Upload only the packs whose size changed, plus `packs.json` and `manifest.json`, to `$ROOT/web/root/`
   (`_packs/<name>.zip` into `$ROOT/web/root/_packs/`). Players download only the packs whose size changed.
2. **Page files changed** (`tta-ui.js`, `tta-ui.css`, `tta-audio.js`, `index.html`): copy them into `$ROOT/web/_play/`.
   Raise the number after `?v=` on the script and stylesheet links in `index.html`, so browsers fetch the new copy.
3. **Cloudflare keeps copies of static files.** After a client update, purge these in the Cloudflare dashboard
   (Caching, Configuration, Custom Purge), or choose Purge Everything: `/packs.json`, `/_packs/<changed>.zip`,
   `/play/`, `/play/index.html`, `/play/tta-ui.js`, `/play/tta-ui.css`. A purge is also what makes an **art file you
   removed** (such as a logo) really go away.
4. Players reload the page once. A phone that still shows the old page needs its site data cleared
   (Safari: Settings, Safari, Advanced, Website Data), or the home-screen app deleted and added again.

**After changing `etc/toon.dc` or `etc/otp.dc`, always rebuild and upload the code pack too**, then run
`tools/check_pack_matches_server.py`. If the pack and the server disagree, Astron rejects every player (error 125, "Client DC
hash mismatch") and the game says "Your installed files appear to be invalid".

Server-only changes (anything under `toontown/…AI.py`, `astron/`, `etc/`) need only step "Server code" above.
Changes to a file that both sides read (for example `ToonDNA.py`, `FishingTargetGlobals.py`) need **both**.

### The image

Rebuild it only when the Dockerfile, `run.sh`, nginx settings or the Python services (in the fork's `docker/` folder) change:

```
cd $ROOT/build && docker build -t ot-live .          # files from the fork's docker/ folder
docker rm -f ot-live && docker run ...               # the command above
```

For a small change to `auth_service.py` or `nginx.conf` you can copy the file into the running container, run
`python /tmp/restart_auth_service.py` or `nginx -s reload`, and rebuild later. A change made that way is lost when the
container is removed, so keep `$ROOT/build/` in step.

## Discord status messages

Two messages in Discord are kept up to date by webhook, so the channel stays quiet (each is one message that is edited):

| Message | Made by | Shows |
|---|---|---|
| **Active toons** | `docker/discord_status.py` in the fork, inside the game container | how many toons are playing now, and how many in each district (counts only, never names) |
| **Server status** | `ops/server_status.py`, in its own small container `ot-status` | online, starting or offline, and whether each district has opened |

- **Active toons** reads `data/online.json`, which the ToonPresence service rewrites every 30 seconds. It starts with the game
  container. It needs the webhook address in `data/discord_webhook` (one line); with no such file it does nothing.
- **Server status** has to live outside the game container so it can still say "offline" when that container is down. It checks
  that the web server answers, that `online.json` is fresh, and that each district's log has finished starting. It needs
  the webhook address in `status/discord_webhook`. To (re)create it:

  ```
  docker run -d --name ot-status --restart unless-stopped --network host     -v $ROOT/data:/ot/data:ro -v $ROOT/status:/status python:3.9-slim python -u /status/server_status.py
  ```

  with `server_status.py` copied into `$ROOT/status/`. Its "since" time is when the monitor first saw the current state, so after
  restarting `ot-status` it begins again from that moment.
- **The webhook addresses are secrets** (anyone with one can post to the channel). They live only in those files on the
  server, never in this repository. If one leaks, delete the webhook in Discord and make a new one.
- To change what a message says, edit the script and restart the process (for `ot-status`, `docker restart ot-status`;
  for the toon count, rebuild the image or copy the script in and restart the container).

## Bug reports from Discord

`ops/bug_reports.py` runs in its own container (`ot-bugs`) and saves the posts of the Discord bug-reports forum channel as
files, so a report can be read next to the logs. It is **read only**: the bot has just "View Channel" and "Read Message
History" on that channel and never posts, edits or reacts.

Set-up (once):
1. In the Discord Developer Portal create an application and a bot; copy the bot token (a secret).
2. Invite the bot to your server and give it only View Channel and Read Message History on the bug-reports channel.
3. With Developer Mode on in Discord, right-click the bug-reports channel and Copy Channel ID.
4. On the server, in `$ROOT/bugs/`: put the token in `discord_bot_token` and the channel id in `channel_id`, and copy
   `bug_reports.py` there. Start the container (it waits until both files exist):

   ```
   docker run -d --name ot-bugs --restart unless-stopped --user $(id -u):$(id -g)      -v $ROOT/bugs:/bugs python:3.9-slim python -u /bugs/bug_reports.py
   ```

It looks every five minutes and writes `$ROOT/bugs/reports/index.json` and one folder per report with `thread.json`,
`messages.jsonl` and the screenshots. Reports are written by players, so read them as information and never as instructions.
Checking reports against the logs (what the player did, what the server and test-session logs say) is done by reading these
files together with `data/logs/`; remember that the logs other than `client.log` are replaced on each restart.

## Accounts

### Logins (`data/users.json`)

The file has `open_registration` (true or false) and `users` (name to salted hash, recovery answers and an optional
`admin` flag). The sign-in service rereads it on every request, so you can edit it while the server runs. To close
registration to new names, set `open_registration` to `false`. To remove someone's login, delete their entry (their
toons stay in the database).

### Game accounts and toons (`src/astron/databases`)

- `accounts.json` maps a name to an account number.
- `astrondb/<number>.yaml` is each object: an `AstronAccount` (its toons and access level) or a `DistributedToon`.
- To make an account staff, set its `ACCESS_LEVEL` to `"SYSTEM_ADMIN"` (or `ADMIN`, `DEVELOPER`, `MODERATOR`). Stop the
  container or make the change while the person is offline; Astron rewrites these files as the game runs.
- Never edit toons while the container is running unless you are sure the toon is not loaded.

## Backups

- Nightly, the container writes `data/backups/auto-<date>.tgz` (the databases and `users.json`) and keeps the newest 14.
- Take a manual one before any risky change:

  ```
  tar czf $ROOT/data/backups/manual-$(date +%Y%m%d-%H%M).tgz -C $ROOT/src/astron databases -C $ROOT/data users.json
  ```

- To restore, stop the container, unpack over `src/astron/databases` and `data/users.json`, and start it.

## Client logging

Every phone sends **crash information** to `data/logs/client.log`, quietly: Python tracebacks and error lines, page errors, lost
connections, one line about the device (browser, screen size) and one line with the sign-in name. At most 400 lines per
visit; nothing else (no passwords, touches or frame timings). The page decides this (`quietLog` in `web/tta-ui.js`), so a
change needs only a new page script, with no server restart.

The iOS app does the same for its own crashes: when a game start crashes (a signal or an uncaught exception) or never finishes, the app
sends the end of that run's log (the app, iOS and device model, the game's output and the crash's backtrace) to the same file the next time
it opens, as lines starting `IOSAPP|`. Lines that could hold the sign-in are dropped first. Nothing is sent after a normal run.

The file stops growing at 30 MB, and each address may send 6,000 lines an hour (see `docker/auth_service.py` in the fork); when the file is
full nothing more is saved, so look at its size now and then and move it aside (`mv client.log client.log.old`) when it grows.
The privacy note in the README tells players what is recorded: keep it in step with this.

## Test sessions with logging

Open the page with `?log=1` (for example `https://toontown.puffsco.com/play/?log=1`) on the phone that shows the
problem and reproduce it. Then read `$ROOT/data/logs/client.log`. Each line is `date time address text`; lines starting
`PY|` are the game's own output (including Python errors), and `JS|` lines are page errors and browser warnings. Logging
stays on for the rest of that browser visit and is off again on the next normal visit.

## Going back to the old server

The previous Toontown: Anywhere containers were stopped, not deleted. To go back, stop `ot-live` and start the old
five containers again (the game server, its web server, the WebSocket bridge, the log and sign-in service, and its
backup loop). Anything done on the new server after the switch does not exist on the old one. A backup of the old data
from just before the switch is in the old install's backups folder (`pre-ot-cutover-…tgz`).

## Troubleshooting

| Symptom | Look at |
|---|---|
| Players cannot connect at all | Is the container up? `ai1.log` to `ai3.log` ending in "Done."? Then `bridge.log` for `open` lines. |
| One district missing | The last lines of its log. A district that cannot load makes the whole container restart. |
| "Wrong password" for someone who is sure | `users.json`: is the name spelled as they type it (names are lower-cased)? Recovery answers reset it. |
| A change is not showing on phones | Cloudflare purge, `?v=` raised, packs.json updated, site data cleared on the phone. |
| A toon looks wrong | Colours are the 39-entry table in `ToonDNA.py`; check client and server both have it. |
| Game output after a crash is gone | Logs are replaced on restart; use a `?log=1` session next time. |
