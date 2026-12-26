"""Desktop write -> watched Markdown indexing -> Steno v3, without a live server or an embedding provider."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from reme.components.file_chunker import MarkdownFileChunker
from reme.components.file_store import LocalFileStore
from reme.components.job import BaseJob
from reme.config import resolve_app_config
from reme.core.context import ApplicationContext
from reme.enumeration import ComponentEnum
from reme.steps.index.init_changes import recover_watched_index
from reme.twinwake import Visibility, configure
from reme.twinwake.steno_v3 import pipeline
from reme.twinwake.steno_v3.l4_renderer import count_tokens

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
BLOCKED_NOTES = {
    "revoked": {"revoked": True},
    "secret_blocked": {"secret": True},
    "future_known_at": {"known_at": "2999-12-24T01:00:00Z"},
}


@pytest_asyncio.fixture
async def desktop(tmp_path, monkeypatch):
    """Run the configured jobs with synchronous index_update_loop rules, not a background watcher."""
    monkeypatch.chdir(tmp_path)
    for key in ("REME_TWINWAKE", "REME_STENO_V3", "REME_STENO_V3_R4", "REME_SEARCH_LIMIT"):
        monkeypatch.delenv(key, raising=False)
    defaults = resolve_app_config(log_config=False)
    context = ApplicationContext(workspace_dir=str(tmp_path), jobs=defaults["jobs"])
    store = LocalFileStore(name="default", embedding_store="")
    markdown = MarkdownFileChunker(app_context=context, **defaults["components"]["file_chunker"]["markdown"])
    context.components = {
        ComponentEnum.FILE_STORE: {"default": store},
        ComponentEnum.FILE_CHUNKER: {"markdown": markdown},
    }
    write = BaseJob(name="write_create_only", app_context=context, **defaults["jobs"]["write_create_only"])
    search = BaseJob(name="search", app_context=context, **defaults["jobs"]["search"])
    daily = BaseJob(name="daily_write", app_context=context, **defaults["jobs"]["daily_write"])
    async with store, markdown, write, search, daily:
        yield SimpleNamespace(context=context, write=write, search=search, store=store, daily=daily)


async def _write(app, path, content, **metadata):
    response = await app.write(path=path, name="Example", description="Test note", content=content, metadata=metadata)
    assert response.success, response.answer
    assert Path(path).is_file()
    return response


async def _search(app, query, **kwargs):
    result = await app.search(query=query, **kwargs)
    assert result.success, result.answer
    trace = result.metadata["runtime_trace"]
    assert trace["engine"] == "steno_v3" and trace["commit_ok"]
    assert count_tokens(result.answer) == trace["final_tokens"] <= 4500
    return result


@pytest.fixture
def authorized_views(monkeypatch):
    # Observe the real L0 result; never manufacture chunks, evidence or records.
    views = []
    authorize = pipeline.build_authorized_view

    def observe(**kwargs):
        view = authorize(**kwargs)
        views.append(view)
        return view

    monkeypatch.setattr(pipeline, "build_authorized_view", observe)
    return views


async def test_daily_write_preserves_session_and_day(desktop, authorized_views):
    day = "2021-12-08"
    response = await desktop.daily(
        date=day, name="Trip", description="Train", session_id="trip-7", content="Outbound sleeper train."
    )
    assert response.success, response.answer
    result = await _search(desktop, "sleeper")
    assert "Outbound sleeper train." in result.answer
    note = next(record for record in authorized_views[-1].records if record.path == f"daily/{day}/Trip.md")
    assert note.session_id == "trip-7"
    assert note.timestamp.startswith(day)
    assert not note.user_text and not note.assistant_text


async def test_correction_from_disk_reaches_authorized_view_and_rendering(desktop, authorized_views):
    old = "digest/v1.md"
    new = "digest/v2.md"
    await _write(desktop, old, "Kyoto hotel: Alpha.", timestamp="2021-12-01T09:00:00Z")
    original = Path(old).read_bytes()
    # Only the explicit path links these two notes: no shared Five4 topic, entity or session.
    fields = {
        "supersedes_ids": [old],
        "five4_op": "update",
        "five4_item": "hotel",
        "event_type": "booking",
        "date_clue_text": "Check in at noon",
        "entities": ["Kyoto", "Beta"],
        "entity_keys": ["Beta", "Japan"],
        "known_at": "2021-12-05T09:00:00Z",
        "timestamp": "2021-12-04T09:00:00Z",
        "session_id": "trip-5",
    }
    await _write(desktop, new, "Kyoto hotel: Beta.", **fields)
    assert Path(old).read_bytes() == original
    chunks = {c.path: c for c in desktop.store.file_chunks.values()}
    assert fields.items() <= chunks[new].metadata.items()

    result = await _search(desktop, "Kyoto hotel")
    current = next(record for record in authorized_views[-1].records if record.path == new)
    assert current.supersedes_ids == (old,)
    assert current.extra["five4_op"] == "update"
    assert current.extra["date_clue_text"] == fields["date_clue_text"]
    assert set(current.entity_keys) == {"Beta", "Japan", "Kyoto"} and len(current.entity_keys) == 3
    assert current.session_id == "trip-5"
    assert datetime.fromisoformat(current.known_at) == datetime.fromisoformat(fields["known_at"])
    assert datetime.fromisoformat(current.timestamp) == datetime.fromisoformat(fields["timestamp"])
    assert "历史旧值→已被更新] Kyoto hotel: Alpha." in result.answer
    assert "最新生效] Kyoto hotel: Beta." in result.answer


async def test_l0_rejects_markdown_flags_and_future_knowledge(desktop):
    await _write(desktop, "daily/public.md", "orchard allowed")
    expected = {}
    for reason, flags in BLOCKED_NOTES.items():
        path = f"digest/{reason}.md"
        await _write(desktop, path, f"orchard forbidden{reason}", timestamp="2021-12-20T10:00:00Z", **flags)
        chunk = next(c for c in desktop.store.file_chunks.values() if c.path == path)
        expected[chunk.id] = reason
    result = await _search(desktop, "orchard")
    assert result.metadata["runtime_trace"]["l0_rejected"] == expected
    assert "orchard allowed" in result.answer
    assert "forbidden" not in result.model_dump_json()


@pytest.mark.parametrize(("topic", "separator"), [("quartz", ""), ("cobalt", "\n")])
async def test_markdown_line_parts_survive_packing(desktop, topic, separator):
    first = (topic + " ALPHA " + "gallery " * 30)[:249] + "。"
    second = topic + " BETA"
    await _write(desktop, f"digest/{topic}.md", first + separator + second)
    chunks = list(desktop.store.file_chunks.values())
    assert sorted((c.start_line, c.end_line) for c in chunks) == [(6, 6), (7, 7) if separator else (6, 6)]

    result = await _search(desktop, topic, limit=18)
    trace = result.metadata["runtime_trace"]
    counts = result.metadata["counts"]
    assert trace["r4_reranker_active"] and trace["l1_channel_counts"]["dialogue"] == counts["keyword"] == 2
    assert counts["returned"] == counts["delivered"] == 2, (trace["final_tokens"], result.answer)
    assert counts["supplemental"] == 0
    assert result.answer.count(first) == result.answer.count(second) == 1

    # The same deduplication guard also runs on neighbor refill after the primary limit.
    limited = await _search(desktop, topic, limit=1)
    assert limited.metadata["counts"]["supplemental"] == 1
    assert limited.answer.count(first) == limited.answer.count(second) == 1


async def test_duplicate_markdown_line_parts_are_still_deduplicated(desktop):
    part = ("quartz ALPHA " + "gallery " * 30)[:249] + "。"
    await _write(desktop, "digest/quartz.md", part * 2)
    assert len({c.id for c in desktop.store.file_chunks.values()}) == 2
    result = await _search(desktop, "quartz")
    assert result.metadata["runtime_trace"]["l1_channel_counts"]["dialogue"] == 2
    assert result.metadata["counts"]["returned"] == result.answer.count(part) == 1
    assert result.metadata["counts"]["supplemental"] == 0


@pytest.mark.parametrize("queries", [[], ["quartz", "mineral"]])
async def test_same_file_refill_respects_visibility_revocation_and_scope(desktop, queries):
    path = "digest/rock.md"
    await _write(desktop, path, "# Anchor\nquartz mineral\n\n# Details\ncobalt\n")
    await _write(desktop, "daily/hidden.md", "# Anchor\nquartz mineral\n\n# Details\nrestricted\n")
    configure(desktop, visibility=Visibility(now=NOW, paths=frozenset({path})))
    anchor, neighbor = sorted(
        (c for c in desktop.store.file_chunks.values() if c.path == path), key=lambda c: c.start_line
    )
    result = await _search(desktop, "quartz", queries=queries, limit=1)
    trace = result.metadata["runtime_trace"]
    assert trace["multi_query"] is bool(queries)
    assert trace["l1_channel_counts"]["neighbor"] == 1
    assert "cobalt" in result.answer and "restricted" not in result.model_dump_json()
    sections = result.metadata["assembly"]["sections"]
    assert {"source_id": neighbor.id, "kind": "supplemental", "status": "packed"} in sections
    scope = {"metadata": {"section_idx": anchor.metadata["section_idx"]}}
    assert anchor.metadata["section_idx"] != neighbor.metadata["section_idx"]
    for options in ({"revoked_ids": [neighbor.id]}, {"search_filter": scope}):
        limited = await _search(desktop, "quartz", queries=queries, limit=1, **options)
        assert "quartz" in limited.answer
        assert "cobalt" not in limited.model_dump_json()
        assert limited.metadata["twinwake"]["selected_source_ids"] == [anchor.id]


async def test_create_only_extension_and_index_receipts(desktop):
    path = "digest/test.markdown"
    denied = await desktop.write(path=path, name="Test", description="Invalid", content="must not land")
    assert not denied.success and denied.metadata["error_code"] == "unsupported_extension"
    assert not Path(path).exists()
    outside = await _write(desktop, "notes/test.md", "outside")
    assert outside.metadata["indexed"] is False
    assert outside.metadata["index_skip_reason"] == "outside_watch_rules"
    inside = await _write(desktop, "digest/test.md", "inside")
    assert inside.metadata["indexed"] is True and inside.metadata["index_skip_reason"] is None
    assert [c.path for c in desktop.store.file_chunks.values()] == ["digest/test.md"]


@pytest.mark.parametrize("index_body", ["orchard public entry", "# Journal\norchard public entry\n\n# Notes"])
async def test_daily_index_does_not_leak(desktop, index_body):
    """An auto-generated daily index is not an independent source of private note descriptions."""
    day = "2021-12-08"
    index = Path(f"daily/{day}.md")
    index.parent.mkdir(exist_ok=True)
    index.write_text(index_body, encoding="utf-8")
    for name, flags in BLOCKED_NOTES.items():
        response = await desktop.daily(
            date=day,
            name=name,
            description=f"orchard forbidden-{name}",
            session_id="trip-8",
            content="orchard forbidden text",
            metadata=flags,
        )
        assert response.success, response.answer
    # The direct write indexes each note, then daily_write refreshes a separate, watched file.
    before = index.read_bytes()
    assert b"<!-- notes:auto -->" in before
    scan = await recover_watched_index(desktop.context)
    assert scan.success and index.read_bytes() == before
    result = await _search(desktop, "orchard")
    assert "orchard public entry" in result.answer
    assert "forbidden" not in result.answer
    assert "forbidden" not in result.model_dump_json()


async def test_oversized_atomic_neighbor_does_not_displace_primary_or_exceed_budget(desktop):
    oversized = "cobalt " * 5000
    assert count_tokens(oversized) > 4500
    await _write(desktop, "digest/long.md", f"# Anchor\nquartz\n\n# Code\n```\n{oversized}\n```\n")
    result = await _search(desktop, "quartz", limit=1)
    assert result.metadata["runtime_trace"]["l1_channel_counts"]["neighbor"] == 1
    assert "quartz" in result.answer and "cobalt" not in result.answer
    assert result.metadata["counts"]["supplemental"] == 0
