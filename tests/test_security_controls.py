import os
import tempfile
import unittest
from unittest.mock import patch

from secrets_manager import load_secret, save_secret
from storage_paths import data_dir, data_file


class SecurityControlsTests(unittest.TestCase):
    def test_runtime_data_uses_configured_external_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"SOVEREIGNSWARM_DATA_DIR": temp_dir}):
                self.assertEqual(data_dir().as_posix(), temp_dir)
                self.assertEqual(os.path.dirname(data_file("state.duckdb")), temp_dir)

    def test_runtime_filename_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            data_file("../outside.json")

    def test_secrets_are_read_from_environment(self):
        with patch.dict(os.environ, {"TEST_SERVICE_TOKEN": "test-value"}):
            self.assertEqual(load_secret("TEST_SERVICE_TOKEN"), "test-value")

    def test_plaintext_secret_persistence_fails_closed(self):
        with self.assertRaises(RuntimeError):
            save_secret("TEST_SERVICE_TOKEN", "never-write-this")

if __name__ == "__main__":
    unittest.main()
