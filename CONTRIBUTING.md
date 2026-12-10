# Contributing to Toontown: Anywhere

Thanks for helping. This page is the short version of how work gets from your machine to the live game. The full system is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); running the server is in [docs/OPERATIONS.md](docs/OPERATIONS.md).

## The pieces and where they live

| What | Repository | Branch players get |
|---|---|---|
| Game and server code (Open Toontown fork, `otpy`, the Docker image) | [lPuffyy/open-toontown-anywhere](https://github.com/lPuffyy/open-toontown-anywhere) | `anywhere` |
| Web client, page shell, app wrappers, pack builder, ops scripts, docs | [lPuffyy/toontown-anywhere](https://github.com/lPuffyy/toontown-anywhere) (this repo) | `main` |
| Game art, sound and DNA (the resource packs) | `toontown-anywhere-resources` | `main` |

No Disney game files (models, textures, sounds) belong in the two code repositories. Art and sound changes go to the resources
repository only.

## Environments

| | Where | Who deploys | Purpose |
|---|---|---|---|
| **Dev** | the Zima, port 7381 (`http://192.168.40.134:7381/play/`, home network) | **automatic, within about two minutes of a merge** | see a merged change running with real clients |
| **Live** | ts1, `https://toontown.puffsco.com/` | **automatic, nightly at 04:00 Central** | players |

Only the maintainer has server access. You never need SSH to contribute: open a pull request, and once it is merged it is on dev
within minutes and on live that night.

## The `remaster` branch (experiments)

Work that is not meant for players yet, such as the remastered textures, goes into a pull request aimed at **`remaster`** in either code
repository, not `main` or `anywhere`. A separate test server on the Zima (`http://192.168.40.134:7382/play/`, home network) updates itself
from it. Nothing on `remaster` reaches dev or live unless the maintainer merges it into `anywhere` / `main`. Details: docs/OPERATIONS.md.

## How a change gets to players

1. **Branch** from `anywhere` (code) or `main` (web/ops). One topic per branch, for example `fix/tug-of-war-score`.
2. **Open a pull request** into the same branch you started from. Describe what you changed, why, and how you tested it. The automatic
   checks run on it (see Testing).
3. **Review**: the maintainer reads it. Anything that touches the network protocol, accounts, or the DC files gets extra care. Review is the
   gate, so a pull request should be tested as far as you can before it is opened.
4. **Merge**. Within about two minutes the dev server pulls the new `anywhere` head, copies the changed files in, restarts, checks that the
   server and the client pack agree, and publishes the pack (the log is `nightly/poll.log` on the Zima). Nothing happens if only docs changed.
5. **Live, that night.** At 04:00 Central the live server does the same thing, plus a database backup first. If the server does not come
   back, or the check fails, it rolls back by itself and posts the failure to Discord.

**Important:** a merge into `anywhere` is on its way to players. Dev is the safety net between the merge and 04:00: play the change there
the same day. If something is wrong, the maintainer puts a `HOLD` file on ts1 (`/opt/ot-live/nightly/HOLD`), which makes that night's run
restart only, and a fix or a revert gets merged. Reverting a merge is a normal, welcome thing to do.

## Rules that have bitten us

- **DC files (`etc/toon.dc`, `etc/otp.dc`)**: the server and the client pack must have the same DC hash, or every player is thrown out
  (error 125). Changing them changes the hash. Say so loudly in the pull request. The nightly job handles the order (server first, then the
  pack) and checks it, but a DC change also locks out any player still on an old pack until their client updates, so batch DC changes.
- **Server code lives inside the Docker image on live.** Editing a file on the host does nothing. Never hot-patch live by hand; use a pull
  request and the nightly job.
- **No secrets** in any repository: webhook URLs, tokens, passwords, keys. They live on the servers only.
- **No Disney content** and no classic characters (Mickey and friends). If unsure, ask.
- **Player data** (names, chat, IP addresses) never goes into logs you post, issues, or pull requests.
- Keep changes **small and focused**. A pull request that mixes a fix, a refactor and a new feature is hard to test on dev and hard to roll back.

## Testing

- **Automatic checks** run on every pull request into `anywhere` (workflow `Pull request checks` in the fork): every Python file compiles on
  Python 3.9, Panda3D reads the DC files and reports their hash (a change from `anywhere` is flagged as a warning, not a failure), and the
  browser code pack builds with no new patch warnings. Results show on the pull request and on the run's summary page. In this repository a
  branch named `ci/<topic>` runs the same checks without a pull request. They do not start the game server (it needs resource files that are
  not in the repository), so they never replace the dev test.
- Run the checks that exist for the area you touched. The web repo has a settings parity check (`.github/workflows/parity-checks.yml`).
- For server changes, say in the pull request how you exercised it (what you did in game, which districts, what you expected).
- Include the game log or error text if you are fixing a crash.
- If you cannot test something (for example iOS Safari behaviour), say so. Untested is fine, hidden is not.

## Ways to help without writing code

- **Test on dev** and report what you find: [docs/TESTING_ON_DEV.md](docs/TESTING_ON_DEV.md) says what to try and what a good report contains.
- **Report bugs** in the Discord bug forum; they are collected automatically.
- **Art, sound and DNA** changes: pull requests to the resources repository. Cosmetics and holiday items follow the layout already used
  there (for example `phase_4/maps/cosmetics/`).
- **Docs and the quest guide**: improve anything in [`docs/`](docs).

## Commit and pull request style

- A short imperative first line saying what changed and why it matters to players or developers.
- If an AI tool wrote part of the change, keep the `Co-Authored-By` line it adds; the project discloses this (see the README).
- Do not rewrite shared history on `anywhere` or `main`.

## Community

Discord: <https://discord.gg/f7YYstu7dA> (help, bug reports, chat). By contributing you agree your work is under the project's
[BSD 3-Clause License](LICENSE).
