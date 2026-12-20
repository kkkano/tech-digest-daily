"""
数据源注册表与分源时间窗口策略
统一编排多源并发采集、显式记录 DISABLED/UNCONFIGURED/DEGRADED/FAILED 状态
时间流源使用 UTC + 滚动窗口（默认 36h），榜单源不按时间硬裁切
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import DigestConfig
from models import NewsItem, SourceResult, SourceStatus, SourceType
from research.search import ChainedWebSearch
from sources.base import BaseSource
from sources.devto import DevToSource
from sources.github_trending import GitHubTrendingSource
from sources.hackernews import HackerNewsSource
from sources.hf_papers import HFPapersSource
from sources.linuxdo import LinuxDoSource
from sources.producthunt import ProductHuntSource
from sources.reddit import RedditSource
from sources.rss_feeds import RSSFeedsSource
from sources.v2ex import V2EXSource
from sources.x_source import XSource
from utils.http_client import RuleProxyHTTPClient


SOURCE_ORDER = (
    "github",
    "hackernews",
    "hf_papers",
    "rss",
    "v2ex",
    "reddit",
    "linuxdo",
    "x",
    "producthunt",
    "devto",
)


def apply_time_window(
    items: list[NewsItem],
    *,
    is_ranking_source: bool,
    window_hours: int = 36,
    now_utc: Optional[datetime] = None,
) -> list[NewsItem]:
    """
    分源时间窗口过滤：
    - 榜单源（GitHub Trending / HF Daily Papers）：不做时间裁切，完全依靠历史去重。
    - 时间流源：仅过滤明确早于 cutoff 的条目；无时间戳条目不静默丢弃。
    """
    if is_ranking_source or not items:
        return list(items)

    reference = now_utc or datetime.now(timezone.utc)
    cutoff = reference - timedelta(hours=window_hours)

    kept: list[NewsItem] = []
    for item in items:
        if item.published_at is None:
            kept.append(item)
            continue
        if item.published_at >= cutoff:
            kept.append(item)
    return kept


def build_sources(
    config: DigestConfig,
    http_client: RuleProxyHTTPClient,
    web_search: Optional[ChainedWebSearch] = None,
) -> list[tuple[str, BaseSource, bool, int]]:
    """根据配置构建全量数据源清单: (key, source_instance, enabled, limit)"""
    instances: dict[str, BaseSource] = {
        "github": GitHubTrendingSource(http_client=http_client),
        "hackernews": HackerNewsSource(http_client=http_client),
        "hf_papers": HFPapersSource(http_client=http_client),
        "rss": RSSFeedsSource(feeds_config_path=config.feeds_config_path, http_client=http_client),
        "v2ex": V2EXSource(api_token=config.v2ex_api_token, http_client=http_client),
        "reddit": RedditSource(
            client_id=config.reddit_client_id,
            client_secret=config.reddit_client_secret,
            http_client=http_client,
            web_search=web_search,
        ),
        "linuxdo": LinuxDoSource(
            cookie=config.linuxdo_cookie,
            http_client=http_client,
            web_search=web_search,
        ),
        "x": XSource(
            bearer_token=config.x_bearer_token,
            enable_search_fallback=config.enable_x_search_fallback,
            http_client=http_client,
            web_search=web_search,
        ),
        "producthunt": ProductHuntSource(http_client=http_client),
        "devto": DevToSource(http_client=http_client),
    }

    entries: list[tuple[str, BaseSource, bool, int]] = []
    for key in SOURCE_ORDER:
        src = instances[key]
        enabled = config.source_enabled.get(key, False)
        limit = config.source_limits.get(key, 12)
        entries.append((key, src, enabled, limit))
    return entries


def fetch_all_sources(
    config: DigestConfig,
    http_client: RuleProxyHTTPClient,
    web_search: Optional[ChainedWebSearch] = None,
    now_utc: Optional[datetime] = None,
) -> list[SourceResult]:
    """并发拉取所有数据源并保持稳定展示顺序"""
    entries = build_sources(config, http_client, web_search)
    result_map: dict[str, SourceResult] = {}
    active: list[tuple[str, BaseSource, int]] = []

    for key, src, enabled, limit in entries:
        if not enabled:
            result_map[key] = SourceResult(
                source=src.source_type,
                items=[],
                success=False,
                error_message="配置已禁用",
                source_id=src.source_id,
                source_name=src.display_name,
                status=SourceStatus.DISABLED,
                fetched_count=0,
                kept_count=0,
            )
        else:
            active.append((key, src, limit))

    def _run_one(key: str, src: BaseSource, limit: int) -> tuple[str, SourceResult]:
        try:
            res = src.fetch(limit=limit)
        except Exception as exc:
            res = SourceResult(
                source=src.source_type,
                items=[],
                success=False,
                error_message=str(exc),
                source_id=src.source_id,
                source_name=src.display_name,
                status=SourceStatus.FAILED,
            )

        res.fetched_count = max(res.fetched_count, len(res.items))
        if res.items:
            filtered = apply_time_window(
                res.items,
                is_ranking_source=src.is_ranking_source,
                window_hours=config.stream_window_hours,
                now_utc=now_utc,
            )
            # 搜索兜底源由于索引延迟，若 36h 为空则放宽至 7 天窗口再尝试一次
            if not filtered and res.via_fallback and not src.is_ranking_source:
                filtered = apply_time_window(
                    res.items,
                    is_ranking_source=False,
                    window_hours=max(config.stream_window_hours, 168),
                    now_utc=now_utc,
                )
            res.items = filtered
            res.kept_count = len(filtered)
            if len(filtered) == 0 and res.status in (SourceStatus.OK, SourceStatus.DEGRADED):
                res.status = SourceStatus.EMPTY
        else:
            res.kept_count = 0
        return key, res

    if active:
        with ThreadPoolExecutor(max_workers=min(6, len(active))) as executor:
            futures = [executor.submit(_run_one, key, src, limit) for key, src, limit in active]
            for future in as_completed(futures):
                key, res = future.result()
                result_map[key] = res

    return [result_map[key] for key in SOURCE_ORDER if key in result_map]
