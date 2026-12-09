#!/bin/sh
# Dev server (Zima, container ot-test): update it right after a merge. Run every minute by the colton crontab.
# Asks GitHub for the head of the fork's `anywhere` branch and of the resources repository (one cheap request each). Only when one of them
# moved does it run the same update the live server gets at night, in IMAGE MODE: the server becomes the image GitHub builds for that
# commit (about 40 seconds after the merge), and the container is recreated from it (dev_recreate.sh). It restarts nothing when nothing
# that matters changed. If the image is not published yet (exit code 3) it is tried again next minute, for up to 30 minutes.
# (Resources are not extracted into the server's folder: dev mounts the old live folder for those, which must not be written to. The
# resource PACKS players download are still updated.)
# A head is recorded even when its update fails, so a broken commit is tried once, not every minute (fix it and merge again).
ROOT=/DATA/AppData/ot-test
WORK=$ROOT/nightly
FORK=https://github.com/lPuffyy/open-toontown-anywhere
RES=https://github.com/lPuffyy/toontown-anywhere-resources
WEB=https://github.com/lPuffyy/toontown-anywhere              # the web repository: page, glue, pack builder (branch main)
BRANCH=${DEV_BRANCH:-anywhere}                       # only changed to test this script

mkdir -p "$WORK"
exec 9>"$WORK/poll.lock"
flock -n 9 || exit 0                                   # an update is still running

now="$(git ls-remote "$FORK" refs/heads/$BRANCH | cut -f1) $(git ls-remote "$RES" HEAD | cut -f1) $(git ls-remote "$WEB" refs/heads/main | cut -f1)"
case "$now" in " "*|*"  "*|*" ") echo "$(date '+%F %T') GitHub did not answer, trying again next minute" >> "$WORK/poll.log"; exit 0;; esac
[ "$now" = "$(cat "$WORK/polled" 2>/dev/null)" ] && exit 0
echo "$now" > "$WORK/polled"

echo "$(date '+%F %T') new head: $now" >> "$WORK/poll.log"
mkdir -p /tmp/dc
DOCKER_CONFIG=/tmp/dc python3 "$WORK/nightly_update.py" --root "$ROOT" --container ot-test --port 7381 \
    --fork-branch "$BRANCH" --web --only-if-changed --label Dev --updates-webhook-file "$WORK/updates_webhook" \
    --image ghcr.io/lpuffyy/open-toontown-anywhere --recreate-cmd "sh $WORK/dev_recreate.sh" \
    --carry "$ROOT/src/party_data:/ot/src/party_data,$ROOT/src/holiday_data:/ot/src/holiday_data" >> "$WORK/poll.log" 2>&1
rc=$?
echo "$(date '+%F %T') update finished with exit code $rc" >> "$WORK/poll.log"
if [ $rc -eq 3 ]; then                                  # the GitHub image is not there yet: forget this head so the next minute tries again
    [ -f "$WORK/notready" ] || date +%s > "$WORK/notready"
    if [ $(( $(date +%s) - $(cat "$WORK/notready") )) -lt 1800 ]; then rm -f "$WORK/polled"; else echo "$(date '+%F %T') no image after 30 minutes, giving up on this head" >> "$WORK/poll.log"; rm -f "$WORK/notready"; fi
else
    rm -f "$WORK/notready"
fi
