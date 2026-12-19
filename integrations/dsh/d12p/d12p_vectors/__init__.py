"""Local-only embedding provider. Importing this package performs no service calls."""

__all__=["LocalEmbeddings","EmbeddingUnavailable","ENCODER_SHA256"]

def __getattr__(name):
    if name in __all__:
        from . import local
        return getattr(local,name)
    raise AttributeError(name)
