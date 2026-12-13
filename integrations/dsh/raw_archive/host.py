"""Single-owner offline host. The caller owns consent, capture, paths and revision selection.

Grants are local to one instance. Withdrawal persists in the vault. No service or summary engine.
"""

import hashlib
import json
import threading
from functools import wraps
from pathlib import Path

from . import vault


def digest(b):
    return hashlib.sha256(b).hexdigest()


def wire(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf8")


def identity(files):
    return digest(wire([[p, len(b), digest(b)] for p, b in sorted(files.items())]))


def index_module():
    # Optional: capture, restoration and material do not import this module.
    from . import index

    return index


def serialized(function):
    @wraps(function)
    def call(self, *a, **kw):
        with self.lock:
            return function(self, *a, **kw)

    return call


def _validate_document(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("id"), str) or not isinstance(doc.get("turns"), list):
        raise ValueError("invalid history")
    ids = set()
    for m in doc["turns"]:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"] or m["id"] in ids:
            raise ValueError("ambiguous turn identity")
        if not isinstance(m.get("role"), str) or not isinstance(m.get("text"), str):
            raise ValueError("invalid projection")
        ids.add(m["id"])
    return doc


def fixture_document(files):
    """Read only the synthetic conversation.json format, never infer a native format."""
    return _validate_document(json.loads(files["conversation.json"]))


class LabHost:
    """One serialized trusted offline owner per db+scope+session. No client authentication here."""

    def __init__(self, db, scope, session, *, enabled=False, project=fixture_document):
        self.db = Path(db)
        self.scope = scope
        self.session = session
        self.enabled = enabled is True
        self._view = project
        self._grant = {}
        self._current = None
        self._cache = {}
        self.lock = threading.RLock()

    def _check_on(self):
        if not self.enabled:
            raise PermissionError("disabled")

    @serialized
    def stage(self, rev, files, expected):
        """The trusted upstream manifest must cover the entire frozen snapshot."""
        self._check_on()
        if type(files) is not dict or not files or any(
            type(p) is not str or type(b) is not bytes for p, b in files.items()
        ):
            raise ValueError("file bundle")
        snapshot = files.copy()
        if expected != {p: digest(b) for p, b in snapshot.items()}:
            raise ValueError("incomplete source")
        if type(rev) is not int or (self._current and rev < self._current[0]):
            raise ValueError("invalid or older revision")
        vault.archive(self.db, self.scope, self.session, rev, snapshot)
        state = rev, identity(snapshot)
        if self._current != state:
            self.end_access()
            self._current = state
        return state

    @serialized
    def select(self, rev, stamp):
        """After restart, resupply the trusted revision and package identity."""
        self._check_on()
        self.end_access()
        if type(rev) is not int or (self._current and rev < self._current[0]):
            raise PermissionError("revision")
        files = vault.restore(self.db, self.scope, self.session, rev)
        if identity(files) != stamp:
            raise PermissionError("revision")
        self._current = (rev, stamp)

    @serialized
    def issue(self, scope, session, rev, purpose, *, through=None, approved=False):
        self._check_on()
        if not (
            approved is True and self._current and type(rev) is int and rev == self._current[0]
            and scope == self.scope and session == self.session
        ):
            raise PermissionError("access")
        if purpose not in ("restore", "search", "summary", "maintenance"):
            raise PermissionError("purpose")
        if through is not None and (type(through) is not int or through < 0 or purpose == "restore"):
            raise PermissionError("range")
        key = object()
        self._grant[key] = (self._current, purpose, through)
        return key

    @serialized
    def withdraw(self):
        self._check_on()
        self.end_access()
        self._current = None
        vault.revoke(self.db, self.scope, self.session)

    @serialized
    def end_access(self):
        self._grant.clear()
        self._cache.clear()

    @serialized
    def discard_features(self):
        self._cache.clear()

    def _read(self, key, purpose):
        self._check_on()
        ticket = self._grant.get(key)
        if not ticket or ticket[0] != self._current or purpose != ticket[1]:
            raise PermissionError("access")
        rev, stamp = self._current
        # Historical packages remain recoverable but cannot re-enter search or material.
        read = vault.restore if purpose == "restore" else vault._restore_current
        files = read(self.db, self.scope, self.session, rev)
        if identity(files) != stamp:
            raise PermissionError("revision drift")
        return files, ticket[2]

    @serialized
    def original(self, key):
        return self._read(key, "restore")[0]

    @serialized
    def restore_to(self, key, target):
        self._read(key, "restore")
        return vault.export(self.db, self.scope, self.session, self._current[0], Path(target))

    def _projection(self, key, purpose):
        files, n = self._read(key, purpose)
        doc = self._view(files)
        if self._view is not fixture_document:
            _validate_document(doc)
        if doc["id"] != self.session:
            raise PermissionError("session")
        # Do not expose metadata, attachments, or later turns to the optional index.
        turns = [{k: m[k] for k in ("id", "role", "text")} for m in doc["turns"][:n]]
        return dict(id=self.session, turns=turns)

    @serialized
    def material(self, key, purpose):
        if purpose not in ("summary", "maintenance"):
            raise PermissionError("purpose")
        doc = self._projection(key, purpose)
        return dict(doc=doc, revision=self._current[0], view=digest(wire(doc)), purpose=purpose)

    def _index(self, doc, stamp):
        impl = index_module()
        if stamp not in self._cache:
            self._cache[stamp] = wire(impl.build(doc))
        return impl, json.loads(self._cache[stamp])

    @serialized
    def candidates(self, key, question, *, mode="base", limit=3, seeds=None):
        doc = self._projection(key, "search")
        visible = {x["id"]: x for x in doc["turns"]}
        if type(limit) is not int or not 0 <= limit <= 60 or mode not in ("base", "features"):
            raise ValueError("request")
        if seeds is not None and (
            not isinstance(seeds, list) or len(seeds) > 60 or any(i not in visible for i in seeds)
        ):
            raise PermissionError("seeds")
        if not doc["turns"] or not limit or not isinstance(question, str) or not question.strip():
            return []
        stamp = digest(wire(doc))
        impl, data = self._index(doc, stamp)
        result = impl.search(data, question, mode=mode, limit=limit, seeds=seeds)
        if len(result) > limit or len(result) != len(set(result)) or any(
            x not in visible or x in (seeds or []) for x in result
        ):
            raise ValueError("invalid reference")
        # The index supplies only IDs. Resolve all text and roles from fresh authorized originals.
        return [
            dict(
                scope=self.scope, session=self.session, revision=self._current[0], view=stamp,
                message_id=i, role=visible[i]["role"], source_revision=digest(wire(visible[i])),
                text=visible[i]["text"],
            )
            for i in result
        ]
