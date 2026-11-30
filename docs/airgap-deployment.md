# Transfer the S-57 extension and chart service

For the containerized manager and GeoServer Cloud **3.0.0**, follow [Build, test and deploy cache-only ENC packages](cloud-manager-airgap.md). The guide covers Windows Podman Desktop, Artifactory and fully disconnected builds.

On the connected machine run the exporter from the source checkout. The default transfer includes both standalone plugin ZIPs, the source and operator kit, the stock OSGeo 3.0.2 GDAL image and the matching operator image. The optional builder export also contains the JDK/Maven/GDAL builder and its populated Maven repository. Use matching Linux CPU architectures on both machines.

```bash
export CONTAINER_ENGINE=podman     # or docker
airgap/export.sh /transfer/enc --with-builder
./enc prepare --archive /path/to/cells.zip --out /transfer/exchange
```

Transfer the output directory and the prepared exchange. Verify the manifest and follow the [destination instructions](../airgap/START-HERE.md). Each plugin ZIP also has an individual SHA-256 file. To recompile with networking disabled, run these commands from the extracted kit with the transfer files one directory above it.

```bash
"$CONTAINER_ENGINE" load -i ../builder.tar
mkdir -p .runtime/plugin-maven
tar -xzf ../maven.tar.gz -C .runtime/plugin-maven
container/build-plugins.sh --offline
container/demo.sh --offline --empty --recreate
```

For a new chart edition, prepare and transfer the complete exchange directory, then run the same deploy command for its workspace. The operator stages and validates the new generation before switching the store. An offline rehearsal can use a single local exchange. The full NOAA launcher downloads chart inputs when its catalogue volume is empty.

To start the NOAA demo offline, stage the matched `ENCProdCat.xml` and `All_ENCs.zip` files in the catalogue volume’s `downloads/` directory. For the default container the volume name is `geoserver-enc-catalogue`. Run `container/demo.sh --offline` to index, publish, prewarm and seed that delivery. The offline launcher checks the preloaded images and archives before using them.

## Transfer a converted catalog

On the preparation machine, run `./enc manager --data-dir "$HOME/enc-library"`, prepare a saved exchange and choose an export mode.

- **Export cache only** packages the catalog index, converted GeoPackages, native edge data, publication metadata and reports. GeoServer reads each cell directly from its prepared files, including after a restart. Keep the source exchange on the preparation machine for future updates or reconversion. You can export an existing prepared generation.
- **Export for transfer** also includes the original base cells and updates.

Take the chosen ZIP and its displayed SHA-256 to the destination. For cache-only packages, install a plugin and deploy tools with cache-only support. Deployment checks the conversion recipe, GDAL version, dictionary and edge-data revision before publication.

After starting the destination server with `container/demo.sh --offline --empty`, run:

```bash
sha256sum /transfer/catalog.zip   # Compare with the checksum shown at export.
./enc deploy --prepared /transfer/catalog.zip
```

Deployment verifies the file hashes and publishes the workspace recorded in the package. A cache-only export installs in its own generation directory so a full export of the same charts can coexist with it. Repeating the command verifies the installed generation and retries publication. A different workspace name changes the cache keys. To use another workspace, deploy the source exchange through the regular preparation workflow.

### Cache-only deployment rehearsal

On 30 November 2026, a fresh Linux/Podman GeoServer 3.0.2 instance with GDAL 3.12.2 served the Lower Danube cache-only package using preloaded images and empty volumes. The rehearsal used the cache-only plugin and deploy tools from the working tree. The tagged v0.6.0 release predates this feature.

For an isolated rehearsal, choose an unused container name and set `ENC_NETWORK=none` when creating the server. Run map checks from inside the container using loopback. For example, this request uses the Lower Danube catalog's saved Sulina view. The first preview extent printed by deploy returned a single-color image for this dataset.

```bash
export ENC_CONTAINER=enc-cache-only-rehearsal
ENC_NETWORK=none container/demo.sh --offline --empty
./enc deploy --prepared /transfer/catalog.zip
podman inspect --format '{{.HostConfig.NetworkMode}}' "$ENC_CONTAINER"  # Expect none.
podman exec "$ENC_CONTAINER" curl -fsS \
  'http://127.0.0.1:8080/geoserver/wms?service=WMS&version=1.1.1&request=GetMap&layers=ro_danube:chart_day&styles=&srs=EPSG:4326&bbox=29.665537,45.156142,29.669537,45.158942&width=1000&height=1000&format=image/png' > sulina-day.png
```

The ZIP matched the manager's SHA-256 (`9dfeb3397329b36b1fcd9cdceaf0c284bcc801b03997875968ddc5ce0d898c41`). It contained 177 GeoPackages and 177 edge databases. The destination chart volumes contained zero S-57 base cells. Day, dusk and night WMS requests each returned a nonblank 1000 × 1000 PNG. A zoom-16 WMTS day tile returned a nonblank 256 × 256 PNG. All four responses matched byte for byte after restarting GeoServer. Redeployment selected the same generation and reported it was already serving.
