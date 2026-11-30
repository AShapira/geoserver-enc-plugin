#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
"${CONTAINER_ENGINE:-podman}" build --pull=never --platform linux/amd64 --network none -f cloud/manager/jar.Dockerfile \
  --output type=local,dest=cloud/artifacts .
(cd cloud/artifacts && sha256sum gs-s57-cloud-3.0.0.jar > gs-s57-cloud-3.0.0.jar.sha256)
