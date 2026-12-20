"""
Hugging Face Daily Papers 数据源（榜单源）
调用官方公开 API 获取当日精选 AI/ML 论文与社区点赞排行
"""

from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource, parse_datetime_utc


class HFPapersSource(BaseSource):
    """Hugging Face Daily Papers 数据源"""

    API_URL = "https://huggingface.co/api/daily_papers"
    is_ranking_source = True

    @property
    def source_type(self) -> SourceType:
        return SourceType.HF_PAPERS

    @property
    def display_name(self) -> str:
        return "HF Daily Papers"

    def fetch(self, limit: int = 15) -> SourceResult:
        try:
            resp = self.http.get(
                self.API_URL,
                headers={"Accept": "application/json"},
                timeout=20.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, list):
                return self._create_success_result([])

            items: list[NewsItem] = []
            for entry in payload:
                item = self._parse_entry(entry)
                if item:
                    items.append(item)

            items.sort(key=lambda x: x.score or 0, reverse=True)
            for rank, item in enumerate(items[:limit], 1):
                item.rank = rank
            return self._create_success_result(items[:limit])
        except Exception as exc:
            return self._create_error_result(f"HF Daily Papers 采集失败: {exc}")

    def _parse_entry(self, entry: dict) -> Optional[NewsItem]:
        if not isinstance(entry, dict):
            return None
        paper = entry.get("paper") if isinstance(entry.get("paper"), dict) else entry
        paper_id = (paper.get("id") or "").strip()
        title = (entry.get("title") or paper.get("title") or "").strip()
        if not title or not paper_id:
            return None

        summary = (entry.get("summary") or paper.get("summary") or "").strip()
        arxiv_url = f"https://arxiv.org/abs/{paper_id}"
        hf_url = f"https://huggingface.co/papers/{paper_id}"
        upvotes = int(paper.get("upvotes") or entry.get("upvotes") or 0)
        num_comments = int(entry.get("numComments") or 0)

        authors_raw = paper.get("authors") or []
        author_names = [
            a.get("name", "").strip()
            for a in authors_raw
            if isinstance(a, dict) and a.get("name")
        ]
        author_str = ", ".join(author_names[:4]) + (" et al." if len(author_names) > 4 else "")

        published_at = parse_datetime_utc(entry.get("publishedAt") or paper.get("publishedAt"))

        return NewsItem(
            source=self.source_type,
            source_id=self.source_id,
            title=title,
            url=arxiv_url,
            description=summary[:800] if summary else title,
            score=upvotes,
            comments=num_comments,
            author=author_str,
            published_at=published_at,
            discussion_url=hf_url,
            raw_excerpt=summary[:4000],
            extra={
                "arxiv_id": paper_id,
                "hf_url": hf_url,
                "ai_keywords": paper.get("ai_keywords") or [],
                "github_repo": paper.get("githubRepo") or "",
            },
        )
