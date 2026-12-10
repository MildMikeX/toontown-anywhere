#!/bin/sh
# Remaster test server (Zima, container ot-remaster, port 7382): recreate the container from the image tagged
# ghcr.io/lpuffyy/open-toontown-anywhere:remaster-run (its own local tag, so it never touches dev's :vps). Called by nightly_update.py in
# image mode (--recreate-cmd --local-tag remaster-run). Same layout as dev_recreate.sh, but its own folders under /DATA/AppData/ot-remaster
# and its own data: players, toons and packs here are separate from dev and from live. The game's original resources folder is shared
# READ-ONLY with dev (nothing here can write to it).
export DOCKER_CONFIG=/tmp/dc
mkdir -p /tmp/dc
D=/DATA/AppData/ot-remaster
docker rm -f ot-remaster >/dev/null 2>&1
exec docker run -d --name ot-remaster -p 7382:80 --restart no \
    -v $D/web:/ot/web \
    -v $D/data:/ot/data \
    -v $D/run.sh:/ot/run.sh:ro \
    -v $D/src/astron/databases:/ot/src/astron/databases \
    -v $D/ot/src/config:/ot/src/config \
    -v $D/src/data:/ot/src/data \
    -v $D/src/estate_data:/ot/src/estate_data \
    -v $D/src/party_data:/ot/src/party_data \
    -v $D/src/holiday_data:/ot/src/holiday_data \
    -v /DATA/AppData/ot-live/src/resources:/ot/src/resources:ro \
    ghcr.io/lpuffyy/open-toontown-anywhere:remaster-run
