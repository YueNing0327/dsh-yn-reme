# SPDX-License-Identifier: Apache-2.0
"""Offline checks for the bundled reader. Run python -B -S -X utf8 test_demo.py."""

from __future__ import annotations

import copy
import unittest
from unittest.mock import Mock, patch

from d12p_full_date import open_reader
from d12p_vectors import weights
from demo import calendar_preview, demonstrate, linked_packet, sample_packet


class ReaderExampleTests(unittest.TestCase):
    def test_update_points_back_to_the_original(self):
        nodes = linked_packet()["nodes"]
        initial = next(node for node in nodes if node["source_ids"] == [1])
        changed = next(node for node in nodes if node["source_ids"] == [2])
        changes = list(zip(changed["target"], changed["op"], changed["src"], strict=True))
        self.assertIn((initial["id"], "edit", [2]), changes)

    def test_only_today_proposes_the_reminder(self):
        self.assertEqual(calendar_preview(), {"before": [], "today": [3], "already_shown": [], "withdrawn": []})

    def test_missing_parameters_explain_the_fallback(self):
        with (
            patch.object(weights, "verify_weights", side_effect=weights.WeightsUnavailable("absent")),
            patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")),
        ):
            report = demonstrate()
        self.assertEqual(report["reader"]["requested"], "full_date")
        self.assertEqual(report["reader"]["active"], "D12P")
        self.assertEqual(report["reader"]["reason"], "weights_unavailable")
        self.assertEqual(report["reader"]["added_turns"], [])
        self.assertTrue(report["reader"]["original_preserved"])

    def test_offline_example_uses_bundled_parameters_when_dependencies_are_present(self):
        from d12p_full_date.reader import _dependencies

        self.assertTrue(weights.verify_weights())
        available = _dependencies() is None
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")):
            result = demonstrate()["reader"]
        if available:
            self.assertEqual(result["active"], "full_date")
            self.assertIn(2, result["added_turns"])
        else:
            self.assertEqual(result["reason"], "tokenizer_or_runtime_unavailable")
            self.assertTrue(result["original_preserved"])

    def test_disabled_reader_preserves_bytes(self):
        packet = sample_packet()
        original = copy.deepcopy(packet)
        with open_reader(enabled=False) as read:
            result = read(packet)
        self.assertEqual(result["memory"].encode("utf-8"), original["memory"].encode("utf-8"))
        self.assertEqual(result["audit"]["reason"], "disabled")
        self.assertEqual(original, packet)

    def test_unavailable_weights_do_not_start_the_provider(self):
        provider = Mock(side_effect=AssertionError("unexpected embedding request"))
        with (
            patch.object(weights, "verify_weights", side_effect=weights.WeightsUnavailable("missing")),
            open_reader(vector_mode="provided", provider=provider) as read,
        ):
            result = read(sample_packet())
        self.assertEqual(result["audit"]["reason"], "weights_unavailable")
        provider.assert_not_called()

    def test_permissions_still_apply_without_weights(self):
        with open_reader(vector_mode="off") as read:
            sample = sample_packet()
            with self.assertRaises(PermissionError):
                read({**sample, "authorized": False})
            with self.assertRaises((ValueError, PermissionError)):
                read({**sample, "denied": [1]})
            other = sample_packet()
            other["turns"][0]["domain"] = "another-owner"
            with self.assertRaises((ValueError, PermissionError)):
                read(other)


if __name__ == "__main__":
    unittest.main()
