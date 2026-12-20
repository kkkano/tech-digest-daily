"""
数据源模块
导出全部数据源适配器与注册表
"""

from .base import BaseSource
from .github_trending import GitHubTrendingSource
from .hackernews import HackerNewsSource
from .hf_papers import HFPapersSource
from .rss_feeds import RSSFeedsSource
from .v2ex import V2EXSource
from .reddit import RedditSource
from .linuxdo import LinuxDoSource
from .x_source import XSource
from .producthunt import ProductHuntSource
from .devto import DevToSource
from .depth_fetcher import DepthFetcher, enrich_results
from .registry import fetch_all_sources, apply_time_window

__all__ = [
    "BaseSource",
    "GitHubTrendingSource",
    "HackerNewsSource",
    "HFPapersSource",
    "RSSFeedsSource",
    "V2EXSource",
    "RedditSource",
    "LinuxDoSource",
    "XSource",
    "ProductHuntSource",
    "DevToSource",
    "DepthFetcher",
    "enrich_results",
    "fetch_all_sources",
    "apply_time_window",
]
