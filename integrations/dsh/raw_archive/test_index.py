"""Isolated index tests. All material is synthetic and stays in memory."""

import unittest
from copy import deepcopy

from .index import build, explain, search


def projection(*texts):
    return {
        "id": "sample",
        "turns": [{"id": f"m{i}", "role": "user", "text": text} for i, text in enumerate(texts)],
    }


class IndexTests(unittest.TestCase):
    def test_original_code_point_partition(self):
        pieces = ["🪴e\u0301“青瓷！”", "\r\n", "　重１．５㎏。", "\u2028", "尾段 "]
        text = "".join(pieces)
        doc = projection("首句。", text, "")
        doc["turns"][1]["role"] = "assistant"
        index = build(doc)
        result = explain(index, "m1")
        self.assertEqual(result["doc"], "sample")
        self.assertEqual(len(result["sentences"]), len(pieces))
        offset = 0
        for sid, (sentence, piece) in enumerate(zip(result["sentences"], pieces), 1):
            end = offset + len(piece)
            self.assertEqual(index["spans"][sid], [1, offset, end])
            self.assertEqual((sentence["sid"], sentence["ordinal"]), (sid, 1))
            self.assertEqual((sentence["id"], sentence["role"]), ("m1", "assistant"))
            self.assertEqual((sentence["start"], sentence["end"], sentence["text"]), (offset, end, piece))
            for feature in sentence["features"]:
                lo, hi = feature["start"], feature["end"]
                self.assertTrue(offset <= lo < hi <= end)
                self.assertEqual(feature["text"], text[lo:hi])
            offset = end
        self.assertEqual(index["spans"][-1], [2, 0, 0])
        self.assertEqual(explain(index, "m2")["sentences"][0]["text"], "")
        self.assertEqual(explain(index, "missing"), {})

    def test_normalized_reverse_lookups_keep_original_anchors(self):
        cases = [
            ("００７．５０", "7.5", "num:15/2"),
            ("１．５㎏", "1500g", "qty:1500:g"),
            ("三厘米", "30mm", "qty:30:mm"),
            ("下午三点半", "15:30", "time:15:30"),
            ("ＱＸ－４２Ｂ", "qx42b", "code:qx42b"),
        ]
        for literal, query, key in cases:
            with self.subTest(literal=literal):
                prefix = "🪴。记录："
                index = build(projection(prefix + literal + "。", "背景。"))
                self.assertEqual(search(index, query, mode="base"), [])
                self.assertEqual(search(index, query, mode="features"), ["m0"])
                lo, hi = len(prefix), len(prefix) + len(literal)
                self.assertEqual(index["sparse"][key], [[1, lo, hi]])
                self.assertIn(
                    {"key": key, "start": lo, "end": hi, "text": literal},
                    explain(index, "m0")["sentences"][1]["features"],
                )

    def test_no_combining_across_sentences(self):
        index = build(projection("青。瓷。", "青瓷。", "三。厘米。", "三厘米。"))
        for mode in ("base", "features"):
            self.assertEqual(search(index, "青瓷", mode=mode), ["m1"])
        self.assertEqual(search(index, "30mm", mode="features"), ["m3"])

    def test_no_inferred_or_imported_edges(self):
        doc = projection("关于《青瓷》型号 QX-42。", "那个改成下午三点半。", "取消。")
        edge = {"topic": 0, "content": 1, "weight": 1.0}
        doc["links"] = [edge]
        index = build(doc)
        self.assertEqual(index["links"], [])
        # Even an old index carrying edges must not expose or score them.
        index["links"].append(edge)
        for mode in ("base", "features"):
            self.assertEqual(search(index, "青瓷", mode=mode), ["m0"])
            self.assertEqual(search(index, "青瓷", mode=mode, seeds=["m0"]), [])
            self.assertEqual(search(index, "", mode=mode, seeds=["m0"]), [])
        for mid in ("m0", "m1"):
            self.assertEqual(explain(index, mid)["hints"], [])
        for mode in ("near", "linked", "unknown"):
            with self.assertRaises(ValueError):
                search(index, "青瓷", mode=mode, seeds=["m0"])

    def test_exclusions_before_limit_and_stable_ties(self):
        doc = projection("Orchid", "Orchid", "Orchid", "Iris")
        doc["turns"][0]["id"] = "z"
        original = deepcopy(doc)
        index = build(doc)
        for mode in ("base", "features"):
            self.assertEqual(search(index, "ORCHID", mode=mode), ["z", "m1", "m2"])
            self.assertEqual(search(index, "orchid", mode=mode, seeds=["z", "absent"], limit=1), ["m1"])
            for seeds in ([], ["absent"], ["z", "m1", "m2"]):
                self.assertEqual(search(index, "orchid", mode=mode, seeds=seeds), [])
            self.assertEqual(search(index, "orchid", mode=mode, limit=0), [])
            self.assertEqual(search(index, "orchid", mode=mode, limit=-1), [])
        self.assertEqual(doc, original)
        self.assertEqual(index, build(original))

    def test_projection_validation(self):
        for field, value in (("id", "m0"), ("id", "bad id"), ("role", "other"), ("text", None)):
            with self.subTest(field=field, value=value):
                doc = projection("red", "blue")
                doc["turns"][1][field] = value
                with self.assertRaises(ValueError):
                    build(doc)
