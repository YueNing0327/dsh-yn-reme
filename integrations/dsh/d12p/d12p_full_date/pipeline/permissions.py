"""Shared top-level grant check for every public read boundary."""
from __future__ import annotations


class Grant:
    """Track authorization across copies of an active packet, never across requests."""
    def __init__(self, owner):
        self._owner=owner
        self._domain=owner["domain"]
        self._time=owner["now"]
        self._base=owner.get("base")
        self._approval=tuple(key for key in ("allowed","authorized") if key in owner)
        self._excluded=restrictions(owner)
        self._question=owner.get("question")
        self._table=owner.get("turns")
        if not isinstance(self._table,(list,dict)):
            raise PermissionError("invalid source table")
        entries=self._table.items() if isinstance(self._table,dict) else enumerate(self._table)
        self._rows=tuple((k,row) for k,row in entries)
        # The outer owner retains the immutable content proof. Derived
        # snapshots also bind their row identities, not just the grant flags.
        self._proof=None
        self._flags=[]
        if owner.get("_original_grant") is None:
            copies=[]
            for key,row in self._rows:
                if type(row) is not dict:
                    raise PermissionError("malformed source record")
                copies.append((key,row.copy()))
                if "authorized" in row or "allowed" in row:
                    self._flags.append((row,row.get("authorized"),row.get("allowed")))
            self._proof=dict(copies) if type(self._table) is dict else [item for _,item in copies]

    def check(self):
        if (self._domain!=self._owner.get("domain") or self._time!=self._owner.get("now")
                or self._base!=self._owner.get("base") or self._owner.get("question")!=self._question
                or any(self._owner.get(k) is not True for k in self._approval)
                or self._excluded!=restrictions(self._owner)):
            raise PermissionError("request is no longer authorized")
        table=self._owner.get("turns")
        if (table is not self._table or len(table)!=len(self._rows)
                or (self._proof is not None and table!=self._proof)
                or any(table[key] is not row for key,row in self._rows)
                or any(row.get("authorized") is not authorized or row.get("allowed") is not allowed
                       for row,authorized,allowed in self._flags)):
            raise PermissionError("authorization source was changed or replaced")


def restrictions(request, *, explicit=False):
    """Fail closed on contradictory or malformed flags, even with otherwise valid evidence.

    Authenticated internal adapters historically omit the whole-packet flags.
    A raw host submission must affirm its grant. A negative flag invalidates
    the whole request; an explicit set of row IDs can only narrow access.
    """
    if not isinstance(request, dict):
        raise PermissionError("invalid request")
    parent=request.get("_original_grant")
    if parent is not None:
        if type(parent) is not Grant:
            raise PermissionError("untrusted grant")
        parent.check()
    if explicit and request.get("authorized") is not True:
        raise PermissionError("missing host approval")
    domain=request.get("domain")
    if not isinstance(domain,str) or not domain.strip() or request.get("scope",domain)!=domain:
        raise PermissionError("conflicting scope")
    for condition in ("authorized","allowed"):
        if request.get(condition,True) is not True:
            raise PermissionError("top-level approval missing or false")
    for marker in ("deleted","ban","private"):
        if request.get(marker,False) is not False:
            raise PermissionError("unavailable request")
    excluded=set()
    for field in ("denied","withdrawn","revoked"):
        status=request.get(field,False)
        if status is False:
            continue
        if type(status) not in (list,tuple,set,frozenset):
            raise PermissionError("scope unavailable or invalid")
        if any(type(number) is not int or number<=0 for number in status):
            raise PermissionError("incorrect source exclusion")
        excluded.update(status)
    return excluded


def check_unchanged(request,expected):
    if restrictions(request)!=set(expected):
        raise PermissionError("authorization changed while reading")
