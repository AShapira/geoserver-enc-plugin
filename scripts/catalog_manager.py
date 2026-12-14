"""Persistent provider library and background jobs for the local catalog manager."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import cache
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.parse import unquote, urlsplit
import uuid
import zipfile

import manager_packages as packages
from deployment import ROOT, run_generation
from exchange import manifest, tree_digest
from prepared import export, prepare_generation
from providers import PROFILES, download, extract, prepare

PROJECT = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@contextmanager
def database(root):
    with closing(sqlite3.connect(root/'manager.sqlite', timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        with db:
            yield db


def initialize(root):
    for name in ('snapshots', 'logs', 'catalogues', 'exports'):
        (root/name).mkdir(parents=True, exist_ok=True)
    with database(root) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS providers(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL, kind TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS snapshots(
                id TEXT PRIMARY KEY, provider TEXT REFERENCES providers, created TEXT NOT NULL,
                location TEXT NOT NULL, digest TEXT NOT NULL, cells INTEGER, generation TEXT,
                package TEXT, checksum TEXT, bytes INTEGER);
            CREATE TABLE IF NOT EXISTS cache_exports(
                snapshot TEXT PRIMARY KEY REFERENCES snapshots(id), generation TEXT NOT NULL,
                package TEXT NOT NULL, checksum TEXT NOT NULL, bytes INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, provider TEXT REFERENCES providers, action TEXT NOT NULL,
                snapshot TEXT, created TEXT NOT NULL, status TEXT NOT NULL, error TEXT);
        """)
        db.executemany('INSERT OR IGNORE INTO providers VALUES(?,?,?,?)',
                       [(key, profile[0], profile[3], 'builtin') for key, profile in PROFILES.items()])


@cache
def atlas_sources():
    records = json.loads((PROJECT/'manager/atlas/sources.json').read_text(encoding='utf-8'))
    return {source['id']: source for source in records}


def import_selection(root, selection, apply=False):
    if packages.mode() == 'airgapped':
        raise ValueError('Atlas downloads require the online manager')
    if not isinstance(selection, dict) or selection.get('format') != 'enc-source-selection-1':
        raise ValueError('Choose an ENC Source Atlas selection file')
    ids = selection.get('sources')
    if not isinstance(ids, list) or not ids or not all(isinstance(key, str) for key in ids):
        raise ValueError('Expected a list of selected source IDs')
    sources = atlas_sources()
    reviewed = []
    with database(root) as db:
        if apply:
            db.execute('BEGIN IMMEDIATE')
        for key in dict.fromkeys(ids):
            source = sources.get(key)
            if not source or not source.get('packages'):
                raise ValueError(f'This manager has no importable atlas source named {key}')
            # Custom providers use lowercase workspace IDs.
            provider = 'ATLAS_' + key
            exists = db.execute('SELECT 1 FROM providers WHERE id=?', (provider,)).fetchone()
            if apply and not exists:
                db.execute('INSERT INTO providers VALUES(?,?,?,?)',
                           (provider, source['name'], source['access'], 'atlas'))
            reviewed.append({'id': provider, 'name': source['name'], 'license': source['license'],
                             'description': source['description'], 'exists': bool(exists)})
    return {'sources': reviewed}


def local_source_path(location):
    path = Path(location).expanduser().resolve()
    if packages.mode() != 'standalone' and not path.is_relative_to('/input'):
        raise ValueError('Container chart sources must be under /input')
    return path


def save_provider(root, location, name='', provider=None):
    location = location.strip()
    if not location:
        raise ValueError('Enter a download URL or local path')
    url = urlsplit(location)
    if url.scheme:
        if packages.mode() == 'airgapped':
            raise ValueError('Choose a local ZIP or exchange folder under /input on the airgapped manager')
        if url.scheme not in ('http', 'https') or not url.hostname:
            raise ValueError('Use a direct HTTP(S) ZIP URL or a local path')
        kind = 'url'
        suggested = Path(unquote(url.path)).stem or url.hostname
    else:
        path = local_source_path(location)
        location = str(path)
        kind = 'local'
        suggested = path.stem if path.suffix.lower() == '.zip' else path.name
    name = name.strip() or suggested or 'Charts'
    with database(root) as db:
        db.execute('BEGIN IMMEDIATE')
        if provider:
            updated = db.execute("UPDATE providers SET name=?, location=?, kind=? WHERE id=? AND kind IN ('url','local')",
                                 (name, location, kind, provider))
            if not updated.rowcount:
                raise ValueError('Select a custom provider to edit')
        else:
            base = re.sub('[^a-z0-9]+', '_', name.lower()).strip('_')[:48]
            if not base or not base[0].isalpha():
                base = 'enc_' + base
            provider = base
            suffix = 2
            while db.execute('SELECT 1 FROM providers WHERE id=?', (provider,)).fetchone():
                provider = f'{base}_{suffix}'
                suffix += 1
            db.execute('INSERT INTO providers VALUES(?,?,?,?)', (provider, name, location, kind))
    return provider


def acquire(root, provider, dest):
    location = provider['location']
    if provider['kind'] == 'builtin':
        prepare(dest, provider['id'])
    elif provider['kind'] == 'atlas':
        prepare(dest, atlas_source=atlas_sources()[provider['id'].removeprefix('ATLAS_')])
    else:
        local = local_source_path(location) if provider['kind'] == 'local' else dest.parent/'download.zip'
        if provider['kind'] == 'local' and local.is_dir():
            if root.is_relative_to(local):
                raise ValueError('The exchange folder contains the manager data directory. Choose the chart folder itself.')
            print('Copying exchange folder', flush=True)
            original = tree_digest(local)
            shutil.copytree(local, dest, symlinks=True)
            if tree_digest(dest) != original:
                raise ValueError('Source changed during import')
        else:
            if provider['kind'] == 'url':
                print('Downloading chart archive', flush=True)
                download(location, local)
            elif not local.is_file():
                raise ValueError(f'Cannot read local chart source: {location}')
            if not zipfile.is_zipfile(local):
                raise ValueError('Source must contain a ZIP archive. For a website, use its direct ZIP download URL.')
            print('Extracting chart archive', flush=True)
            extract(local, dest)
    if not any(p.is_file() and not p.name.startswith('._') for p in dest.rglob('*.000')):
        raise ValueError('Exchange contains no S-57 base cells (.000)')
    manifest(dest)
    return tree_digest(dest)


def convert(root, provider, snapshot):
    if packages.mode() != 'standalone':
        return prepare_generation(root/'snapshots'/snapshot['id'], provider['id'], 4, snapshot['digest']).name
    # Standalone preparation shares the same assets and absolute cell paths as deployment.
    print('Checking offline conversion runtime', flush=True)
    assets = subprocess.check_output([PROJECT/'container/runtime.sh', '--offline'], text=True).strip()
    engine = os.environ.get('CONTAINER_ENGINE', 'podman')
    image = os.environ.get('ENC_OPERATOR_IMAGE', 'localhost/enc-operator:3.0.2')
    options = []
    if Path(engine).name == 'docker' and os.getuid() != 0:
        options = ['--user', f'{os.getuid()}:{os.getgid()}']
    return run_generation([engine, 'run', '--rm', '--pull=never', '--network', 'none', *options,
                    '-v', f'{assets}:/opt/enc/s57:ro',
                    '-v', f'{PROJECT}/scripts:/opt/enc/scripts:ro',
                    '-v', f'{root}/snapshots/{snapshot["id"]}:/input:ro',
                    '-v', f'{root}/catalogues:/opt/enc-cache/catalogues',
                    '--entrypoint', 'python3', image, '-u', '/opt/enc/scripts/prepared.py',
                    'stage', provider['id'], '4', snapshot['digest']])


def run_job(root, job_id, provider, worker_lock=None):
    with database(root) as db:
        job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        snapshot = db.execute('SELECT * FROM snapshots WHERE id=?', (job['snapshot'],)).fetchone()
    action = job['action']
    if action in ('test-package', 'deploy-package', 'deploy-export'):
        package_dir = root/'exports' if action == 'deploy-export' else packages.TRANSFER
        packages.deploy(root, provider['name'], provider['sha256'], provider.get('current'), package_dir)
        statement, params = 'SELECT 1', ()
    elif action == 'acquire':
        with tempfile.TemporaryDirectory(dir=root/'snapshots', prefix=f'.{job_id}-') as tmp:
            exchange = Path(tmp)/'exchange'
            digest = acquire(root, provider, exchange)
            exchange.rename(root/'snapshots'/job_id)
        statement = 'INSERT INTO snapshots(id,provider,created,location,digest) VALUES(?,?,?,?,?)'
        params = (job_id, provider['id'], now(), provider['location'], digest)
    else:
        parent = catalogue_root(root)/provider['id']
        if action == 'prepare':
            generation = convert(root, provider, snapshot)
            directory = parent/generation
            cells = json.loads((directory/'catalogue-report.json').read_text())['indexed_cells']
            statement = 'UPDATE snapshots SET generation=?, cells=? WHERE id=?'
            if snapshot['generation'] != generation:
                statement = 'UPDATE snapshots SET generation=?, cells=?, package=NULL, checksum=NULL, bytes=NULL WHERE id=?'
            params = (generation, cells, snapshot['id'])
        else:
            cache_only = action == 'export-cache-only'
            suffix = '-cache-only' if cache_only else ''
            output = packages.TRANSFER if cache_only and packages.mode() == 'online' else root/'exports'
            package = output/f'{provider["id"]}-{job_id}{suffix}.zip'
            print('Writing transfer package', flush=True)
            checksum = export(parent/snapshot['generation'], package, provider['name'], cache_only=cache_only)
            if cache_only:
                if packages.mode() != 'standalone':
                    sidecar = package.with_suffix('.zip.sha256.tmp')
                    sidecar.write_text(f'{checksum}  {package.name}\n')
                    sidecar.replace(package.with_suffix('.zip.sha256'))
                statement = 'INSERT OR REPLACE INTO cache_exports(snapshot,generation,package,checksum,bytes) VALUES(?,?,?,?,?)'
                params = (snapshot['id'], snapshot['generation'], str(package), checksum, package.stat().st_size)
            else:
                statement = 'UPDATE snapshots SET package=?, checksum=?, bytes=? WHERE id=?'
                params = (str(package), checksum, package.stat().st_size, snapshot['id'])
    with database(root) as db:
        db.execute(statement, params)
        db.execute("UPDATE jobs SET status='complete' WHERE id=?", (job_id,))
        if worker_lock:
            worker_lock.close()  # Release before the terminal status becomes visible.


@contextmanager
def job_lock(root):
    with (root/'.job.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock


def recover(root, db):
    # Synchronize with a worker that released its file lock just before its final commit.
    db.execute('BEGIN IMMEDIATE')
    for job in db.execute("SELECT * FROM jobs WHERE status='running'"):
        if job['action'] == 'acquire':
            parent = root/'snapshots'
            prefix = job['id']
            orphan = parent/prefix
            if orphan.is_dir():
                shutil.rmtree(orphan)
        elif job['action'] in ('export', 'export-cache-only'):
            parent = root/'exports'
            prefix = f'{job["provider"]}-{job["id"]}'
            if job['action'] == 'export-cache-only':
                prefix += '-cache-only'
                if packages.mode() == 'online':
                    parent = packages.TRANSFER
                if packages.mode() != 'standalone':
                    for suffix in ('.zip.sha256', '.zip.sha256.tmp'):
                        (parent/(prefix+suffix)).unlink(missing_ok=True)
            (parent/(prefix+'.zip')).unlink(missing_ok=True)
        else:
            continue
        for scratch in parent.glob(f'.{prefix}-*'):
            shutil.rmtree(scratch)
    db.execute("UPDATE jobs SET status='interrupted', error='Worker stopped. You can retry this action.' "
               "WHERE status='running'")


def catalogue_root(root):
    return root/'catalogues' if packages.mode() == 'standalone' else ROOT


def local_export(root, snapshot_id):
    if packages.mode() != 'airgapped':
        raise ValueError('Local export deployment requires the airgapped manager')
    with database(root) as db:
        row = db.execute("""SELECT e.package, e.checksum FROM cache_exports e JOIN snapshots s
            ON s.id=e.snapshot AND s.generation=e.generation WHERE s.id=?""", (snapshot_id,)).fetchone()
    if not row or Path(row['package']).parent != root/'exports':
        raise ValueError('Export a cache-only package for this saved exchange first')
    return Path(row['package']), row['checksum']


def start_job(root, provider_id, action, snapshot_id=None, checksum=None, current=None):
    mode = packages.mode()
    deployment = (mode, action) in {('online', 'test-package'), ('airgapped', 'deploy-package'),
                                    ('airgapped', 'deploy-export')}
    if mode == 'airgapped' and action == 'export':
        raise ValueError('Choose Export cache only on the airgapped manager')
    if not deployment and action not in ('acquire', 'prepare', 'export', 'export-cache-only'):
        raise ValueError('Unknown catalog action')
    with job_lock(root) as lock:
        with database(root) as db:
            recover(root, db)
            provider = db.execute('SELECT * FROM providers WHERE id=?', (provider_id,)).fetchone()
            if deployment:
                name, directory = snapshot_id, packages.TRANSFER
                if action == 'deploy-export':
                    path, exported_checksum = local_export(root, snapshot_id)
                    if checksum != exported_checksum:
                        raise ValueError('Review the current local export before deploying')
                    name, directory = path.name, path.parent
                if not checksum or packages.read_checksum(name, directory) != checksum:
                    raise ValueError('Review the current package before deploying')
                provider_id = None
                provider = {'name': name, 'sha256': checksum, 'current': current}
            elif not provider:
                raise ValueError('Unknown provider')
            elif mode == 'airgapped' and action == 'acquire' and provider['kind'] != 'local':
                raise ValueError('Offline import requires a local chart source. Choose a saved exchange to prepare it.')
            if not deployment and action != 'acquire':
                snapshot = db.execute('SELECT * FROM snapshots WHERE id=? AND provider=?',
                                      (snapshot_id, provider_id)).fetchone()
                if not snapshot:
                    raise ValueError('Choose a saved exchange for this provider')
                if action in ('export', 'export-cache-only') and not snapshot['generation']:
                    raise ValueError('Prepare the catalog before exporting')
            job_id = uuid.uuid4().hex
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,'running',NULL)",
                       (job_id, provider_id, action, snapshot_id, now()))
        # The child inherits the lock and records its own result even if the UI restarts.
        with (root/'logs'/f'{job_id}.log').open('w') as log:
            worker = subprocess.Popen(
                [sys.executable, '-u', __file__, str(root), job_id, json.dumps(dict(provider)), str(lock.fileno())],
                stdout=log, stderr=subprocess.STDOUT, pass_fds=(lock.fileno(),), start_new_session=True)
            Thread(target=worker.wait, daemon=True).start()
    return job_id


def state(root):
    with database(root) as db:
        if db.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
            try:
                with job_lock(root):
                    recover(root, db)
                    db.commit()
            except BlockingIOError:
                pass
        providers = [dict(row) for row in db.execute('SELECT * FROM providers ORDER BY name COLLATE NOCASE')]
        for p in providers:
            if p['kind'] == 'builtin':
                p['attribution'] = PROFILES[p['id']][2]
            if p['kind'] in ('atlas', 'builtin'):
                source = atlas_sources().get(p['id'].removeprefix('ATLAS_'))
                if source:
                    p.update(continents=source['continents'], description=source['description'],
                             license=source['license'], terms=source['terms'])
                    p.setdefault('attribution', source.get('credit', source['publisher']))
        receipts = [json.loads(path.read_text()) for path in sorted(root.glob('*-receipt.json'))]
        return {'dataDir': str(root), 'catalogueDir': str(catalogue_root(root)), 'providers': providers,
                'mode': packages.mode(), 'packages': packages.list_packages() if packages.mode() != 'standalone' else [],
                'receipts': receipts, 'publicUrl': os.environ.get('GEOSERVER_PUBLIC_URL', ''),
                'snapshots': [dict(row) for row in db.execute("""
                    SELECT s.*, e.package AS cache_package, e.checksum AS cache_checksum, e.bytes AS cache_bytes
                    FROM snapshots s LEFT JOIN cache_exports e ON e.snapshot=s.id AND e.generation=s.generation
                    ORDER BY s.rowid DESC""")],
                'jobs': [dict(row) for row in db.execute('SELECT * FROM jobs ORDER BY rowid DESC')]}


if __name__ == '__main__':
    data = Path(sys.argv[1])
    with os.fdopen(int(sys.argv[4]), 'a') as worker_lock:
        try:
            run_job(data, sys.argv[2], json.loads(sys.argv[3]), worker_lock)
        except Exception as error:
            print(error, flush=True)
            with database(data) as db:
                db.execute("UPDATE jobs SET status='failed', error=? WHERE id=?", (str(error), sys.argv[2]))
                worker_lock.close()
            sys.exit(1)
