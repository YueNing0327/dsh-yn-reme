"""Acceptance tests for create-only summary writes, concurrency, correction-chain passthrough, and user management.

Covers the 4 required acceptance suites:
1. Duplicate write rejection (`write_create_only` with `force_create_only=True` even when caller sends
   `create_only=False`, plus `write(create_only=True)`): returns failure with `error_code="already_exists"`
   and preserves original file bytes 100% unchanged.
2. Concurrent same-path writes (`asyncio.gather` x 10): strictly 1 succeeds and 9 fail; disk bytes match
   the unique winner with zero corruption (both via `WriteStep` and direct OS-atomic `write_file_create_only`).
3. Correction record linkage & old summary immutability: `notes/v1.md` followed by `notes/v2.md` with
   existing metadata fields (`supersedes_ids`, `five4_op`, `five4_target`, `five4_item`, `event_type`,
   `date_clue_text`, `status`) -> `v1.md` disk bytes 100% unchanged, and `evidence_map_to_records()` +
   `StenoV3Pipeline` (`five4_engine.build_links_and_status`) resolves the correction chain and OLD->NEW labels.
4. User independent data management preserved: `SaveStep` (`/save`) and default `WriteStep` (`/write` with
   `force_create_only=False`) continue to support overwrite/management operations.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
import unittest

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _bootstrap_imports() -> None:
    """Allow running in minimal venvs without optional host deps (aiofiles/frontmatter/agentscope/loguru)."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    import types

    try:
        import loguru  # noqa: F401
    except ModuleNotFoundError:
        loguru_mod = types.ModuleType("loguru")
        loguru_mod.logger = logging.getLogger("reme.test")
        sys.modules["loguru"] = loguru_mod

    try:
        import aiofiles  # noqa: F401
    except ModuleNotFoundError:
        aiofiles_mod = types.ModuleType("aiofiles")
        aiofiles_os_mod = types.ModuleType("aiofiles.os")

        class _AsyncFile:
            def __init__(self, path, mode="r", encoding=None, errors=None):
                self._f = open(path, mode, encoding=encoding, errors=errors)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                self._f.close()

            async def read(self, size=-1):
                return self._f.read(size)

            def __aiter__(self):
                return self

            async def __anext__(self):
                line = self._f.readline()
                if not line:
                    raise StopAsyncIteration
                return line

        async def _stat(path):
            return os.stat(path)

        aiofiles_mod.open = lambda path, mode="r", encoding=None, errors=None: _AsyncFile(
            path, mode=mode, encoding=encoding, errors=errors
        )
        aiofiles_os_mod.stat = _stat
        aiofiles_mod.os = aiofiles_os_mod
        sys.modules["aiofiles"] = aiofiles_mod
        sys.modules["aiofiles.os"] = aiofiles_os_mod

    try:
        import frontmatter  # noqa: F401
    except ModuleNotFoundError:
        fm_mod = types.ModuleType("frontmatter")

        class _Post:
            def __init__(self, content: str, **metadata: Any):
                self.content = content
                self.metadata = dict(metadata)

        def _dumps(post: _Post) -> str:
            header = yaml.safe_dump(post.metadata, sort_keys=False, allow_unicode=True).strip()
            return f"---\n{header}\n---\n\n{post.content}"

        def _loads(text: str) -> _Post:
            if text.startswith("---\n"):
                parts = text.split("\n---\n", 1)
                if len(parts) == 2:
                    meta = yaml.safe_load(parts[0][4:]) or {}
                    body = parts[1].lstrip("\n")
                    return _Post(body, **meta)
            return _Post(text)

        fm_mod.Post = _Post
        fm_mod.dumps = _dumps
        fm_mod.loads = _loads
        sys.modules["frontmatter"] = fm_mod

    try:
        import agentscope  # noqa: F401
    except ModuleNotFoundError:
        ag = types.ModuleType("agentscope")
        ag_msg = types.ModuleType("agentscope.message")
        for name in ("Msg", "AssistantMsg", "SystemMsg", "TextBlock", "UserMsg"):
            setattr(ag_msg, name, object)
        ag_tok = types.ModuleType("agentscope.token")
        ag_tok.TokenCounterBase = object
        ag_mod = types.ModuleType("agentscope.model")
        ag_mod.ChatModelBase = object
        sys.modules["agentscope"] = ag
        sys.modules["agentscope.message"] = ag_msg
        sys.modules["agentscope.token"] = ag_tok
        sys.modules["agentscope.model"] = ag_mod

        # Stub eager top-level package __init__s that pull in full agentscope steps
        reme_root = str(REPO_ROOT / "reme")
        for pkg, sub in (
            ("reme", ""),
            ("reme.steps", "steps"),
            ("reme.steps.file_io", os.path.join("steps", "file_io")),
            ("reme.components", "components"),
            ("reme.components.agent_wrapper", os.path.join("components", "agent_wrapper")),
            ("reme.components.file_catalog", os.path.join("components", "file_catalog")),
            ("reme.components.file_store", os.path.join("components", "file_store")),
            ("reme.utils", "utils"),
            ("reme.utils.files", os.path.join("utils", "files")),
            ("reme.utils.prompt", os.path.join("utils", "prompt")),
            ("reme.core", "core"),
        ):
            if pkg not in sys.modules:
                m = types.ModuleType(pkg)
                m.__path__ = [os.path.join(reme_root, sub) if sub else reme_root]
                sys.modules[pkg] = m

        # Minimal registry & base step stubs only when full reme.core isn't importable
        if "reme.core.registry" not in sys.modules:
            reg_mod = types.ModuleType("reme.core.registry")

            class _Registry:
                def register(self, _name: str):
                    def _deco(cls):
                        return cls
                    return _deco

            reg_mod.R = _Registry()
            sys.modules["reme.core.registry"] = reg_mod

        if "reme.steps.base_step" not in sys.modules:
            bs_mod = types.ModuleType("reme.steps.base_step")

            class _Response:
                def __init__(self):
                    self.success: bool = False
                    self.answer: str = ""
                    self.metadata: dict[str, Any] = {}

            class _RuntimeContext(dict):
                def __init__(self, **kwargs):
                    super().__init__(**kwargs)
                    self.response = _Response()

            class _BaseStep:
                def __init__(self, name: str = "", app_context: Any = None, **kwargs: Any):
                    self.name = name or self.__class__.__name__
                    self.app_context = app_context
                    self.kwargs = dict(kwargs)
                    self.workspace_path = Path(kwargs.get("workspace_path") or ".")
                    self.context: _RuntimeContext | None = None
                    self.logger = logging.getLogger(self.name)

                async def __call__(self, **kwargs: Any):
                    self.context = _RuntimeContext(**kwargs)
                    await self.execute()
                    return self.context.response

            bs_mod.BaseStep = _BaseStep
            sys.modules["reme.steps.base_step"] = bs_mod

        if "reme.utils.logger_utils" not in sys.modules:
            lu_mod = types.ModuleType("reme.utils.logger_utils")
            lu_mod.get_logger = lambda **_kw: logging.getLogger("reme.test")
            sys.modules["reme.utils.logger_utils"] = lu_mod

        if "reme.utils.files.file_watch" not in sys.modules:
            fw_mod = types.ModuleType("reme.utils.files.file_watch")
            fw_mod.build_watch_rules = lambda *_a, **_kw: None
            fw_mod.match_file = lambda *_a, **_kw: False
            sys.modules["reme.utils.files.file_watch"] = fw_mod

        if "reme.schema" not in sys.modules:
            sch_mod = types.ModuleType("reme.schema")
            sch_mod.FileChunk = SimpleNamespace
            sys.modules["reme.schema"] = sch_mod


_bootstrap_imports()

import frontmatter  # noqa: E402

from reme.steps.file_io._file_io import write_file_create_only  # noqa: E402
from reme.steps.file_io.save import SaveStep  # noqa: E402
from reme.steps.file_io.write import WriteStep  # noqa: E402
from reme.twinwake.steno_v3.five4_engine import build_links_and_status  # noqa: E402
from reme.twinwake.steno_v3.l0_auth import build_authorized_view  # noqa: E402
from reme.twinwake.steno_v3.pipeline import StenoV3Pipeline  # noqa: E402
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records  # noqa: E402


def _make_step(step_cls, workspace: Path, **step_kwargs):
    """Instantiate a FileIO step bound to a temporary workspace without touching global app state."""
    fake_app_ctx = SimpleNamespace(
        app_config=SimpleNamespace(workspace_dir=str(workspace), language="en", jobs={}),
        metadata={},
        jobs={},
        components={},
    )
    step = step_cls(app_context=fake_app_ctx, workspace_path=workspace, **step_kwargs)
    if not hasattr(step, "workspace_path") or step.workspace_path != workspace:
        try:
            step.workspace_path = workspace
        except AttributeError:
            pass
    return step


class TestStenoWriteCreateOnly(unittest.TestCase):
    """Acceptance suite for create-only summary writes and correction chains."""

    def test_server_requires_md_and_preserves_extensionless_fallback(self):
        async def _run():
            with TemporaryDirectory() as tmp:
                ws = Path(tmp)
                for suffix in (".markdown", ".MARKDOWN", ".txt"):
                    path = f"digest/invalid{suffix}"
                    result = await _make_step(WriteStep, ws, force_create_only=True)(path=path, content="test")
                    self.assertFalse(result.success)
                    self.assertEqual(result.metadata["error_code"], "unsupported_extension")
                    self.assertFalse((ws / path).exists())

                result = await _make_step(WriteStep, ws, force_create_only=True)(path="digest/valid", content="ok")
                self.assertTrue(result.success)
                self.assertTrue((ws / "digest/valid.md").is_file())
                self.assertIs(result.metadata["indexed"], False)
                self.assertEqual(result.metadata["index_skip_reason"], "sync_index_unavailable")

        asyncio.run(_run())

    def test_01_duplicate_write_rejected_and_original_bytes_intact(self):
        """Duplicate write_create_only & write(create_only=True) fail with already_exists; original bytes unchanged."""
        async def _run():
            with TemporaryDirectory() as tmp:
                ws = Path(tmp)
                target = ws / "notes" / "budget-v1.md"

                # 1a. First write via server-locked force_create_only=True succeeds
                step_locked = _make_step(WriteStep, ws, force_create_only=True)
                res1 = await step_locked(
                    path="notes/budget-v1.md",
                    name="Budget V1",
                    description="Initial budget summary",
                    content="Original budget is 100,000 CNY.",
                )
                self.assertTrue(res1.success, f"First write should succeed: {res1.answer}")
                self.assertTrue(target.is_file())
                original_bytes = target.read_bytes()

                # 1b. Duplicate write via force_create_only=True even when caller maliciously sends create_only=False
                step_locked_2 = _make_step(WriteStep, ws, force_create_only=True)
                res2 = await step_locked_2(
                    path="notes/budget-v1.md",
                    name="Budget Overwrite Attempt",
                    description="Malicious overwrite",
                    content="Tampered budget is 999,999 CNY.",
                    create_only=False,
                )
                self.assertFalse(res2.success, "force_create_only=True must reject duplicate write")
                self.assertEqual(res2.metadata.get("error_code"), "already_exists")
                self.assertIn("already exists", res2.answer.lower())
                self.assertEqual(target.read_bytes(), original_bytes, "Original file bytes must be 100% untouched")

                # 1c. Duplicate write via request-level create_only=True on normal WriteStep
                step_req = _make_step(WriteStep, ws, force_create_only=False)
                res3 = await step_req(
                    path="notes/budget-v1.md",
                    name="Budget Overwrite 2",
                    description="Request-level create_only",
                    content="Another tampered payload.",
                    create_only=True,
                )
                self.assertFalse(res3.success, "write(create_only=True) must reject duplicate write")
                self.assertEqual(res3.metadata.get("error_code"), "already_exists")
                self.assertEqual(target.read_bytes(), original_bytes, "Original file bytes must remain 100% untouched")

                # 1d. Direct OS-level write_file_create_only raises FileExistsError and never truncates
                with self.assertRaises(FileExistsError):
                    await write_file_create_only(target, "raw overwrite attempt", encoding="utf-8")
                self.assertEqual(target.read_bytes(), original_bytes)

        asyncio.run(_run())

        # 1e. Verify default.yaml config exposes write_create_only (force_create_only: true), write (create_only), and save
        cfg = yaml.safe_load((REPO_ROOT / "reme" / "config" / "default.yaml").read_text(encoding="utf-8"))
        jobs = cfg["jobs"]
        self.assertIn("write_create_only", jobs)
        self.assertEqual(jobs["write_create_only"]["steps"][0]["backend"], "write_step")
        self.assertIs(jobs["write_create_only"]["steps"][0]["force_create_only"], True)
        self.assertIn("create_only", jobs["write"]["parameters"]["properties"])
        self.assertEqual(jobs["write"]["parameters"]["properties"]["create_only"]["type"], "boolean")
        self.assertIn("save", jobs)
        self.assertEqual(jobs["save"]["steps"][0]["backend"], "save_step")

    def test_02_concurrent_same_path_writes_strictly_one_winner(self):
        """10 concurrent writes to the same path -> strictly 1 succeeds, 9 fail, disk bytes match unique winner."""
        async def _run():
            with TemporaryDirectory() as tmp:
                ws = Path(tmp)
                n_writers = 10

                # 2a. Concurrent WriteStep(force_create_only=True)
                async def _write_step_one(idx: int):
                    step = _make_step(WriteStep, ws, force_create_only=True)
                    body = f"Winner payload #{idx} — atomic marker [{idx:02d}]"
                    res = await step(
                        path="notes/race.md",
                        name=f"Race {idx}",
                        description=f"Concurrent writer {idx}",
                        content=body,
                    )
                    return idx, body, res

                results = await asyncio.gather(*(_write_step_one(i) for i in range(n_writers)))
                winners = [(idx, body, res) for idx, body, res in results if res.success]
                losers = [(idx, body, res) for idx, body, res in results if not res.success]

                self.assertEqual(len(winners), 1, f"Expected strictly 1 winner, got {len(winners)}")
                self.assertEqual(len(losers), n_writers - 1, f"Expected {n_writers - 1} losers, got {len(losers)}")
                for _idx, _body, res in losers:
                    self.assertEqual(res.metadata.get("error_code"), "already_exists")

                win_idx, win_body, _ = winners[0]
                disk_text = (ws / "notes" / "race.md").read_text(encoding="utf-8")
                parsed = frontmatter.loads(disk_text)
                self.assertEqual(parsed.metadata.get("name"), f"Race {win_idx}")
                self.assertEqual(parsed.metadata.get("description"), f"Concurrent writer {win_idx}")
                self.assertEqual(parsed.content.strip(), win_body)

                # 2b. Concurrent direct write_file_create_only() without asyncio.Lock (proves OS O_CREAT|O_EXCL)
                raw_target = ws / "notes" / "os-race.md"
                payloads = [f"OS-atomic-winner-{i}-{'X' * 256}\n".encode("utf-8") for i in range(n_writers)]

                async def _raw_one(idx: int):
                    try:
                        await write_file_create_only(raw_target, payloads[idx])
                        return idx, True
                    except FileExistsError:
                        return idx, False

                raw_results = await asyncio.gather(*(_raw_one(i) for i in range(n_writers)))
                raw_winners = [idx for idx, ok in raw_results if ok]
                raw_losers = [idx for idx, ok in raw_results if not ok]
                self.assertEqual(len(raw_winners), 1)
                self.assertEqual(len(raw_losers), n_writers - 1)
                self.assertEqual(raw_target.read_bytes(), payloads[raw_winners[0]])

        asyncio.run(_run())

    def test_03_correction_record_linkage_and_old_summary_unchanged(self):
        """v2 correction links v1 via existing metadata fields; v1 bytes unchanged; Steno v3 resolves OLD->NEW."""
        async def _run():
            with TemporaryDirectory() as tmp:
                ws = Path(tmp)
                v1_path = ws / "notes" / "v1.md"
                v2_path = ws / "notes" / "v2.md"

                # Write v1 summary
                step1 = _make_step(WriteStep, ws, force_create_only=True)
                r1 = await step1(
                    path="notes/v1.md",
                    name="Project Budget v1",
                    description="Initial project budget estimate",
                    content="Project Alpha budget is 100,000 CNY.",
                    metadata={"five4_item": "budget", "status": "active"},
                )
                self.assertTrue(r1.success, r1.answer)
                v1_bytes_before = v1_path.read_bytes()

                # Write v2 correction summary referencing v1 using existing field system
                step2 = _make_step(WriteStep, ws, force_create_only=True)
                r2 = await step2(
                    path="notes/v2.md",
                    name="Project Budget v2 (Correction)",
                    description="Corrected project budget estimate",
                    content="Correction: Project Alpha budget is updated to 150,000 CNY.",
                    metadata={
                        "supersedes_ids": ["notes/v1.md"],
                        "five4_op": "correct",
                        "five4_target": "notes/v1.md",
                        "five4_item": "budget",
                        "event_type": "correction",
                        "date_clue_text": "[2026-12-25 (预算修订)] 预算上调至 150,000 CNY",
                        "status": "active",
                    },
                )
                self.assertTrue(r2.success, r2.answer)

                # Hard assertion: v1.md on disk is 100% byte-identical
                self.assertEqual(v1_path.read_bytes(), v1_bytes_before)

                # Parse both files back from disk into ReMe Evidence objects
                post_v1 = frontmatter.loads(v1_path.read_text(encoding="utf-8"))
                post_v2 = frontmatter.loads(v2_path.read_text(encoding="utf-8"))

                ev_v1 = SimpleNamespace(
                    source={
                        "source_id": "notes/v1.md",
                        "path": "notes/v1.md",
                        "time": "2026-12-20T10:00:00Z",
                        "turn": 1,
                    },
                    chunk=SimpleNamespace(path="notes/v1.md", start_line=1, end_line=10, metadata=post_v1.metadata),
                    body=post_v1.content.strip(),
                    first_time=None,
                    last_time=None,
                )
                ev_v2 = SimpleNamespace(
                    source={
                        "source_id": "notes/v2.md",
                        "path": "notes/v2.md",
                        "time": "2026-12-25T10:00:00Z",
                        "turn": 2,
                    },
                    chunk=SimpleNamespace(path="notes/v2.md", start_line=1, end_line=12, metadata=post_v2.metadata),
                    body=post_v2.content.strip(),
                    first_time=None,
                    last_time=None,
                )

                # Verify evidence_map_to_records passes through all existing fields completely
                records = evidence_map_to_records({"notes/v1.md": ev_v1, "notes/v2.md": ev_v2})
                by_id = {rec["id"]: rec for rec in records}
                rec_v2 = by_id["notes/v2.md"]
                self.assertEqual(rec_v2["supersedes_ids"], ("notes/v1.md",))
                self.assertEqual(rec_v2["extra"]["five4_op"], "correct")
                self.assertEqual(rec_v2["extra"]["five4_item"], "budget")
                self.assertEqual(rec_v2["extra"]["five4_target"], "notes/v1.md")
                self.assertEqual(rec_v2["extra"]["event_type"], "correction")
                self.assertEqual(
                    rec_v2["extra"]["date_clue_text"],
                    "[2026-12-25 (预算修订)] 预算上调至 150,000 CNY",
                )
                self.assertEqual(rec_v2["extra"]["status"], "active")

                # Also verify `supersedes` alias passthrough from metadata
                ev_alias = SimpleNamespace(
                    source={"source_id": "notes/v3.md", "path": "notes/v3.md", "time": "2026-12-26T10:00:00Z"},
                    chunk=SimpleNamespace(
                        path="notes/v3.md",
                        start_line=1,
                        end_line=5,
                        metadata={"supersedes": "notes/v2.md"},
                    ),
                    body="Alias test",
                    first_time=None,
                    last_time=None,
                )
                alias_recs = evidence_map_to_records({"notes/v3.md": ev_alias})
                self.assertEqual(alias_recs[0]["supersedes_ids"], ("notes/v2.md",))

                # Drive L0 + five4_engine.build_links_and_status directly
                view = build_authorized_view(
                    query="Project Alpha budget",
                    raw_records=records,
                    now="2026-12-25T12:00:00Z",
                )
                supersedes_map, head_map, status_map = build_links_and_status(view.records)
                self.assertEqual(supersedes_map.get("notes/v2.md"), ("notes/v1.md",))
                self.assertEqual(head_map.get("notes/v1.md"), ("notes/v2.md",))
                self.assertEqual(status_map.get("notes/v1.md"), "superseded")
                self.assertEqual(status_map.get("notes/v2.md"), "latest_update")

                # Drive full StenoV3Pipeline and verify OLD->NEW status labels in rendered prompt
                receipt = StenoV3Pipeline().run(
                    query="Project Alpha budget",
                    raw_records=records,
                    now="2026-12-25T12:00:00Z",
                )
                self.assertIn("150,000 CNY", receipt.text)
                self.assertIn("最新生效", receipt.text)
                self.assertIn("历史旧值→已被更新", receipt.text)

        asyncio.run(_run())

    def test_04_user_management_save_and_write_preserved(self):
        """Backend SaveStep (/save) and normal WriteStep (force_create_only=False) remain functional for users."""
        async def _run():
            with TemporaryDirectory() as tmp:
                ws = Path(tmp)
                managed_md = ws / "notes" / "user-managed.md"

                # 4a. Normal WriteStep (force_create_only=False) creates and then overwrites
                w1 = _make_step(WriteStep, ws, force_create_only=False)
                r1 = await w1(
                    path="notes/user-managed.md",
                    name="User Note",
                    description="Initial",
                    content="Version 1",
                )
                self.assertTrue(r1.success, r1.answer)

                w2 = _make_step(WriteStep, ws, force_create_only=False)
                r2 = await w2(
                    path="notes/user-managed.md",
                    name="User Note",
                    description="Updated by user",
                    content="Version 2",
                )
                self.assertTrue(r2.success, r2.answer)
                self.assertIn("Version 2", managed_md.read_text(encoding="utf-8"))

                # 4b. SaveStep (/save) saves verbatim and supports expected_mtime guard
                s1 = _make_step(SaveStep, ws)
                sr1 = await s1(path="notes/user-managed.md", content="# User Verbatim Edit\nUpdated directly.\n")
                self.assertTrue(sr1.success, sr1.answer)
                self.assertEqual(managed_md.read_text(encoding="utf-8"), "# User Verbatim Edit\nUpdated directly.\n")
                saved_mtime = sr1.metadata.get("mtime")
                self.assertTrue(saved_mtime)

                s2 = _make_step(SaveStep, ws)
                sr2 = await s2(
                    path="notes/user-managed.md",
                    content="# User Verbatim Edit 2\nWith mtime guard.\n",
                    expected_mtime=saved_mtime,
                )
                self.assertTrue(sr2.success, sr2.answer)
                self.assertEqual(
                    managed_md.read_text(encoding="utf-8"),
                    "# User Verbatim Edit 2\nWith mtime guard.\n",
                )

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
