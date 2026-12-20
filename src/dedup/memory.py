"""
内存去重器
支持规范化 URL（去追踪参数/统一协议/去尾斜杠）、GitHub owner/repo 与 arXiv ID 精确跨源去重及标题去重
"""

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem


TRACKING_QUERY_PREFIXES = ("utm_", "mc_", "fbclid", "gclid", "ref", "ref_src", "ref_url", "si", "spm", "source")
TITLE_PREFIXES = ("show hn:", "ask hn:", "tell hn:", "launch hn:", "[p]", "[d]", "[r]", "[n]")


def normalize_url(url: str) -> str:
    """规范化 URL 用于精确去重"""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        path = re.sub(r"/{2,}", "/", parsed.path).rstrip("/")
        filtered_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if not any(k.lower().startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES)
        ]
        filtered_qs.sort()
        query = urlencode(filtered_qs)
        return urlunparse((scheme, netloc, path, "", query, ""))
    except Exception:
        return raw.lower().rstrip("/")


def extract_entity_key(url: str) -> str:
    """从 URL 提取跨源唯一实体键（GitHub 仓库 / arXiv 论文）"""
    raw = (url or "").strip()
    if not raw:
        return ""
    gh_match = re.match(r"https?://(?:www\.)?github\.com/([^/]+)/([^/#?]+)", raw, flags=re.IGNORECASE)
    if gh_match:
        owner = gh_match.group(1).lower()
        repo = gh_match.group(2).lower().removesuffix(".git")
        if owner not in ("topics", "trending", "features", "orgs", "settings", "explore"):
            return f"github:{owner}/{repo}"

    arxiv_match = re.search(
        r"(?:arxiv\.org/(?:abs|pdf|html)/|huggingface\.co/papers/)(\d{4}\.\d{4,5})",
        raw,
        flags=re.IGNORECASE,
    )
    if arxiv_match:
        return f"arxiv:{arxiv_match.group(1)}"

    return ""


def normalize_title(title: str) -> str:
    """标题标准化"""
    if not title:
        return ""
    text = title.lower().strip()
    for prefix in TITLE_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    text = re.sub(r"[^\w\u4e00-\u9fff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class MemoryDedup:
    """同一轮采集内的内存去重器"""

    def __init__(self):
        self._seen_ids: set[str] = set()
        self._seen_urls: set[str] = set()
        self._seen_entities: set[str] = set()
        self._seen_titles: set[str] = set()

    def is_duplicate(self, item: NewsItem) -> bool:
        if item.unique_id in self._seen_ids:
            return True

        norm_url = normalize_url(item.url)
        item.canonical_url = norm_url or item.url
        if norm_url and norm_url in self._seen_urls:
            return True

        entity_key = extract_entity_key(item.url)
        if entity_key and entity_key in self._seen_entities:
            return True

        norm_title = normalize_title(item.title)
        if norm_title and len(norm_title) >= 12 and norm_title in self._seen_titles:
            return True

        return False

    def mark_seen(self, item: NewsItem) -> None:
        self._seen_ids.add(item.unique_id)
        norm_url = normalize_url(item.url)
        if norm_url:
            item.canonical_url = norm_url
            self._seen_urls.add(norm_url)
        entity_key = extract_entity_key(item.url)
        if entity_key:
            self._seen_entities.add(entity_key)
        norm_title = normalize_title(item.title)
        if norm_title and len(norm_title) >= 12:
            self._seen_titles.add(norm_title)

    def filter_duplicates(self, items: list[NewsItem]) -> list[NewsItem]:
        unique_items: list[NewsItem] = []
        for item in items:
            if not self.is_duplicate(item):
                self.mark_seen(item)
                unique_items.append(item)
        return unique_items

    def reset(self) -> None:
        self._seen_ids.clear()
        self._seen_urls.clear()
        self._seen_entities.clear()
        self._seen_titles.clear()

    @property
    def seen_count(self) -> int:
        return len(self._seen_ids)
