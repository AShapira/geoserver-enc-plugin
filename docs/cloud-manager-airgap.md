# Run the ENC manager with GeoServer Cloud 3.0.0

Both managers convert S-57 sources with the GDAL and Java runtime in the manager image. The **online manager** can download exchanges or import local files. The **airgapped manager** imports local files and prepares saved exchanges, including those originally downloaded on an online workstation. Either manager can export a cache-only ZIP. The airgapped manager can deploy a local export or an incoming transfer package to GeoServer Cloud.

## Workstation and build inputs

Use Linux/amd64 containers, Podman, a Compose provider, and a copy of this checkout including the binary under `cloud/artifacts`. The examples run in Bash from the repository root. For Windows with Podman Desktop, see the PowerShell instructions below. Allow space for the 12 default runtime images, any optional service images, snapshots, prepared generations, installed generations, transfer ZIPs and tiles. In the verified amd64 build, the two-image rebuild archive occupied 3.07 GiB and the 12-image runtime archive occupied 5.48 GiB, before adding chart ZIPs. NOAA's nationwide exchange is substantially larger than the individual inland sources.

The manager build uses two pinned **linux/amd64** images and the repository checkout. The build runs with networking disabled. All Python and native dependencies come from the images.

| Input | Used for |
| --- | --- |
| `ghcr.io/osgeo/gdal:ubuntu-full-3.13.3` | Final base. Supplies Python, SQLite, NumPy, S-57 conversion, the chart dictionaries, and the GDAL PNG driver for map verification. |
| `docker.io/geoservercloud/geoserver-cloud-wms:3.0.0` | Supplies the complete Java runtime and the Cloud libraries needed by the ENC edge-cache helper. |
| [Compiled Cloud plugin and checksum](../cloud/artifacts/) and the checkout | The build verifies the JAR, adds the manager scripts and UI, and builds the inland chart dictionaries. |

The manager needs no Debian package bundle, APT or PyPI repository, compiler, or Pillow installation. Use the same finished manager image on both workstations. When upgrading from the GDAL 3.12.2 manager, prepare the saved exchanges again and export fresh ZIPs. The installer checks the GDAL version, dictionaries, and conversion recipe in each package.

## A. Build with images mirrored in Artifactory

Mirror both OCI images into the internal registry, preserving the following amd64 manifest digests. Substitute your internal repository paths. On the Podman machine, configure registry HTTPS trust (for a private CA, install the approved PEM at `/etc/containers/certs.d/<registry-host[:port]>/ca.crt`) and run `podman login registry.example.internal` if required. Pull **both** images before the offline build.

```bash
export GDAL_IMAGE='registry.example.internal/enc/gdal:ubuntu-full-3.13.3@sha256:a1d85cd27aeb14a7644cb78e9286cddebb7e1eb4c82caaa987fc9226941e71a2'
export GEOSERVER_WMS_IMAGE='registry.example.internal/enc/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059'
podman pull --platform linux/amd64 "$GDAL_IMAGE"
podman pull --platform linux/amd64 "$GEOSERVER_WMS_IMAGE"
podman image inspect --format '{{.Architecture}} {{.Digest}}' "$GDAL_IMAGE" "$GEOSERVER_WMS_IMAGE"
```

From the checkout root, run the [build and smoke check](#build-and-smoke-check) below. The build needs no repository credentials.

## B. Transfer build inputs into a fully disconnected network

On a connected Linux/amd64 machine, run the following from the source revision you intend to deploy. Use an empty kit directory. The local tags let the destination build from the saved image identities after loading.

```bash
kit=/path/to/rebuild
mkdir -p "$kit"
gdal='ghcr.io/osgeo/gdal:ubuntu-full-3.13.3@sha256:a1d85cd27aeb14a7644cb78e9286cddebb7e1eb4c82caaa987fc9226941e71a2'
wms='docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059'
podman pull --platform linux/amd64 "$gdal"
podman pull --platform linux/amd64 "$wms"
podman tag "$gdal" localhost/enc-build-gdal:3.13.3
podman tag "$wms" localhost/enc-build-wms:3.0.0
podman save --multi-image-archive -o "$kit/build-images.tar" localhost/enc-build-gdal:3.13.3 localhost/enc-build-wms:3.0.0
git archive --format=tar -o "$kit/source.tar" HEAD
(cd "$kit" && sha256sum build-images.tar source.tar > SHA256SUMS)
```

Transfer this kit and verify its checksums against a trusted copy. Inside the isolated network:

```bash
kit=/path/to/rebuild
(cd "$kit" && sha256sum -c SHA256SUMS)
podman load -i "$kit/build-images.tar"
mkdir -p ~/enc-cloud-src
tar -xf "$kit/source.tar" -C ~/enc-cloud-src
cd ~/enc-cloud-src
export GDAL_IMAGE=localhost/enc-build-gdal:3.13.3
export GEOSERVER_WMS_IMAGE=localhost/enc-build-wms:3.0.0
```

## Build and smoke check

Run in the repository root using the two image references set in A or B. For a connected build using the upstream images, pull the pinned upstream references shown in B and set `GDAL_IMAGE="$gdal"` and `GEOSERVER_WMS_IMAGE="$wms"`.

```bash
podman build --platform linux/amd64 --pull=never --network none --format docker \
  --build-arg GDAL_IMAGE="$GDAL_IMAGE" --build-arg GEOSERVER_WMS_IMAGE="$GEOSERVER_WMS_IMAGE" \
  -f cloud/manager/manager.Dockerfile -t localhost/enc-manager:3.0.0 .
podman run --rm --pull=never --network none --entrypoint sh localhost/enc-manager:3.0.0 -ec '
  cd /opt/enc/scripts
  python3 -c "from osgeo import gdal; assert all(gdal.GetDriverByName(d) for d in (\"S57\",\"GPKG\",\"SQLite\",\"PNG\"))"
  python3 -c "from prepared import runtime,cache_reader_revision; print(runtime(),cache_reader_revision())"
'
podman image inspect --format '{{.Id}}' localhost/enc-manager:3.0.0
```

Expect GDAL 3.13.3, dictionary hashes, and a 16-character edge revision. Distribute this finished image in the runtime kit to give both managers the same image ID. After loading a new image at the existing tag, rerun your stack's Compose command with `up -d --force-recreate manager` to replace the manager container and retain its volumes.

## Start the online manager and Cloud

Build the manager using the instructions above. The default deployment starts Web UI, GWC, WFS, REST and WMS behind the gateway. WCS and WPS each have a Compose profile. To include either service, export `COMPOSE_PROFILES=wcs`, `wps`, or `wcs,wps` in the shell used to prepare images, build services and save the offline kit. The service build installs the ENC JAR in each selected GeoServer application.

```bash
for svc in wms rest webui wfs gwc config gateway; do
  podman pull "docker.io/geoservercloud/geoserver-cloud-$svc:3.0.0"
done
for svc in wcs wps; do
  if [[ ",${COMPOSE_PROFILES:-}," == *",$svc,"* ]]; then
    podman pull "docker.io/geoservercloud/geoserver-cloud-$svc:3.0.0"
  fi
done
for image in docker.io/library/alpine:3.24.0 docker.io/library/rabbitmq:4.1-management-alpine \
             docker.io/hashicorp/consul:1.22.5 docker.io/postgis/postgis:17-3.5; do
  podman pull "$image"
done
cloud/manager/build-services.sh
mkdir -p ~/enc-online/{transfer,input}
cp cloud/manager/example.env ~/enc-online/.env
chmod 600 ~/enc-online/.env
```

Edit the copied environment file. Set three distinct passwords and **absolute** paths for `ENC_TRANSFER` and `ENC_INPUT`. Paths resolve on the Podman machine. Keep `ENC_GATEWAY_BIND=127.0.0.1` for a local test. `GEOSERVER_PUBLIC_URL` is the browser-visible base including `/geoserver/cloud`. The manager binds on the workstation's loopback interface. Only the online manager joins the acquisition network.

```bash
podman compose -p enc-online --env-file ~/enc-online/.env \
  -f cloud/manager/compose.yml -f cloud/manager/compose.online.yml up -d
```

Set `COMPOSE_PROFILES` in the deployment's environment file to enable the optional services you built. Rerun the same `up -d` command to add services to an existing project. Open the GeoServer UI at `<public-base>/web/`. The optional services advertise capabilities at `<public-base>/ows?service=WCS&request=GetCapabilities` and `<public-base>/ows?service=WPS&request=GetCapabilities`.

To run only acquisition and export, append `manager` to the Compose command. Start the rest of the stack before testing a package.

Open [the catalog manager](http://127.0.0.1:18765). Select a built-in provider, import a selection from the source atlas, or add a local source under `/input`. For example, select Walloon and Czech inland waterways in the atlas and import the JSON. The built-in NOAA provider already supplies the regional NOAA charts. Choose **Download exchange** (or **Import exchange**), **Prepare catalog**, then **Export cache only**. Open **Transfer packages → Review package → Test package**. Wait for **complete** and inspect the day preview and viewer. The test installs the *exported ZIP*, checks a WFS feature, renders day/dusk/night WMS and verifies repeated WMTS tile hits. Job history retains the log. The ZIP includes the converted GeoPackages, edge databases, inventory and attribution profile. Original exchange cells stay in the online library.

## Transfer and start the isolated stack

On the online machine, create the **one-time runtime kit** in an empty folder. It contains the 12 default images plus one image per enabled profile, image IDs, offline Compose files, an environment template and checksums. Set the same `COMPOSE_PROFILES` in the destination environment file to start those services.

```bash
cloud/manager/save-images.sh /path/to/new/cloud-kit
```

Transfer the kit to the isolated workstation. Check the SHA256SUMS file against a trusted copy. Load using the same Podman account and machine that will run Compose. The runtime kit supplies the prebuilt manager. The two-image kit in B is needed only for rebuilding it from source.

```bash
cd /path/to/cloud-kit
bash load-images.sh
mkdir -p ~/enc-airgapped/{input,transfer}
cp example.env ~/enc-airgapped/.env
chmod 600 ~/enc-airgapped/.env
```

Set the passwords and the absolute path of the incoming package folder in `ENC_TRANSFER`. To import raw charts, set `ENC_INPUT` to the absolute source folder visible to the container engine. This can be on disk, removable media or a mounted share. The manager sees it read-only at `/input`. Package-only installations can omit `ENC_INPUT`. For LAN maps, set `ENC_GATEWAY_BIND` to the serving host address (or `0.0.0.0`) and `GEOSERVER_PUBLIC_URL` to the hostname and port clients use. The published gateway serves GeoServer routes including its authenticated administration interface. Apply your site's network policy and TLS termination there. The manager stays on localhost. On one workstation running both stacks, set different `ENC_PORT` and `ENC_MANAGER_PORT` and adjust the public URL on the second stack.

```bash
podman compose -p enc-airgapped --env-file ~/enc-airgapped/.env \
  -f compose.yml -f compose.airgapped.yml up -d
```

### Convert a local exchange on the isolated workstation

1. Place a producer ZIP or exchange folder in `ENC_INPUT`. Keep numbered updates such as `.001` beside their `.000` base cell. In **Add local source**, enter the container path, for example `/input/harbor.zip` or `/input/harbor`. Choose **Import exchange** and wait for **Saved**. You can now disconnect the source media.
2. Choose **Prepare catalog** on the saved exchange. The job builds the index, GeoPackages and edge databases and reports **Ready** with a cell count. You can start here for any exchange already in this manager library. Import, preparation and export also work when you start only the `manager` service.
3. Choose **Export cache only**. The manager writes the verified ZIP and its matching `.zip.sha256` under `/library/exports`. To publish on this workstation, start the Cloud services and select **Review local export → Deploy local export**. The receipt includes the checksum, a map preview and the viewer link.

To take a local export to another workstation, copy the pair from the manager container. Run the following in the kit directory, substituting the ZIP filename shown beside the saved exchange.

```bash
manager_id=$(podman ps -q --filter label=com.docker.compose.project=enc-airgapped \
  --filter label=com.docker.compose.service=manager)
package=replace-with-exported-name.zip
podman cp "$manager_id:/library/exports/$package" .
podman cp "$manager_id:/library/exports/$package.sha256" .
sha256sum -c "$package.sha256"
```

### Deploy an incoming package

Copy the tested **ZIP first, then its matching `.zip.sha256`**, both with their original filenames, into the destination transfer directory. The manager mounts it read-only. Choose **Review package → Deploy package**, then inspect the receipt, map preview and viewer. Compare the displayed SHA-256 with the source workstation's result. If startup is still in progress, wait for the Cloud services and click **Retry**. The manager verifies the whole ZIP, member hashes, runtime and cache index before publishing. Previous generations remain on disk. A failed publication attempts to restore the previous catalog. An interrupted publication is recovered on the next deployment. To return to a previous delivery, review and deploy its saved ZIP and checksum.

Persistent, project-scoped volumes hold the manager library, staging data, installed generations, Cloud resources, PostgreSQL, RabbitMQ and tiles. Only the manager writes installed generations. All GeoServer readers see them read-only under `/srv/enc/catalogues`. Use the same project name after restart. `podman compose ... down` preserves volumes. The `-v` switch removes them.

## Windows PowerShell with Podman Desktop

Use the **rootless** account of a running Linux/amd64 Podman machine and a Compose provider. In the Windows acceptance run, the rootful connection built the image but could not resolve service names on the internal network. The rootless connection provided service discovery and localhost forwarding. Keep the checkout on the guest Linux filesystem for executable bits and line endings. Place the kit, chart transfer folder and optional build-image archive on an accessible Windows drive. For a WSL-backed Podman machine, `C:\ENC` appears as `/mnt/c/ENC`. In the following PowerShell example replace the machine name and paths with your own. Use the same account/connection for the build, image load and Compose. [Podman machine mounts](https://docs.podman.io/en/latest/markdown/podman-machine-init.1.html)

```powershell
$Machine = 'podman-machine-default'
$GuestUser = 'user'  # the rootless Linux account on this machine
podman machine list
podman system connection list
podman machine ssh --username $GuestUser $Machine 'id; uname -m; df -h /; ls /mnt/c/ENC'
New-Item -ItemType Directory -Force C:\ENC\transfer,C:\ENC\input | Out-Null
podman machine ssh --username $GuestUser $Machine
```

At that **Linux shell prompt**, use A or B above. For B set `kit=/mnt/c/ENC/rebuild`. For A configure registry CA trust in the guest and use the internal OCI image references. Run the Bash smoke check in that same shell. Run the build and Compose with the same guest account so they share the local image store. [Podman build options](https://docs.podman.io/en/stable/markdown/podman-build.1.html)

To run the prebuilt offline stack entirely from PowerShell, prepare `C:\ENC\cloud-kit` and edit `C:\ENC\airgapped.env` from the kit's template. Set `ENC_TRANSFER=/mnt/c/ENC/transfer` for guest-side Compose. The following commands invoke the **guest's** Compose provider. Check `podman compose version` in the guest before disconnecting, or stage the provider with your workstation software. If the provider is installed only on Windows, use Windows-side `podman compose` with the local paths to the two YAML files and env file, and set the transfer bind source to the path supported by that provider.

```powershell
podman machine ssh --username $GuestUser $Machine 'bash /mnt/c/ENC/cloud-kit/load-images.sh'
podman machine ssh --username $GuestUser $Machine 'cd /mnt/c/ENC/cloud-kit && podman compose -p enc-airgapped --env-file /mnt/c/ENC/airgapped.env -f compose.yml -f compose.airgapped.yml up -d'
Invoke-RestMethod http://127.0.0.1:18765/api/state | Select-Object mode,packages
Start-Process http://127.0.0.1:18765/
```

For raw charts, set `ENC_INPUT=/mnt/c/ENC/input` in the guest-side Compose environment file before starting the manager. Copy a producer ZIP to `C:\ENC\input\harbor.zip` in Explorer and enter `/input/harbor.zip` in **Add local source**. Follow the local conversion steps above. To copy a local export back to Windows, use the guest Bash prompt and run the `podman ps` and `podman cp` commands above with `/mnt/c/ENC/transfer/` as the copy destination. Incoming prepared ZIP/sidecar pairs go directly in `C:\ENC\transfer`. The browser uses Windows localhost. LAN access to the gateway also depends on the Windows firewall and port forwarding.

## Rebuilding just the plugin

The service images and manager consume [the released JAR and SHA-256](../cloud/artifacts/). To rebuild it after Java or portrayal changes, preload the two pinned images listed in [jar.Dockerfile](../cloud/manager/jar.Dockerfile), then run `cloud/manager/rebuild-jar.sh` from the checkout. This compiles against the actual 3.0.0 service libraries and uses fixed timestamps and sorted entries. Rebuild the selected service images and the manager together, then produce a new infrastructure kit.

## Verified deployment with GDAL 3.13.3

On 2026-11-30, the online Linux manager prepared and tested three cache-only packages against GeoServer Cloud 3.0.0. A fresh rootless Windows Podman Desktop stack loaded the 12-image runtime kit and deployed those exact ZIPs from a Windows transfer folder on its internal container network. Both deployments used manager image ID `dd7e20e28169ad4e20f7de8a77119967964dc347ffacbfaea9e4351d4cbe5d4f`. Each ZIP contained zero original exchange cells.

| Delivery | Base files | Unique cells | SHA-256 of tested ZIP |
| --- | ---: | ---: | --- |
| NOAA US5NY1AI with its .001 update | 1 | 1 | `2d1beba8b675dbdca179cae9261a0c4e8b5f91f11adf11b6f28fef7b2f71948c` |
| Walloon inland waterways | 33 | 33 | `480ad150ef13f201c8af0490aeb1d4adfa178519c58f3b3e3bc83c7aefe1f2e5` |
| Czech Elbe and Vltava waterways | 61 | 60 | `8e4426b1e69c577f927c03be6b51155b3067fce1931726da2eaa9c827d9dcaaf` |

The Czech delivery contained two filenames for one byte-identical chart. The checksums above identify these particular exports. Use the online receipt for your own transfer.

- Both stacks returned WFS features for each delivery. All nine WMS images and nine WMTS tiles (day, dusk and night for each workspace) matched byte-for-byte across stacks. Each tile returned a cache miss followed by a hit. The manager's three day previews matched the WMS response hashes.
- The Windows manager rejected an incorrect ZIP checksum. A replacement package that rendered a blank chart triggered rollback. GeoServer's REST API confirmed the store pointed at the previous generation, and redeploying the original ZIP succeeded.
- The manager built with networking disabled on Linux and again inside the rootless Windows Podman machine using the two archived input images and the source tree. The rebuilt image reported GDAL 3.13.3 and Java edge-cache revision `454147d47262ab60`. The Artifactory commands use example registry paths. Registry credentials, private CA trust and site network access require verification at your installation.

The [v0.8.0 deployment guide](https://github.com/AShapira/geoserver-enc-plugin/blob/v0.8.0/docs/cloud-manager-airgap.md) records the previous GDAL 3.12.2 acceptance run.
