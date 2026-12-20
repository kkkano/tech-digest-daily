"""
V2EX 数据源
优先使用 V2EX_API_TOKEN 调 API v2（科技/AI/程序员节点）；
未配 Token 时回退公开 v1 热榜与 RSS 接口（命中代理域名规则）
"""

from datetime import datetime, timezone
from typing import Optional
import calendar
import os
import sys

import feedparser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource, parse_datetime_utc
from utils.http_client import RuleProxyHTTPClient


class V2EXSource(BaseSource):
    """V2EX 社区数据源"""

    HOT_API_V1 = "https://www.v2ex.com/api/topics/hot.json"
    LATEST_API_V1 = "https://www.v2ex.com/api/topics/latest.json"
    NODE_API_V2 = "https://www.v2ex.com/api/v2/nodes/{node}/topics"
    TECH_FEED = "https://www.v2ex.com/feed/tab/tech.xml"
    DEFAULT_NODES = ("ai", "programmer", "create")

    def __init__(
        self,
        api_token: str = "",
        http_client: Optional[RuleProxyHTTPClient] = None,
    ):
        super().__init__(http_client=http_client)
        self.api_token = (api_token or "").strip()

    @property
    def source_type(self) -> SourceType:
        return SourceType.V2EX

    @property
    def display_name(self) -> str:
        return "V2EX"

    def fetch(self, limit: int = 15) -> SourceResult:
        errors: list[str] = []

        # 通道 1：官方 API v2（配置了 V2EX_API_TOKEN）
        if self.api_token:
            try:
                items = self._fetch_api_v2(limit)
                if items:
                    return self._create_success_result(items)
            except Exception as exc:
                errors.append(f"v2:{exc}")

        # 通道 2：公开 v1 热榜 + 科技区 Atom Feed
        items: list[NewsItem] = []
        seen_urls = set()

        try:
            for item in self._fetch_api_v1(limit):
                if item.url not in seen_urls:
                    seen_urls.add(item.url)
                    items.append(item)
        except Exception as exc:
            errors.append(f"v1:{exc}")

        if len(items) < limit:
            try:
                for item in self._fetch_rss(limit):
                    if item.url not in seen_urls:
                        seen_urls.add(item.url)
                        items.append(item)
            except Exception as exc:
                errors.append(f"rss:{exc}")

        if items:
            items.sort(key=lambda x: x.comments or 0, reverse=True)
            for rank, item in enumerate(items[:limit], 1):
                item.rank = rank
            return self._create_success_result(items[:limit])

        return self._create_error_result("; ".join(errors) or "V2EX 无返回数据")

    def _fetch_api_v2(self, limit: int) -> list[NewsItem]:
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Accept": "application/json",
        }
        items: list[NewsItem] = []
        seen = set()
        for node in self.DEFAULT_NODES:
            resp = self.http.get(
                self.NODE_API_V2.format(node=node),
                headers=headers,
                params={"p": 1},
                timeout=15.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            rows = payload.get("result") if isinstance(payload, dict) else []
            for row in rows or []:
                item = self._parse_topic_json(row, node_fallback=node)
                if item and item.url not in seen:
                    seen.add(item.url)
                    items.append(item)
        items.sort(key=lambda x: x.comments or 0, reverse=True)
        return items[:limit]

    def _fetch_api_v1(self, limit: int) -> list[NewsItem]:
        resp = self.http.get(self.HOT_API_V1, headers={"Accept": "application/json"}, timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return []
        items: list[NewsItem] = []
        for row in data[: limit * 2]:
            item = self._parse_topic_json(row)
            if item:
                items.append(item)
        return items[:limit]

    def _fetch_rss(self, limit: int) -> list[NewsItem]:
        resp = self.http.get(self.TECH_FEED, timeout=15.0)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        items: list[NewsItem] = []
        for entry in (parsed.entries or [])[:limit]:
            title = (entry.get("title") or "").strip()
            url = (entry.get("link") or "").strip()
            if not title or not url:
                continue
            published_at = None
            ts = entry.get("published_parsed") or entry.get("updated_parsed")
            if ts:
                published_at = datetime.fromtimestamp(calendar.timegm(ts), tz=timezone.utc)
            elif entry.get("published"):
                published_at = parse_datetime_utc(str(entry.get("published")))
            summary = (entry.get("summary") or title).strip()[:600]
            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=self.source_id,
                    title=title,
                    url=url,
                    description=summary,
                    author=(entry.get("author") or "").strip(),
                    published_at=published_at,
                    discussion_url=url,
                    extra={"channel": "rss_tech"},
                )
            )
        return items

    def _parse_topic_json(self, row: dict, node_fallback: str = "") -> Optional[NewsItem]:
        if not isinstance(row, dict):
            return None
        title = (row.get("title") or "").strip()
        url = (row.get("url") or "").strip()
        topic_id = row.get("id")
        if not url and topic_id:
            url = f"https://www.v2ex.com/t/{topic_id}"
        if not title or not url:
            return None

        content = (row.get("content") or "").strip()
        node = row.get("node") if isinstance(row.get("node"), dict) else {}
        node_name = node.get("name") or node.get("title") or node_fallback
        member = row.get("member") if isinstance(row.get("member"), dict) else {}
        author = member.get("username") or ""

        created = row.get("created")
        published_at = None
        if isinstance(created, (int, float)):
            published_at = datetime.fromtimestamp(created, tz=timezone.utc)

        return NewsItem(
            source=self.source_type,
            source_id=self.source_id,
            title=title,
            url=url,
            description=(content[:600] if content else title),
            comments=int(row.get("replies") or 0),
            author=author,
            published_at=published_at,
            discussion_url=url,
            raw_excerpt=content[:3000],
            extra={"node": node_name, "topic_id": topic_id},
        )
