# SPDX-License-Identifier: Apache-2.0
"""Exercise installation boundaries using synthetic files in disposable directories."""

from importlib.util import find_spec
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d12p_vectors import weights


class PublicDistributionTests(unittest.TestCase):
    def test_parameter_files_contain_only_inference_fields(self):
        allowed = set("""
            1 2 4 8 16 24 32 48 64 80 F11 P11 T06 T11 T13 aggregation base base_id
            base_model base_sha256 bias boost calibration coef coefficients columns dim distributions
            encoder_sha256 encoder_weight_sha256 excluded feature_hash features features_sha features_sha256
            focus frozen_sha256 gate hybrid intercept linear low mean model models overlap parser profile
            protocol rank rate raw reference relative residual risk scale span_sha256 tables threshold
            trees uncertain usage v1 variant version weight weights
        """.split())
        labels = {
            "T06-v1", "authorized-visible-continuations-v1", "new", "new_history", "package",
            "partial-support-1", "support-v2-direct-1", "v2-span-content-focus-1", "v2-t11-residual-1",
        }

        def check(value, field=None):
            if isinstance(value, dict):
                self.assertTrue(set(value) <= allowed, "unexpected inference field")
                for key, child in value.items():
                    check(child, key)
            elif isinstance(value, list):
                for child in value:
                    check(child, field)
            elif isinstance(value, str):
                if field in {"columns", "features"}:
                    self.assertRegex(value, r"^[A-Za-z_][A-Za-z0-9_]{0,55}\Z")
                elif field in {"version", "profile", "protocol", "variant", "usage"}:
                    self.assertIn(value, labels)
                else:
                    self.assertIn(field, {"feature_hash", "features_sha", "features_sha256", "base_model",
                                          "encoder_weight_sha256", "base_sha256", "span_sha256", "frozen_sha256",
                                          "parser", "aggregation", "encoder_sha256", "base_id"})
                    self.assertRegex(value, r"^[a-f0-9]{64}\Z")
            else:
                self.assertIn(type(value), (float, int))
                self.assertTrue(math.isfinite(value))

        for name in weights.manifest():
            check(json.loads((weights.reader_root() / name).read_bytes()))

    @unittest.skipUnless(find_spec("numpy"), "requires the inference dependencies")
    def test_reader_loads_all_scorers_and_calibration_tables(self):
        from d12p_full_date.evidence import api, legacy
        from d12p_full_date.evidence_v2 import legacy as contrast
        from d12p_full_date.evidence_v3 import adaptive, model
        from d12p_full_date.evidence_v4 import estimator

        self.assertIn("T11", legacy.thresholds())
        self.assertIn("T11", legacy.engine(None).rankers)
        self.assertTrue(legacy.t06(None)[1]["trees"])
        self.assertTrue(api._load()[0]["focus"])
        self.assertTrue(contrast.model()["model"]["trees"])
        self.assertTrue(adaptive.load()["hybrid"])
        self.assertTrue(model.load()["weights"])
        self.assertEqual(estimator.load(None)[0]["profile"], "new")
        with self.assertRaises(ValueError):
            estimator.load("unknown")

    def test_all_inference_parameters_are_bundled_and_verified(self):
        inventory = weights.manifest()
        self.assertEqual(len(inventory), 21)
        self.assertTrue(weights.verify_weights())
        self.assertEqual(weights.install(weights.reader_root()), 0)

    def test_offline_restore_and_changed_bytes(self):
        source = weights.reader_root()
        first = next(iter(weights.manifest()))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch.object(weights, "reader_root", return_value=root):
                with self.assertRaises(weights.WeightsUnavailable):
                    weights.verify_weights()
                self.assertEqual(weights.install(source), 21)
                target = root / first
                data = target.read_bytes()
                target.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                with self.assertRaises(weights.WeightsUnavailable):
                    weights.verify_weights()
                with self.assertRaises(weights.WeightsUnavailable):
                    weights.install(source)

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
