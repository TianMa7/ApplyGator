"""Auto-discovery and registration for ATS and custom fetchers."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Callable
from typing import Any, cast

from applygator.core.browser import BrowserBackend
from applygator.fetchers.base import BaseFetcher

_FETCHER_REGISTRY: dict[str, type[BaseFetcher]] = {}


def register_fetcher(name: str) -> Callable[[type[BaseFetcher]], type[BaseFetcher]]:
    """Decorator to register a fetcher class under a fetcher_type key."""

    def _decorator(cls: type[BaseFetcher]) -> type[BaseFetcher]:
        _FETCHER_REGISTRY[name] = cls
        return cls

    return _decorator


def discover_fetchers() -> None:
    """Import all modules under applygator.fetchers.ats and applygator.fetchers.custom."""
    for pkg_name in ("applygator.fetchers.ats", "applygator.fetchers.custom"):
        pkg = importlib.import_module(pkg_name)
        pkg_path = getattr(pkg, "__path__", None)
        if pkg_path is None:
            continue
        for module_info in pkgutil.iter_modules(pkg_path):
            importlib.import_module(f"{pkg_name}.{module_info.name}")


def get_fetcher(
    name: str,
    *,
    browser_backend: BrowserBackend | None = None,
) -> BaseFetcher:
    """Instantiate a registered fetcher by fetcher_type name."""
    if name not in _FETCHER_REGISTRY:
        discover_fetchers()
    cls = _FETCHER_REGISTRY.get(name)
    if cls is None:
        raise KeyError(f"Unknown fetcher_type: {name!r}")
    if browser_backend is not None:
        params = inspect.signature(cls.__init__).parameters
        accepts_backend = "browser_backend" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if accepts_backend:
            return cast(BaseFetcher, cast(Any, cls)(browser_backend=browser_backend))
    return cls()


def list_fetchers() -> list[str]:
    """Return sorted list of registered fetcher_type names."""
    discover_fetchers()
    return sorted(_FETCHER_REGISTRY.keys())
