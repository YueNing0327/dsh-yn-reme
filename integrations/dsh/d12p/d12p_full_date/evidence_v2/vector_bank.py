"""Read-only, scoped, independently provisioned exact-text embeddings."""
from functools import cache
import json
import hashlib
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from d12p_full_date.evidence.protocol import ENCODER

_PROVIDED=ContextVar("approved_independent_vectors",default=None)

@contextmanager
def supplied(bank,encoder_sha256):
    """Use exactly one host-authorized request cache."""
    if type(encoder_sha256) is not str or not encoder_sha256.strip():
        raise ValueError("incompatible embedding engine")
    previous=_PROVIDED.set(bank)
    try:
        yield
    finally:
        _PROVIDED.reset(previous)

def vectors():
    explicit=_PROVIDED.get()
    if explicit is None:
        raise PermissionError("no active embedding scope")
    return explicit
