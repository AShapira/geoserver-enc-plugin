# Run the ENC manager with GeoServer Cloud 3.0.0

Use the **online manager** to acquire charts, prepare the catalog, export a cache-only ZIP, and test that ZIP on Cloud. At the destination, use the **airgapped manager** to review the same ZIP, install it, publish the layers, and verify the maps. The GeoServer administration UI can inspect the resulting store, layers and styles. The manager handles the package checksum, extraction, cache compatibility and publication.

## Workstation and build inputs

Use Linux/amd64 containers, Podman, a Compose provider, and a copy of this checkout including the binary under `cloud/artifacts`. The examples run in Bash from the repository root. For Windows with Podman Desktop, see the PowerShell instructions below. Allow space for all 12 runtime images, snapshots, prepared generations, installed generations, transfer ZIPs and tiles. NOAA's nationwide exchange is substantially larger than the individual inland sources.

| Input | Used for |
| --- | --- |
| GeoServer Cloud WMS **3.0.0**, amd64 manifest `sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059` | Manager base. It supplies Ubuntu 26.04 (resolute), Java 25 and the Cloud/GeoTools library classpath. |
| `python3`, `gdal-bin`, `gdal-data`, `python3-gdal`, `python3-pil` | HTTP manager and SQLite, S-57 conversion, Python GDAL bindings and PNG verification. The full amd64 installation transaction includes 116 new or upgraded Debian packages with versions and SHA-256 in [amd64.lock](../cloud/manager/amd64.lock). |
| [Compiled Cloud plugin and checksum](../cloud/artifacts/) | The manager and five Cloud service images use the same JAR. It contains the cache reader, styles and viewer. |
| Repository scripts, manager UI, cache recipe and inland dictionaries | Copied by the [manager Dockerfile](../cloud/manager/manager.Dockerfile). |

Mirror the Python bindings **as Ubuntu packages** alongside their native libraries. An Artifactory PyPI mirror alone cannot supply the GDAL executables, data files, native ABI or Java runtime. The manager build uses zero pip packages, Maven artifacts or compiler downloads.

## A. Build on the isolated network using Artifactory

1. In the connected environment, populate the internal OCI repository with the pinned linux/amd64 WMS image. Preserve its manifest digest when mirroring. Populate a signed Artifactory Debian repository with the exact package versions in the lock, including dependencies from Ubuntu resolute main/universe and updates/security as applicable. Retain a snapshot or a local repository so superseded versions stay available. Replicate the repository **and its signed index** into the isolated network. Obtain its URL, suite, components and trusted signing-key fingerprint from the administrator. [JFrog Debian repositories](https://docs.jfrog.com/artifactory/docs/debian-repositories)
2. Inside the isolated network, configure the Podman engine to trust the registry's HTTPS issuer. For a private CA on Linux, install the approved PEM at `/etc/containers/certs.d/<registry-host[:port]>/ca.crt` on the machine running Podman. Use `podman login registry.example.internal` if required. Choose the registry's actual repository path, then pull from the **internal** registry.

```bash
export BASE_IMAGE='registry.example.internal/enc/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059'
podman pull --platform linux/amd64 "$BASE_IMAGE"
podman image inspect --format '{{.Architecture}} {{.Digest}}' "$BASE_IMAGE"
(cd cloud/artifacts && sha256sum -c gs-s57-cloud-3.0.0.jar.sha256)
```

3. Create a private directory outside the checkout, for example `~/enc-build-secrets` (mode 0700). Save the repository configuration as `artifactory.sources` in this directory. The following example uses a virtual repository preserving Ubuntu's suites. Match the values advertised by your internal repository. For a local snapshot with one suite, list only that suite.

```text
Types: deb
URIs: https://packages.example.internal/artifactory/ubuntu-virtual
Suites: resolute resolute-updates resolute-security
Components: main universe
Architectures: amd64
Signed-By: /tmp/enc-archive.gpg
```

4. Save the trusted binary OpenPGP public keyring as `archive.gpg`. For an ASCII-armored key, inspect its fingerprint and use `gpg --dearmor --output archive.gpg archive.asc`. For a repository preserving Ubuntu's original signatures, set `Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg` and omit the `apt_key` secret. If the repository requires authentication, create a mode-0600 `apt.auth` in the private directory using the following APT auth.conf syntax. Keep tokens out of the URL, Dockerfile, Compose environment and build arguments.

```text
machine packages.example.internal/artifactory/ubuntu-virtual
login REPLACE_WITH_READ_ONLY_USER
password REPLACE_WITH_READ_ONLY_TOKEN
```

5. Build locally. Include the `apt_ca` secret for a private HTTPS CA and `apt_auth` for authenticated APT access. Omit optional secret arguments when their files are unnecessary. The registry trust in step 2 and APT's HTTPS trust inside the build are separate. Build secrets are mounted for one instruction. APT checks the signed metadata and the build checks every downloaded artifact against the lock before installation.

```bash
secrets_dir="$HOME/enc-build-secrets"
podman build --pull=never --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --build-arg DEPENDENCY_SOURCE=mirror \
  --secret "id=apt_sources,src=$secrets_dir/artifactory.sources" \
  --secret "id=apt_key,src=$secrets_dir/archive.gpg" \
  --secret "id=apt_auth,src=$secrets_dir/apt.auth" \
  --secret "id=apt_ca,src=$secrets_dir/ca.pem" \
  -f cloud/manager/manager.Dockerfile -t localhost/enc-manager:3.0.0 .
```

For a version resolution error, locate the missing package/version in the lock and add it to the signed internal snapshot. For a TLS error, check the hostname and CA on the side making the request. A hash mismatch means the package bytes differ from the approved build inputs.

## B. Build with no network access during the build

On a connected Linux/amd64 staging machine, obtain the exact base and use its APT database to download the locked native closure into an empty folder. Retain the image archive, dependency folder and source checkout together. Obtain the checksum manifest over your trusted transfer channel.

```bash
base='docker.io/geoservercloud/geoserver-cloud-wms:3.0.0@sha256:f9a8ef21edecb76fcbcb58b115fece795782967b8fa66cd6d8db134d326c8059'
podman pull "$base"
export BASE_IMAGE="$base"
mkdir -p /path/to/rebuild
cloud/manager/stage-debs.sh /path/to/rebuild/debs
podman tag "$base" localhost/enc-wms-base:3.0.0
podman save -o /path/to/rebuild/wms-base.tar localhost/enc-wms-base:3.0.0
(cd /path/to/rebuild && sha256sum wms-base.tar debs/*.deb > SHA256SUMS)
git archive --format=tar -o /path/to/rebuild/source.tar HEAD
(cd /path/to/rebuild && sha256sum source.tar >> SHA256SUMS)
```

In the air gap, verify before loading, extract the checkout, and run the build from its root. This path also works when the base was pulled from internal Artifactory and the locked debs were transferred independently.

```bash
kit=/path/to/rebuild
(cd "$kit" && sha256sum -c SHA256SUMS)
podman load -i "$kit/wms-base.tar"
mkdir -p ~/enc-cloud-src
tar -xf "$kit/source.tar" -C ~/enc-cloud-src
cd ~/enc-cloud-src
podman build --pull=never --network none --build-arg BASE_IMAGE=localhost/enc-wms-base:3.0.0 \
  -v "$kit/debs:/run/enc-debs:ro" -f cloud/manager/manager.Dockerfile \
  -t localhost/enc-manager:3.0.0 .
```

Check either image independently of Cloud. Expect Python, the S-57 and GPKG drivers, four cache runtime fields and a 16-hex-character edge revision.

```bash
podman run --rm --pull=never --network none --entrypoint sh localhost/enc-manager:3.0.0 -ec '
  python3 --version
  ogrinfo --format S57 >/dev/null
  ogrinfo --format GPKG >/dev/null
  cd /opt/enc/scripts
  python3 -c "from prepared import runtime,cache_reader_revision; print(runtime(),cache_reader_revision())"
'
```

## Start the online manager and Cloud

Build the manager using A or B. For the initial online build you can also run B's staging and build commands on the same machine. Prepare the tagged service bases and infrastructure images once. The service build adds the checked-in JAR to REST, WMS, WFS, Web UI and GWC, and adds the viewer route to the tagged config server.

```bash
for svc in wms rest webui wfs gwc config gateway; do
  podman pull "docker.io/geoservercloud/geoserver-cloud-$svc:3.0.0"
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

To run only acquisition and export, append `manager` to the Compose command. Start the rest of the stack before testing a package.

Open [the catalog manager](http://127.0.0.1:18765). Select a built-in provider, import a selection from the source atlas, or add a local source under `/input`. For example, select Walloon and Czech inland waterways in the atlas and import the JSON. The built-in NOAA provider already supplies the regional NOAA charts. Choose **Download exchange** (or **Import exchange**), **Prepare catalog**, then **Export cache only**. Open **Transfer packages → Review package → Test package**. Wait for **complete** and inspect the day preview and viewer. The test installs the *exported ZIP*, checks a WFS feature, renders day/dusk/night WMS and verifies repeated WMTS tile hits. Job history retains the log. The ZIP includes the converted GeoPackages, edge databases, inventory and attribution profile. Original exchange cells stay in the online library.

## Transfer and start the isolated stack

On the online machine, create the **one-time runtime kit** in an empty folder. It contains the 12 resolved images, image IDs, offline Compose files, an environment template and checksums.

```bash
cloud/manager/save-images.sh /path/to/new/cloud-kit
```

Transfer the kit to the isolated workstation. Check the SHA256SUMS file against a trusted copy. Load using the same Podman account and machine that will run Compose. If building the manager locally, load the infrastructure kit **first**, then build and tag the local manager using A or B.

```bash
cd /path/to/cloud-kit
bash load-images.sh
mkdir -p ~/enc-airgapped/transfer
cp example.env ~/enc-airgapped/.env
chmod 600 ~/enc-airgapped/.env
```

Set the passwords and `ENC_TRANSFER` in the destination environment file. For LAN maps, set `ENC_GATEWAY_BIND` to the serving host address (or `0.0.0.0`) and `GEOSERVER_PUBLIC_URL` to the hostname and port clients use. The published gateway serves GeoServer routes including its authenticated administration interface. Apply your site's network policy and TLS termination there. The manager stays on localhost. On one workstation running both stacks, set different `ENC_PORT` and `ENC_MANAGER_PORT` and adjust the public URL on the second stack.

```bash
podman compose -p enc-airgapped --env-file ~/enc-airgapped/.env \
  -f compose.yml -f compose.airgapped.yml up -d
```

For each chart delivery, copy the tested **ZIP first, then its matching `.zip.sha256`**, both with their original filenames, into the destination transfer directory. The manager mounts it read-only. Open the manager on the destination, choose **Review package → Deploy package**, then inspect the receipt, map preview and viewer. Compare the displayed SHA-256 with the online result. If startup is still in progress, wait for the Cloud services and click **Retry**. The manager verifies the whole ZIP, member hashes, runtime and cache index before publishing. Previous generations remain on disk. A failed publication attempts to restore the previous catalog. An interrupted publication is recovered on the next deployment. To intentionally return to a previous delivery, review and deploy its saved ZIP and checksum.

Persistent, project-scoped volumes hold the manager library, staging data, installed generations, Cloud resources, PostgreSQL, RabbitMQ and tiles. Only the manager writes installed generations. All five GeoServer readers see them read-only under `/srv/enc/catalogues`. Use the same project name after restart. `podman compose ... down` preserves volumes. The `-v` switch removes them.

## Windows PowerShell with Podman Desktop

Use the **rootless** account of a running Linux/amd64 Podman machine and a Compose provider. In the Windows acceptance run, the rootful connection built the image but could not resolve service names on the internal network. The rootless connection provided service discovery and localhost forwarding. Keep the checkout on the guest Linux filesystem for executable bits and line endings. Place the kit, chart transfer folder and optional deb bundle on an accessible Windows drive. For a WSL-backed Podman machine, `C:\ENC` appears as `/mnt/c/ENC`. In the following PowerShell example replace the machine name and paths with your own. Use the same account/connection for the build, image load and Compose. [Podman machine mounts](https://docs.podman.io/en/latest/markdown/podman-machine-init.1.html)

```powershell
$Machine = 'podman-machine-default'
$GuestUser = 'user'  # the rootless Linux account on this machine
podman machine list
podman system connection list
podman machine ssh --username $GuestUser $Machine 'id; uname -m; df -h /; ls /mnt/c/ENC'
New-Item -ItemType Directory -Force C:\ENC\transfer | Out-Null
podman machine ssh --username $GuestUser $Machine
```

At that **Linux shell prompt**, use A or B above. For B set `kit=/mnt/c/ENC/rebuild`. For A keep the APT secrets in the guest account's private directory and configure registry CA trust in the guest. Run the Bash smoke check in that same shell. Use the full Linux Podman client there for build bind mounts and secrets. [Podman build options](https://docs.podman.io/en/stable/markdown/podman-build.1.html)

To run the prebuilt offline stack entirely from PowerShell, prepare `C:\ENC\cloud-kit` and edit `C:\ENC\airgapped.env` from the kit's template. Set `ENC_TRANSFER=/mnt/c/ENC/transfer` for guest-side Compose. The following commands invoke the **guest's** Compose provider. Check `podman compose version` in the guest before disconnecting, or stage the provider with your workstation software. If the provider is installed only on Windows, use Windows-side `podman compose` with the local paths to the two YAML files and env file, and set the transfer bind source to the path supported by that provider.

```powershell
podman machine ssh --username $GuestUser $Machine 'bash /mnt/c/ENC/cloud-kit/load-images.sh'
podman machine ssh --username $GuestUser $Machine 'cd /mnt/c/ENC/cloud-kit && podman compose -p enc-airgapped --env-file /mnt/c/ENC/airgapped.env -f compose.yml -f compose.airgapped.yml up -d'
Invoke-RestMethod http://127.0.0.1:18765/api/state | Select-Object mode,packages
Start-Process http://127.0.0.1:18765/
```

Copy subsequent ZIP/sidecar pairs in Explorer to `C:\ENC\transfer`. The browser uses Windows localhost. LAN access to the gateway additionally depends on the Windows firewall and the chosen WSL/Podman port forwarding. Verify the public viewer URL from the actual client network.

## Rebuilding just the plugin

The service images and manager consume [the released JAR and SHA-256](../cloud/artifacts/). To rebuild it after Java or portrayal changes, preload the two pinned images listed in [jar.Dockerfile](../cloud/manager/jar.Dockerfile), then run `cloud/manager/rebuild-jar.sh` from the checkout. This compiles against the actual 3.0.0 service libraries and uses fixed timestamps and sorted entries. Rebuild all five service images and the manager together, then produce a new infrastructure kit.

## Acceptance results, 30 November 2026

Two separate Linux Podman projects received the same transfer ZIPs. The destination had a fresh PostgreSQL catalog, private volumes and an internal-only network. Its five GeoServer readers had read-only mounts for installed charts. A separate Windows WSL-backed Podman Desktop machine loaded the 12-image kit and rebuilt the manager from the base and deb bundle with networking disabled. PowerShell reached its rootless manager and gateway over Windows localhost and deployed all three packages from a Windows transfer directory.

| Transfer | Delivered base files | Unique indexed cells | Verified package SHA-256 |
| --- | ---: | ---: | --- |
| NOAA US5NY1AI with its .001 update | 1 | 1 | `f0e70a8a11d2d678c7d003f48e16d00e77a443ea419dea7c6842e5ed5921a5e0` |
| Walloon waterways | 33 | 33 | `75146fb861395716e59e74e7ca1106aa4fe14bcd7e4c0f0578dacca12cb70ad9` |
| Czech waterways | 61 | 60 | `613dd55bbf69f35116a9b0556c352dc81a566764110a4c068c1a481b9ee32a21` |

The Czech delivery included two filenames for one byte-identical chart. The manager preserved both originals in its acquisition snapshot and indexed the unique update chain once. Each ZIP contained zero exchange files. Package SHA-256 identifies the specific export in this test. A new export has its own checksum.

- All three workspaces returned WFS features and distinct day, dusk and night WMS and WMTS images. Each palette's WMS and WMTS image hashes matched between the two Linux stacks. After tile truncation, each NOAA sample palette returned a WMTS `MISS` followed by a byte-identical `HIT`.
- All three packages passed again after the manager and Cloud services restarted. Browser checks covered package review, mode-specific actions and visible chart previews.
- A deliberately incorrect ZIP checksum failed before publication. A replacement with an empty preview rolled back. A valid replacement and an intentional return to the earlier ZIP both passed. Killing the manager during a replacement left an interrupted job. The next deployment recovered the journal and verified the original chart.
- Both build paths passed. The mirror test used a private signed APT fixture with HTTPS, a private CA and basic authentication. Customer Artifactory URLs, tokens, and LAN firewall policies are site-specific and were outside this test. An independent clean JAR rebuild produced the checked-in SHA-256.
