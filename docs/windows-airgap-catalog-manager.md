# ENC catalog manager v0.6.0 on an air-gapped Windows workstation

For the containerized manager and GeoServer Cloud **3.0.0**, follow [Build, test and deploy cache-only ENC packages](cloud-manager-airgap.md). The guide covers Windows Podman Desktop, Artifactory and fully disconnected builds.

**Goal.** Build the conversion plugin from local source, run the catalog manager, import one sample S-57 exchange, and produce a verified transfer ZIP. The Windows browser supplies the UI. The Python manager, Podman CLI, build scripts and data directory live together inside the existing Podman Linux machine. GeoServer can stay stopped.

**Instructions for the local LLM.** Run each numbered step in order. The headings identify the shell. Substitute paths from the workstation inventory. Use the existing Podman machine and a fresh working directory for the first installation. Keep the machine disconnected. If an input is missing, report the exact installed image, file, or dependency that is needed. Record the final catalog path, cell count, export path and SHA-256. On subsequent runs, reuse the library and skip the completed setup steps.

## 1. Inventory the offline inputs

| Input | What to look for |
| --- | --- |
| Source | Release `v0.6.0`, commit `deef86107220459083d2120b1da2fb10b97fe06b`. The tree contains `enc`, `manager/`, `scripts/`, `container/`, `src/`, `portrayal/upstream/` and `pom.xml`. |
| Linux images | Runtime base `docker.osgeo.org/geoserver:3.0.2-gdal`, project operator `localhost/enc-operator:3.0.2`, project builder `localhost/enc-builder:3.13.3`. They must run on the machine’s Linux CPU architecture. They may already be loaded or available as `stock.tar`, `operator.tar` and `builder.tar`. |
| Java dependencies | `maven.tar.gz` from the project’s offline build kit, or a populated Maven repository from a successful build of both plugin profiles. This is separate from the three images. |
| Chart input | A producer ZIP or extracted directory of unencrypted S-57 cells. Keep each `.000` base cell with its numbered updates and auxiliary files. A converted GeoPackage or a manager transfer ZIP serves a different purpose. |
| Local tools | PowerShell, Podman and Windows OpenSSH client (`ssh.exe`, `scp.exe`). In the Linux machine, Bash, Python 3 with SQLite, Podman, tar, and GNU coreutils. Python 3.12 works. Node, npm and a Java installation on Windows are unnecessary. |

**If “all external images” means upstream base images only:** check for the two `localhost/enc-*` project images explicitly. The release Dockerfiles install additional OS packages with APT. Upstream images alone do not supply the complete offline build. The project’s `airgap/export.sh … --with-builder` produces all three image archives and the Maven cache on a staging system. Ask for the missing artifacts from that export if needed. If your source kit already includes the release-built `dist/geoserver-3.0.2-s57-plugin.zip` and its checksum, you may instead run the manager using that plugin and the stock/operator images. In that case skip the Maven build and record that the plugin was supplied prebuilt.

## 2. Inspect the existing machine — Windows PowerShell

The examples use `C:\ENC\inbox` for local transfer files. Choose the actual machine name from the first command. Run `podman machine start $Machine` only if the listed machine is stopped.

```powershell
podman machine list
$Machine = 'podman-machine-default'
$Inbox = 'C:\ENC\inbox'
New-Item -ItemType Directory -Force $Inbox | Out-Null
Get-Command podman, ssh.exe, scp.exe

$Info = @(podman machine inspect $Machine | ConvertFrom-Json)[0]
$VmUser = $Info.SSHConfig.RemoteUsername
$Key = $Info.SSHConfig.IdentityPath
$SshPort = $Info.SSHConfig.Port
$Login = "$VmUser@127.0.0.1"
ssh.exe -i $Key -p $SshPort $Login 'id; uname -m; command -v bash python3 podman tar sha256sum; df -h "$HOME"'
```

Use the machine’s existing SSH identity. A first-time host-key prompt may appear. Check that the account can write to its home and run Linux Podman. Allow space there for image imports, the Maven cache, snapshots, converted data and exports. Keep the build tree and library on the guest Linux filesystem so executable bits, file locks and container bind mounts all work.

## 3. Copy the source, dependencies and sample into the guest — Windows PowerShell

For a Git checkout containing the release tag, create a tar from the local Git objects. This preserves release line endings and executable bits. This command uses no network.

```powershell
$Repo = 'C:\ENC\geoserver-enc-plugin'
git -C $Repo rev-parse 'v0.6.0^{commit}'
git -C $Repo archive --format=tar --output="$Inbox\source.tar" v0.6.0
```

For a supplied source folder without Git metadata, use the following **instead**. Set `$Repo` to the folder containing `pom.xml`. This list includes the inputs used by the build and manager. For a release source tar already laid out at its root, simply place it in the inbox as `source.tar`.

```powershell
tar.exe -cf "$Inbox\source.tar" -C $Repo enc pom.xml LICENSE NOTICE.md manager scripts container src portrayal
```

Place the sample ZIP in the inbox as `sample.zip`, and the Maven cache archive as `maven.tar.gz`. For an extracted sample, package the entire exchange folder using `tar.exe -cf "$Inbox\sample-exchange.tar" -C 'C:\path\to\exchange' .` and transfer that tar in place of `sample.zip`. Retain the supplier checksums when available.

```powershell
Set-Location $Inbox
ssh.exe -i $Key -p $SshPort $Login 'mkdir -p "$HOME/enc-inbox"'
scp.exe -i $Key -P $SshPort .\source.tar .\maven.tar.gz .\sample.zip "${Login}:enc-inbox/"
```

Copy any missing image archives the same way. For example, when all three need loading:

```powershell
scp.exe -i $Key -P $SshPort .\stock.tar .\operator.tar .\builder.tar "${Login}:enc-inbox/"
```

If the inbox already contains an official `enc-kit.zip` from **v0.6.0**, you may transfer that in place of `source.tar`. In step 4 extract it with `unzip "$IN/enc-kit.zip" -d "$APP"` and run `(cd "$APP" && sha256sum -c SHA256SUMS)`. The kit includes the source and prebuilt plugins. A supplier’s outer `SHA256SUMS` can also be checked from the inbox when all its named files are present. The sample chart is a separate input.

## 4. Set up the build tree — Linux Bash inside the Podman machine

Enter the Linux machine from the same PowerShell session:

```powershell
podman machine ssh --username $VmUser $Machine
```

Run the rest of this step in Bash. Keep these variables for the following steps. The example assumes a first installation from `source.tar`.

```bash
set -euo pipefail
export CONTAINER_ENGINE=podman
WORK="$HOME/enc-work-v060"
IN="$HOME/enc-inbox"
APP="$WORK/source"
LIB="$WORK/library"
export ENC_MAVEN_CACHE="$WORK/maven"
mkdir -p "$APP" "$LIB" "$ENC_MAVEN_CACHE" "$WORK/input"
tar -xf "$IN/source.tar" -C "$APP"
cd "$APP"

python3 -c 'import sys, sqlite3, fcntl, zipfile; from pathlib import Path; assert hasattr(Path, "is_relative_to"); print(sys.version, sqlite3.sqlite_version)'
test -f manager/index.html
test -f scripts/prepared.py
test -f portrayal/upstream/chartsymbols.xml
python3 -c 'import xml.etree.ElementTree as E; assert E.parse("pom.xml").getroot().findtext("{*}version") == "0.6.0"'
chmod +x enc container/build-plugins.sh container/runtime.sh scripts/ogr_inland.py
podman info --format '{{.Host.Arch}} rootless={{.Host.Security.Rootless}}'
```

Use the same Linux account and image store for loading, building and running. If the Linux Python check fails, provision a compatible guest Python from local installation media, or run this procedure in an existing WSL2 Linux distribution with Python and its own working native Podman engine. In that alternative, load the images in that distribution, keep its files in its Linux home, and open the UI through WSL’s Windows localhost forwarding. The manager imports POSIX `fcntl` and passes file descriptors to workers, so ordinary Windows Python cannot run this release.

Inspect the images from **this Bash shell** and load only the missing ones:

```bash
stock=docker.osgeo.org/geoserver:3.0.2-gdal
operator=localhost/enc-operator:3.0.2
builder=localhost/enc-builder:3.13.3
podman image exists "$stock"    || podman load -i "$IN/stock.tar"
podman image exists "$operator" || podman load -i "$IN/operator.tar"
podman image exists "$builder"  || podman load -i "$IN/builder.tar"
podman image inspect --format '{{.RepoTags}} {{.Architecture}}' "$stock" "$operator" "$builder"
```

For the prebuilt-plugin path, omit the builder check and load. If an archive loads under a different name, inspect its provenance and target, then tag the matching image with the exact expected name using `podman tag EXISTING_IMAGE EXPECTED_NAME`. A Windows-side image listing can show a different rootful or rootless store.

## 5. Build from source and initialize conversion — Linux Bash

```bash
cd "$APP"
tar -xzf "$IN/maven.tar.gz" -C "$ENC_MAVEN_CACHE"
test -d "$ENC_MAVEN_CACHE/org/apache/maven"

container/build-plugins.sh --offline 2>&1 | tee "$WORK/build.log"
(cd dist && sha256sum -c geoserver-2.28.0-s57-plugin.zip.sha256)
(cd dist && sha256sum -c geoserver-3.0.2-s57-plugin.zip.sha256)
container/runtime.sh --offline
```

The build compiles both GeoServer target profiles. Look for two Maven `BUILD SUCCESS` messages and the two plugin ZIPs in `dist/`. Maven uses its local repository in offline mode and the build container uses `--network none --pull=never`. The last command verifies the 3.0.2 ZIP and prepares its plugin JAR and inland dictionaries. The manager serves its bundled HTML and JavaScript directly from the source tree.

**Using a supplied prebuilt plugin:** run only `(cd dist && sha256sum -c geoserver-3.0.2-s57-plugin.zip.sha256)` and `container/runtime.sh --offline` in this step.

## 6. Stage the sample and start the manager — Linux Bash

For a ZIP:

```bash
cp "$IN/sample.zip" "$WORK/input/sample.zip"
SAMPLE="$WORK/input/sample.zip"
python3 -m zipfile -t "$SAMPLE"
```

For the directory packaged in step 3, use this block instead:

```bash
mkdir -p "$WORK/input/exchange"
tar -xf "$IN/sample-exchange.tar" -C "$WORK/input/exchange"
SAMPLE="$WORK/input/exchange"
find "$SAMPLE" -type f -name '*.000' -print -quit
```

Print the absolute source path, then start the foreground service:

```bash
printf 'Use this source location in the UI: %s\n' "$SAMPLE"
cd "$APP"
./enc manager --data-dir "$LIB" --port 18765
```

The terminal should print `ENC catalog manager: http://127.0.0.1:18765/`. Leave this shell open. The manager uses loopback inside the guest and its conversion containers run with networking disabled.

## 7. Open the Windows UI and prepare the catalog

In a **second Windows PowerShell**, first try:

```powershell
(Invoke-RestMethod 'http://127.0.0.1:18765/api/state').dataDir
```

An answer ending in `/enc-work-v060/library` identifies this instance. If Windows cannot reach it, open a localhost-only SSH tunnel. Recreate the SSH variables from step 2 in that shell and run:

```powershell
ssh.exe -i $Key -p $SshPort -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18765:127.0.0.1:18765 $Login
```

Leave the tunnel open. Use the same local and guest port because the manager checks the HTTP Host header. Then:

1. Open **http://127.0.0.1:18765/** in the Windows browser.
2. Choose **Add provider**. Paste the **absolute Linux path printed in step 6**. An optional display name is `Sample ENC`. Save.
3. Choose **Import exchange**. Wait for a saved snapshot. Use the local input on this installation; the built-in download actions contact public chart authorities.
4. Choose **Prepare catalog** on that snapshot. Follow the job log through indexing, GeoPackage conversion and edge processing. Success is **Ready** with a positive cell count.
5. Expand **File locations and checksum** for the catalog path. Choose **Export for transfer**. Record the package path and the SHA-256 shown in the UI.

### Shell-only alternative for a local LLM

Use this once **instead of** the five UI actions, in a second Linux Bash shell on the same machine. Set `SAMPLE` to the ZIP or directory actually staged. The script uses only Python’s standard library and the manager’s local v0.6.0 API. Running it again creates another provider and snapshot.

```bash
SAMPLE="$HOME/enc-work-v060/input/sample.zip"
python3 - "$SAMPLE" <<'PY'
import hashlib, json, sys, time
from pathlib import Path
from urllib.request import Request, urlopen

base = 'http://127.0.0.1:18765'
def api(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(base + path, data=data, headers={'Content-Type': 'application/json'})
    with urlopen(req, timeout=30) as response:
        return json.load(response)

sample = Path(sys.argv[1]).resolve(strict=True)
provider = api('/api/providers', {'name': 'Sample ENC', 'location': str(sample)})['id']
def job(action, snapshot=None):
    fields = {'provider': provider, 'action': action}
    if snapshot:
        fields['snapshot'] = snapshot
    key = api('/api/jobs', fields)['id']
    print(action, key, flush=True)
    while True:
        row = next(j for j in api('/api/state')['jobs'] if j['id'] == key)
        if row['status'] == 'complete':
            return key
        if row['status'] != 'running':
            raise SystemExit(str(row['error']) + '\n' + api('/api/logs/' + key)['log'])
        time.sleep(2)

snapshot = job('acquire')
job('prepare', snapshot)
job('export', snapshot)
state = api('/api/state')
s = next(x for x in state['snapshots'] if x['id'] == snapshot)
catalog = Path(state['dataDir'])/'catalogues'/provider/s['generation']
package = Path(s['package'])
with package.open('rb') as stream:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024*1024), b''):
        digest.update(block)
assert s['cells'] > 0 and (catalog/'catalogue.sqlite').is_file()
assert digest.hexdigest() == s['checksum']
print(json.dumps({'cells': s['cells'], 'catalog': str(catalog), 'package': str(package),
                  'sha256': s['checksum']}, indent=2))
PY
```

## 8. Copy the verified export back to Windows and restart later

In Windows PowerShell, use the SSH variables from step 2. Substitute the **full guest package path** reported by the UI or API.

```powershell
$GuestZip = '/replace/with/the/reported/package.zip'
$Out = 'C:\ENC\output'
New-Item -ItemType Directory -Force $Out | Out-Null
scp.exe -i $Key -P $SshPort "${Login}:$GuestZip" "$Out\catalog.zip"
if ($LASTEXITCODE -ne 0) { throw 'Catalog copy failed' }
(Get-FileHash "$Out\catalog.zip" -Algorithm SHA256).Hash
```

Compare the Windows hash with the recorded SHA-256, ignoring letter case. A match and a positive cell count complete the exercise. To restart, wait for active jobs to finish, stop the manager with Ctrl+C, and later run the following in the same guest account. Reopen the tunnel if it was used. The data directory holds providers, snapshots, job logs, converted catalogs and exports; preserve it when moving or replacing the VM.

```bash
cd "$HOME/enc-work-v060/source"
./enc manager --data-dir "$HOME/enc-work-v060/library" --port 18765
```

## Alternative when the Podman machine lacks host Python

Use this route if the workstation already has a WSL2 Linux distribution provisioned with Bash, Linux Python 3, GNU tools and a native Podman engine. List the installed distributions from PowerShell and enter the appropriate one, substituting its actual name:

```powershell
wsl.exe --list --verbose
$Distro = 'Ubuntu'
wsl.exe --distribution $Distro
```

In its Bash shell, set `IN=/mnt/c/ENC/inbox` in step 4 and run steps 4–6 there. Confirm `podman info` works in the distribution and load the image archives into that engine. Keep `WORK`, `APP`, `LIB` and the Maven cache under the distribution’s Linux home. The transfer inbox alone lives on the Windows drive. Use `http://127.0.0.1:18765/` from Windows when WSL localhost forwarding is enabled. For shell-only operation, enter the same distribution in a second terminal and run the API example locally. For handoff, copy the reported ZIP to a mounted Windows directory:

```bash
mkdir -p /mnt/c/ENC/output
cp "/actual/guest/path/from/the/manager.zip" /mnt/c/ENC/output/catalog.zip
sha256sum /mnt/c/ENC/output/catalog.zip
```

The SSH identity and tunnel from the Podman machine apply only to that machine. A separately installed WSL distribution has its own files, services and image storage.

## Troubleshooting by failure point

| Symptom | Check and recovery |
| --- | --- |
| Build wants an image or APT repository | Check the exact three image names in the guest user’s store. Use the offline build flag. The project builder and operator are derived images with packages already installed. |
| Maven reports an unresolved dependency in offline mode | Read the first missing coordinate in the build log. Point `ENC_MAVEN_CACHE` at the directory directly containing `org/` and the other group directories. A cache with a top-level `.m2/repository/` needs that inner directory. Restore a cache populated for both target profiles. |
| `python3` missing or `No module named fcntl` | Run the guest Python check from step 4. A Python executable installed only inside the operator container cannot launch the guest-host manager. |
| Script reports `bash\r`, `python3\r` or permission denied | Prefer the local Git archive in step 3. For a Windows working copy, restore LF endings on the copied shell/Python entry points and executable bits from step 4. Keep `scripts/ogr_inland.py` executable because GDAL conversion invokes it directly. |
| A container cannot read the source or write the Maven cache or output | Confirm the invoking guest account owns its working tree and use guest-native paths. On an enforcing SELinux guest, inspect denials. If labeling is the cause, apply a shared container label to the dedicated work tree with `podman run --rm --network none --pull=never -v "$WORK:/enc-work:z" --entrypoint /bin/true "$stock"`, then retry. Limit this to the dedicated tree. |
| Browser unreachable or HTTP 403 | From a second guest shell, run `python3 -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:18765/api/state').status)"`. A 200 isolates the issue to Windows forwarding. Check the tunnel identity and port, and use `127.0.0.1` in the browser. For a port collision, choose a free port for the manager, both tunnel endpoints, browser and API script together. |
| Import finds no base cells or cannot read the path | Use the guest path to a producer ZIP or a directory with real `.000` files. Unpack an outer delivery wrapper if it contains nested ZIPs. Keep adjacent numbered updates intact. |
| Conversion fails after a successful import | Open the selected job log or read the corresponding file in `library/logs/`. Fix the reported runtime, disk or chart error and retry the saved snapshot. A second source import is unnecessary. |

## Reference and verification

The source entry points for this procedure are `enc`, `scripts/catalog_manager.py`, `container/build-plugins.sh`, `container/runtime.sh` and `airgap/export.sh` in release v0.6.0. The Linux offline build was rehearsed with an archived copy of this tag, the three local amd64 images and a restored Maven cache. The shell-only example also imported and prepared sample cell US5NY1AI and verified its exported ZIP against the manager’s SHA-256. These checks ran on Linux. Windows SSH, machine configuration and browser forwarding must be checked on the target workstation.

Optional online references for the person assembling an offline kit: [release source](https://github.com/AShapira/geoserver-enc-plugin/tree/v0.6.0), [Podman machine SSH](https://docs.podman.io/en/latest/markdown/podman-machine-ssh.1.html), [Podman machine inspection](https://docs.podman.io/en/latest/markdown/podman-machine-inspect.1.html), and [Microsoft WSL localhost networking](https://learn.microsoft.com/en-us/windows/wsl/networking). The commands above can be used without opening these links.
