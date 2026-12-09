#!/bin/sh
# Dev server (Zima, container ot-test): update it right after a merge. Run every minute by ot-dev-poll.timer.
# Asks GitHub for the head of the fork's `anywhere` branch and of the resources repository (one cheap request each). Only when one of them
# moved does it run the same update the live server gets at night, but skipping the restart if nothing that matters changed.
# (Resources are not extracted into the server's folder: dev mounts the old live folder for those, which must not be written to. The
# resource PACKS players download are still updated.)
# A head is recorded even when its update fails, so a broken commit is tried once, not every minute (fix it and merge again).
ROOT=/DATA/AppData/ot-test
WORK=$ROOT/nightly
FORK=https://github.com/lPuffyy/open-toontown-anywhere
RES=https://github.com/lPuffyy/toontown-anywhere-resources
BRANCH=${DEV_BRANCH:-anywhere}                       # only changed to test this script

mkdir -p "$WORK"
exec 9>"$WORK/poll.lock"
flock -n 9 || exit 0                                   # an update is still running

now="$(git ls-remote "$FORK" refs/heads/$BRANCH | cut -f1) $(git ls-remote "$RES" HEAD | cut -f1)"
case "$now" in " "*|*" ") echo "$(date '+%F %T') GitHub did not answer, trying again next minute" >> "$WORK/poll.log"; exit 0;; esac
[ "$now" = "$(cat "$WORK/polled" 2>/dev/null)" ] && exit 0
echo "$now" > "$WORK/polled"

echo "$(date '+%F %T') new head: $now" >> "$WORK/poll.log"
mkdir -p /tmp/dc
DOCKER_CONFIG=/tmp/dc python3 "$WORK/nightly_update.py" --root "$ROOT" --container ot-test --port 7381 \
    --fork-branch "$BRANCH" --skip /ot/run.sh,etc/live.prc --only-if-changed --label Dev >> "$WORK/poll.log" 2>&1
echo "$(date '+%F %T') update finished with exit code $?" >> "$WORK/poll.log"
