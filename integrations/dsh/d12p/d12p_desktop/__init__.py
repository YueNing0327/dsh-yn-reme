"""Opt-in integration for file-backed ReMe application instances."""
from .packet import enhance_packet

__all__ = ("enhance_packet", "install")
__version__ = "4.1.0"


def install(app, *, domain, memory_root, authorize, provider=None, timeout=5.0):
    """Attach a reader to one ReMe application. The host owns the authorization callback."""
    from .service import install_reader
    return install_reader(app, domain=domain, memory_root=memory_root, authorize=authorize,
                          provider=provider, timeout=timeout)
