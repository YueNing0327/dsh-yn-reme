"""Install and verify separately authorized local JSON weights. No downloads and no executable imports."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

PACKAGE=Path(__file__).resolve().parent
MANIFEST_SHA256="67296641ea687d2819a175f923529301f13ad1f3eb355600b5b196db7259c4ec"

class WeightsUnavailable(RuntimeError):
    """The complete approved checkpoint set is absent or unverified."""

def reader_root() -> Path:
    return PACKAGE/"reader"

def _require(condition,reason):
    if not condition:
        raise WeightsUnavailable(reason)

def manifest():
    try:
        data=(PACKAGE/"external_weights.json").read_bytes()
    except OSError as exc:
        raise WeightsUnavailable("The signed parameter list is unavailable") from exc
    _require(hashlib.sha256(data).hexdigest()==MANIFEST_SHA256,"The parameter list has changed")
    parsed=json.loads(data)
    _require(parsed["version"]==1 and len(parsed["files"])==21,"Incomplete checkpoint list")
    return parsed["files"]

def _location(root,name):
    parts=name.split("/")
    _require(parts[0] in ("core","t06","t11") and all(n and n not in (".","..") for n in parts)
             and name.endswith(".json"),"Unrecognized parameter entry")
    path=root.joinpath(*parts)
    try:
        resolved=path.resolve()
    except (RuntimeError,OSError) as exc:
        raise WeightsUnavailable("Cannot safely resolve a parameter location") from exc
    _require(path==resolved and resolved.is_relative_to(root),"Linked checkpoint paths are not accepted")
    return path

def _read(root,name,expected):
    path=_location(root,name)
    try:
        _require(path.is_file() and path.stat().st_size==expected["bytes"],"Missing or incomplete checkpoint: "+name)
        raw=path.read_bytes()
    except OSError as exc:
        raise WeightsUnavailable("Unreadable checkpoint: "+name) from exc
    _require(hashlib.sha256(raw).hexdigest()==expected["sha256"],"Incorrect checkpoint: "+name)
    return raw

def verify_weights() -> bool:
    """Raise WeightsUnavailable if any required parameter object is missing or modified."""
    for name,expected in manifest().items():
        _read(reader_root(),name,expected)
    return True

def install(source) -> int:
    """Verify every source and destination before adding absent files; never overwrite existing files."""
    raw_path=os.fspath(source)
    if raw_path.startswith(("\\\\","//")):
        raise WeightsUnavailable("Use an authorized local directory")
    source_path=Path(os.path.abspath(raw_path))
    _require(source_path.is_dir() and source_path.resolve()==source_path,"Use a local directory without links")
    root=reader_root()
    package=manifest()
    accepted={name:_read(source_path,name,item) for name,item in package.items()}
    destinations={}
    for name,expected in package.items():
        path=_location(root,name)
        if path.exists():
            _read(root,name,expected)
        else:
            destinations[name]=path
    for name,path in destinations.items():
        path.parent.mkdir(parents=True,exist_ok=True)
        _location(root,name)
        try:
            with path.open("xb") as output:
                output.write(accepted[name])
        except FileExistsError:
            _read(root,name,package[name])
    verify_weights()
    return len(destinations)

def main():
    parser=argparse.ArgumentParser(description="Verify or import authorized local D12P weights. No download is performed.")
    commands=parser.add_subparsers(dest="command",required=True)
    commands.add_parser("verify",help="verify all local weights")
    incoming=commands.add_parser("install",help="import an independently licensed checkpoint set")
    incoming.add_argument("source",help="local reader folder containing core, t06 and t11")
    args=parser.parse_args()
    try:
        if args.command=="install":
            print(f"Imported {install(args.source)} verified parameter files.")
        else:
            verify_weights()
        print("All 21 parameter files match the approved SHA-256 values.")
    except (WeightsUnavailable,OSError) as exc:
        print(str(exc),file=sys.stderr)
        return 2
    return 0

if __name__=="__main__":
    raise SystemExit(main())
