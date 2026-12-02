"""Fetcher base classes and registry."""

from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import (
    discover_fetchers,
    get_fetcher,
    list_fetchers,
    register_fetcher,
)

__all__ = [
    "BaseFetcher",
    "discover_fetchers",
    "get_fetcher",
    "list_fetchers",
    "register_fetcher",
]
