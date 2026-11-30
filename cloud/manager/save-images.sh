#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
kit=$(realpath -m "${1:?Supply a new or empty kit folder}")
mkdir -p "$kit"
if [[ -n "$(ls -A "$kit")" ]]; then echo "Choose an empty kit folder" >&2; exit 1; fi
# Rendering offline Compose only needs placeholder values to enumerate images.
config=$(GEOSERVER_PASSWORD=- POSTGRES_PASSWORD=- RABBITMQ_PASSWORD=- ENC_TRANSFER=/transfer \
    podman compose -f cloud/manager/compose.yml -f cloud/manager/compose.airgapped.yml config)
mapfile -t images < <(sed -nE 's/^[[:space:]]+image: (.*)$/\1/p' <<<"$config" | sort -u)
[[ ${#images[@]} -gt 0 ]]
for image in "${images[@]}"; do
    printf '%s %s\n' "$(podman image inspect --format '{{.Id}}' "$image")" "$image"
done > "$kit/images.lock"
podman save --multi-image-archive -o "$kit/images.tar" "${images[@]}"
cp cloud/manager/{compose.yml,compose.airgapped.yml,example.env,load-images.sh} "$kit/"
(cd "$kit" && sha256sum images.tar images.lock *.yml example.env load-images.sh > SHA256SUMS)
