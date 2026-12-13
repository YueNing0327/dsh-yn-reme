"""Black-box single-file operations on disposable inputs only."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from . import snapshot as s


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.raw = self.home / s.LOG
        self.data = b'\x00\xff\r\n\t\x80'
        self.raw.write_bytes(self.data)
        self.db = self.home / '临时 01.w11.db'

    def test_opaque_bytes_do_not_need_decoder(self):
        info = s.save(self.raw, self.db)
        self.assertEqual(info['size'], len(self.data))
        with self.assertRaises(s.NotProjectable):
            s.lookup(self.db, 'irrelevant')
        self.assertEqual(s.restore(self.db, self.home / '恢复 副本'), info)
        self.assertEqual((self.home / '恢复 副本' / s.LOG).read_bytes(), self.data)

    def test_no_replacement(self):
        s.save(self.raw, self.db)
        self.raw.write_bytes(b'different')
        with self.assertRaises(FileExistsError):
            s.save(self.raw, self.db)
        with self.assertRaises(FileExistsError):
            s.restore(self.db, self.home)
        self.assertEqual(self.raw.read_bytes(), b'different')
        self.assertEqual(s.verify(self.db)['size'], len(self.data))

    def test_changing_source_and_live_output_refused(self):
        with mock.patch.object(s, '_stable', side_effect=[b'one', b'two']):
            with self.assertRaises(ValueError):
                s.save(self.raw, self.db)
        self.assertFalse(self.db.exists())
        protected = self.home / '.dsh'
        protected.mkdir()
        with self.assertRaises(ValueError):
            s.save(self.raw, protected / self.db.name)
        self.assertEqual(list(protected.iterdir()), [])

    def test_companion_collision(self):
        self.db.with_name(self.db.name + '-wal').write_bytes(b'collision')
        with self.assertRaises(FileExistsError):
            s.save(self.raw, self.db)
        self.assertFalse(self.db.exists())

    def test_corruption_prevents_export(self):
        s.save(self.raw, self.db)
        conn = sqlite3.connect(self.db)
        try:
            conn.execute('UPDATE parts SET body=?', (b'modified',))
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(s.vault.CorruptPackage):
            s.restore(self.db, self.home / 'fresh')
        self.assertFalse((self.home / 'fresh').exists())

    def test_project_only_explicit_current_view(self):
        text = '  下午两点到，带设备 AX-77。\t\r\n'
        msg = {'turns': [{'id': 'a7', 'role': 'user', 'text': text}]}
        fixture = self.home / 'conversation.json'
        fixture.write_text(json.dumps(msg), encoding='utf8')
        s.save(fixture, self.db)
        before = self.db.read_bytes()
        self.assertEqual(s.lookup(self.db, 'AX77', features=True)[0]['text'], text)
        self.assertEqual(s.lookup(self.db, '14:00', features=True)[0]['role'], 'user')
        self.assertEqual(s.lookup(self.db, ''), [])
        self.assertEqual(before, self.db.read_bytes())
