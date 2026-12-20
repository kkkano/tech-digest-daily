"""
Hacker News 数据源
使用官方 Firebase API 获取热门故事，补齐 UTC published_at 与 HN 讨论链接
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource


class HackerNewsSource(BaseSource):
    """Hacker News 数据源"""

    BASE_URL = "https://hacker-news.firebaseio.com/v0"

    @property
    def source_type(self) -> SourceType:
        return SourceType.HACKERNEWS

    @property
    def display_name(self) -> str:
        return "Hacker News"

    def fetch(self, limit: int = 20) -> SourceResult:
        try:
            story_ids = self._get_top_story_ids(min(limit * 3, 90))
            items = self._fetch_stories(story_ids, limit)
            return self._create_success_result(items)
        except Exception as exc:
            return self._create_error_result(f"Hacker News 采集失败: {exc}")

    def _get_top_story_ids(self, limit: int) -> list[int]:
        resp = self.http.get(f"{self.BASE_URL}/topstories.json", timeout=12.0)
        resp.raise_for_status()
        data = resp.json()
        return data[:limit] if isinstance(data, list) else []

    def _fetch_stories(self, story_ids: list[int], limit: int) -> list[NewsItem]:
        items: list[NewsItem] = []
        if not story_ids:
            return items

        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(self._fetch_story, sid) for sid in story_ids]
            for future in as_completed(futures):
                try:
                    item = future.result()
                    if item:
                        items.append(item)
                except Exception:
                    continue

        items.sort(key=lambda x: ((x.score or 0) + (x.comments or 0) * 0.5), reverse=True)
        for rank, item in enumerate(items[:limit], 1):
            item.rank = rank
        return items[:limit]

    def _fetch_story(self, story_id: int) -> Optional[NewsItem]:
        try:
            resp = self.http.get(f"{self.BASE_URL}/item/{story_id}.json", timeout=10.0)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return None
            if data.get("type") != "story" or data.get("dead") or data.get("deleted"):
                return None

            title = (data.get("title") or "").strip()
            if not title:
                return None

            hn_url = f"https://news.ycombinator.com/item?id={story_id}"
            story_url = (data.get("url") or "").strip() or hn_url
            published_at = None
            raw_time = data.get("time")
            if isinstance(raw_time, (int, float)):
                published_at = datetime.fromtimestamp(raw_time, tz=timezone.utc)

            raw_text = (data.get("text") or "").strip()
            description = raw_text[:500] if raw_text else title

            return NewsItem(
                source=self.source_type,
                source_id=self.source_id,
                title=title,
                url=story_url,
                description=description,
                score=int(data.get("score") or 0),
                comments=int(data.get("descendants") or 0),
                author=data.get("by") or "",
                published_at=published_at,
                discussion_url=hn_url,
                extra={
                    "hn_id": story_id,
                    "hn_url": hn_url,
                },
            )
        except Exception:
            return None
