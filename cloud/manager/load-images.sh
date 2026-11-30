#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
sha256sum -c SHA256SUMS
podman load -i images.tar
while read -r id image; do
    [[ "$(podman image inspect --format '{{.Id}}' "$image")" == "$id" ]] || { echo "Image identity differs: $image" >&2; exit 1; }
done < images.lock
