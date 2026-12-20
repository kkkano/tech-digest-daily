"""
深度信息获取器（升级兼容层）
复用 research.content_fetcher 提供 GitHub / arXiv / 网页通用原文抓取
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
import os

from models import NewsItem, SourceResult, SourceType
from research.content_fetcher import ContentFetcher
from utils.http_client import RuleProxyHTTPClient


class DepthFetcher:
    """深度信息获取器（保持与旧接口兼容）"""

    def __init__(
        self,
        github_token: Optional[str] = None,
        http_client: Optional[RuleProxyHTTPClient] = None,
    ):
        self.github_token = github_token or os.environ.get("GITHUB_TOKEN", "")
        self.fetcher = ContentFetcher(http_client=http_client, github_token=self.github_token)

    def enrich_github_item(self, item: NewsItem) -> None:
        excerpt = self.fetcher.fetch_github_evidence(item.url, item=item)
        if excerpt and len(excerpt) > len(item.raw_excerpt):
            item.raw_excerpt = excerpt

    def enrich_item(self, item: NewsItem) -> None:
        if item.source == SourceType.GITHUB:
            self.enrich_github_item(item)
            return
        excerpt = self.fetcher.fetch_url_excerpt(item.url, item=item)
        if excerpt and len(excerpt) > len(item.raw_excerpt):
            item.raw_excerpt = excerpt

    def enrich_items_batch(self, items: list[NewsItem], source_type: SourceType, max_items: int = 8) -> None:
        if not items:
            return
        targets = items[:max_items]
        with ThreadPoolExecutor(max_workers=min(4, len(targets))) as executor:
            futures = [executor.submit(self.enrich_item, item) for item in targets]
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception:
                    continue


def enrich_results(
    results: list[SourceResult],
    github_token: Optional[str] = None,
    http_client: Optional[RuleProxyHTTPClient] = None,
) -> None:
    """为 GitHub 与论文类条目补充基础深度上下文"""
    fetcher = DepthFetcher(github_token=github_token, http_client=http_client)
    for result in results:
        if result.success and result.items and result.source in (SourceType.GITHUB, SourceType.HF_PAPERS):
            fetcher.enrich_items_batch(result.items, result.source, max_items=6)
