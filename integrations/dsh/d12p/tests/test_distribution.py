# SPDX-License-Identifier: Apache-2.0
"""Exercise installation boundaries using synthetic files in disposable directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d12p_vectors import weights


class PublicDistributionTests(unittest.TestCase):
    def test_unverified_weights_are_not_installed(self):
        inventory = weights.manifest()
        self.assertEqual(len(inventory), 21)
        self.assertTrue(all(not (weights.reader_root() / name).exists() for name in inventory))
        with self.assertRaises(weights.WeightsUnavailable):
            weights.verify_weights()

    def test_corrupt_input_cannot_replace_host_material(self):
        first, entry = next(iter(weights.manifest().items()))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            material = folder / "input" / first
            material.parent.mkdir(parents=True)
            material.write_bytes(bytes(entry["bytes"]))
            destination = folder / "site" / first
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"existing")
            with patch.object(weights, "reader_root", return_value=folder / "site"):
                with self.assertRaises(weights.WeightsUnavailable):
                    weights.install(folder / "input")
            self.assertEqual(destination.read_bytes(), b"existing")
            self.assertEqual([p for p in (folder / "site").rglob("*") if p.is_file()], [destination])

    def test_unknown_checkpoint_does_not_trigger_a_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("socket.socket.connect", side_effect=AssertionError("network access")):
                with self.assertRaises(weights.WeightsUnavailable):
                    weights.install(Path(tmp).resolve())


if __name__ == "__main__":
    unittest.main()
