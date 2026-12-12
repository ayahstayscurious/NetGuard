from .base import Backend, ToolResult  # noqa: F401
from .sim import SimBackend  # noqa: F401


def make_backend(kind: str = "sim", **kw) -> Backend:
    if kind == "sim":
        return SimBackend(**kw)
    if kind == "real":
        from .real import RealBackend
        return RealBackend(**kw)
    raise ValueError(f"unknown backend {kind!r}")
