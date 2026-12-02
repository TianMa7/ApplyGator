"""Core ATS fetcher templates."""

from applygator.fetchers.ats.ashby import AshbyFetcher
from applygator.fetchers.ats.greenhouse import GreenhouseFetcher
from applygator.fetchers.ats.lever import LeverFetcher

__all__ = [
    "AshbyFetcher",
    "GreenhouseFetcher",
    "LeverFetcher",
]
