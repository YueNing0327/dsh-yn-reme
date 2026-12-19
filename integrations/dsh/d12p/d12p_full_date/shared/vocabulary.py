"""Offline-only cl100k_base resolution. No cache warming, downloads or environment edits."""
from hashlib import sha256
from pathlib import Path
from threading import RLock
import os

NAME="9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
EXPECTED="223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
_data=None
_lock=RLock()


def configure_tokenizer(path):
    """Set one verified vocabulary for the process. Accept a file or its cache directory."""
    global _data
    location=Path(path).expanduser()
    if location.is_dir():
        location=location/NAME
    raw=location.read_bytes()
    if sha256(raw).hexdigest()!=EXPECTED:
        raise ValueError("cl100k_base checksum mismatch")
    with _lock:
        _data=raw


def get_vocabulary(expected):
    if expected!=EXPECTED:
        raise ValueError("unsupported D12P vocabulary")
    with _lock:
        if _data is None:
            for variable in ("D12P_CL100K_PATH","TIKTOKEN_CACHE_DIR","DATA_GYM_CACHE_DIR"):
                value=os.environ.get(variable)
                if value:
                    configure_tokenizer(value)
                    break
        if _data is None:
            raise FileNotFoundError("set D12P_CL100K_PATH or TIKTOKEN_CACHE_DIR for the verified tokenizer")
        return _data
