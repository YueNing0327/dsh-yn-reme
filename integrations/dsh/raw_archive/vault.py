"""W11 raw packages. The host must authorize the exact scope/session/revision."""

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class CorruptPackage(ValueError):
    """A stored package did not match its commitment."""


class TargetExists(FileExistsError, ValueError):
    """An export destination must be new."""


_ID = re.compile(r"[A-Za-z0-9_-]+")
_BAD = re.compile(r'[\x00-\x1f<>:"\\|?*]')
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", re.I)
_SCHEMA = (
    "CREATE TABLE revoked (scope TEXT, session TEXT, PRIMARY KEY(scope,session)) WITHOUT ROWID",
    "CREATE TABLE packages (scope TEXT, session TEXT, rev TEXT, seal TEXT NOT NULL, "
    "PRIMARY KEY(scope,session,rev)) WITHOUT ROWID",
    "CREATE TABLE parts (scope TEXT, session TEXT, rev TEXT, name TEXT, body BLOB NOT NULL, "
    "PRIMARY KEY(scope,session,rev,name)) WITHOUT ROWID",
)
_WHERE = " WHERE scope=? AND session=? AND rev=?"


def _key(scope, session, rev):
    if not all(type(s) is str and _ID.fullmatch(s) for s in (scope, session)):
        raise ValueError("invalid scope or session")
    if type(rev) is not int or rev < 1:
        raise ValueError("invalid revision")
    return scope, session, str(rev)


def _describe(key, files):
    # Validate the original spelling. Never repair, decode or rewrite package paths.
    if type(files) is not dict:
        raise ValueError("expected dict[str, bytes]")
    tree = {}
    entries = []
    for name, body in files.items():
        if type(name) is not str or type(body) is not bytes or _BAD.search(name):
            raise ValueError("invalid file name or body")
        name.encode("utf-8")
        components = name.split("/")
        node = tree
        for i, part in enumerate(components):
            if not part or part.endswith((".", " ")) or _DEVICE.fullmatch(part.split(".")[0].rstrip(" ")):
                raise ValueError("unsafe path component")
            leaf = i == len(components) - 1
            # Fold only to detect aliasing on case-insensitive destinations.
            original, child = node.setdefault(part.casefold(), (part, None if leaf else {}))
            if original != part or (child is None) != leaf:
                raise ValueError("ambiguous package paths")
            node = child
        entries.append({"path": name, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()})
    entries.sort(key=lambda entry: entry["path"])
    result = {"format": "vault11/1", "scope": key[0], "session": key[1],
              "rev": int(key[2]), "files": entries}
    canonical = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    result["sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return result


def _denied():
    return PermissionError("package unavailable")


@contextmanager
def _transaction(db, *, write):
    if not isinstance(db, Path):
        raise ValueError("db must be a Path")
    if not write and not db.exists():
        raise _denied()
    uri = db.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as cx:
        if write:
            cx.execute("PRAGMA synchronous=FULL")
        cx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        with cx:
            if not cx.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                if not write:
                    raise _denied()
                for sql in _SCHEMA:
                    cx.execute(sql)
            yield cx


def _load(cx, key, *, allow_new=False):
    if cx.execute("SELECT 1 FROM revoked WHERE scope=? AND session=?", key[:2]).fetchone():
        raise _denied()
    row = cx.execute("SELECT seal FROM packages" + _WHERE, key).fetchone()
    if row is None:
        if cx.execute("SELECT 1 FROM parts" + _WHERE + " LIMIT 1", key).fetchone():
            raise CorruptPackage("missing package header")
        if allow_new:
            return None
        raise _denied()
    files = dict(cx.execute("SELECT name, body FROM parts" + _WHERE, key))
    try:
        info = _describe(key, files)
    except ValueError as exc:
        raise CorruptPackage("invalid stored file") from exc
    if info["sha256"] != row[0]:
        raise CorruptPackage("package checksum mismatch")
    return info, files


def archive(db, scope, session, rev, files):
    """Commit one immutable package, or verify an identical replay."""
    key = _key(scope, session, rev)
    if type(files) is not dict:
        raise ValueError("expected dict[str, bytes]")
    snapshot = files.copy()
    info = _describe(key, snapshot)
    with _transaction(db, write=True) as cx:
        prior = _load(cx, key, allow_new=True)
        if prior is not None:
            if prior[1] != snapshot:
                raise ValueError("revision conflict")
            return
        cx.execute("INSERT INTO packages VALUES (?,?,?,?)", (*key, info["sha256"]))
        cx.executemany("INSERT INTO parts VALUES (?,?,?,?,?)",
                       ((*key, name, body) for name, body in snapshot.items()))


def manifest(db, scope, session, rev):
    key = _key(scope, session, rev)
    with _transaction(db, write=False) as cx:
        return _load(cx, key)[0]


def restore(db, scope, session, rev):
    key = _key(scope, session, rev)
    with _transaction(db, write=False) as cx:
        return _load(cx, key)[1]


def _restore_current(db, scope, session, rev):
    """Only project the latest revision, even if an older host is still open."""
    key = _key(scope, session, rev)
    with _transaction(db, write=False) as cx:
        # Revisions are canonical positive decimal strings, not SQLite-sized integers.
        latest = cx.execute(
            "SELECT rev FROM packages WHERE scope=? AND session=? ORDER BY length(rev) DESC, rev DESC LIMIT 1",
            key[:2],
        ).fetchone()
        if latest != (key[2],):
            raise _denied()
        return _load(cx, key)[1]


def export(db, scope, session, rev, target):
    """Write only into a fresh directory below a trusted, stable parent."""
    files = restore(db, scope, session, rev)
    if not isinstance(target, Path):
        raise ValueError("target must be a Path")
    try:
        target.mkdir()
    except FileExistsError as exc:
        raise TargetExists("target must not exist") from exc
    try:
        created = set()
        for name, body in files.items():
            dest = target
            prefix = []
            for part in name.split("/")[:-1]:
                prefix.append(part)
                dest /= part
                if tuple(prefix) not in created:
                    dest.mkdir()
                    created.add(tuple(prefix))
            with (target / name).open("xb") as stream:
                stream.write(body)
    except BaseException:
        shutil.rmtree(target)
        raise


def revoke(db, scope, session):
    key = _key(scope, session, 1)[:2]
    with _transaction(db, write=True) as cx:
        cx.execute("INSERT OR IGNORE INTO revoked VALUES (?,?)", key)
