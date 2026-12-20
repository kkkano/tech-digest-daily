"""
linux.do 社区数据源
优先尝试通过规则代理请求 Discourse JSON / RSS（支持可选 LINUXDO_COOKIE）；
遇 Cloudflare 403 时自动降级至联网搜索（site:linux.do）并标记 DEGRADED
"""

from typing import Optional
import calendar
from datetime import datetime, timezone
import os
import sys

import feedparser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceStatus, SourceType
from research.search import ChainedWebSearch
from sources.base import BaseSource, parse_datetime_utc
from utils.http_client import RuleProxyHTTPClient


class LinuxDoSource(BaseSource):
    """linux.do 开发者社区数据源"""

    LATEST_JSON = "https://linux.do/latest.json"
    TOP_JSON = "https://linux.do/top.json"
    LATEST_RSS = "https://linux.do/latest.rss"

    def __init__(
        self,
        cookie: str = "",
        http_client: Optional[RuleProxyHTTPClient] = None,
        web_search: Optional[ChainedWebSearch] = None,
    ):
        super().__init__(http_client=http_client)
        self.cookie = (cookie or "").strip()
        self.web_search = web_search

    @property
    def source_type(self) -> SourceType:
        return SourceType.LINUXDO

    @property
    def display_name(self) -> str:
        return "linux.do"

    def fetch(self, limit: int = 12) -> SourceResult:
        direct_error = ""
        headers = {"Accept": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie

        # 通道 1：Discourse JSON API
        try:
            items = self._fetch_discourse_json(headers, limit)
            if items:
                return self._create_success_result(items)
        except Exception as exc:
            direct_error = f"JSON {exc}"

        # 通道 2：Discourse RSS
        try:
            items = self._fetch_rss(limit)
            if items:
                return self._create_success_result(items)
        except Exception as exc:
            direct_error = f"{direct_error}; RSS {exc}" if direct_error else f"RSS {exc}"

        # 通道 3：联网搜索兜底（标记 DEGRADED）
        if self.web_search and self.web_search.search_available:
            items = self._fetch_via_search(limit)
            if items:
                return self._create_success_result(
                    items,
                    status=SourceStatus.DEGRADED,
                    via_fallback=True,
                    error_message="联网检索覆盖近 36h 社区热帖",
                )

        return self._create_error_result(
            f"linux.do 直连受限 ({direct_error or '403'}) 且无可用搜索兜底",
            status=SourceStatus.FAILED,
        )

    def _fetch_discourse_json(self, headers: dict, limit: int) -> list[NewsItem]:
        resp = self.http.get(self.TOP_JSON, headers=headers, params={"period": "daily"}, timeout=12.0)
        if resp.status_code != 200:
            resp = self.http.get(self.LATEST_JSON, headers=headers, timeout=12.0)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}")

        data = resp.json()
        topics = data.get("topic_list", {}).get("topics", []) if isinstance(data, dict) else []
        items: list[NewsItem] = []
        for topic in topics[:limit]:
            if not isinstance(topic, dict):
                continue
            title = (topic.get("title") or "").strip()
            tid = topic.get("id")
            slug = topic.get("slug") or "topic"
            if not title or not tid:
                continue
            url = f"https://linux.do/t/{slug}/{tid}"
            excerpt = (topic.get("excerpt") or title).strip()
            published_at = parse_datetime_utc(topic.get("bumped_at") or topic.get("created_at"))
            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=self.source_id,
                    title=title,
                    url=url,
                    description=excerpt[:600],
                    score=int(topic.get("like_count") or 0),
                    comments=int(topic.get("posts_count") or 0),
                    published_at=published_at,
                    discussion_url=url,
                    extra={"views": topic.get("views", 0)},
                )
            )
        return items

    def _fetch_rss(self, limit: int) -> list[NewsItem]:
        resp = self.http.get(self.LATEST_RSS, timeout=12.0)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}")
        parsed = feedparser.parse(resp.content)
        items: list[NewsItem] = []
        for entry in (parsed.entries or [])[:limit]:
            title = (entry.get("title") or "").strip()
            url = (entry.get("link") or "").strip()
            if not title or not url:
                continue
            ts = entry.get("published_parsed")
            published_at = datetime.fromtimestamp(calendar.timegm(ts), tz=timezone.utc) if ts else None
            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=self.source_id,
                    title=title,
                    url=url,
                    description=(entry.get("summary") or title)[:600],
                    published_at=published_at,
                    discussion_url=url,
                )
            )
        return items

    def _fetch_via_search(self, limit: int) -> list[NewsItem]:
        ym = datetime.now(timezone.utc).strftime("%Y-%m")
        queries = [
            f"site:linux.do AI Claude Codex Agent MCP 实测 {ym}",
            f"site:linux.do 大模型 开源 编程 工具 {ym}",
        ]
        items: list[NewsItem] = []
        seen = set()

        def _collect(recent_days: int) -> None:
            for q in queries:
                if len(items) >= limit:
                    return
                resp = self.web_search.search(q, max_results=max(6, limit // 2 + 2), recent_days=recent_days)
                for src in resp.sources:
                    if "linux.do" not in src.url.lower() or src.url in seen:
                        continue
                    seen.add(src.url)
                    items.append(
                        NewsItem(
                            source=self.source_type,
                            source_id=self.source_id,
                            title=src.title or src.url,
                            url=src.url,
                            description=src.snippet or src.title,
                            published_at=parse_datetime_utc(src.published_at),
                            discussion_url=src.url,
                            raw_excerpt=src.snippet,
                            extra={"via_search": True, "search_provider": src.provider},
                        )
                    )
                    if len(items) >= limit:
                        return

        _collect(recent_days=2)
        if len(items) < min(6, limit):
            _collect(recent_days=3)
        return items
