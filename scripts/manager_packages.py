"""Transfer-folder packages and recoverable publication to GeoServer Cloud."""
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
import zipfile

from prepared import CACHE_FORMAT, HEX, PROFILE, header, install, runtime, transfer

TRANSFER = Path('/transfer')
INSTALLED = Path('/srv/enc/catalogues')


def mode():
    return os.environ.get('ENC_MANAGER_MODE', 'standalone')


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False))
    temporary.replace(path)


def read_checksum(name, directory=None):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,230}\.zip', name):
        raise ValueError('Choose a package ZIP filename')
    path = (directory or TRANSFER)/name
    sidecar = path.with_name(name+'.sha256')
    if path.is_symlink() or sidecar.is_symlink() or not path.is_file() or not sidecar.is_file():
        raise ValueError('The package ZIP and its SHA-256 file must both be present')
    if sidecar.stat().st_size > 1024:
        raise ValueError('Invalid SHA-256 file')
    parts = sidecar.read_text().strip().split(maxsplit=1)
    if len(parts) != 2 or not re.fullmatch(HEX, parts[0]) or parts[1].lstrip('*') != name:
        raise ValueError('Invalid SHA-256 or filename in '+sidecar.name)
    return parts[0]


def list_packages():
    return [p.name for p in sorted(TRANSFER.glob('*.zip')) if p.with_name(p.name+'.sha256').is_file()]


def inspect_package(name, directory=None):
    checksum = read_checksum(name, directory)
    with zipfile.ZipFile((directory or TRANSFER)/name) as archive:
        data = header(archive)
        if data['format'] != CACHE_FORMAT:
            raise ValueError('Choose an ENC cache-only transfer package')
        report = json.loads(archive.read('catalogue-report.json'))
        profile = json.loads(archive.read(PROFILE))
    if not isinstance(report, dict) or not isinstance(profile, dict):
        raise ValueError('Invalid package report or attribution profile')
    return {**{k: data[k] for k in ('workspace','generation','title')}, 'sha256': checksum,
            'cells':report.get('indexed_cells'), 'attribution':profile.get('attribution', '')}


def registry():
    path = Path(os.environ['GEOSERVER_DATA_DIR'])/'www/enc-sources.json'
    return json.loads(path.read_text()) if path.exists() else {}


def finish(journal, item):
    root = journal.parent
    ws = item['workspace']
    preview = root/'pending-preview.png'
    if preview.exists():
        preview.replace(root/(ws+'-preview.png'))
    write_json(root/(ws+'-receipt.json'), item['verified'])
    journal.unlink()


def prune_types(server, ws, desired):
    # Only the chart datastore of this manager-owned workspace is reconciled.
    path = f'/rest/workspaces/{ws}/datastores/chart/featuretypes'
    types = json.loads(server.request('GET', path+'.json')).get('featureTypes') or {}
    for feature in types.get('featureType', []):
        name = feature['name']
        if name not in desired:
            server.request('DELETE', path+'/'+quote(name, safe='')+'?recurse=true')


def restore(journal):
    from publish import Server, publish_catalogue
    item = json.loads(journal.read_text())
    ws = item['workspace']
    if 'verified' in item:
        finish(journal, item)
        return
    server = Server(os.environ['GEOSERVER_URL'], 'admin', os.environ['GEOSERVER_PASSWORD'])
    if item['previous']:
        record = item['previous']
        directory = INSTALLED/ws/record['generation']
        (directory/'.publishing').touch()
        profile = json.loads((directory/PROFILE).read_text())
        publish_catalogue(directory, ws, record['title'], {**profile, 'view':record['view']})
        prune_types(server, ws, json.loads((directory/'portrayal-day/publication.json').read_text())['layers'])
    elif item['new']:
        path = '/rest/workspaces/'+ws
        for palette in ('day','dusk','night'):
            tile = f'/gwc/rest/layers/{ws}:chart_{palette}.xml'
            if server.exists(tile):
                server.request('DELETE', tile)
        if server.exists(path+'.json'):
            server.request('DELETE',path+'?recurse=true')
        records = registry()
        if ws in records:
            del records[ws]
            write_json(Path(os.environ['GEOSERVER_DATA_DIR'])/'www/enc-sources.json', records)
    journal.unlink()


def detailed_view(directory):
    from osgeo import ogr
    with sqlite3.connect(directory/'catalogue.sqlite') as db:
        candidate = db.execute("""SELECT cache_key, class FROM cells JOIN cell_classes ON cell=name
            WHERE class IN ('DEPARE','i_depare','FAIRWY') AND features>0
            ORDER BY features DESC, name, class LIMIT 1""").fetchone()
    if not candidate:
        raise ValueError('No depth or fairway features for the chart preview')
    key, layer = candidate
    ds = ogr.Open(str(directory/'cache'/(key+'.gpkg')))
    for f in ds.GetLayerByName(layer):
        geom = f.GetGeometryRef()
        if geom and not geom.IsEmpty():
            point = geom.PointOnSurface()
            return [point.GetX(), point.GetY(), 16]
    raise ValueError('Preview features have no usable geometry')


def wait_for_catalog(server):
    deadline = time.monotonic() + 180
    while True:
        try:
            server.request('GET', '/rest/workspaces.json')
            return
        except (RuntimeError, URLError) as error:
            cause = error.__cause__
            if isinstance(cause, HTTPError) and cause.code not in (500, 502, 503, 504):
                raise
            if time.monotonic() >= deadline:
                raise
            print('Waiting for the Cloud catalog service', flush=True)
            time.sleep(3)


def deploy(root, name, checksum, current=None, package_dir=None):
    from publish import Server, publish_catalogue
    from catalogue_smoke import BlankChartError
    from check_sources import check
    url = os.environ['GEOSERVER_URL']
    server = Server(url,'admin',os.environ['GEOSERVER_PASSWORD'])
    journal = root/'pending-publication.json'
    if journal.exists():
        wait_for_catalog(server)
        print('Restoring interrupted publication', flush=True)
        restore(journal)
    details = inspect_package(name, package_dir)
    if checksum != details['sha256']:
        raise ValueError('The package checksum changed. Review the package again.')
    ws = details['workspace']
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        copy = Path(tmp)/'package.zip'
        with ((package_dir or TRANSFER)/name).open('rb') as source, copy.open('wb') as dest:
            if transfer(source, dest) != checksum:
                raise ValueError('Transfer ZIP checksum mismatch')
        directory = install(copy, ws, runtime(), INSTALLED)
        if directory.name != details['generation']:
            raise ValueError('Transfer changed during import')
    records = registry()
    previous = records.get(ws)
    if current is not None and current != (previous or {}).get('generation', ''):
        raise ValueError('The published generation changed. Review the package again.')
    wait_for_catalog(server)
    exists = server.exists('/rest/workspaces/'+ws+'.json')
    if exists and not previous:
        raise ValueError('The workspace already exists outside the manager: '+ws)
    profile = json.loads((directory/PROFILE).read_text())
    transaction = dict(workspace=ws, previous=previous, new=not exists)
    write_json(journal, transaction)
    try:
        publish_catalogue(directory, ws, details['title'], profile)
        record = registry()[ws]
        manifest = json.loads((directory/'portrayal-day/publication.json').read_text())
        if previous and previous['generation'] != directory.name:
            prune_types(server, ws, manifest['layers'])
        cls = next(iter(manifest['layers']))
        query = urlencode(dict(service='WFS', version='2.0.0', request='GetFeature',
                               typeNames=ws+':'+cls, count=1, outputFormat='application/json'))
        if not json.loads(server.request('GET', '/wfs?'+query))['features']:
            raise ValueError('Published WFS feature type is empty: '+cls)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            preview = Path(tmp)
            try:
                receipt = check(url, ws, record['view'], preview)
            except BlankChartError:
                if 'view' in profile:
                    raise
                print('Checking a preview centered on a depth or fairway feature', flush=True)
                record['view'] = detailed_view(directory)
                receipt = check(url, ws, record['view'], preview)
                updated = registry()
                updated[ws] = record
                write_json(Path(os.environ['GEOSERVER_DATA_DIR'])/'www/enc-sources.json', updated)
            (preview/(ws+'-day.png')).replace(root/'pending-preview.png')
        transaction['verified'] = {**details, **receipt, 'wfs':cls}
        write_json(journal, transaction)
    except Exception:
        print('Publication check failed. Restoring the previous catalog.', flush=True)
        restore(journal)
        raise
    finish(journal, transaction)
    print('Verified WFS, day/dusk/night WMS and cached WMTS', flush=True)
