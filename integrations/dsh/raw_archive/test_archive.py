"""Offline contract checks using only synthetic, caller-supplied snapshots."""

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

from . import vault
from .host import LabHost, digest, identity, wire
from .reader import SearchHost

SCOPE = "garden"
SESSION = "plot_7"
KEY = (SCOPE, SESSION, 1)
FIRST = {"id": "a", "role": "user", "text": "  🌱 Aster 42 cm.\r\n蓝色。\t"}
LATER = {"id": "b", "role": "assistant", "text": "Marigold only."}


def snapshot(first=FIRST):
    doc = {
        "id": SESSION,
        "future": "Marigold",
        "turns": [
            {**first, "extra": "Marigold"},
            LATER,
            {"id": "c", "role": "tool", "text": ""},
            {"id": "d", "role": "system", "text": " \r\n"},
        ],
    }
    return {
        "conversation.json": (json.dumps(doc, ensure_ascii=False, indent=2) + "\r\n").encode(),
        "branches/蓝/event": b"\xef\xbb\xbf{}\r\n\x00",
        "assets/unknown.bin": bytes(range(256)),
        "empty": b"",
    }


def expected(files):
    return {path: hashlib.sha256(body).hexdigest() for path, body in files.items()}


def exported(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        # Use a trusted, writable working directory and inherit its permissions.
        self.root = Path.cwd() / f"archive-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.db = self.root / "archive.db"
        self.files = snapshot()
        self.host = SearchHost(self.db, SCOPE, SESSION, enabled=True)

    def stage(self):
        return self.host.stage(1, self.files, expected(self.files))

    def grant(self, purpose, *, through=None, revision=1):
        return self.host.issue(SCOPE, SESSION, revision, purpose, through=through, approved=True)

    def test_exact_bytes_manifest_replay_and_conflict(self):
        files = self.files
        vault.archive(self.db, *KEY, files)
        vault.archive(self.db, *KEY, dict(reversed(files.items())))
        with self.assertRaises(ValueError):
            vault.archive(self.db, *KEY, {**files, "empty": b"!"})
        info = vault.manifest(self.db, *KEY)
        self.assertEqual((info["scope"], info["session"], info["rev"]), KEY)
        self.assertEqual(
            info["files"],
            [{"path": p, "size": len(files[p]), "sha256": h} for p, h in sorted(expected(files).items())],
        )
        seal = info.pop("sha256")
        canonical = json.dumps(info, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(seal, hashlib.sha256(canonical).hexdigest())
        self.assertEqual(vault.restore(self.db, *KEY), files)

    def test_unknown_keys_are_not_empty_packages(self):
        with self.assertRaises(PermissionError):
            vault.restore(self.db, *KEY)
        self.assertFalse(self.db.exists())
        vault.archive(self.db, *KEY, {})
        self.assertEqual(vault.restore(self.db, *KEY), {})
        for key in [("other", SESSION, 1), (SCOPE, "other", 1), (SCOPE, SESSION, 2)]:
            with self.subTest(key=key):
                for read in (vault.manifest, vault.restore):
                    with self.assertRaises(PermissionError):
                        read(self.db, *key)
                with self.assertRaises(PermissionError):
                    vault.export(self.db, *key, self.root / "missing")
                self.assertFalse((self.root / "missing").exists())

    def test_capture_requires_complete_snapshot_but_not_a_known_format(self):
        hashes = expected(self.files)
        missing = self.files.copy()
        del missing["empty"]
        for files in [missing, {**self.files, "empty": b"x"}, {**self.files, "more": b""}]:
            with self.subTest(paths=list(files)), self.assertRaises(ValueError):
                self.host.stage(1, files, hashes)
            with self.assertRaises(PermissionError):
                vault.restore(self.db, *KEY)
        opaque = {"unknown.format": b"\xff\x00"}
        self.host.stage(1, opaque, expected(opaque))
        self.assertEqual(self.host.original(self.grant("restore")), opaque)

    def test_export_never_merges_or_overwrites(self):
        self.stage()
        key = self.grant("restore")
        target = self.root / "new"
        self.host.restore_to(key, target)
        self.assertEqual(exported(target), self.files)
        (target / "empty").write_bytes(b"keep")
        blank = self.root / "blank"
        blank.mkdir()
        for existing in (target, blank, target / "empty"):
            with self.subTest(target=existing.name), self.assertRaises(FileExistsError):
                self.host.restore_to(key, existing)
        self.assertEqual(exported(target), {**self.files, "empty": b"keep"})
        self.assertEqual(list(blank.iterdir()), [])

    def test_unsafe_or_ambiguous_paths_reject_the_whole_package(self):
        unsafe = ["../x", "a/../x", "/x", "a//x", "./x", "a/", r"a\x", "C:/x", "x:y", "NUL.txt", "a. ", "x\0y"]
        cases = [(name,) for name in unsafe] + [("A", "a"), ("a", "a/b"), ("a/b", "a"), ("A/x", "a/y")]
        for names in cases:
            files = {"good": b"keep", **dict.fromkeys(names, b"bad")}
            with self.subTest(names=names), self.assertRaises(ValueError):
                vault.archive(self.db, *KEY, files)
            with self.assertRaises(PermissionError):
                vault.restore(self.db, *KEY)

    def test_default_closed_and_explicit_authorization(self):
        disabled = LabHost(self.db, SCOPE, SESSION)
        with self.assertRaises(PermissionError):
            disabled.stage(1, self.files, expected(self.files))
        self.assertFalse(self.db.exists())
        with self.assertRaises(PermissionError):
            self.grant("search")
        self.stage()
        with self.assertRaises(PermissionError):
            self.host.issue(*KEY, "restore")
        for key in [("other", SESSION, 1), (SCOPE, "other", 1), (SCOPE, SESSION, 2)]:
            with self.subTest(key=key), self.assertRaises(PermissionError):
                self.host.issue(*key, "search", approved=True)
        for purpose, n in [("other", None), ("restore", 1), ("summary", -1), ("search", True)]:
            with self.subTest(purpose=purpose, through=n), self.assertRaises(PermissionError):
                self.grant(purpose, through=n)

    def test_grants_are_purpose_bound_and_end_with_access(self):
        self.stage()
        operations = {
            "restore": self.host.original,
            "summary": lambda k: self.host.material(k, "summary"),
            "maintenance": lambda k: self.host.material(k, "maintenance"),
            "search": lambda k: self.host.lookup(k, "Aster"),
        }
        grants = {name: self.grant(name) for name in operations}
        for name, read in operations.items():
            self.assertTrue(read(grants[name]))
            for other, key in grants.items():
                if other != name:
                    with self.subTest(operation=name, grant=other), self.assertRaises(PermissionError):
                        read(key)
        with self.assertRaises(PermissionError):
            self.host.restore_to(grants["search"], self.root / "denied")
        self.assertFalse((self.root / "denied").exists())
        self.host.end_access()
        for name, read in operations.items():
            with self.assertRaises(PermissionError):
                read(grants[name])

    def test_prefix_is_the_entire_view_even_after_full_search(self):
        self.stage()
        full = self.grant("search")
        (later,) = self.host.lookup(full, "Marigold")
        self.assertEqual(later["message_id"], "b")
        prefix = self.grant("search", through=1)
        doc = {"id": SESSION, "turns": [FIRST]}
        for purpose in ("summary", "maintenance"):
            material = self.host.material(self.grant(purpose, through=1), purpose)
            self.assertEqual(material["doc"], doc)
            self.assertEqual(material["view"], digest(wire(doc)))
        self.assertEqual(self.host.lookup(self.grant("search", through=0), "Aster"), [])
        with self.assertRaises(PermissionError):
            self.host.lookup(prefix, "Aster", seeds=["b"])
        for mode in ("base", "features"):
            self.assertEqual(self.host.lookup(prefix, "Marigold", mode=mode), [])
            (hit,) = self.host.lookup(prefix, "Aster", mode=mode)
            self.assertEqual((hit["message_id"], hit["text"]), ("a", FIRST["text"]))
            self.assertEqual(hit["source_revision"], digest(wire(FIRST)))
            self.assertEqual(hit["view"], digest(wire(doc)))
            self.assertNotIn(b"Marigold", wire(hit))
        with self.assertRaises(PermissionError):
            self.host.locate(prefix, "a", revision=1, view=later["view"])
        with self.assertRaises(PermissionError):
            self.host.locate(prefix, "b", revision=1, view=hit["view"])
        detail = self.host.locate(prefix, "a", revision=1, view=hit["view"])["detail"]
        self.assertNotIn(b"Marigold", wire(detail))
        self.assertTrue(detail["sentences"])
        for part in detail["sentences"]:
            self.assertEqual(part["text"], FIRST["text"][part["start"] : part["end"]])

    def test_only_direct_modes_and_no_relation_hints(self):
        self.stage()
        key = self.grant("search")
        for mode in ("near", "linked"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.host.lookup(key, "Aster", mode=mode)
        (hit,) = self.host.lookup(key, "Aster", mode="features")
        detail = self.host.locate(key, "a", revision=1, view=hit["view"])["detail"]
        self.assertEqual(detail.get("hints", []), [])
        self.assertNotIn("links", detail)

    def test_cache_rebuild_and_revision_change(self):
        self.stage()
        key = self.grant("search")
        original = self.host.lookup(key, "Aster")
        (old,) = original
        self.host.discard_features()
        self.assertEqual(self.host.lookup(key, "Aster"), original)
        revised = snapshot({**FIRST, "text": "Clover"})
        self.host.stage(2, revised, expected(revised))
        with self.assertRaises(PermissionError):
            self.host.lookup(key, "Aster")
        current = self.grant("search", revision=2)
        self.assertEqual(self.host.lookup(current, "Aster"), [])
        (new,) = self.host.lookup(current, "Clover")
        self.assertEqual((new["revision"], new["text"]), (2, "Clover"))
        self.assertNotEqual(old["view"], new["view"])
        for rev, view in [(1, new["view"]), (2, old["view"])]:
            with self.assertRaises(PermissionError):
                self.host.locate(current, "a", revision=rev, view=view)
        self.assertEqual(vault.restore(self.db, *KEY), self.files)

    def test_revocation_blocks_warm_cache_and_late_replay(self):
        self.stage()
        self.host.stage(2, self.files, expected(self.files))
        key = self.grant("search", revision=2)
        (hit,) = self.host.lookup(key, "Aster")
        vault.archive(self.db, "other", SESSION, 1, self.files)
        # Withdrawal by another owner must take effect even for a warm reader.
        LabHost(self.db, SCOPE, SESSION, enabled=True).withdraw()
        with self.assertRaises(PermissionError):
            self.host.lookup(key, "Aster")
        with self.assertRaises(PermissionError):
            self.host.locate(key, "a", revision=2, view=hit["view"])
        for revision in (1, 2, 3):
            with self.assertRaises(PermissionError):
                vault.restore(self.db, SCOPE, SESSION, revision)
            with self.assertRaises(PermissionError):
                vault.archive(self.db, SCOPE, SESSION, revision, self.files)
        self.assertEqual(vault.restore(self.db, "other", SESSION, 1), self.files)

    def test_fresh_interpreter_recovery_without_index_or_source(self):
        stamp = identity(self.files)
        self.assertEqual(self.stage(), (1, stamp))
        old_key = self.grant("restore")
        reopened = LabHost(self.db, SCOPE, SESSION, enabled=True)
        reopened.select(1, stamp)
        with self.assertRaises(PermissionError):
            reopened.original(old_key)
        target = self.root / "recovered"
        child = """
import sys
from pathlib import Path

parent, db, scope, session, stamp, target = sys.argv[1:]
sys.path.insert(0, parent)
sys.modules["raw_archive.index"] = None
from raw_archive.host import LabHost

host = LabHost(Path(db), scope, session, enabled=True)
try:
    host.select(1, "0" * 64)
except PermissionError:
    pass
else:
    raise AssertionError("wrong snapshot accepted")
host.select(1, stamp)
key = host.issue(scope, session, 1, "restore", approved=True)
host.restore_to(key, Path(target))
"""
        parent = str(Path(__file__).resolve().parents[1])
        args = [parent, str(self.db), SCOPE, SESSION, stamp, str(target)]
        subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", child, *args],
            cwd=self.root,
            check=True,
            timeout=30,
        )
        self.assertEqual(exported(target), self.files)


if __name__ == "__main__":
    unittest.main()
