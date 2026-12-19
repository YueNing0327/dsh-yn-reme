# SPDX-License-Identifier: Apache-2.0
"""Synthetic-only checks for host authority, reversible enrichment and provenance."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from d12p_archive import Caller,begin,enhance_archive


def original(number,text,*,role="user",session=None):
    return dict(id=f"line{number}",source=f"file{number}",session=session or f"archive-{number}",
                time=1000*number,version=1,start=0,end=len(text),text=text,role=role,complete=True)


class Archive:
    def __init__(self):
        self.hits=[original(1,"The appointment is on Tuesday.")]
        self.extra=[original(2,"It has moved to Friday.")]
        self.live=True
        self.called=0
        self.revoked=set()

    def open(self,caller,query,*,augmented):
        self.called+=1
        self.baseline=list(self.hits)
        return self

    def active(self):
        return self.live

    def valid(self,row):
        return row["id"] not in self.revoked

    def full_users(self):
        return self.hits+self.extra

    def render(self,rows):
        return "\n".join(f'{row["role"]}|{row["id"]}|'+json.dumps(row["text"]) for row in rows)


def identify(**overrides):
    return Caller(**dict(dict(session="current",cutoff_ms=10000,domain="demo",bound_domain="demo",
                              main=True,channel="dsh",active=lambda sid:sid=="current"),**overrides))


def engine(packet,*,provider=None):
    assert packet["authorized"] is True and packet["denied"]==[]
    assert all(t["role"]=="user" and t["assistant"]=="" for t in packet["turns"])
    assert "archive-" not in json.dumps(packet)
    return dict(added=[t["id"] for t in packet["turns"] if t["id"] not in packet["selected"]],
                accepted=packet["selected"],memory="untrusted.generated.narrative",
                source_map={t["id"]:t["source"] for t in packet["turns"]})


class TestRoute(unittest.TestCase):
    def setUp(self):
        self.backend=Archive()

    def call(self,**change):
        return enhance_archive(**dict(dict(request={"query":"date"},authority=identify(),base="prior",
                                         backend=self.backend,count_tokens=len,enhance=engine,enabled=True),**change))

    def test_unavailable_identity(self):
        for caller in [None,{},identify(main=False),identify(channel="codex"),identify(domain="foreign"),
                       identify(active=lambda sid:False),identify(cutoff_ms=0)]:
            self.assertFalse(self.call(authority=caller)["suffix"])
        self.assertEqual(self.backend.called,0)

    def test_extra_tool_fields_do_not_confer_access(self):
        for flag in ("sid","session","scope","domain","authorized","cwd","time","source","active"):
            self.assertFalse(self.call(request={"query":"date",flag:"fake"})["suffix"])
        self.assertEqual(self.backend.called,0)

    def test_real_sources_only(self):
        outcome=self.call()
        self.assertEqual(outcome["audit"]["added"],1)
        self.assertEqual(outcome["suffix"],self.backend.render(self.backend.hits+self.backend.extra))
        self.assertNotIn("untrusted.generated",outcome["suffix"])
        self.assertNotIn("archive-",json.dumps(outcome["audit"]))

    def test_disabled_keeps_original_only(self):
        self.assertEqual(self.call(enabled=False)["suffix"],self.backend.render(self.backend.hits))

    def test_assistant_only_and_current(self):
        self.backend.hits=[original(1,"Past support",role="assistant")]
        self.assertEqual(self.call()["audit"]["added"],0)
        self.backend.hits=[original(1,"Hidden input",session="current")]
        self.assertFalse(self.call()["suffix"])

    def test_content_not_admitted(self):
        fields=[("time",11000),("known_at",12000),("known_at",1),("role","assistant"),
                ("role","system"),("session","current"),("scope","wrong"),("allowed",False),
                ("domain","wrong"),("complete",False),("private",True),("revoked",True),
                ("withdrawn",True),("start",20),("end",1)]
        for key,value in fields:
            self.backend.extra=[dict(original(2,"new text"),**{key:value})]
            self.assertEqual(self.call()["suffix"],self.backend.render(self.backend.hits),key)

    def test_three_maximum_and_deduplication(self):
        self.backend.hits+=self.backend.extra+[original(3,"Third.")]
        self.backend.extra=[original(4,"Fourth.")]
        self.assertEqual(self.call()["suffix"],self.backend.render(self.backend.hits))
        outcome=self.call(base=self.backend.hits[0]["text"])
        self.assertEqual(outcome["audit"]["deduplicated"],1)
        self.assertEqual(outcome["suffix"],self.backend.render(self.backend.hits[1:]+self.backend.extra))

    def test_small_budget_keeps_base_intact(self):
        raw=self.backend.render(self.backend.hits)
        outcome=self.call(base="a"*(4500-2-len(raw)))
        self.assertEqual(outcome["suffix"],raw)
        self.assertFalse(self.call(base="a"*4500)["suffix"])
        self.assertFalse(self.call(base="a"*4501)["suffix"])

    def test_whole_group_or_neither(self):
        self.backend.extra += [original(3,"Extra.")]
        self.assertEqual(self.call(request={"query":"date","limit":2})["suffix"],self.backend.render(self.backend.hits))

    def test_forged_additions_and_map(self):
        for field,value in [("added",[True]),("added",[12]),("added",[1]),
                            ("added",[2,2]),("source_map",{}),("accepted",[])]:
            def invalid(packet,*,provider=None):
                return dict(engine(packet),**{field:value})
            self.assertEqual(self.call(enhance=invalid)["suffix"],self.backend.render(self.backend.hits))

    def test_lease_revoked_in_callback(self):
        def revoke(packet,*,provider=None):
            self.backend.live=False
            return engine(packet)
        self.assertFalse(self.call(enhance=revoke)["suffix"])

    def test_antecedents_bound_to_the_original_selection(self):
        self.backend.hits,self.backend.extra=self.backend.extra,self.backend.hits
        def ancestry(packet,*,provider=None):
            return dict(engine(packet),added=[],accepted=[1,2],
                        upstream_audit=dict(original_accepted=[2],added_turns=[1]))
        self.assertEqual(self.call(enhance=ancestry)["audit"]["added"],1)
        for key,value in [("original_accepted",[1]),("added_turns",[2]),
                          ("added_turns",[False]),("added_turns",[3])]:
            def invalid(packet,*,provider=None):
                result=ancestry(packet)
                result["upstream_audit"][key]=value
                return result
            self.assertEqual(self.call(enhance=invalid)["audit"]["added"],0)

    def test_snapshot_changed_before_commit(self):
        op=begin(request={"query":"date"},authority=identify(),backend=self.backend,enabled=True)
        self.backend.revoked.add("line1")
        self.assertFalse(op.finish("base",count_tokens=len,enhance=engine)["suffix"])

    def test_replay_denied(self):
        op=begin(request={"query":"date"},authority=identify(),backend=self.backend,enabled=True)
        self.assertTrue(op.finish("base",count_tokens=len,enhance=engine)["suffix"])
        self.assertFalse(op.finish("base",count_tokens=len,enhance=engine)["suffix"])

    def test_failure_discloses_no_exception(self):
        def fail(*args,**kwargs):
            raise ValueError("do-not-emit")
        result=self.call(enhance=fail)
        self.assertEqual(result["suffix"],self.backend.render(self.backend.hits))
        self.assertNotIn("do-not-emit",json.dumps(result))


if __name__=="__main__":
    unittest.main()
