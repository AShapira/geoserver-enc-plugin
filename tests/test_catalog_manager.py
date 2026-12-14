"""Regression checks for provider history, worker recovery and offline catalog transfer."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from cache_key import snapshot_path
import catalog_manager as manager
from deployment import generation_id
from exchange import tree_digest
import prepared


class ManagerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base/'library'
        manager.initialize(self.root)
        self.folder = self.base/'cells'
        self.folder.mkdir()
        (self.folder/'CELL.000').write_bytes(b'base')
        (self.folder/'CELL.001').write_bytes(b'update')

    def job(self, provider, action='acquire', snapshot=None):
        with patch('catalog_manager.subprocess.Popen'):
            key = manager.start_job(self.root, provider['id'], action, snapshot)
        manager.run_job(self.root, key, provider)
        return key

    def test_atlas_selection_is_opt_in_atomic_and_repeatable(self):
        selection = {'format': 'enc-source-selection-1', 'sources': ['antarctic', 'wallonia']}
        initial = manager.state(self.root)['providers']
        preview = manager.import_selection(self.root, selection)
        self.assertFalse(any(s['exists'] for s in preview['sources']))
        self.assertEqual(manager.state(self.root)['providers'], initial)
        for invalid in ('unknown', 'linz'):
            with self.assertRaises(ValueError):
                manager.import_selection(self.root, dict(selection, sources=['antarctic', invalid]), apply=True)
            self.assertEqual(manager.state(self.root)['providers'], initial)
        manager.import_selection(self.root, selection, apply=True)
        manager.initialize(self.root)
        repeated = manager.import_selection(self.root, selection, apply=True)
        self.assertTrue(all(s['exists'] for s in repeated['sources']))
        state = manager.state(self.root)
        self.assertEqual(len(state['providers']), len(initial) + 2)
        self.assertEqual(state['jobs'], [])
        antarctic = next(p for p in state['providers'] if p['id'] == 'ATLAS_antarctic')
        self.assertEqual(antarctic['continents'], ['Antarctica'])
        with self.assertRaises(ValueError):
            manager.save_provider(self.root, 'https://example.org', 'Edited', antarctic['id'])
        def write_exchange(url, destination):
            self.assertEqual(url, 'https://charts.noaa.gov/ENCs/AQ_ENCs.zip')
            with zipfile.ZipFile(destination, 'w') as archive:
                archive.writestr('ENC_ROOT/CELL.000', b'base')

        exchange = self.base/'exchange'
        with patch('providers.download', write_exchange):
            manager.acquire(self.root, antarctic, exchange)
        provenance = json.loads((exchange/'exchange.json').read_text())
        self.assertEqual(provenance['source'], antarctic['description'])
        self.assertEqual(provenance['terms'], antarctic['terms'])

    def test_sources_snapshot_and_recovery(self):
        archive = self.base/'charts.zip'
        with zipfile.ZipFile(archive, 'w') as out:
            for path in self.folder.iterdir():
                out.write(path, path.name)
        for location in (str(self.folder), str(archive), 'https://authority.example/download?id=1'):
            provider_id = manager.save_provider(self.root, location, 'My charts')
            row = next(p for p in manager.state(self.root)['providers'] if p['id'] == provider_id)
            with patch('catalog_manager.download', lambda url, dest: dest.write_bytes(archive.read_bytes())):
                key = self.job(row)
            snapshot = self.root/'snapshots'/key
            self.assertEqual(tree_digest(snapshot), tree_digest(self.folder))
        with manager.job_lock(self.root), self.assertRaises(BlockingIOError):
            manager.start_job(self.root, provider_id, 'acquire')
        with patch('catalog_manager.subprocess.Popen'):
            interrupted = manager.start_job(self.root, provider_id, 'prepare', key)
        manager.save_provider(self.root, str(self.folder/'missing'), 'Renamed', provider_id)
        (self.folder/'CELL.001').write_bytes(b'changed')
        manager.initialize(self.root)
        state = manager.state(self.root)
        self.assertEqual(len(state['snapshots']), 3)
        self.assertEqual(len(state['providers']), 9)
        self.assertEqual(next(j for j in state['jobs'] if j['id'] == interrupted)['status'], 'interrupted')
        self.assertEqual((snapshot/'CELL.001').read_bytes(), b'update')
        self.assertEqual(next(p for p in state['providers'] if p['id'] == provider_id)['name'], 'Renamed')

    def test_bad_source_keeps_last_exchange_and_its_manifest(self):
        (self.folder/'exchange.json').write_text('{"format":"enc-exchange-1","expected_base_count":1}')
        key = manager.save_provider(self.root, str(self.folder))
        provider = next(p for p in manager.state(self.root)['providers'] if p['id'] == key)
        snapshot = self.root/'snapshots'/self.job(provider)
        self.assertEqual((snapshot/'exchange.json').read_bytes(), (self.folder/'exchange.json').read_bytes())
        (self.folder/'CELL.000').unlink()
        with self.assertRaisesRegex(ValueError, 'no S-57 base'):
            self.job(provider)
        self.assertEqual(len(manager.state(self.root)['snapshots']), 1)
        with patch('catalog_manager.download', lambda url, dest: dest.write_text('<html>chart website</html>')):
            with self.assertRaisesRegex(ValueError, 'direct ZIP'):
                manager.acquire(self.root, dict(kind='url', location='https://example.org'), self.base/'out')

    def test_failed_worker_can_retry_after_restart(self):
        location = self.base/'missing'
        provider = manager.save_provider(self.root, str(location))

        def acquire_and_wait():
            job_id = manager.start_job(self.root, provider, 'acquire')
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = next(j for j in manager.state(self.root)['jobs'] if j['id'] == job_id)
                if job['status'] != 'running':
                    return job
                time.sleep(.05)
            self.fail('Worker did not finish')

        failed = acquire_and_wait()
        self.assertEqual(failed['status'], 'failed')
        self.assertIn(str(location), failed['error'])
        self.folder.rename(location)
        manager.initialize(self.root)
        self.assertEqual(acquire_and_wait()['status'], 'complete')
        state = manager.state(self.root)
        self.assertEqual(len(state['snapshots']), 1)
        self.assertEqual(state['jobs'][-1]['status'], 'failed')

    def test_airgapped_prepares_saved_url_exchange(self):
        key = manager.save_provider(self.root, 'https://example.org/charts.zip')
        provider = next(p for p in manager.state(self.root)['providers'] if p['id'] == key)
        def download(url, destination):
            with zipfile.ZipFile(destination, 'w') as archive:
                for path in self.folder.iterdir():
                    archive.write(path, path.name)
        with patch('catalog_manager.download', download):
            snapshot = self.job(provider)
        generation = self.base/'staging'/key/'generation'
        generation.mkdir(parents=True)
        (generation/'catalogue-report.json').write_text('{"indexed_cells":1}')
        with patch.dict('os.environ', ENC_MANAGER_MODE='airgapped'), patch.object(manager, 'ROOT', self.base/'staging'), \
                patch.object(manager, 'prepare_generation', return_value=generation) as convert:
            manager.initialize(self.root)
            self.job(provider, 'prepare', snapshot)
            state = manager.state(self.root)
            convert.assert_called_once_with(self.root/'snapshots'/snapshot, key, 4, state['snapshots'][0]['digest'])
            self.assertEqual(state['catalogueDir'], str(self.base/'staging'))
            self.assertEqual(state['snapshots'][0]['cells'], 1)

    def staged_catalog(self):
        (self.folder/'exchange.json').write_text(json.dumps({'format':'enc-exchange-1', 'attribution':'Chart agency'}))
        digest = tree_digest(self.folder)
        runtime = {'gdal': 'test GDAL'}
        generation = generation_id(digest, runtime)
        self.assertNotEqual(generation, generation_id(digest, {'gdal':'new GDAL'}))
        workspace = 'demo'
        directory = self.base/'source'/workspace/generation
        directory.mkdir(parents=True)
        self.folder.rename(directory/'exchange')
        (directory/'runtime.json').write_text(json.dumps(runtime))
        with closing(sqlite3.connect(directory/'catalogue.sqlite')) as db, db:
            db.execute('CREATE TABLE cells(path TEXT)')
            db.execute("INSERT INTO cells VALUES('exchange/CELL.000')")
            db.execute('CREATE TABLE metadata(key TEXT,value TEXT)')
            db.execute("INSERT INTO metadata VALUES('archive_sha256',?)", (digest,))
            db.execute("INSERT INTO metadata VALUES('format','enc-catalogue-1')")
        (directory/'cache').mkdir()
        for name in prepared.REPORTS - {'catalogue.sqlite'}:
            (directory/name).write_text('report')
        canonical = prepared.ROOT/workspace/generation/'exchange/CELL.000'
        snapshot = snapshot_path(directory/'exchange/CELL.000', directory/'cache', None, runtime['gdal'],
                                 identity_path=canonical)
        snapshot.write_bytes(b'converted')
        snapshot.with_name(snapshot.stem+'-'+'a'*16+'.edges.sqlite').write_bytes(b'edges')
        return directory, runtime

    def test_airgapped_deploy_uses_reviewed_local_export(self):
        directory, _ = self.staged_catalog()
        (directory/'catalogue-report.json').write_text('{"indexed_cells":1}')
        with patch.dict('os.environ', ENC_MANAGER_MODE='airgapped'), patch.object(manager, 'ROOT', directory.parent.parent):
            key = manager.save_provider(self.root, '/input/charts.zip', 'Demo')
            with manager.database(self.root) as db:
                db.execute("""INSERT INTO snapshots(id,provider,created,location,digest,generation)
                    VALUES('saved',?,?,?,?,?)""", (key, 'today', '/input/charts.zip', 'digest', directory.name))
            provider = next(p for p in manager.state(self.root)['providers'] if p['id'] == key)
            self.job(provider, 'export-cache-only', 'saved')
            path, checksum = manager.local_export(self.root, 'saved')
            self.assertEqual(path.parent, self.root/'exports')
            self.assertEqual(manager.packages.read_checksum(path.name, path.parent), checksum)
            self.assertEqual(manager.packages.inspect_package(path.name, path.parent)['cells'], 1)
            with self.assertRaisesRegex(ValueError, 'Review'):
                manager.start_job(self.root, None, 'deploy-export', 'saved', '0'*64)
            with patch('catalog_manager.subprocess.Popen') as worker, patch.object(manager.packages, 'deploy') as deploy:
                job = manager.start_job(self.root, None, 'deploy-export', 'saved', checksum, 'previous')
                manager.run_job(self.root, job, json.loads(worker.call_args.args[0][-2]))
                deploy.assert_called_once_with(self.root, path.name, checksum, 'previous', path.parent)
            path.with_suffix('.zip.sha256').write_text(f'{"0"*64}  {path.name}\n')
            with self.assertRaisesRegex(ValueError, 'Review'):
                manager.start_job(self.root, None, 'deploy-export', 'saved', checksum)
            with manager.database(self.root) as db:
                db.execute("UPDATE snapshots SET generation='new' WHERE id='saved'")
            with self.assertRaisesRegex(ValueError, 'Export a cache-only package'):
                manager.local_export(self.root, 'saved')

    def test_transfer_rejects_changed_content_runtime_and_cache_location(self):
        directory, runtime = self.staged_catalog()
        workspace, generation = directory.parent.name, directory.name
        package = self.base/'transfer.zip'
        prepared.export(directory, package, 'My charts')
        target = self.base/'install'
        prepared.install(package, workspace, runtime, target)
        installed = target/workspace/generation/'catalogue.sqlite'
        timestamp = installed.stat().st_mtime_ns
        prepared.install(package, workspace, runtime, target)
        with self.assertRaisesRegex(ValueError, 'Incompatible'):
            prepared.install(package, workspace, {'gdal':'other'}, target)
        for change in ('content', 'workspace'):
            damaged = self.base/(change+'.zip')
            with zipfile.ZipFile(package) as source, zipfile.ZipFile(damaged, 'w') as out:
                for name in source.namelist():
                    data = source.read(name)
                    if change == 'content' and name == 'edge-report.log':
                        data += b'changed'
                    if change == 'workspace' and name == 'prepared.json':
                        manifest = json.loads(data)
                        manifest['workspace'] = 'renamed'
                        data = json.dumps(manifest).encode()
                    out.writestr(name, data)
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch|destination cache paths'):
                prepared.install(damaged, workspace if change == 'content' else 'renamed', runtime, target)
        self.assertFalse((target/'renamed'/generation).exists())
        self.assertEqual(installed.stat().st_mtime_ns, timestamp)

    def test_cache_only_transfer_from_existing_generation(self):
        directory, runtime = self.staged_catalog()
        workspace = directory.parent.name
        index_checksum = prepared.sha(directory/'catalogue.sqlite')
        full = self.base/'full.zip'
        package = self.base/'cache.zip'
        prepared.export(directory, full, 'Charts')
        prepared.export(directory, package, 'Charts', cache_only=True)
        with zipfile.ZipFile(package) as archive:
            data = prepared.header(archive)
            self.assertFalse(any(n.startswith('exchange/') for n in archive.namelist()))
            self.assertEqual(json.loads(archive.read(prepared.PROFILE)), {'attribution': 'Chart agency'})
        self.assertEqual(prepared.sha(directory/'catalogue.sqlite'), index_checksum)
        self.assertNotEqual(data['generation'], directory.name)
        target = self.base/'installation'
        prepared.install(full, workspace, runtime, target)
        with patch('prepared.cache_reader_revision', return_value='b'*16):
            with self.assertRaisesRegex(ValueError, 'edge data revision'):
                prepared.install(package, workspace, runtime, target)
        installed = target/workspace/data['generation']
        self.assertFalse(installed.exists())
        with patch('prepared.cache_reader_revision', return_value='a'*16):
            prepared.install(package, workspace, {**runtime, 'plugin':'updated-reader'}, target)
            prepared.install(package, workspace, runtime, target)
            with self.assertRaisesRegex(ValueError, 'Incompatible'):
                prepared.install(package, workspace, {'gdal':'different converter'}, target)
        self.assertFalse((installed/'exchange').exists())
        with closing(sqlite3.connect(installed/'catalogue.sqlite')) as db:
            key, = db.execute('SELECT cache_key FROM cells').fetchone()
        self.assertTrue((installed/'cache'/(key+'.gpkg')).is_file())
        self.assertTrue((target/workspace/directory.name/'exchange'/'CELL.000').is_file())

        edge = next((directory/'cache').glob('*.edges.sqlite'))
        edge.unlink()
        with self.assertRaisesRegex(ValueError, 'edge data'):
            prepared.export(directory, self.base/'incomplete.zip', 'Charts', cache_only=True)
        self.assertFalse((self.base/'incomplete.zip').exists())
