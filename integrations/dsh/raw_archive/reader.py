"""Read authorized search projections only; no notes, inference or write-back."""

from .host import LabHost, digest, serialized, wire


class SearchHost(LabHost):
    @serialized
    def locate(self, key, mid, *, revision, view):
        current = self._projection(key, "search")
        stamp = digest(wire(current))
        ids = {m["id"]: m for m in current["turns"]}
        if type(revision) is not int or revision != self._current[0] or stamp != view or mid not in ids:
            raise PermissionError("reference unavailable")
        module, data = self._index(current, stamp)
        detail = module.explain(data, mid)
        msg = ids[mid]
        if detail["id"] != mid or detail["doc"] != self.session or detail["role"] != msg["role"]:
            raise ValueError("unexpected anchor")
        source_revision = digest(wire(msg))
        for part in detail["sentences"]:
            if part["id"] != mid or part["role"] != msg["role"]:
                raise ValueError("misbound message")
            pos, end = part["start"], part["end"]
            if not 0 <= pos <= end <= len(msg["text"]) or part["text"] != msg["text"][pos:end]:
                raise ValueError("invalid span")
            part["source_revision"] = source_revision
            for feature in part["features"]:
                lo, hi = feature["start"], feature["end"]
                if not pos <= lo <= hi <= end or feature["text"] != msg["text"][lo:hi]:
                    raise ValueError("wrong feature")
        return dict(
            scope=self.scope, revision=revision, view=stamp, session=self.session, kind="retrieval_hint_only",
            detail=dict(doc=self.session, id=mid, role=msg["role"], sentences=detail["sentences"]),
        )

    @serialized
    def lookup(self, key, query, *, seeds=None, mode="base", limit=3, chars=360):
        if type(chars) is not int or not 0 <= chars <= 10000:
            raise ValueError("budget")
        picks = self.candidates(key, query, mode=mode, limit=limit, seeds=seeds)
        result = []
        for item in picks:
            n = len(item["text"])
            if n > chars:
                continue
            chars -= n
            result.append(item)
        return result
