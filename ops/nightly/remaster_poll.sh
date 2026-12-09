#!/bin/sh
# Remaster test server (Zima, container ot-remaster, port 7382): update it right after a push to the `remaster` branch of either repository.
# Run every minute by the colton crontab. Same idea as dev_poll.sh, but it follows the fork's `remaster` branch and the web repository's
# `remaster` branch (the resources repository's main, shared with everyone), and it is a separate server with separate data. Nothing on
# the `remaster` branches reaches live or dev, and nothing on `anywhere`/`main` reaches this server until it is merged into `remaster`.
# Does not post to Discord (no updates webhook). A head is recorded even when its update fails, so a broken commit is tried once.
ROOT=/DATA/AppData/ot-remaster
WORK=$ROOT/nightly
FORK=https://github.com/lPuffyy/open-toontown-anywhere
RES=https://github.com/lPuffyy/toontown-anywhere-resources
WEB=https://github.com/lPuffyy/toontown-anywhere
BRANCH=remaster

mkdir -p "$WORK"
exec 9>"$WORK/poll.lock"
flock -n 9 || exit 0

now="$(git ls-remote "$FORK" refs/heads/$BRANCH | cut -f1) $(git ls-remote "$RES" HEAD | cut -f1) $(git ls-remote "$WEB" refs/heads/$BRANCH | cut -f1)"
case "$now" in " "*|*"  "*|*" ") echo "$(date '+%F %T') GitHub did not answer, trying again next minute" >> "$WORK/poll.log"; exit 0;; esac
[ "$now" = "$(cat "$WORK/polled" 2>/dev/null)" ] && exit 0
echo "$now" > "$WORK/polled"

echo "$(date '+%F %T') new head: $now" >> "$WORK/poll.log"
mkdir -p /tmp/dc
DOCKER_CONFIG=/tmp/dc python3 "$WORK/nightly_update.py" --root "$ROOT" --container ot-remaster --port 7382 \
    --fork-branch "$BRANCH" --web --web-branch "$BRANCH" --only-if-changed --label Remaster \
    --image ghcr.io/lpuffyy/open-toontown-anywhere --local-tag remaster-run --recreate-cmd "sh $WORK/remaster_recreate.sh" \
    --carry "$ROOT/src/party_data:/ot/src/party_data,$ROOT/src/holiday_data:/ot/src/holiday_data" >> "$WORK/poll.log" 2>&1
rc=$?
echo "$(date '+%F %T') update finished with exit code $rc" >> "$WORK/poll.log"
if [ $rc -eq 3 ]; then
    [ -f "$WORK/notready" ] || date +%s > "$WORK/notready"
    if [ $(( $(date +%s) - $(cat "$WORK/notready") )) -lt 1800 ]; then rm -f "$WORK/polled"; else echo "$(date '+%F %T') no image after 30 minutes, giving up on this head" >> "$WORK/poll.log"; rm -f "$WORK/notready"; fi
else
    rm -f "$WORK/notready"
fi
