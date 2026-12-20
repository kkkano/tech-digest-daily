"""
Product Hunt 数据源（可选开关）
通过官方 Atom Feed 获取近期新品，统一 UTC aware 时间戳
"""

from bs4 import BeautifulSoup
from typing import Optional
import xml.etree.ElementTree as ET
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceType
from sources.base import BaseSource, parse_datetime_utc


class ProductHuntSource(BaseSource):
    """Product Hunt 数据源"""

    RSS_URL = "https://www.producthunt.com/feed"

    @property
    def source_type(self) -> SourceType:
        return SourceType.PRODUCTHUNT

    @property
    def display_name(self) -> str:
        return "Product Hunt"

    def fetch(self, limit: int = 8) -> SourceResult:
        try:
            resp = self.http.get(self.RSS_URL, timeout=20.0)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            entries = root.findall("atom:entry", ns)

            items: list[NewsItem] = []
            for rank, entry in enumerate(entries, 1):
                if len(items) >= limit:
                    break
                item = self._parse_entry(entry, ns, rank)
                if item:
                    items.append(item)
            return self._create_success_result(items)
        except Exception as exc:
            return self._create_error_result(f"Product Hunt 采集失败: {exc}")

    def _parse_entry(self, entry, ns: dict, rank: int) -> Optional[NewsItem]:
        title_elem = entry.find("atom:title", ns)
        if title_elem is None or not title_elem.text:
            return None
        title = title_elem.text.strip()

        link_elem = entry.find("atom:link", ns)
        url = (link_elem.get("href", "") if link_elem is not None else "").strip()
        if not url:
            return None

        published_elem = entry.find("atom:published", ns)
        published_at = parse_datetime_utc(published_elem.text if published_elem is not None else None)

        content_elem = entry.find("atom:content", ns)
        description = title
        if content_elem is not None and content_elem.text:
            soup = BeautifulSoup(content_elem.text, "lxml")
            first_p = soup.find("p")
            if first_p:
                text = first_p.get_text(" ", strip=True)
                if text:
                    description = text

        author_elem = entry.find("atom:author/atom:name", ns)
        author = author_elem.text.strip() if author_elem is not None and author_elem.text else ""

        return NewsItem(
            source=self.source_type,
            source_id=self.source_id,
            title=title,
            url=url,
            description=description,
            author=author,
            rank=rank,
            published_at=published_at,
        )
