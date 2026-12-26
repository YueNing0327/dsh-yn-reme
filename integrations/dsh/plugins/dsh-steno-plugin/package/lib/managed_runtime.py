"""Build the package-owned runtime once. Never import Python code from a workspace."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path


def prepare_models():
    from reme.components.as_embedding.local_hf_as_embedding import (
        LocalHFAsEmbedding,
        _DEFAULT_LOCAL_MODEL,
        _DEFAULT_MODEL_WEIGHTS_SHA256,
    )

    embedding = LocalHFAsEmbedding(model=os.environ.get("STENO_LOCAL_EMBEDDING_MODEL") or _DEFAULT_LOCAL_MODEL)
    source, cache = embedding._resolve_model_source()
    if embedding.model_name == _DEFAULT_LOCAL_MODEL:
        with (Path(source) / "model.safetensors").open("rb") as weights:
            if hashlib.file_digest(weights, "sha256").hexdigest() != _DEFAULT_MODEL_WEIGHTS_SHA256:
                raise RuntimeError("Incorrect cached Steno weights")
    elif not Path(source).is_dir():
        from huggingface_hub import snapshot_download

        snapshot_download(repo_id=source, cache_dir=cache)


def install(wheel, signature, local):
    # The desktop process coalesces concurrent calls. This lock also protects
    # against two unrelated hosts preparing the same venv at the same time.
    root = Path.cwd()
    marker = root / ".steno-runtime"
    venv = root / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.exists() and marker.exists() and marker.read_text(encoding="utf-8") == signature:
        return
    marker.write_text("pending", encoding="utf-8")
    refresh = python.exists()
    if not refresh:
        subprocess.run([sys.executable, "-I", "-B", "-m", "venv", venv], check=True)
    command = [python, "-I", "-B", "-X", "utf8"]
    pip = [*command, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    subprocess.run([*pip, f"{wheel}[twinwake]"], check=True)
    if refresh:
        # Different Steno releases can bundle different code with the same wheel version.
        subprocess.run([*pip, "--no-deps", "--force-reinstall", "--no-index", wheel], check=True)
    if local == "1":
        source = [] if os.getenv("PIP_INDEX_URL") else ["--index-url", "https://download.pytorch.org/whl/cpu"]
        subprocess.run([*pip, *source, "torch"], check=True)
        packages = ["transformers", "huggingface_hub"]
        if os.name == "nt":
            packages.append("msvc-runtime")
        subprocess.run([*pip, *packages], check=True)
        if os.name == "nt":
            # As in bootstrap.ps1, a fresh Windows install may lack the VC runtime.
            site = venv / "Lib/site-packages"
            for folder in (site, venv / "Scripts", venv / "DLLs"):
                for library in folder.glob("*.dll"):
                    if library.name.lower().startswith(("msvcp", "vcruntime", "concrt", "vcomp", "ucrtbase")):
                        destination = site / "torch/lib" / library.name
                        if not destination.exists():
                            shutil.copyfile(library, destination)
        subprocess.run([*command, "-c", "import torch, transformers"], check=True)
        subprocess.run([*command, __file__, "--models"], check=True)
    marker.write_text(signature, encoding="utf-8")


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        raise SystemExit(78)
    if sys.argv[1] == "--models":
        prepare_models()
    else:
        with Path(".steno-install.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            install(*sys.argv[1:])
