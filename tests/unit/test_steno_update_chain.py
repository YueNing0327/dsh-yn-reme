"""Correction links are ordered by instant, never by the spelling of an offset or a record ID."""

from types import SimpleNamespace

import pytest

from reme.twinwake.projection import Evidence
from reme.twinwake.steno_v3.five4_engine import build_links_and_status
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records, run_reme_with_steno_v3

NOW = "2026-04-20T12:00:00Z"
QUERY = "Kyoto hotel"


def _note(key, value, stamp, **links):
    text = f"{QUERY} {value}"
    source = {"path": f"digest/{key}.md", "utterances": [{"speaker": None, "text": text}]}
    meta = dict(timestamp=stamp, five4_item="hotel", five4_op="update", **links)
    return Evidence(SimpleNamespace(metadata=meta), source, text, None, None)


def _links(notes):
    view = build_authorized_view(query=QUERY, now=NOW, raw_records=evidence_map_to_records(notes))
    assert len(view.records) == len(notes)
    return build_links_and_status(view.records)


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("new_stamp", ["2026-04-19T03:00:00Z", "2026-04-19T03:00:00"])
def test_mixed_offset_updates_keep_original_timestamps_and_one_live_head(linked, new_stamp):
    old_stamp = "2026-04-19T10:00:00+08:00"  # 02:00 UTC; naive timestamps use L0's UTC convention.
    links = {"supersedes_ids": ["digest/old.md"]} if linked else {}
    notes = {"new": _note("new", "Beta", new_stamp, **links), "old": _note("old", "Alpha", old_stamp)}
    receipt = run_reme_with_steno_v3(query=QUERY, evidence_map=notes, now=NOW)
    assert receipt.commit_ok
    old = f"[{old_stamp} | 历史旧值→已被更新] Kyoto hotel Alpha"
    new = f"[{new_stamp} | 最新生效] Kyoto hotel Beta"
    assert old in receipt.text and new in receipt.text
    assert receipt.text.index(old) < receipt.text.index(new)
    assert _links(notes) == ({"new": ("old",)}, {"old": ("new",)}, {"old": "superseded", "new": "latest_update"})


def test_three_updates_cross_midnight_and_resolve_to_the_last_head():
    notes = {
        "last": _note("last", "Gamma", "2026-04-19T04:00:00Z"),
        "old": _note("old", "Alpha", "2026-04-19T10:00:00+08:00"),
        "middle": _note("middle", "Beta", "2026-04-18T22:00:00-05:00"),
    }
    edges, heads, tags = _links(notes)
    assert edges == {"last": ("middle",), "middle": ("old",)}
    assert heads == {"middle": ("last",), "old": ("last",)}
    assert tags == {"old": "superseded", "middle": "superseded", "last": "latest_update"}


def test_implicit_update_follows_explicit_head_even_when_tied_ids_sort_backwards():
    notes = {
        "old": _note("old", "Alpha", "2026-04-19T10:00:00+08:00"),
        "middle": _note("middle", "Beta", "2026-04-19T02:00:00Z", five4_target="old"),
        "last": _note("last", "Gamma", "2026-04-19T03:00:00Z"),
    }
    edges, heads, _ = _links(notes)
    assert edges == {"last": ("middle",), "middle": ("old",)}
    assert heads == {"middle": ("last",), "old": ("last",)}


def test_implicit_edge_cannot_reverse_a_transitive_explicit_correction():
    notes = {
        "old": _note("old", "Alpha", "2026-04-19T03:00:00Z"),
        "middle": _note("middle", "Beta", "2026-04-19T04:00:00Z", five4_target="old"),
        "last": _note("last", "Gamma", "2026-04-19T02:00:00Z", supersedes_ids=["middle"]),
    }
    edges, heads, tags = _links(notes)
    assert edges == {"last": ("middle",), "middle": ("old",)}
    assert heads == {"middle": ("last",), "old": ("last",)}
    assert tags["last"] == "latest_update"


@pytest.mark.parametrize(
    "old_stamp, new_stamp",
    [("2026-04-19T10:00:00+08:00", "2026-04-19T02:00:00Z"), (None, None), ("invalid", None)],
)
def test_ambiguous_time_needs_an_explicit_link_or_turn_not_an_id(old_stamp, new_stamp):
    notes = {"old": _note("old", "Alpha", old_stamp), "new": _note("new", "Beta", new_stamp)}
    # Legacy non-Markdown records can reach Five4 with an invalid timestamp; Markdown fails closed at L0.
    if old_stamp == "invalid":
        notes["old"].source["path"] = "session/old.jsonl"
    assert _links(notes) == ({}, {}, {})
    notes["new"].chunk.metadata["supersedes_ids"] = ["old"]
    assert _links(notes) == ({"new": ("old",)}, {"old": ("new",)}, {"old": "superseded", "new": "latest_update"})
    del notes["new"].chunk.metadata["supersedes_ids"]
    notes["old"].source["turn"], notes["new"].source["turn"] = 1, 2
    assert _links(notes)[1] == {"old": ("new",)}
