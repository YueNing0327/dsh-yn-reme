"""Verified same-day conversation sources associated with a host's indexed notes."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import json
import re
import stat
import unicodedata

import yaml

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_@.-]{0,179}$")
_NOTE = re.compile(r"^daily/(\d{4}-\d{2}-\d{2})/[^/\\:\x00-\x1f]+\.md$")
_SECRET = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_)[\w-]{12,}|\bbearer\s+[\w./+=~-]{8,}|"
    r"(?:api[-_ ]?key|secret|password|access[-_ ]?token|authorization|私钥|密钥|密码|口令)"
    r"\s*[=:：]\s*\S+|-----BEGIN [^\n]*PRIVATE KEY|(?:https?|socks5)://[^\s/:]+:[^\s@]+@|"
    r"\b[A-Za-z0-9_-]{42,}\b|<(?:system-reminder|pool-reminder|environment_context|"
    r"permissions instructions|collaboration_mode|subagent_notification)\b|"
    r"# AGENTS\.md instructions|^# 长期记忆|(?:^|\n)Message Type:|"
    r"(?:^|\n)【(?:相关记忆|最近对话|作答核对|作答契约|今日事项线索|现在)】|"
    r"(?:^|\n)========== daily/|(?:不要|别)(?:记录|保存|记住|存入记忆)|"
    r"\b(?:do not|don't) (?:remember|record|store|save) (?:this|my|the following))"
)
_REVOKED = ("private","withdrawn","revoked","ban","deleted","denied","suppressed","redacted","archived")


def _permitted(data, domain, sid, now, *, depth=0):
    """A grant belongs to exactly one speaker, session and visibility window."""
    if (not isinstance(data,dict) or depth>3 or data.get("allowed",True) is not True
            or data.get("authorized",True) is not True or data.get("domain",domain)!=domain
            or data.get("scope",domain)!=domain or data.get("session_id",sid)!=sid
            or data.get("session",sid)!=sid or data.get("role","user")!="user"
            or data.get("speaker","user")!="user"
            or any(data.get(flag,False) is not False for flag in _REVOKED)):
        return False
    if "known_at" in data:
        try:
            stamp=datetime.fromisoformat(data["known_at"])
            if stamp.utcoffset() is None or stamp>now:
                return False
        except (ValueError,TypeError,OverflowError):
            return False
    extra=data.get("metadata")
    return extra is None or _permitted(extra,domain,sid,now,depth=depth+1)


def _identity(info):
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


def _read(root, relative):
    path=root/relative
    if path.resolve(strict=True)!=path or not path.is_relative_to(root):
        raise PermissionError("Redirected source")
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or
            getattr(info,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0)):
        raise PermissionError("Unavailable source")
    raw=path.read_bytes()
    if _identity(info)!=_identity(path.lstat()):
        raise PermissionError("Changing source")
    return raw, (_identity(info),sha256(raw).digest())


def _grant(authorize, domain):
    values=authorize(domain)
    if not isinstance(values,Mapping):
        raise PermissionError("The host must grant session and message identities")
    allowed={}
    for sid,entries in values.items():
        if (not isinstance(sid,str) or not _SAFE.fullmatch(sid) or sid.endswith(".") or
                not isinstance(entries,(set,frozenset,list,tuple))):
            raise PermissionError("Invalid conversation grant")
        if not all(isinstance(item,str) and item.strip() for item in entries):
            raise PermissionError("Invalid message permission")
        allowed[sid]=frozenset(entries)
    return allowed


def _body(content, domain, sid, now):
    if isinstance(content,str):
        return content
    if isinstance(content,list) and len(content)==1:
        item=content[0]
        if _permitted(item,domain,sid,now) and item.get("type")=="text" and isinstance(item.get("text"),str):
            return item["text"]
    return ""


@dataclass(frozen=True)
class SourceView:
    root: Path
    domain: str
    authorization: dict
    files: dict
    turns: list
    note_turns: dict

    def check(self,authorize):
        """Check both membership and exact bytes at the delivery boundary."""
        if self.authorization != _grant(authorize,self.domain):
            raise PermissionError("Live message permissions changed")
        for relative,identity in self.files.items():
            if _read(self.root,relative)[1]!=identity:
                raise PermissionError("Source changed during lookup")

    def fingerprint(self):
        return {t["source"]:sha256(json.dumps([self.domain,t["time"],t["known_at"],t["user"]],
                ensure_ascii=False).encode("utf8")).digest() for t in self.turns}


def capture(root, domain, note_paths, now, authorize):
    """Admit only user messages with an independent grant and a current same-day link.

    A note may narrow the grant but cannot grant access to an entire conversation.
    Speaker identity is established by the host's immutable message key.
    """
    root=Path(root)
    if (not root.is_absolute() or root.resolve(strict=True)!=root or
            now.tzinfo is None or now.utcoffset() is None):
        raise PermissionError("Untrusted root or clock")
    permissions=_grant(authorize,domain)
    files={}
    groups=defaultdict(list)
    for relative in sorted(set(note_paths)):
        match=_NOTE.fullmatch(relative)
        if not match:
            continue
        try:
            day=date.fromisoformat(match[1])
            if day>now.date():
                continue
            raw,identity=_read(root,relative)
            header=raw.decode("utf-8-sig").splitlines()
            if not header or header[0]!="---":
                continue
            stop=header.index("---",1)
            if stop>256:
                continue
            meta=yaml.safe_load("\n".join(header[1:stop]))
            if not isinstance(meta,dict):
                continue
            sid=meta.get("session_id")
            if (not isinstance(sid,str) or sid not in permissions or not _permitted(meta,domain,sid,now) or
                    meta.get("source_conversation")!=f"[[session/dialog/{sid}.jsonl]]"):
                continue
            files[relative]=identity
            groups[sid,day].append(relative)
        except (FileNotFoundError,ValueError,UnicodeError,yaml.YAMLError):
            continue
    raw_turns=[]
    for sid in sorted({key[0] for key in groups}):
        relative=f"session/dialog/{sid}.jsonl"
        try:
            data,identity=_read(root,relative)
        except FileNotFoundError:
            continue
        files[relative]=identity
        seen=set()
        for line_no,line in enumerate(data.splitlines(),1):
            if not line.strip():
                continue
            message=json.loads(line)
            if not isinstance(message,dict) or message.get("role")!="user":
                continue
            key=message.get("id")
            if not isinstance(key,str) or key not in permissions[sid]:
                continue
            if key in seen:
                raise PermissionError("Ambiguous source identity")
            seen.add(key)
            if not _permitted(message,domain,sid,now) or message.get("name","user")!="user":
                continue
            try:
                stamp=datetime.fromisoformat(message["created_at"])
                known=datetime.fromisoformat(message.get("known_at",message["created_at"]))
                if (stamp.utcoffset() is None or known.utcoffset() is None or
                        not stamp<=known<=now):
                    continue
                stamp=stamp.astimezone(now.tzinfo)
            except (KeyError,TypeError,ValueError,OverflowError):
                continue
            notes=groups.get((sid,stamp.date()))
            text=_body(message.get("content"),domain,sid,now)
            if not notes or not text.strip() or _SECRET.search(text):
                continue
            locator=sha256((domain+"\0"+sid+"\0"+key).encode()).hexdigest()
            raw_turns.append((stamp,sid,key,known,relative,line_no,text,notes,locator))
    turns=[]
    note_turns=defaultdict(list)
    for number,(stamp,sid,_,known,relative,line_no,text,notes,locator) in enumerate(sorted(raw_turns),1):
        turns.append(dict(id=number,role="user",domain=domain,allowed=True,authorized=True,
                          session=sid,source=locator,time=stamp.isoformat(),
                          known_at=known.astimezone(now.tzinfo).isoformat(),
                          user=text,assistant="",path=relative,line=line_no))
        for note in notes:
            note_turns[note].append(number)
    return SourceView(root,domain,permissions,files,turns,dict(note_turns))


def _terms(text):
    text=unicodedata.normalize("NFKC",text).casefold()
    words=set(re.findall(r"[a-z0-9]{2,}",text))
    for chars in re.findall(r"[\u3400-\u9fff]+",text):
        words.update(chars[i:i+2] for i in range(len(chars)-1))
    return words


def project(view, question, paths, candidate_ids, selected_ids, vector_ids, keyword_ids):
    """Map each native note ranking to the same authorized, original user turns."""
    query=_terms(question)
    overlap={t["id"]:len(_terms(t["user"]) & query) for t in view.turns}
    def ranked(ids):
        sources={}
        for key in ids:
            for number in sorted(view.note_turns.get(paths.get(key),()),
                                 key=lambda n:(-overlap[n], -n)):
                sources.setdefault(number,None)
        return list(sources)
    selected=[]
    for key in selected_ids:
        matching=ranked((key,))
        if matching and overlap[matching[0]] and matching[0] not in selected:
            selected.append(matching[0])
    return dict(selected=selected,pool=ranked(candidate_ids),
                vector=ranked(vector_ids),keyword=ranked(keyword_ids))
