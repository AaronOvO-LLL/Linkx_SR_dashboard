"""Protect disposable-copy and offline-runner boundaries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import verify_project as verify


class VerificationBoundaryTests(unittest.TestCase):
    def test_copy_excludes_live_data_and_only_changes_copied_extraction_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            (source / 'config').mkdir(parents=True)
            config = source / 'config' / 'app.json'
            original = '{"extraction": {"provider": "llm"}}'
            config.write_text(original, encoding='utf-8')
            (source / 'data').mkdir()
            (source / 'data' / 'customer.db').write_bytes(b'private')
            (source / '.env').write_text('SECRET=private', encoding='utf-8')
            (source / 'config' / '.env.local').write_text('SECRET=private', encoding='utf-8')
            (source / 'app.py').write_text('# source', encoding='utf-8')
            destination = root / 'copy'
            verify.prepare_copy(source, destination)
            self.assertEqual(config.read_text(encoding='utf-8'), original)
            self.assertEqual(json.loads((destination / 'config' / 'app.json').read_text())['extraction']['provider'], 'rule')
            self.assertEqual(list((destination / 'data').iterdir()), [])
            self.assertFalse((destination / '.env').exists())
            self.assertFalse((destination / 'config' / '.env.local').exists())
            self.assertTrue((destination / 'app.py').exists())

    def test_child_does_not_inherit_credentials_or_python_path(self):
        with patch.dict('os.environ', {'PATH': 'python-path', 'LS_LLM_API_KEY': 'private',
                                     'GC_SECRET_KEY': 'private', 'PYTHONPATH': 'live-source',
                                     'LS_ENV': 'production'}, clear=True):
            env = verify.child_environment(Path('scratch'))
        self.assertEqual(env['PATH'], 'python-path')
        self.assertEqual(env['LS_ENV'], 'development')
        self.assertNotIn('LS_LLM_API_KEY', env)
        self.assertNotIn('GC_SECRET_KEY', env)
        self.assertNotIn('PYTHONPATH', env)

    def test_network_registry_and_external_process_access_are_refused(self):
        for event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.bind', 'subprocess.Popen', 'os.system'):
            with self.subTest(event=event), self.assertRaises(RuntimeError):
                verify.offline_guard(event, ())
        with self.assertRaises(FileNotFoundError):
            verify.offline_guard('winreg.OpenKey', ())


if __name__ == '__main__':
    unittest.main()
