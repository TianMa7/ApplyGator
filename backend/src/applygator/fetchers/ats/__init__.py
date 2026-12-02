"""Core ATS fetcher templates."""

from applygator.fetchers.ats.ashby import AshbyFetcher
from applygator.fetchers.ats.greenhouse import GreenhouseFetcher
from applygator.fetchers.ats.lever import LeverFetcher
from applygator.fetchers.ats.ultipro import UltiProFetcher
from applygator.fetchers.ats.workday import WorkdayFetcher

__all__ = [
    "AshbyFetcher",
    "GreenhouseFetcher",
    "LeverFetcher",
    "UltiProFetcher",
    "WorkdayFetcher",
]
