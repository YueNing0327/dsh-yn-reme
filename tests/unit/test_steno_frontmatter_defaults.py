"""Default desktop indexing, upgrade and MCP discovery contracts."""

from datetime import datetime, timezone

import pytest

from reme.components.file_chunker import MarkdownFileChunker
from reme.components.file_store import LocalFileStore
from reme.components.job import BaseJob
from reme.components.service.mcp_tools import make_mcp_job_tool
from reme.config import resolve_app_config
from reme.core.context import ApplicationContext
from reme.enumeration import ComponentEnum
from reme.steps.index.init_changes import recover_watched_index
from reme.steps.index.update_changes import UpdateIndexStep
from reme.twinwake.search import _fast_store_snapshot_signature, _project_chunks_cached
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.l1_channels import _bm25f_scores, clear_bm25f_doc_cache, get_bm25f_doc_cache_stats
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records


def test_default_mcp_search_supports_optional_queries():
    """Inspect the MCP tool generated from the actual job declaration."""
    config = resolve_app_config(log_config=False)
    job = BaseJob(name="search", **config["jobs"]["search"])
    tool = make_mcp_job_tool(job, injected_job_kwargs={}, tool_error_on_failure=True)
    queries = tool.parameters["properties"]["queries"]
    assert queries["type"] == "array"
    assert queries["items"] == {"type": "string"}
    assert tool.parameters["required"] == ["query"]


@pytest.mark.asyncio
@pytest.mark.parametrize("max_ast_sections", [0, 100])
async def test_default_markdown_projects_retrieval_metadata_not_source_overrides(tmp_path, max_ast_sections):
    config = resolve_app_config(log_config=False)["components"]["file_chunker"]["markdown"]
    config["max_ast_sections"] = max_ast_sections
    path = tmp_path / "note.md"
    path.write_text(
        "---\nsection_path: [forged]\nsource_id: forged\nknown_at: 2026-02-03\n"
        "timestamp: 2026-02-02T01:00:00Z\n_REVOKED: true\n_SECRET: false\n"
        "entities: [subject]\nentity_keys: [project]\nsession_id: sample\n"
        "supersedes: [old]\nfive4_target: previous\nfive4_item: updated\n"
        "event_type: correction\nstatus: active\n---\n# Title\nBody\n",
        encoding="utf-8",
    )
    _, chunks = await MarkdownFileChunker(**config).chunk(path)
    metadata = chunks[0].metadata
    assert "source_id" not in metadata
    assert metadata.get("section_path") == (["Title"] if max_ast_sections else None)
    assert metadata.items() >= {
        "known_at": "2026-02-03",
        "timestamp": "2026-02-02T01:00:00Z",
        "_REVOKED": True,
        "_SECRET": False,
        "entities": ["subject"],
        "entity_keys": ["project"],
        "session_id": "sample",
        "supersedes": ["old"],
        "five4_target": "previous",
        "five4_item": "updated",
        "event_type": "correction",
        "status": "active",
    }.items()


@pytest.mark.asyncio
async def test_managed_store_recovers_missing_frontmatter_once_before_serving(tmp_path, monkeypatch):
    """Reload persisted legacy shards without touching the source file or rebuilding unrelated notes."""
    monkeypatch.chdir(tmp_path)
    config = resolve_app_config(log_config=False, workspace_dir=str(tmp_path))
    context = ApplicationContext(**config)
    options = config["components"]["file_chunker"]["markdown"]
    (tmp_path / "digest").mkdir()
    path = tmp_path / "digest" / "note.md"
    path.write_text("---\nsecret: true\n---\n# A\nalpha\n# B\nbeta\n", encoding="utf-8")
    (tmp_path / "digest" / "other.md").write_text("unchanged", encoding="utf-8")
    original_stat = path.stat()
    for enabled, expected_modified in [(False, 0), (True, 1), (True, 0)]:
        chunker = MarkdownFileChunker(app_context=context, **options)
        if not enabled:
            chunker.include_frontmatter_in_metadata = False
        store = LocalFileStore(name="default", embedding_store="")
        context.components[ComponentEnum.FILE_CHUNKER] = {"markdown": chunker}
        context.components[ComponentEnum.FILE_STORE] = {"default": store}
        async with store, chunker:
            before = _fast_store_snapshot_signature(store)
            result = await recover_watched_index(context)
            assert result.success
            assert result.metadata["counts"] == {
                "added": 0 if enabled else 2,
                "modified": expected_modified,
                "deleted": 0,
            }
            notes = [chunk for chunk in store.file_chunks.values() if chunk.path == "digest/note.md"]
            assert len(notes) == 2
            assert all(chunk.metadata.get("secret") is (True if enabled else None) for chunk in notes)
            assert (_fast_store_snapshot_signature(store) != before) == bool(not enabled or expected_modified)
    assert path.stat().st_mtime_ns == original_stat.st_mtime_ns


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 257])
async def test_entity_only_change_invalidates_snapshot_and_bm25f(tmp_path, monkeypatch, count):
    """Exercise both snapshot signature paths, with constant body, line numbers and chunk IDs."""
    monkeypatch.chdir(tmp_path)
    config = resolve_app_config(log_config=False, workspace_dir=str(tmp_path))
    context = ApplicationContext(**config)
    chunker = MarkdownFileChunker(app_context=context, **config["components"]["file_chunker"]["markdown"])
    store = LocalFileStore(name="default", embedding_store="")
    context.components[ComponentEnum.FILE_CHUNKER] = {"markdown": chunker}
    context.components[ComponentEnum.FILE_STORE] = {"default": store}
    path = tmp_path / "digest" / "test.md"
    path.parent.mkdir()
    update = UpdateIndexStep(app_context=context)

    async def publish(change, entity=None):
        if entity:
            path.write_text(f"---\nentities: [{entity}]\n---\n" + "x" * (250 * count), encoding="utf-8")
        response = await update(changes=[{"path": str(path), "change": change}])
        assert response.success
        return _fast_store_snapshot_signature(store)

    def score():
        evidence, _ = _project_chunks_cached(
            store.file_chunks.values(), session_dir="session", visibility=None, now=datetime.now(timezone.utc),
        )
        view = build_authorized_view(query="nimbus", raw_records=evidence_map_to_records(evidence))
        assert len(view.records) == count
        return _bm25f_scores(view.query, view.records)

    async with store, chunker:
        clear_bm25f_doc_cache()
        initial = await publish("added", "cirrus")
        ids = set(store.file_chunks)
        assert not any(score())
        assert await publish("modified") == initial
        assert not any(score())
        assert get_bm25f_doc_cache_stats()["hits"] == count
        changed = await publish("modified", "nimbus")
        assert changed != initial and set(store.file_chunks) == ids
        assert all(value > 0 for value in score())
        assert get_bm25f_doc_cache_stats()["misses"] == 2 * count
        path.unlink()
        assert await publish("deleted") != changed
        assert not store.file_chunks
        clear_bm25f_doc_cache()
