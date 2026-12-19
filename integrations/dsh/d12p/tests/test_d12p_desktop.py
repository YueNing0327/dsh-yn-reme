"""Public, self-contained authorization checks. Uses no credentials or models."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d12p_desktop.history import capture, project


class SourceBinding(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.now = datetime(2026, 1, 3, tzinfo=timezone.utc)
        self.note = "daily/2026-01-02/note.md"
        path = self.root / self.note
        path.parent.mkdir(parents=True)
        path.write_text("---\nsession_id: one\nsource_conversation: "
                        "'[[session/dialog/one.jsonl]]'\n---\nA meeting.\n", encoding="utf8")
        self.dialog = self.root / "session/dialog/one.jsonl"
        self.dialog.parent.mkdir(parents=True)
        self.first = dict(role="user", id="a", created_at="2026-01-02T02:00:00Z",
                          content=[dict(type="text", text="Meeting on the third floor")])
        self.grants = {"one": {"a"}}
        self.write(self.first, dict(self.first, id="b"))

    def write(self, *rows):
        self.dialog.write_text("".join(json.dumps(row) + "\n" for row in rows),
                               encoding="utf8")

    def authorize(self, domain):
        return self.grants if domain == "mine" else {}

    def read(self):
        return capture(self.root, "mine", [self.note], self.now, self.authorize)

    def test_message_authorization(self):
        view = self.read()
        self.assertEqual(len(view.turns), 1)
        self.assertEqual(view.turns[0]["line"], 1)
        ranks = project(view, "Meeting", {"a": self.note}, ["a"], ["a"], [], ["a"])
        self.assertEqual(ranks, dict(selected=[1], pool=[1], vector=[], keyword=[1]))
        view.check(self.authorize)

    def test_conflicting_grants(self):
        for conflicting in (dict(domain="other"), dict(role="assistant"),
                            dict(metadata={"revoked": True}), dict(authorized=False),
                            dict(content=[dict(type="text", text="one", scope="other")]),
                            dict(created_at="2026-01-03T01:00:00Z"),
                            dict(created_at="2026-01-01T00:00:00Z")):
            with self.subTest(conflicting=conflicting):
                self.write(dict(self.first, **conflicting))
                self.assertEqual(self.read().turns, [])

    def test_revocation(self):
        view = self.read()
        self.grants.clear()
        with self.assertRaises(PermissionError):
            view.check(self.authorize)
        self.assertEqual(self.read().turns, [])

    def test_edited_source(self):
        view = self.read()
        self.write(dict(self.first, content="Other text"))
        with self.assertRaises(PermissionError):
            view.check(self.authorize)

    def test_duplicate_message(self):
        self.write(self.first, self.first)
        with self.assertRaises(PermissionError):
            self.read()


if __name__ == "__main__":
    unittest.main()
