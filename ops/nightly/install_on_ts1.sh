#!/bin/bash
# Install (or update) the nightly update job on ts1. Run from the repository root on the PC:   ops/nightly/install_on_ts1.sh
# Creates /opt/ot-live/nightly with the script, the pack builder and the DC probe, installs the systemd service + timer, and enables the
# timer. It does NOT create or remove the HOLD file: `touch /opt/ot-live/nightly/HOLD` makes every run restart-only.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
ssh ts1 "sudo mkdir -p /opt/ot-live/nightly/build && sudo chown -R admin:admin /opt/ot-live/nightly"
scp -q "$HERE/nightly_update.py" "$REPO/tools/probe_server_dc_hash.py" ts1:/opt/ot-live/nightly/
scp -q "$REPO/web/make_ot_packs.py" "$REPO/web/NOTICE.txt" ts1:/opt/ot-live/nightly/build/
scp -q "$HERE/ot-nightly.service" "$HERE/ot-nightly.timer" ts1:/tmp/
ssh ts1 "sudo mv /tmp/ot-nightly.service /tmp/ot-nightly.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now ot-nightly.timer && systemctl list-timers ot-nightly.timer --no-pager"
