import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import catalog_manager
import manager_packages as packages


class ManagerPackagesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.transfer = self.root/'transfer'
        self.transfer.mkdir()

    def test_transfer_pair_and_filename(self):
        with patch.object(packages, 'TRANSFER', self.transfer):
            path = self.transfer/'charts.zip'
            path.write_bytes(b'partial')
            self.assertEqual(packages.list_packages(), [])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            sidecar = path.with_suffix('.zip.sha256')
            sidecar.write_text(f'{digest}  wrong.zip\n')
            with self.assertRaisesRegex(ValueError, 'filename'):
                packages.read_checksum(path.name)
            sidecar.write_text(f'{digest}  charts.zip\n')
            self.assertEqual(packages.read_checksum(path.name), digest)
            with self.assertRaises(ValueError):
                packages.read_checksum('../charts.zip')
            path.unlink()
            path.symlink_to(sidecar)
            with self.assertRaises(ValueError):
                packages.read_checksum(path.name)

    def test_airgapped_rejects_remote_acquisition_before_job(self):
        catalog_manager.initialize(self.root)
        url = catalog_manager.save_provider(self.root, 'https://example.org/charts.zip')
        selection = {'format':'enc-source-selection-1', 'sources':['wallonia']}
        atlas = catalog_manager.import_selection(self.root, selection, apply=True)['sources'][0]['id']
        with patch.dict('os.environ', ENC_MANAGER_MODE='airgapped'), patch('catalog_manager.subprocess.Popen') as worker:
            for provider in ('noaa', url, atlas):
                with self.subTest(provider=provider), self.assertRaisesRegex(ValueError, 'local chart source'):
                    catalog_manager.start_job(self.root, provider, 'acquire')
            with self.assertRaisesRegex(ValueError, '/input'):
                catalog_manager.save_provider(self.root, 'https://example.org/other.zip')
            with self.assertRaisesRegex(ValueError, '/input'):
                catalog_manager.save_provider(self.root, '/library/chart.zip')
            with self.assertRaisesRegex(ValueError, 'online manager'):
                catalog_manager.import_selection(self.root, selection, apply=True)
            self.assertEqual(catalog_manager.state(self.root)['jobs'], [])
            worker.assert_not_called()

    def test_recover_verified_receipt_after_preview_rename(self):
        journal = self.root/'pending-publication.json'
        receipt = {'generation':'previously-verified'}
        journal.write_text(json.dumps({'workspace':'river','verified':receipt}))
        preview = self.root/'river-preview.png'
        preview.write_bytes(b'already renamed')
        packages.restore(journal)
        self.assertFalse(journal.exists())
        self.assertEqual(json.loads((self.root/'river-receipt.json').read_text()), receipt)
        self.assertEqual(preview.read_bytes(), b'already renamed')

    def test_interrupted_offline_export_cleans_library_and_preserves_inbox(self):
        catalog_manager.initialize(self.root)
        name = 'noaa-unfinished-cache-only.zip'
        exports = self.root/'exports'
        for suffix in ('', '.sha256', '.sha256.tmp'):
            (exports/(name+suffix)).touch()
        (self.transfer/name).touch()
        with catalog_manager.database(self.root) as db:
            db.execute("INSERT INTO jobs VALUES('unfinished','noaa','export-cache-only',NULL,'today','running',NULL)")
        with patch.dict('os.environ', ENC_MANAGER_MODE='airgapped'), patch.object(packages, 'TRANSFER', self.transfer):
            state = catalog_manager.state(self.root)
        self.assertEqual(state['jobs'][0]['status'], 'interrupted')
        self.assertEqual(list(exports.iterdir()), [])
        self.assertTrue((self.transfer/name).is_file())
