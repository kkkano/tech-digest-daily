"""
Dev.to 数据源（可选开关）
使用 Dev.to 公开 API 获取近期热门工程与 AI 文章，统一 UTC aware 时间戳
"""

from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource, parse_datetime_utc


class DevToSource(BaseSource):
    """Dev.to 数据源"""

    BASE_URL = "https://dev.to/api/articles"

    @property
    def source_type(self) -> SourceType:
        return SourceType.DEVTO

    @property
    def display_name(self) -> str:
        return "Dev.to"

    def fetch(self, limit: int = 10, top: int = 2) -> SourceResult:
        try:
            resp = self.http.get(
                self.BASE_URL,
                params={"per_page": limit, "top": top},
                headers={"Accept": "application/json"},
                timeout=15.0,
            )
            resp.raise_for_status()
            articles = resp.json()
            if not isinstance(articles, list):
                return self._create_success_result([])

            items: list[NewsItem] = []
            for rank, article in enumerate(articles, 1):
                item = self._parse_article(article, rank)
                if item:
                    items.append(item)
            return self._create_success_result(items)
        except Exception as exc:
            return self._create_error_result(f"Dev.to 采集失败: {exc}")

    def _parse_article(self, article: dict, rank: int) -> Optional[NewsItem]:
        if not isinstance(article, dict):
            return None
        title = (article.get("title") or "").strip()
        url = (article.get("url") or "").strip()
        if not title or not url:
            return None

        description = (article.get("description") or "").strip() or title
        user = article.get("user") or {}
        author = user.get("name") or user.get("username") or ""
        published_at = parse_datetime_utc(article.get("published_at"))

        return NewsItem(
            source=self.source_type,
            source_id=self.source_id,
            title=title,
            url=url,
            description=description,
            score=int(article.get("positive_reactions_count") or 0),
            comments=int(article.get("comments_count") or 0),
            author=author,
            rank=rank,
            published_at=published_at,
            extra={
                "tags": article.get("tag_list") or [],
                "reading_time": article.get("reading_time_minutes", 0),
            },
        )
