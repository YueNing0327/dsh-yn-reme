"""One-shot change producer: diff watched files against file_store/file_catalog."""

from pathlib import Path
from typing import Callable, Iterable

from ._change_batch import coalesce_changes
from ._watch_rules import build_context_watch_rules, managed_index_job
from ..base_step import BaseStep
from ...components.file_chunker import MarkdownFileChunker
from ...components.file_store import LocalFileStore
from ...core.registry import R
from ...enumeration import ComponentEnum
from ...schema import FileNode
from ...utils.files.file_version import stat_version
from ...utils.files.file_watch import WatchRule, collect_existing, diff_files


@R.register("init_changes_step")
class InitChangesStep(BaseStep):
    """Scan once, write ``context["changes"]``, then dispatch change handlers."""

    def __init__(
        self,
        monitor_type: str | None = None,
        monitor_name: str = "default",
        store: str | None = None,
        recursive: bool = True,
        require_success: bool = False,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.monitor_type = monitor_type or store
        self.monitor_name = monitor_name
        self.recursive = recursive
        self.require_success = require_success
        if self.monitor_type in {"file_store", "file_catalog"}:
            self.kwargs.setdefault(self.monitor_type, monitor_name)

    def _get_watch_rules(self) -> list[WatchRule]:
        assert self.context is not None
        app_config = self.app_context.app_config if self.app_context else None
        return build_context_watch_rules(app_config, self.workspace_path, self.context, self.file_catalog)

    async def _load_indexed_nodes(self) -> Iterable[FileNode]:
        if self.monitor_type == "file_store":
            return await self.file_store.get_nodes()
        if self.monitor_type == "file_catalog":
            if self.file_catalog is None:
                raise RuntimeError("file_catalog is not initialized!")
            return await self.file_catalog.get_nodes()
        raise ValueError("init_changes_step.monitor_type must be 'file_store' or 'file_catalog'")

    def _markdown_recovery_check(self) -> Callable[[FileNode], bool] | None:
        """Older stores kept frontmatter on nodes only, even when file stats are still current."""
        if not self.require_success or self.monitor_type != "file_store" or self.app_context is None:
            return None
        if not isinstance(self.file_store, LocalFileStore):
            return None
        chunkers = self.app_context.components.get(ComponentEnum.FILE_CHUNKER, {})
        # Match the first registered handler for .md, just as UpdateIndexStep does.
        chunker = next(
            (c for c in chunkers.values() if any(ext.lower().lstrip(".") == "md" for ext in c.supported_extensions)),
            None,
        )
        if not isinstance(chunker, MarkdownFileChunker) or not chunker.include_frontmatter_in_metadata:
            return None
        chunks = self.file_store.file_chunks

        def missing_metadata(node: FileNode) -> bool:
            if not node.chunk_ids or not node.path.lower().endswith(".md"):
                return False
            expected = chunker.frontmatter_metadata(node.front_matter)
            return bool(expected) and any(
                cid not in chunks or expected.keys() - chunks[cid].metadata.keys() for cid in node.chunk_ids
            )

        return missing_metadata

    @staticmethod
    def diff(
        existing: dict[str, float],
        nodes: Iterable[FileNode],
        workspace_path: Path,
        *,
        refresh_legacy_versions: bool = False,
        needs_rechunk: Callable[[FileNode], bool] | None = None,
    ) -> tuple[list[dict], dict[str, int]]:
        """Compute added/modified/deleted vs ``nodes`` and return (changes, counts)."""
        indexed = {
            str(Path(node.path) if Path(node.path).is_absolute() else workspace_path / node.path): node for node in nodes
        }
        disk_mtimes = existing.copy()
        for path in existing.keys() & indexed.keys():
            node = indexed[path]
            if node.st_mtime != existing[path]:
                continue
            if node.source_version is None:
                if refresh_legacy_versions:
                    disk_mtimes[path] = float("inf")
                continue
            try:
                current = Path(path).stat()
            except FileNotFoundError:
                disk_mtimes.pop(path)
            else:
                if stat_version(current) != node.source_version or (needs_rechunk and needs_rechunk(node)):
                    disk_mtimes[path] = float("inf")
        return diff_files(disk_mtimes, {path: node.st_mtime for path, node in indexed.items()})

    async def execute(self):
        assert self.context is not None
        rules = self._get_watch_rules()
        existing = collect_existing(rules, recursive=self.recursive)
        nodes = await self._load_indexed_nodes()
        changes, counts = self.diff(
            existing,
            nodes,
            self.workspace_path,
            refresh_legacy_versions=self.require_success,
            needs_rechunk=self._markdown_recovery_check(),
        )
        changes = coalesce_changes(changes)
        self.context["changes"] = changes
        if changes:
            self.logger.info(f"[{self.name}] scan {self.monitor_type}:{self.monitor_name}: {counts}")
            retry_key = "retry_source_changes_before_watch"
            had_retry_value = retry_key in self.context
            previous_retry_value = self.context.get(retry_key)
            self.context[retry_key] = True
            try:
                responses = await self.dispatch_steps(self.dispatch_step_specs, changes=changes)
                if self.require_success:
                    for response in responses:
                        if not response.success:
                            raise RuntimeError(f"Index recovery failed: {response.answer}")
            finally:
                if had_retry_value:
                    self.context[retry_key] = previous_retry_value
                else:
                    del self.context[retry_key]
        else:
            self.logger.info(f"[{self.name}] {self.monitor_type}:{self.monitor_name} is up to date")
        self.context.response.metadata["counts"] = counts
        return self.context.response


async def recover_watched_index(app_context):
    """Finish recovery of the managed Markdown index before jobs can serve."""
    settings = managed_index_job(app_context)
    if settings is None:
        return None
    job, options, name = settings
    options["require_success"] = True
    watch = job.model_extra or {}
    context_options = {key: watch[key] for key in ("watch_dirs", "watch_suffixes", "watch_filenames") if key in watch}
    return await InitChangesStep(app_context=app_context, **options)(file_store=name, **context_options)
