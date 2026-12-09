#!/bin/sh
# Run ON ts1 (as admin) to switch the nightly update from "copy files into the old container" to IMAGE MODE: the live server becomes the
# image GitHub builds for the fork's head, and the container is recreated from it. Tested on the dev server (Zima) first, see OPERATIONS.md.
#
#   sh enable_image_mode_ts1.sh          shows what it would change and changes nothing
#   sh enable_image_mode_ts1.sh apply    does it
#
# What it changes (a backup of each is kept beside it as *.before-image-mode):
#   1. /opt/ot-live/docker-compose.yml: two more mounted folders, party_data and holiday_data. The game writes parties and caroling progress
#      inside the container, outside every mounted folder; a recreated container would start without them. The nightly job copies the
#      current contents out to these folders just before it replaces the container (--carry), and from then on they live there.
#   2. /etc/systemd/system/ot-nightly.service: --commit-image is replaced by --image, --recreate-cmd and --carry.
# It does not touch the running container. The next 04:00 run does the switch (a rollback image of the old container is saved first).
set -e
COMPOSE=/opt/ot-live/docker-compose.yml
UNIT=/etc/systemd/system/ot-nightly.service
APPLY=${1:-}

echo "compose file: $COMPOSE"
grep -n "party_data" "$COMPOSE" && { echo "already has the party_data mount, nothing to do for the compose file"; DONE_COMPOSE=1; } || DONE_COMPOSE=
grep -q -- "--image" "$UNIT" && { echo "the service already runs in image mode"; exit 0; }

if [ "$APPLY" != "apply" ]; then
    echo "would add to the compose file volumes:"
    echo "      - /opt/ot-live/src/party_data:/ot/src/party_data"
    echo "      - /opt/ot-live/src/holiday_data:/ot/src/holiday_data"
    echo "would change the service line:"
    grep -n "ExecStart" "$UNIT"
    echo "run again with 'apply' to do it"
    exit 0
fi

mkdir -p /opt/ot-live/src/party_data /opt/ot-live/src/holiday_data
# seed the folders now, so a recreate before the next 04:00 run would not lose the data either (the nightly run copies again before it switches)
sudo docker cp ot-live:/ot/src/party_data/. /opt/ot-live/src/party_data/ || true
sudo docker cp ot-live:/ot/src/holiday_data/. /opt/ot-live/src/holiday_data/ || true

if [ -z "$DONE_COMPOSE" ]; then
    sudo cp -a "$COMPOSE" "$COMPOSE.before-image-mode"
    sudo sed -i 's|^\( *\)- /opt/ot-live/src/data:/ot/src/data$|&\n\1- /opt/ot-live/src/party_data:/ot/src/party_data\n\1- /opt/ot-live/src/holiday_data:/ot/src/holiday_data|' "$COMPOSE"
    sudo docker compose -f "$COMPOSE" config -q && echo "compose file is valid"
fi

sudo cp -a "$UNIT" "$UNIT.before-image-mode"
sudo sed -i 's|--commit-image ghcr.io/lpuffyy/open-toontown-anywhere|--image ghcr.io/lpuffyy/open-toontown-anywhere --recreate-cmd "docker compose -f /opt/ot-live/docker-compose.yml up -d --force-recreate ot-live" --carry /opt/ot-live/src/party_data:/ot/src/party_data,/opt/ot-live/src/holiday_data:/ot/src/holiday_data|' "$UNIT"
sudo systemctl daemon-reload
grep -n "ExecStart" "$UNIT"
echo "done: the next run of ot-nightly.service (04:00) uses image mode"
