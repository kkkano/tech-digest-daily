"""
X (Twitter) 数据源
优先级：
1. 配置 X_BEARER_TOKEN 时调用官方 v2 Recent Search API
2. 未配 Token 且启用搜索兜底（ENABLE_X_SEARCH_FALLBACK=true）且存在可用搜索服务时，
   通过联网搜索抓取精选 AI 厂商/研究员近期动态并标记 DEGRADED
3. 否则明确标记 UNCONFIGURED
"""

from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceStatus, SourceType
from research.search import ChainedWebSearch
from sources.base import BaseSource, parse_datetime_utc
from utils.http_client import RuleProxyHTTPClient


class XSource(BaseSource):
    """X (Twitter) AI 社区动态数据源"""

    RECENT_SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
    DEFAULT_API_QUERY = (
        "(from:OpenAI OR from:AnthropicAI OR from:GoogleDeepMind OR from:karpathy "
        "OR from:simonw OR from:sama OR from:DrJimFan OR from:cursor_ai) -is:retweet lang:en"
    )

    def __init__(
        self,
        bearer_token: str = "",
        enable_search_fallback: bool = True,
        http_client: Optional[RuleProxyHTTPClient] = None,
        web_search: Optional[ChainedWebSearch] = None,
    ):
        super().__init__(http_client=http_client)
        self.bearer_token = (bearer_token or "").strip()
        self.enable_search_fallback = enable_search_fallback
        self.web_search = web_search

    @property
    def source_type(self) -> SourceType:
        return SourceType.X

    @property
    def display_name(self) -> str:
        return "X (Twitter)"

    def fetch(self, limit: int = 12) -> SourceResult:
        api_error = ""

        # 通道 1：官方 Recent Search API
        if self.bearer_token:
            try:
                items = self._fetch_official_api(limit)
                return self._create_success_result(items)
            except Exception as exc:
                api_error = f"X API 失败: {exc}"

        # 通道 2：联网搜索兜底（标记 DEGRADED）
        if self.enable_search_fallback and self.web_search and self.web_search.search_available:
            items = self._fetch_via_search(limit)
            if items:
                return self._create_success_result(
                    items,
                    status=SourceStatus.DEGRADED,
                    via_fallback=True,
                    error_message="联网检索覆盖精选 AI 动态",
                )

        if not self.bearer_token:
            return self._create_error_result(
                "未配置 X_BEARER_TOKEN（且未启用或无可用联网搜索兜底）",
                status=SourceStatus.UNCONFIGURED,
            )
        return self._create_error_result(api_error or "X 采集失败", status=SourceStatus.FAILED)

    def _fetch_official_api(self, limit: int) -> list[NewsItem]:
        resp = self.http.get(
            self.RECENT_SEARCH_URL,
            headers={
                "Authorization": f"Bearer {self.bearer_token}",
                "Accept": "application/json",
            },
            params={
                "query": self.DEFAULT_API_QUERY,
                "max_results": min(max(limit, 10), 50),
                "tweet.fields": "created_at,public_metrics,author_id",
                "expansions": "author_id",
                "user.fields": "username,name",
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        users = {
            u["id"]: u
            for u in payload.get("includes", {}).get("users", [])
            if isinstance(u, dict) and u.get("id")
        }

        items: list[NewsItem] = []
        for tweet in payload.get("data", []):
            tid = tweet.get("id")
            text = (tweet.get("text") or "").strip()
            if not tid or not text:
                continue
            author_obj = users.get(tweet.get("author_id"), {})
            username = author_obj.get("username") or "i"
            author_name = author_obj.get("name") or username
            url = f"https://x.com/{username}/status/{tid}"
            metrics = tweet.get("public_metrics") or {}
            score = int(metrics.get("like_count") or 0) + int(metrics.get("retweet_count") or 0) * 2
            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=self.source_id,
                    title=f"@{username}: {text[:120]}",
                    url=url,
                    description=text,
                    score=score,
                    comments=int(metrics.get("reply_count") or 0),
                    author=f"{author_name} (@{username})",
                    published_at=parse_datetime_utc(tweet.get("created_at")),
                    discussion_url=url,
                    raw_excerpt=text,
                )
            )
        items.sort(key=lambda x: x.score or 0, reverse=True)
        return items[:limit]

    def _fetch_via_search(self, limit: int) -> list[NewsItem]:
        from datetime import datetime, timezone
        ym = datetime.now(timezone.utc).strftime("%Y-%m")
        queries = [
            f"site:x.com (OpenAI OR AnthropicAI OR GoogleDeepMind OR karpathy OR simonw) AI agent release {ym}",
            f"site:x.com (Claude Code OR Codex OR Cursor OR MCP OR coding agent) engineering {ym}",
        ]
        items: list[NewsItem] = []
        seen = set()
        for q in queries:
            resp = self.web_search.search(q, max_results=max(5, limit // 2 + 2), recent_days=2)
            for src in resp.sources:
                lower_url = src.url.lower()
                if ("x.com/" not in lower_url and "twitter.com/" not in lower_url) or src.url in seen:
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
                    return items
        return items
