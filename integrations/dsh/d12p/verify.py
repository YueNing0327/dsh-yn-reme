# SPDX-License-Identifier: Apache-2.0
"""Check the public bundle and run its fictional examples without a network or private model files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
INDEX = "PUBLIC.json"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _json_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON field")
    return result


def _safe_path(name: str) -> Path:
    parts = PurePosixPath(name).parts
    _require(parts and not any(p in (".", "..") or "\\" in p or ":" in p for p in parts), "invalid file name")
    path = ROOT.joinpath(*parts)
    _require(path.is_relative_to(ROOT) and path.resolve() == path and path.is_file(), f"invalid bundle path: {name}")
    return path


def public_files() -> dict[str, bytes]:
    """Check exact file bytes. The trusted checkout supplies this inventory."""
    manifest = _safe_path(INDEX).read_bytes()
    data = json.loads(manifest, object_pairs_hook=_json_object)
    _require(data["version"] == "4.1.0", "unexpected reader version")
    table = data["files"]
    _require(len(table) == len({name.casefold() for name in table}), "name collision")
    _require(INDEX not in table, "inventory cannot list itself")
    required = {"demo.py", "test_demo.py", "README.md", "verify.py", "pyproject.toml", "LICENSE"}
    _require(required <= table.keys(), "incomplete public package")
    raw_files = {INDEX: manifest}
    for name, expected in table.items():
        raw = _safe_path(name).read_bytes()
        _require(hashlib.sha256(raw).hexdigest() == expected, f"changed public source: {name}")
        if name.endswith(".py"):
            compile(raw, name, "exec")
        raw_files[name] = raw
    weights = json.loads(raw_files["d12p_vectors/external_weights.json"], object_pairs_hook=_json_object)
    prefix = "d12p_vectors/reader/"
    expected_files = {prefix + name for name in weights["files"]}
    model_files = {name for name in table if name.startswith(prefix) and name.endswith(".json")}
    model_files.discard(prefix + "t11/files.json")
    _require(weights["version"] == 1 and len(expected_files) == 21 and expected_files == model_files,
             "unexpected inference inventory")
    for name, item in weights["files"].items():
        path = prefix + name
        _require(len(raw_files[path]) == item["bytes"] and table[path] == item["sha256"],
                 f"inference artifact mismatch: {name}")
        json.loads(raw_files[path], object_pairs_hook=_json_object)
    return raw_files


def export_files(files: dict[str, bytes], target: Path) -> None:
    """Export the allowlist only. Keep any host-installed checkpoints and configuration out of the copy."""
    target.mkdir(exist_ok=False)
    for name, body in files.items():
        path = target / name
        path.parent.mkdir(exist_ok=True, parents=True)
        _require(path.resolve() == path and path.is_relative_to(target), f"invalid export: {name}")
        with path.open("xb") as output:
            output.write(body)


def run_offline(folder: Path, require_tokenizer: bool = False) -> None:
    def offline(event, _args):
        if event in ("socket.connect", "socket.bind", "socket.getaddrinfo"):
            raise PermissionError("the public smoke tests must not use a network")

    sys.addaudithook(offline)
    sys.path.insert(0, str(folder))
    if require_tokenizer:
        from d12p_full_date import count_tokens

        _require(count_tokens("ready") > 0, "configure the approved local vocabulary first")
    suites = [unittest.defaultTestLoader.loadTestsFromName("test_demo")]
    tests = folder / "tests"
    if tests.is_dir():
        for module in sorted(tests.glob("test_*.py")):
            if module.name == "test_d12p_desktop.py" and not require_tokenizer:
                print("Desktop checks require PyYAML. Use --with-tokenizer in the inference environment.")
                continue
            suites.append(unittest.TestLoader().discover(str(tests), pattern=module.name))
    suite = unittest.TestSuite(suites)
    _require(suite.countTestCases() >= 6, "smoke tests missing")
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    if not outcome.wasSuccessful():
        raise SystemExit(1)
    if require_tokenizer and outcome.skipped:
        raise SystemExit("The inference suite must complete without skips.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="copy the checked public sources into a new directory")
    parser.add_argument("--with-tokenizer", action="store_true", help="also require the local tokenizer and vocabulary")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    _require(sys.flags.isolated and (sys.flags.no_site or args.with_tokenizer), "run python -I -S -B -X utf8 verify.py")
    files = public_files()
    with tempfile.TemporaryDirectory(prefix="d12p-public-") as temporary:
        clean = Path(temporary).resolve() / "source"
        export_files(files, clean)
        run_offline(clean, args.with_tokenizer)
    if args.export is not None:
        target = Path(os.path.abspath(args.export))
        _require(
            target == args.export.resolve() == target.resolve() and not target.exists(),
            "choose a new directory without links",
        )
        export_files(files, target)
    print(f"OK: {len(files)} public files verified, including all 21 D12P inference parameters.")


if __name__ == "__main__":
    main()
