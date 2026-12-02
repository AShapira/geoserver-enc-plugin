#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
for service in wms rest webui wfs gwc wcs wps; do
    if [[ $service == wcs || $service == wps ]]; then
        [[ ",${COMPOSE_PROFILES:-}," == *",$service,"* ]] || continue
    fi
    podman build --network none --pull=never -f cloud/manager/service.Dockerfile \
        --build-arg BASE_IMAGE="docker.io/geoservercloud/geoserver-cloud-$service:3.0.0" \
        -t "localhost/enc-cache-$service:3.0.0" .
done
podman build --network none --pull=never -f cloud/config.Dockerfile --build-arg CLOUD_TAG=3.0.0 -t localhost/enc-cloud-config:3.0.0 .
