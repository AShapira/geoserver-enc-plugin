#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
dest=$(realpath -m "${1:?Supply a destination for the deb bundle}")
mkdir -p "$dest"
base=${BASE_IMAGE:-docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059}
podman run --rm --pull=never --user 0 --entrypoint sh -v "$dest:/out" -v "$PWD/cloud/manager/amd64.lock:/lock:ro" "$base" -ec '
apt-get update --error-on=any
apt-get -y --no-install-recommends --download-only install $(awk "{print \$1 \"=\" \$2}" /lock)
cp /var/cache/apt/archives/*.deb /out/
'
