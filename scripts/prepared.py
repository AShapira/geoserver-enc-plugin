"""Export and install versioned offline catalog packages using the plugin's cache layout."""
from contextlib import closing
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

from cache_key import snapshot_path
from deployment import ROOT, SCRIPT, generation_id, java_classpath, locked, stage
from exchange import manifest, tree_digest
from providers import sha

FORMAT = 'enc-prepared-1'
CACHE_FORMAT = 'enc-prepared-cache-1'
CACHE_INDEX = 'enc-catalogue-cache-1'
PROFILE = 'catalog-profile.json'
HEX = r'[0-9a-f]{64}'
WORKSPACE = r'[A-Za-z][A-Za-z0-9_]*'
REPORTS = {'.validated', 'catalogue.sqlite', 'catalogue-report.json', 'edge-report.log',
           'cache/warm-report.json'}
CACHE_FILE = rf'cache/{HEX}(?:\.gpkg|-[0-9a-f]{{16}}\.edges\.sqlite)'


def runtime():
    assets = Path('/opt/enc/s57')
    return {
        'plugin': sha(assets/'gs-s57.jar'),
        'gdal': subprocess.check_output([SCRIPT/'ogr_inland.py', '--version'], text=True).strip(),
        'dictionary': {p.name: sha(p) for p in sorted(assets.glob('*.csv'))},
        'recipe': sha(SCRIPT.parent/'src/main/resources/org/enc/geoserver/cache-recipe.txt'),
    }


def valid_member(name, package_format=FORMAT):
    path = PurePosixPath(name)
    if str(path) != name or path.is_absolute() or '..' in path.parts or '\\' in name:
        return False
    if name in REPORTS or re.fullmatch(CACHE_FILE, name):
        return True
    return name == PROFILE if package_format == CACHE_FORMAT else name.startswith('exchange/')


def transfer(source, dest=None):
    digest = hashlib.sha256()
    while block := source.read(1024 * 1024):
        digest.update(block)
        if dest is not None:
            dest.write(block)
    return digest.hexdigest()


def header(archive):
    data = json.loads(archive.read('prepared.json'))
    if (not isinstance(data, dict) or data.get('format') not in (FORMAT, CACHE_FORMAT)
            or not isinstance(data.get('title'), str) or not isinstance(data.get('runtime'), dict)
            or not re.fullmatch(WORKSPACE, data.get('workspace', ''))
            or not re.fullmatch(HEX, data.get('generation', ''))):
        raise ValueError('Invalid prepared catalog manifest')
    files = data['files']
    required = REPORTS | {PROFILE} if data['format'] == CACHE_FORMAT else REPORTS
    if not isinstance(files, dict) or not required.issubset(files):
        raise ValueError('Prepared catalog is missing required files')
    names = archive.namelist()
    if len(names) != len(files) + 1 or set(names) != set(files) | {'prepared.json'}:
        raise ValueError('ZIP entries differ from the prepared catalog manifest')
    if not all(valid_member(n, data['format']) and re.fullmatch(HEX, h) for n, h in files.items()):
        raise ValueError('Invalid file or checksum in prepared catalog')
    if data['format'] == CACHE_FORMAT and data['generation'] != cache_generation(data):
        raise ValueError('Cache-only generation does not match its manifest')
    return data


def verify(archive, data, directory=None):
    for name, checksum in data['files'].items():
        with archive.open(name) as stream:
            if directory is None:
                actual = transfer(stream)
            else:
                path = directory/name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as output:
                    actual = transfer(stream, output)
        if checksum != actual:
            raise ValueError(f'Checksum mismatch for {name}')


def cache_generation(data):
    identity = [CACHE_FORMAT, data['workspace'], data['runtime'], data['files']]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_keys(directory, data, members):
    digest = tree_digest(directory/'exchange')
    if generation_id(digest, data['runtime']) != data['generation']:
        raise ValueError('Generation does not match the source exchange')
    with closing(sqlite3.connect((directory/'catalogue.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        paths = db.execute('SELECT rowid,path FROM cells').fetchall()
        indexed = db.execute("SELECT value FROM metadata WHERE key='archive_sha256'").fetchone()
    if not paths or indexed != (digest,):
        raise ValueError('Inventory does not match the source exchange')
    canonical = ROOT/data['workspace']/data['generation']
    keys = {}
    for row, name in paths:
        if not name.startswith('exchange/') or name not in members:
            raise ValueError(f'Missing indexed cell {name}')
        key = snapshot_path(directory/name, Path('cache'), None, data['runtime']['gdal'],
                            identity_path=canonical/name)
        keys[row] = key.stem
    return keys


def validate_cache(keys, members, revision=None):
    expected = set(keys)
    snapshots = {Path(n).stem for n in members if n.startswith('cache/') and n.endswith('.gpkg')}
    edges = [Path(n).name for n in members if n.startswith('cache/') and n.endswith('.edges.sqlite')]
    if (not keys or len(expected) != len(keys) or expected != snapshots
            or {name.split('-')[0] for name in edges} != expected or len(edges) != len(keys)):
        raise ValueError('Converted cells or edge data do not match the destination cache paths')
    if revision and any(not name.endswith('-'+revision+'.edges.sqlite') for name in edges):
        raise ValueError('Incompatible prepared edge data revision')


def cache_index(directory, target, keys):
    shutil.copyfile(directory/'catalogue.sqlite', target)
    with closing(sqlite3.connect(target)) as db, db:
        updated = db.execute("UPDATE metadata SET value=? WHERE key='format' AND value='enc-catalogue-1'",
                             (CACHE_INDEX,))
        if updated.rowcount != 1:
            raise ValueError('Unsupported source catalog format')
        db.execute('ALTER TABLE cells ADD COLUMN cache_key TEXT')
        db.executemany('UPDATE cells SET cache_key=? WHERE rowid=?', ((key, row) for row, key in keys.items()))


def export(directory, destination, title, *, cache_only=False):
    package_format = CACHE_FORMAT if cache_only else FORMAT
    description = {'format': package_format, 'workspace': directory.parent.name, 'generation': directory.name,
                   'title': title, 'runtime': json.loads((directory/'runtime.json').read_text()),
                   'files': {}}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=f'.{destination.stem}-') as tmp:
        package = Path(tmp)/destination.name
        members = {}
        for path in sorted(directory.rglob('*')):
            name = path.relative_to(directory).as_posix()
            if path.is_file() and valid_member(name):
                members[name] = path
        if cache_only:
            keys = source_keys(directory, description, members)
            validate_cache(keys.values(), members)
            members = {n: p for n, p in members.items() if valid_member(n, CACHE_FORMAT)}
            members['catalogue.sqlite'] = Path(tmp)/'catalogue.sqlite'
            cache_index(directory, members['catalogue.sqlite'], keys)
            profile = manifest(directory/'exchange')
            members[PROFILE] = Path(tmp)/PROFILE
            fields = ('title', 'product', 'attribution', 'source', 'view', 'license', 'terms')
            members[PROFILE].write_text(json.dumps({k: profile[k] for k in fields if k in profile}))
        with zipfile.ZipFile(package, 'x', zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for name, path in members.items():
                with path.open('rb') as source, archive.open(name, 'w', force_zip64=True) as out:
                    description['files'][name] = transfer(source, out)
            if cache_only:
                description['generation'] = cache_generation(description)
            else:
                keys = source_keys(directory, description, description['files'])
                validate_cache(keys.values(), description['files'])
            archive.writestr('prepared.json', json.dumps(description))
        print('Verifying exported package', flush=True)
        with zipfile.ZipFile(package) as archive:
            verify(archive, header(archive))
        checksum = sha(package)
        package.replace(destination)
    return checksum


def cache_reader_revision():
    # The installed plugin declares which sidecars its cache-only reader accepts.
    classpath = java_classpath()
    result = subprocess.run(['java', '-cp', classpath, 'org.enc.geoserver.EdgeCache', '--cache-only-revision'],
                            capture_output=True, text=True)
    revision = result.stdout.strip()
    if result.returncode or not re.fullmatch('[0-9a-f]{16}', revision):
        raise ValueError('Install a GeoServer ENC plugin with cache-only catalog support')
    return revision


def validate_cache_index(directory, data, revision):
    with closing(sqlite3.connect((directory/'catalogue.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
        if db.execute("SELECT value FROM metadata WHERE key='format'").fetchone() != (CACHE_INDEX,):
            raise ValueError('Unsupported cache-only catalog index')
        keys = [row[0] for row in db.execute('SELECT cache_key FROM cells')]
    validate_cache(keys, data['files'], revision)


def install(package, expected_workspace, current_runtime, root=ROOT):
    with zipfile.ZipFile(package) as archive:
        data = header(archive)
        cache_only = data['format'] == CACHE_FORMAT
        producer = data['runtime']
        consumer = current_runtime
        if cache_only:
            # Rendering uses the versioned index, snapshot recipe and edge schema.
            # A reader-only plugin change does not require converting the charts again.
            producer = {k: v for k, v in producer.items() if k != 'plugin'}
            consumer = {k: v for k, v in consumer.items() if k != 'plugin'}
            revision = cache_reader_revision()
        if producer != consumer:
            raise ValueError('Incompatible plugin, GDAL, dictionary or conversion recipe')
        if data['workspace'] != expected_workspace:
            raise ValueError('Package workspace differs from the requested workspace')
        parent = root/data['workspace']
        target = parent/data['generation']
        with locked(parent/'.stage.lock'), tempfile.TemporaryDirectory(dir=parent) as tmp:
            directory = Path(tmp)/'generation'
            verify(archive, data, directory)
            if cache_only:
                validate_cache_index(directory, data, revision)
            else:
                keys = source_keys(directory, data, data['files'])
                validate_cache(keys.values(), data['files'])
            if target.exists():
                for name, checksum in data['files'].items():
                    if not (target/name).is_file() or sha(target/name) != checksum:
                        raise ValueError(f'Installed generation differs at {name}')
            else:
                directory.rename(target)
    print('ENC_GENERATION=' + data['generation'], flush=True)
    return target


def prepare_generation(source, workspace, workers, digest):
    identity = runtime()
    directory = stage(source, workspace, workers, digest, identity)
    (directory/'runtime.json').write_text(json.dumps(identity))
    return directory


if __name__ == '__main__':
    if sys.argv[1] == 'install':
        install(Path(sys.argv[2]), sys.argv[3], runtime())
    elif sys.argv[1] == 'stage':
        prepare_generation(Path('/input'), sys.argv[2], int(sys.argv[3]), sys.argv[4])
    else:
        sys.exit('Expected stage or install')
