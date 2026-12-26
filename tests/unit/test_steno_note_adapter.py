"""Desktop note metadata and role boundaries at the Steno v3 adapter."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from reme.twinwake.projection import Evidence
from reme.twinwake.steno_v3.five4_engine import match_user_interaction_rule
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.l1_channels import build_verbatim_channel
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records, run_reme_with_steno_v3

NOW = datetime(2026, 4, 20, 12, tzinfo=timezone.utc)
RULE = "以后我说“起飞”的时候，你要提醒我带好护照。"


def _note(path="digest/memo.md", text=RULE, speaker=None, **meta):
    source = {"path": path, "utterances": [{"speaker": speaker, "text": text}]}
    return Evidence(SimpleNamespace(metadata=meta), source, text, None, None)


def _view(**notes):
    return build_authorized_view(query="起飞", raw_records=evidence_map_to_records(notes), now=NOW)


def test_unsigned_note_rules_without_fabricating_a_user_quote():
    view = _view(note=_note())
    assert not view.records[0].user_text
    assert match_user_interaction_rule(view.records[0], view.query)
    assert [it.text for it in build_verbatim_channel(view)] == [RULE]
    receipt = run_reme_with_steno_v3(query=view.query, evidence_map={"note": _note()}, now=NOW)
    assert RULE in receipt.text and "用户：" not in receipt.text and "[user" not in receipt.text


@pytest.mark.parametrize("role", ["assistant", "system", None, "user"])
def test_session_rule_only_matches_explicit_user(role):
    view = _view(turn=_note("session/dialog/s.jsonl", speaker=role))
    assert match_user_interaction_rule(view.records[0], view.query) is (role == "user")
    assert bool(build_verbatim_channel(view)) is (role == "user")


@pytest.mark.parametrize("role", [None, "assistant"])
def test_note_claims_are_not_assistant_claims(role):
    first = "上周我去杭州西湖旅游了"
    second = "我从来没有去过杭州西湖"
    evidence = {"a": _note("digest/a.md", first), "b": _note("digest/b.md", second, role)}
    receipt = run_reme_with_steno_v3(query="我有没有去过杭州？", evidence_map=evidence, now=NOW)
    assert first in receipt.text and second in receipt.text
    assert ("Potential Self-Contradiction" in receipt.text) is (role is None)
    if role is None:
        assert receipt.text.count(first) == receipt.text.count(second) == 2
