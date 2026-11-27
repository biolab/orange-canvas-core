"""
Tests for trusted workflows utility module.

"""
import os
import tempfile
from unittest.mock import patch

from AnyQt.QtCore import QSettings

from ..trustedworkflows import TrustedWorkflowsManager
from ....gui.test import QAppTestCase


class TestTrustedWorkflowsManager(QAppTestCase):
    def setUp(self):
        super().setUp()
        self.manager = TrustedWorkflowsManager()
        self.clear_trusted_hashes()

    def tearDown(self):
        self.clear_trusted_hashes()
        super().tearDown()

    @staticmethod
    def clear_trusted_hashes():
        """Delete the trusted workflow hashes from QSettings."""
        settings = QSettings()
        settings.beginGroup("security.trusted-workflows")
        # Removes the key together with its array entries.
        settings.remove("items")
        settings.endGroup()

    def test_add_and_trust(self):
        """Added hashes are reported as trusted; duplicates are ignored."""
        self.manager.add_trusted_hash("hash-1")
        self.assertEqual(self.manager.trusted_hashes(), {"hash-1"})
        self.manager.add_trusted_hash("hash-1")
        self.assertEqual(self.manager.trusted_hashes(), {"hash-1"})

    def test_hash_list_is_capped(self):
        """Only the most recent MAX_TRUSTED_HASHES hashes are kept."""
        with patch.object(TrustedWorkflowsManager, "MAX_TRUSTED_HASHES", 5):
            for i in range(8):
                self.manager.add_trusted_hash(f"hash-{i}")
            hashes = self.manager.trusted_hashes()
        self.assertEqual(len(hashes), 5)
        # The oldest entries are discarded first.
        for i in range(3):
            self.assertNotIn(f"hash-{i}", hashes)
        for i in range(3, 8):
            self.assertIn(f"hash-{i}", hashes)

    def test_overwritten_workflow_hash_invalidated(self):
        """Saving over a file revokes trust in its previous contents."""
        path = os.path.join(tempfile.gettempdir(), "trusted-test.ows")
        self.manager.add_trusted_hash("old-hash", path=path)
        self.manager.add_trusted_hash("new-hash", path=path)
        hashes = self.manager.trusted_hashes()
        self.assertNotIn("old-hash", hashes)
        self.assertIn("new-hash", hashes)

    def test_other_paths_not_affected(self):
        """Invalidating one file does not affect other files' hashes."""
        self.manager.add_trusted_hash("hash-a", path="/path/a.ows")
        self.manager.add_trusted_hash("hash-b", path="/path/b.ows")
        self.manager.add_trusted_hash("hash-c", path="/path/a.ows")
        hashes = self.manager.trusted_hashes()
        self.assertNotIn("hash-a", hashes)
        self.assertIn("hash-b", hashes)
        self.assertIn("hash-c", hashes)

    def test_path_normalization(self):
        """The same path given in different forms matches one entry."""
        rel = os.path.join("sub", "..", "rel.ows")
        self.manager.add_trusted_hash("old-hash", path=rel)
        self.manager.add_trusted_hash("new-hash", path="rel.ows")
        hashes = self.manager.trusted_hashes()
        self.assertNotIn("old-hash", hashes)
        self.assertIn("new-hash", hashes)
