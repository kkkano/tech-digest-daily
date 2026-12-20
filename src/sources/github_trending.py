"""
GitHub Trending 数据源（榜单源）
采集 GitHub 每日热门开源项目，移除采集期外部机器翻译以避免限流和慢启动
"""

from bs4 import BeautifulSoup
from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource


class GitHubTrendingSource(BaseSource):
    """GitHub Trending 数据源"""

    BASE_URL = "https://github.com/trending"
    is_ranking_source = True

    @property
    def source_type(self) -> SourceType:
        return SourceType.GITHUB

    @property
    def display_name(self) -> str:
        return "GitHub Trending"

    def fetch(self, limit: int = 18, language: str = "", since: str = "daily") -> SourceResult:
        try:
            url = self._build_url(language, since)
            html = self._fetch_page(url)
            items = self._parse_items(html, limit)
            return self._create_success_result(items)
        except Exception as exc:
            return self._create_error_result(f"GitHub Trending 采集失败: {exc}")

    def _build_url(self, language: str, since: str) -> str:
        url = self.BASE_URL
        if language:
            url = f"{url}/{language}"
        return f"{url}?since={since}"

    def _fetch_page(self, url: str) -> str:
        resp = self.http.get(
            url,
            headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
            timeout=25.0,
        )
        resp.raise_for_status()
        return resp.text

    def _parse_items(self, html: str, limit: int) -> list[NewsItem]:
        soup = BeautifulSoup(html, "lxml")
        items: list[NewsItem] = []

        for rank, article in enumerate(soup.select("article.Box-row")[:limit], 1):
            try:
                item = self._parse_article(article, rank)
                if item:
                    items.append(item)
            except Exception:
                continue
        return items

    def _parse_article(self, article, rank: int) -> Optional[NewsItem]:
        name_elem = article.select_one("h2 a")
        if not name_elem:
            return None

        repo_path = (name_elem.get("href") or "").strip("/")
        if not repo_path or "/" not in repo_path:
            return None

        name = repo_path.replace("/", " / ").strip()
        url = f"https://github.com/{repo_path}"

        desc_elem = article.select_one("p.col-9") or article.select_one("p")
        description = desc_elem.get_text(" ", strip=True) if desc_elem else ""

        lang_elem = article.select_one("[itemprop='programmingLanguage']")
        language = lang_elem.get_text(strip=True) if lang_elem else ""

        stars_elem = article.select_one("a[href$='/stargazers']")
        stars = stars_elem.get_text(strip=True).replace(",", "") if stars_elem else "0"

        forks_elem = article.select_one("a[href$='/forks']")
        forks = forks_elem.get_text(strip=True).replace(",", "") if forks_elem else "0"

        today_elem = article.select_one("span.d-inline-block.float-sm-right")
        stars_today = ""
        if today_elem:
            today_text = today_elem.get_text(" ", strip=True)
            stars_today = (
                today_text.replace("stars today", "")
                .replace("stars this week", "")
                .replace("stars this month", "")
                .strip()
            )

        return NewsItem(
            source=self.source_type,
            source_id=self.source_id,
            title=name,
            url=url,
            description=description,
            score=self._parse_int(stars),
            rank=rank,
            extra={
                "repo": repo_path,
                "language": language,
                "stars": stars,
                "forks": forks,
                "stars_today": stars_today,
            },
        )

    @staticmethod
    def _parse_int(num_str: str) -> int:
        try:
            clean = num_str.replace(",", "").strip().lower()
            if clean.endswith("k"):
                return int(float(clean[:-1]) * 1000)
            return int(float(clean))
        except Exception:
            return 0
