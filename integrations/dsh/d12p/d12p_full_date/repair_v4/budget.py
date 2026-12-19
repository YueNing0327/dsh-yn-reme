"""One exact D12P budget for all semantic control arms."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
from threading import local

from d12p_full_date.shared.render import block, count_tokens, coverage, render, require, restore


_LOCAL=local()


def _length(domain,text):
    # Cache only the digest and count. Never cache authority, source text,
    # model scores, rankings, or whether an item was eligible in another scope.
    if getattr(_LOCAL,"scope",None)!=domain:
        _LOCAL.scope=domain
        _LOCAL.counts=OrderedDict()
    key=sha256(text.encode("utf8")).digest()
    table=_LOCAL.counts
    if key not in table:
        table[key]=count_tokens(text)
        if len(table)>8192:
            table.popitem(last=False)
    return table[key]


def _bound(value,default):
    if value is None:
        return default
    require(type(value) is int and value>=0,"invalid semantic request limit")
    return min(default,value)


class Budget:
    def __init__(self,ctx,policy):
        self.ctx=ctx
        self.limit=min(4500,ctx["limit"])
        self.base=count_tokens(ctx["memory"])
        require(self.base==ctx["tokens"] and self.base<=self.limit,"invalid original budget")
        room=min(ctx["remaining"],self.limit-self.base)
        require(type(room) is int and room>=0,"negative remaining budget")
        requested=len(ctx["turns"]) if policy=="matched" else 3
        self.max_turns=_bound(ctx.get("repair_max_turns"),requested)
        self.max_tokens=_bound(ctx.get("repair_max_tokens"),room)
        self.selected=[]
        self.delta=0
        self.output=ctx["memory"]

    def stop(self):
        if len(self.selected)>=self.max_turns:
            return "turn_limit"
        if self.delta>=self.max_tokens:
            return "token_limit"
        return None

    def attempt(self,number):
        try:
            body=block(self.ctx["turns"][number])
        except ValueError:
            return False,"unrenderable",None
        # All D12P insertions occur at an original section or a source-header
        # boundary. The next block starts with punctuation in both cases.
        # The inserted body ends at a newline boundary. Use the isolated
        # exact cl100k count only to skip a clearly oversized item. Re-render
        # the actual whole package for every selected or boundary case.
        contribution=_length(self.ctx["domain"],body+"\n\n")
        remaining=self.max_tokens-self.delta
        if contribution>remaining+4:
            return False,"token_budget",self.delta+contribution
        proposed=self.selected+[number]
        try:
            memory,edits=render(self.ctx,proposed)
        except ValueError as error:
            if "memory cap exceeded" not in str(error):
                raise
            return False,"memory_cap",self.delta+contribution
        charge=count_tokens(memory)-self.base
        if charge>self.max_tokens:
            return False,"token_budget",charge
        require(0<charge<=self.limit-self.base,"invalid actual cost")
        require(restore(memory,edits)==self.ctx["memory"],"irreversible semantic change")
        complete,_=coverage(memory,self.ctx["turns"],self.ctx["base"])
        require(set(complete)==set(self.ctx["delivered"])|set(proposed),"incomplete user source")
        self.output=memory
        self.selected=proposed
        self.delta=charge
        return True,"included",charge

    def final(self):
        if not self.selected:
            return self.ctx
        complete,partial=coverage(self.output,self.ctx["turns"],self.ctx["base"])
        require(set(complete)==set(self.ctx["delivered"])|set(self.selected),"unverified package")
        return dict(self.ctx,memory=self.output,tokens=self.base+self.delta,
                    remaining=self.limit-self.base-self.delta,evidence={},
                    delivered=complete,partial=partial)
