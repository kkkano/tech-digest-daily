"""
Reddit 数据源
优先级：
1. 官方 OAuth API（配置了 REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET）
2. 规则代理公开 JSON API（未配凭据时尝试）
3. 联网搜索兜底（site:reddit.com，命中 403 / 云 IP 拦截时自动切换并标记 DEGRADED）
4. 无凭据且无搜索工具时明确标记 UNCONFIGURED / FAILED
"""

from datetime import datetime, timezone
from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceStatus, SourceType
from research.search import ChainedWebSearch
from sources.base import BaseSource, parse_datetime_utc
from utils.http_client import RuleProxyHTTPClient


class RedditSource(BaseSource):
    """Reddit AI / 工程子版块数据源"""

    DEFAULT_SUBREDDITS = ("LocalLLaMA", "MachineLearning", "ClaudeAI", "artificial", "codex")
    OAUTH_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
    OAUTH_BASE = "https://oauth.reddit.com"
    PUBLIC_BASE = "https://www.reddit.com"

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        subreddits: Optional[list[str]] = None,
        http_client: Optional[RuleProxyHTTPClient] = None,
        web_search: Optional[ChainedWebSearch] = None,
    ):
        super().__init__(http_client=http_client)
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.subreddits = subreddits or list(self.DEFAULT_SUBREDDITS)
        self.web_search = web_search

    @property
    def source_type(self) -> SourceType:
        return SourceType.REDDIT

    @property
    def display_name(self) -> str:
        return "Reddit"

    def fetch(self, limit: int = 15) -> SourceResult:
        direct_error = ""

        # 通道 1：官方 OAuth API
        if self.client_id and self.client_secret:
            try:
                items = self._fetch_via_oauth(limit)
                if items:
                    return self._create_success_result(items)
            except Exception as exc:
                direct_error = f"OAuth 失败: {exc}"
        else:
            # 通道 2：规则代理直连 JSON
            try:
                items = self._fetch_via_public_json(limit)
                if items:
                    return self._create_success_result(items)
            except Exception as exc:
                direct_error = f"直连受限: {exc}"

        # 通道 3：联网搜索兜底（标记 DEGRADED）
        if self.web_search and self.web_search.search_available:
            items = self._fetch_via_search(limit)
            if items:
                return self._create_success_result(
                    items,
                    status=SourceStatus.DEGRADED,
                    via_fallback=True,
                    error_message="联网检索覆盖近 36h 社区讨论",
                )

        if not self.client_id and not self.client_secret:
            return self._create_error_result(
                f"未配置 REDDIT OAuth 凭据且直连/搜索不可用 ({direct_error or '无搜索工具'})",
                status=SourceStatus.UNCONFIGURED if not direct_error else SourceStatus.FAILED,
            )
        return self._create_error_result(direct_error or "Reddit 采集失败", status=SourceStatus.FAILED)

    def _get_oauth_token(self) -> str:
        resp = self.http.post(
            self.OAUTH_TOKEN_URL,
            headers={
                "User-Agent": "TechDigestDaily/2.0 (by /u/tech_digest_bot)",
                "Accept": "application/json",
            },
            data={"grant_type": "client_credentials"},
            timeout=15.0,
        )
        # 若使用 basic auth 通过 requests 原生发送
        if resp.status_code == 401:
            import base64
            token = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode("utf-8")).decode("ascii")
            resp = self.http.post(
                self.OAUTH_TOKEN_URL,
                headers={
                    "Authorization": f"Basic {token}",
                    "User-Agent": "TechDigestDaily/2.0 (by /u/tech_digest_bot)",
                    "Accept": "application/json",
                },
                data={"grant_type": "client_credentials"},
                timeout=15.0,
            )
        resp.raise_for_status()
        access_token = (resp.json().get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("empty_oauth_token")
        return access_token

    def _fetch_via_oauth(self, limit: int) -> list[NewsItem]:
        token = self._get_oauth_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": "TechDigestDaily/2.0 (by /u/tech_digest_bot)",
            "Accept": "application/json",
        }
        return self._fetch_subreddits(self.OAUTH_BASE, headers, limit)

    def _fetch_via_public_json(self, limit: int) -> list[NewsItem]:
        headers = {
            "User-Agent": "TechDigestDaily/2.0 (+https://github.com/kkkano/tech-digest-daily)",
            "Accept": "application/json",
        }
        return self._fetch_subreddits(self.PUBLIC_BASE, headers, limit)

    def _fetch_subreddits(self, base_url: str, headers: dict, limit: int) -> list[NewsItem]:
        items: list[NewsItem] = []
        per_sub = max(3, limit // max(1, len(self.subreddits)) + 2)
        last_status = None

        for sub in self.subreddits:
            resp = self.http.get(
                f"{base_url}/r/{sub}/hot.json",
                headers=headers,
                params={"limit": per_sub, "raw_json": 1},
                timeout=12.0,
            )
            last_status = resp.status_code
            if resp.status_code in (403, 429):
                raise RuntimeError(f"HTTP {resp.status_code}")
            if resp.status_code != 200:
                continue
            children = resp.json().get("data", {}).get("children", [])
            for child in children:
                post = child.get("data") if isinstance(child, dict) else None
                item = self._parse_post(post, sub)
                if item:
                    items.append(item)

        if not items and last_status and last_status >= 400:
            raise RuntimeError(f"HTTP {last_status}")

        items.sort(key=lambda x: ((x.score or 0) + (x.comments or 0) * 2), reverse=True)
        return items[:limit]

    def _parse_post(self, post: Optional[dict], subreddit: str) -> Optional[NewsItem]:
        if not isinstance(post, dict) or post.get("stickied"):
            return None
        title = (post.get("title") or "").strip()
        permalink = (post.get("permalink") or "").strip()
        if not title or not permalink:
            return None

        discussion_url = f"https://www.reddit.com{permalink}"
        external_url = (post.get("url_overridden_by_dest") or post.get("url") or "").strip()
        url = external_url if external_url.startswith("http") else discussion_url
        selftext = (post.get("selftext") or "").strip()

        created_utc = post.get("created_utc")
        published_at = (
            datetime.fromtimestamp(created_utc, tz=timezone.utc)
            if isinstance(created_utc, (int, float))
            else None
        )

        return NewsItem(
            source=self.source_type,
            source_id=f"reddit:{subreddit}",
            title=title,
            url=url,
            description=(selftext[:700] if selftext else title),
            score=int(post.get("score") or 0),
            comments=int(post.get("num_comments") or 0),
            author=post.get("author") or "",
            published_at=published_at,
            discussion_url=discussion_url,
            raw_excerpt=selftext[:3500],
            extra={"subreddit": subreddit, "source_label": f"Reddit r/{subreddit}"},
        )

    def _fetch_via_search(self, limit: int) -> list[NewsItem]:
        ym = datetime.now(timezone.utc).strftime("%Y-%m")
        queries = [
            f"site:reddit.com/r/LocalLLaMA model release benchmark local inference {ym}",
            f"site:reddit.com/r/ClaudeAI OR site:reddit.com/r/codex coding agent MCP {ym}",
            f"site:reddit.com/r/MachineLearning OR site:reddit.com/r/artificial AI release {ym}",
        ]
        items: list[NewsItem] = []
        seen = set()

        from datetime import timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(hours=36)

        def _collect(recent_days: int) -> None:
            for q in queries:
                if len(items) >= limit:
                    return
                resp = self.web_search.search(q, max_results=max(6, limit // 2 + 1), recent_days=recent_days)
                for src in resp.sources:
                    if "reddit.com" not in src.url.lower() or src.url in seen:
                        continue
                    pub = parse_datetime_utc(src.published_at)
                    # 丢弃搜索引擎返回的明显陈旧帖子，避免被后续窗口过滤后所剩无几
                    if pub is not None and pub < cutoff:
                        continue
                    seen.add(src.url)
                    items.append(
                        NewsItem(
                            source=self.source_type,
                            source_id=self.source_id,
                            title=src.title or src.url,
                            url=src.url,
                            description=src.snippet or src.title,
                            published_at=pub,
                            discussion_url=src.url,
                            raw_excerpt=src.snippet,
                            extra={"via_search": True, "search_provider": src.provider},
                        )
                    )
                    if len(items) >= limit:
                        return

        # 优先按近 1-2 天检索确保落在 36h 窗口内；若结果偏少再放宽一次补充
        _collect(recent_days=2)
        if len(items) < min(6, limit):
            _collect(recent_days=3)
        return items
