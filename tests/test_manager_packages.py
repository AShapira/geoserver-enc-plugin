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

    def test_airgapped_rejects_acquisition_before_job(self):
        with patch.dict('os.environ', ENC_MANAGER_MODE='airgapped'):
            with self.assertRaisesRegex(ValueError, 'transfer package'):
                catalog_manager.start_job(self.root, 'noaa', 'acquire')
        self.assertFalse((self.root/'manager.sqlite').exists())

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
