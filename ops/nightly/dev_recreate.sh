#!/bin/sh
# Dev server (Zima, container ot-test): recreate the container from the image tagged ghcr.io/lpuffyy/open-toontown-anywhere:vps.
# The Zima has no `docker compose`, so this stands in for it. Called by nightly_update.py in image mode (--recreate-cmd). It must match how
# the container was first created: same port, same folders. Dev keeps its own run.sh (it adds a fast catalog delivery for testing).
# Everything players care about is in the folders below, not in the container (party_data and holiday_data are copied out of the old
# container by nightly_update.py --carry just before it is replaced), so removing the old container loses nothing: the nightly
# script saved it as an image (...:vps-before-<time>) first, and a rollback recreates from that.
export DOCKER_CONFIG=/tmp/dc
mkdir -p /tmp/dc
D=/DATA/AppData/ot-test
docker rm -f ot-test >/dev/null 2>&1
exec docker run -d --name ot-test -p 7381:80 --restart no \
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
    ghcr.io/lpuffyy/open-toontown-anywhere:vps
