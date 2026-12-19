"""Validate original-turn grants and source-bound transaction records.

All data is supplied by a trusted host. Hashes detect accidental substitution,
not authorization. Nothing here reads a file, submits a prompt or writes a log.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import re


SCHEMA = "d12p.source-bound.v1"
LOCAL_ID_PREFIX = "d12p-literal-v1-"
OPERATIONS = frozenset(("new", "none", "edit", "add", "confirm", "cancel", "replace", "drop"))
_EXCLUDED = ("private", "deleted", "ban", "revoked", "withdrawn", "denied")


def require(value, reason):
    if not value:
        raise ValueError(reason)


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return sha256(raw).hexdigest()


def time_of(value):
    require(type(value) is str, "timestamp required")
    try:
        result = datetime.fromisoformat(value)
        require(result.utcoffset() is not None, "timestamp requires a time zone")
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid qualified timestamp") from None


def valid_name(value):
    return type(value) is str and bool(value.strip()) and not any(ord(ch) < 32 for ch in value)


def _reference(value):
    # Earlier trusted writers serialized source IDs as canonical decimal strings.
    if type(value) is str and re.fullmatch("[1-9][0-9]*", value):
        value = int(value)
    require(type(value) is int and value > 0, "invalid source position")
    return value


def _permissions(record, domain):
    if (record.get("domain") != domain or record.get("scope", domain) != domain
            or record.get("authorized", True) is not True or record.get("allowed", True) is not True
            or any(record.get(k, False) is not False for k in _EXCLUDED)):
        raise PermissionError("record unavailable in this scope")


class Snapshot:
    """Transient view. IDs are caller-owned positions, never recomputed indexes."""
    def __init__(self, packet):
        if (type(packet) is not dict or packet.get("authorized") is not True
                or packet.get("allowed", True) is not True
                or not valid_name(packet.get("domain"))
                or packet.get("scope", packet["domain"]) != packet["domain"]
                or any(packet.get(k, False) is not False for k in ("deleted", "private", "ban"))):
            raise PermissionError("explicit host permission required")
        self.domain = packet["domain"]
        self.now = time_of(packet.get("now"))
        self.base = packet.get("base")
        require(type(self.base) is int and self.base >= 0, "invalid source boundary")
        self.denied = set()
        for flag in ("revoked", "withdrawn", "denied"):
            entries = packet.get(flag, ())
            if entries is False:
                continue
            if not isinstance(entries, (list, tuple, set, frozenset)):
                raise PermissionError("invalid exclusion grant")
            for n in entries:
                require(type(n) is int and n > 0, "invalid exclusion position")
                self.denied.add(n)
        require(type(packet.get("turns")) is list, "expected approved original turns")
        self.turns = {}
        self.known = {}
        self.by_locator = {}
        self.bindings = {}
        previous = None
        last = 0
        for row in packet["turns"]:
            require(type(row) is dict, "invalid original")
            _permissions(row, self.domain)
            n = row.get("id")
            require(type(n) is int and last < n <= self.base, "non-chronological source ID")
            if (n in self.denied or row.get("allowed") is not True or row.get("role", "user") != "user"
                    or row.get("user_index", 0) is None):
                raise PermissionError("unapproved speaker or turn")
            require(type(row.get("user")) is str and bool(row["user"].strip())
                    and type(row.get("assistant", "")) is str, "missing user evidence")
            require(valid_name(row.get("source")) and valid_name(row.get("session")),
                    "stable session and source required")
            spoken = time_of(row.get("time"))
            known = time_of(row.get("known_at", row.get("time")))
            require((previous is None or previous <= spoken) and spoken <= known <= self.now,
                    "future or non-chronological original")
            locator = digest([self.domain, row["session"], row["source"]])
            require(locator not in self.by_locator, "duplicate original identity")
            proof = digest([locator, "user", spoken.isoformat(), known.isoformat(), row["user"]])
            self.by_locator[locator] = n
            self.bindings[n] = {"locator": locator, "proof": proof}
            self.turns[n] = row
            self.known[n] = known
            last = n
            previous = spoken
        self.signature = digest([self.domain, self.now.isoformat(), self.base,
                                 sorted(self.denied), self.bindings])

    def check_live(self, packet):
        if Snapshot(packet).signature != self.signature:
            raise PermissionError("approved source snapshot changed")


def normalize(snapshot, records):
    """Accept only a complete, acyclic graph anchored in this exact snapshot."""
    require(isinstance(records, (tuple, list)), "expected a list of approved records")
    normalized = []
    seen = set()
    for row in records:
        require(type(row) is dict, "invalid record")
        _permissions(row, snapshot.domain)
        identity = row.get("id")
        require(valid_name(identity) and identity not in seen, "duplicate or invalid record identity")
        seen.add(identity)
        require(all(type(row.get(k)) is str and row[k].strip() for k in ("item", "text")),
                "missing record content")
        publication = _reference(row.get("publish_seq"))
        require(publication in snapshot.turns, "unbound publication")
        at = time_of(row.get("known_at"))
        require(snapshot.known[publication] <= at <= snapshot.now, "invalid publication time")
        if row.get("created_at") is not None:
            require(time_of(row["created_at"]) <= at, "invalid creation time")
        for name in ("source_ids", "target", "op", "src"):
            require(type(row.get(name)) is list and row[name], "missing operation metadata")
        require(len(row["target"]) == len(row["op"]) == len(row["src"]),
                "unaligned target, operation and evidence")
        require("none" not in row["op"] or len(row["op"]) == 1,
                "a non-action cannot be combined with changes")
        source_ids = [_reference(n) for n in row["source_ids"]]
        require(len(set(source_ids)) == len(source_ids), "duplicate source")
        require(all(n in snapshot.turns and n <= publication and snapshot.known[n] <= at
                    for n in source_ids), "unknown, excluded or future evidence")
        if identity.startswith(LOCAL_ID_PREFIX):
            require(len(source_ids)==1
                    and identity==LOCAL_ID_PREFIX+digest(snapshot.bindings[source_ids[0]]),
                    "literal note source changed")
        per_action = []
        unique = set()
        for parent, operation, group in zip(row["target"], row["op"], row["src"], strict=True):
            require(type(operation) is str and operation in OPERATIONS, "unknown operation")
            require((parent is None if operation in ("new", "none") else valid_name(parent)),
                    "action and target disagree")
            require(type(group) is list and group, "operation has no source")
            refs = [_reference(t) for t in group]
            require(len(set(refs)) == len(refs), "duplicate operation source")
            key = (parent, operation, frozenset(refs))
            require(key not in unique, "duplicate operation")
            unique.add(key)
            per_action.append(refs)
        require({n for refs in per_action for n in refs} == set(source_ids),
                "source IDs differ from action evidence")
        normalized.append(dict(domain=snapshot.domain, id=identity, item=row["item"], text=row["text"],
            publish_seq=publication, known_at=row["known_at"], source_ids=source_ids,
            target=list(row["target"]), op=list(row["op"]), src=per_action))
    normalized.sort(key=lambda r: (r["publish_seq"], r["id"]))
    previous = {}
    for row in normalized:
        for target, refs in zip(row["target"],row["src"], strict=True):
            if target is None:
                continue
            parent = previous.get(target)
            require(parent and parent["item"] == row["item"]
                    and parent["publish_seq"] < row["publish_seq"]
                    and time_of(parent["known_at"]) <= time_of(row["known_at"])
                    and max(parent["source_ids"]) < min(refs),
                    "unavailable, conflicting or noncausal target")
        previous[row["id"]] = row
    return normalized


def bind_records(packet, records):
    """Validate trusted new writer output and bind it before cross-request reuse.

    Returns a serializable in-memory object. Storage, opt-in and reauthorization
    belong to the caller. No user source is copied into the locator table.
    """
    snapshot = Snapshot(packet)
    rows = normalize(snapshot, records)
    used = {n for row in rows for n in (row["publish_seq"], *row["source_ids"])}
    payload = dict(schema=SCHEMA, domain=snapshot.domain, records=rows,
                   bindings={str(n):snapshot.bindings[n] for n in sorted(used)})
    snapshot.check_live(packet)
    return dict(payload, sha256=digest(payload))


def validated(snapshot, value):
    if type(value) is not dict:
        return normalize(snapshot, value)
    require(set(value) == {"schema","domain","records","bindings","sha256"}
            and value["schema"] == SCHEMA, "invalid bound record format")
    if value["domain"] != snapshot.domain:
        raise PermissionError("different record domain")
    require(digest({k:v for k,v in value.items() if k != "sha256"}) == value["sha256"],
            "changed record envelope")
    mapping = {}
    require(isinstance(value["bindings"],dict), "invalid source bindings")
    for old, binding in value["bindings"].items():
        require(type(binding) is dict and valid_name(binding.get("locator")), "missing source proof")
        n = snapshot.by_locator.get(binding["locator"])
        if n is None or binding != snapshot.bindings[n]:
            raise PermissionError("source missing, revoked or changed")
        mapping[_reference(old)] = n
    indices = [mapping[n] for n in sorted(mapping)]
    require(indices == sorted(set(indices)), "source order changed")
    converted = []
    require(type(value["records"]) is list, "invalid bound records")
    for row in value["records"]:
        try:
            mapped = dict(row, publish_seq=mapping[row["publish_seq"]],
                          source_ids=[mapping[n] for n in row["source_ids"]],
                          src=[[mapping[n] for n in group] for group in row["src"]])
        except (KeyError,TypeError):
            raise ValueError("unbound source reference") from None
        converted.append(mapped)
    return normalize(snapshot, converted)


def validate_records(packet, records):
    """Direct records refer to the current packet. Envelopes rebind by source proof."""
    snapshot = Snapshot(packet)
    result = validated(snapshot, records)
    snapshot.check_live(packet)
    return result


def append_records(packet, records, additions):
    """Return a source-bound append without changing the prior envelope or store.

    The host explicitly supplies new, trusted records and owns persistence.
    Existing positions are rebound before the combined graph is validated.
    """
    snapshot = Snapshot(packet)
    existing = [] if records is None else validated(snapshot, records)
    require(type(additions) is list and additions, "new approved records required")
    if existing:
        last_position=max(row["publish_seq"] for row in existing)
        last_known=max(time_of(row["known_at"]) for row in existing)
        for row in additions:
            require(type(row) is dict and _reference(row.get("publish_seq")) >= last_position
                    and time_of(row.get("known_at")) >= last_known, "backdated publication")
    result=bind_records(packet,[*existing,*additions])
    snapshot.check_live(packet)
    return result
