"""
可配置 AI 厂商博客与垂直媒体 RSS/Atom 数据源
读取 config/feeds.json 并发拉取；支持标准 RSS/Atom 及 Anthropic 官网文章列表页解析
单个订阅源失败仅记录在 sub_statuses，不拖垮其余订阅
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin
import calendar
import json
import os
import re
import sys

from bs4 import BeautifulSoup
import feedparser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceStatus, SourceType
from sources.base import BaseSource, parse_datetime_utc
from utils.http_client import RuleProxyHTTPClient


def _entry_published_utc(entry) -> Optional[datetime]:
    for attr in ("published_parsed", "updated_parsed"):
        ts = entry.get(attr)
        if ts:
            try:
                return datetime.fromtimestamp(calendar.timegm(ts), tz=timezone.utc)
            except Exception:
                continue
    for attr in ("published", "updated"):
        raw = entry.get(attr)
        if raw:
            dt = parse_datetime_utc(str(raw))
            if dt:
                return dt
    return None


def _clean_html_summary(raw_html: str, max_len: int = 800) -> str:
    if not raw_html:
        return ""
    if "<" in raw_html and ">" in raw_html:
        text = BeautifulSoup(raw_html, "lxml").get_text(" ", strip=True)
    else:
        text = raw_html
    return re.sub(r"\s+", " ", text).strip()[:max_len]


class RSSFeedsSource(BaseSource):
    """可配置多 RSS/博客聚合源"""

    def __init__(
        self,
        feeds_config_path: Optional[Path] = None,
        http_client: Optional[RuleProxyHTTPClient] = None,
    ):
        super().__init__(http_client=http_client)
        self.feeds_config_path = feeds_config_path or (
            Path(__file__).resolve().parent.parent.parent / "config" / "feeds.json"
        )

    @property
    def source_type(self) -> SourceType:
        return SourceType.RSS

    @property
    def display_name(self) -> str:
        return "AI 博客与媒体"

    def load_feeds(self) -> list[dict]:
        if not self.feeds_config_path.exists():
            return []
        data = json.loads(self.feeds_config_path.read_text(encoding="utf-8"))
        feeds = data.get("feeds", []) if isinstance(data, dict) else []
        return [f for f in feeds if isinstance(f, dict) and f.get("enabled", True)]

    def fetch(self, limit: int = 35) -> SourceResult:
        try:
            feeds = self.load_feeds()
        except Exception as exc:
            return self._create_error_result(f"读取 feeds.json 失败: {exc}")

        if not feeds:
            return self._create_error_result("config/feeds.json 未配置任何启用订阅", status=SourceStatus.UNCONFIGURED)

        all_items: list[NewsItem] = []
        sub_statuses: list[dict] = []

        with ThreadPoolExecutor(max_workers=min(6, len(feeds))) as executor:
            future_map = {executor.submit(self._fetch_single_feed, feed): feed for feed in feeds}
            for future in as_completed(future_map):
                feed = future_map[future]
                fid = feed.get("id", feed.get("name", "unknown"))
                fname = feed.get("name", fid)
                try:
                    items = future.result()
                    all_items.extend(items)
                    sub_statuses.append({
                        "id": fid,
                        "name": fname,
                        "status": "ok" if items else "empty",
                        "count": len(items),
                    })
                except Exception as exc:
                    sub_statuses.append({
                        "id": fid,
                        "name": fname,
                        "status": "failed",
                        "count": 0,
                        "error": str(exc)[:120],
                    })

        # 按发布时间倒序（无时间置后）
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        all_items.sort(key=lambda it: it.published_at or epoch, reverse=True)

        ok_feeds = sum(1 for s in sub_statuses if s["status"] in ("ok", "empty"))
        failed_feeds = sum(1 for s in sub_statuses if s["status"] == "failed")
        if ok_feeds == 0 and failed_feeds > 0:
            return self._create_error_result(
                f"全部 {failed_feeds} 个 RSS 订阅抓取失败",
                sub_statuses=sub_statuses,
            )

        status = SourceStatus.OK if all_items else SourceStatus.EMPTY
        if failed_feeds > 0 and all_items:
            status = SourceStatus.DEGRADED

        return self._create_success_result(
            all_items[:limit],
            status=status,
            via_fallback=(failed_feeds > 0),
            error_message=f"{failed_feeds}/{len(feeds)} 个子源失败" if failed_feeds > 0 else None,
            sub_statuses=sub_statuses,
        )

    def _fetch_single_feed(self, feed: dict) -> list[NewsItem]:
        feed_type = (feed.get("type") or "rss").strip().lower()
        url = (feed.get("url") or "").strip()
        if not url:
            return []
        max_items = int(feed.get("max_items") or 5)

        if feed_type == "anthropic_html":
            return self._fetch_anthropic_html(feed, max_items)
        return self._fetch_rss_feed(feed, max_items)

    def _fetch_rss_feed(self, feed: dict, max_items: int) -> list[NewsItem]:
        resp = self.http.get(feed["url"], timeout=18.0)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        entries = parsed.entries or []

        items: list[NewsItem] = []
        feed_id = feed.get("id", "rss")
        feed_name = feed.get("name", feed_id)
        category = feed.get("category", "media")

        for entry in entries[:max_items]:
            title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue

            raw_summary = entry.get("summary") or entry.get("description") or ""
            if not raw_summary and entry.get("content"):
                first_c = entry["content"][0]
                if isinstance(first_c, dict):
                    raw_summary = first_c.get("value") or ""

            summary = _clean_html_summary(raw_summary, max_len=900) or title
            published_at = _entry_published_utc(entry)
            author = (entry.get("author") or "").strip()

            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=f"rss:{feed_id}",
                    title=title,
                    url=link,
                    description=summary,
                    author=author,
                    published_at=published_at,
                    raw_excerpt=_clean_html_summary(raw_summary, max_len=3500),
                    extra={
                        "feed_id": feed_id,
                        "feed_name": feed_name,
                        "category": category,
                    },
                )
            )
        return items

    def _fetch_anthropic_html(self, feed: dict, max_items: int) -> list[NewsItem]:
        """解析 Anthropic News / Engineering 列表页的文章卡片"""
        base_url = feed["url"]
        resp = self.http.get(base_url, timeout=18.0)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")

        feed_id = feed.get("id", "anthropic")
        feed_name = feed.get("name", "Anthropic")
        category = feed.get("category", "official")
        if "/engineering" in base_url:
            allowed_prefixes = ("/engineering/", "/research/")
        else:
            allowed_prefixes = ("/news/",)

        items: list[NewsItem] = []
        seen_urls = set()

        for anchor in soup.find_all("a", href=True):
            href = (anchor.get("href") or "").strip()
            if not any(prefix in href for prefix in allowed_prefixes):
                continue
            if href.rstrip("/") in ("/news", "/engineering", "/research"):
                continue
            full_url = urljoin(base_url, href.split("?")[0].split("#")[0])
            if full_url in seen_urls:
                continue

            heading = anchor.find(["h1", "h2", "h3", "h4"])
            raw_title = heading.get_text(" ", strip=True) if heading else anchor.get_text(" ", strip=True)
            title = re.sub(r"\s+", " ", raw_title).strip()
            if len(title) < 8 or len(title) > 220:
                continue

            # 尝试提取卡片内日期（例如 Dec 18, 2026 / 2026-12-18）
            card_text = anchor.get_text(" ", strip=True)
            published_at = self._extract_date_from_text(card_text)

            seen_urls.add(full_url)
            items.append(
                NewsItem(
                    source=self.source_type,
                    source_id=f"rss:{feed_id}",
                    title=title,
                    url=full_url,
                    description=card_text[:400] if card_text else title,
                    published_at=published_at,
                    extra={
                        "feed_id": feed_id,
                        "feed_name": feed_name,
                        "category": category,
                    },
                )
            )
            if len(items) >= max_items:
                break
        return items

    @staticmethod
    def _extract_date_from_text(text: str) -> Optional[datetime]:
        if not text:
            return None
        iso_match = re.search(r"\b(202\d-\d{2}-\d{2})\b", text)
        if iso_match:
            return parse_datetime_utc(iso_match.group(1) + "T12:00:00Z")
        en_match = re.search(
            r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+202\d\b",
            text,
        )
        if en_match:
            for fmt in ("%b %d, %Y", "%B %d, %Y"):
                try:
                    dt = datetime.strptime(en_match.group(0), fmt)
                    return dt.replace(hour=12, tzinfo=timezone.utc)
                except ValueError:
                    continue
        return None
