"""
多源原文提取与 EvidencePack 组装器
支持 GitHub 仓库（README/Release/语言/近期提交）、arXiv/HF 论文与通用技术文章正文清洗
每条证据控制在 3,000-8,000 字符有效文本，用于事实核验与深度写作
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
from urllib.parse import urlparse
import base64
import re

from bs4 import BeautifulSoup

from models import EventCluster, EvidencePack, EvidenceSource, NewsItem
from research.search import SearchSource
from utils.http_client import RuleProxyHTTPClient


MIN_EXCERPT_CHARS = 80
MAX_EXCERPT_CHARS = 6500
GITHUB_README_LIMIT = 6000

NOISE_TAGS = (
    "script", "style", "noscript", "svg", "iframe", "canvas",
    "nav", "header", "footer", "aside", "form", "button",
)


def clean_markdown(text: str) -> str:
    """清理 Markdown 噪声并保留结构化语义文本"""
    if not text:
        return ""
    text = re.sub(r"```[\s\S]*?```", " [代码示例略] ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_~`]+", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def extract_readable_text(html: str, max_chars: int = MAX_EXCERPT_CHARS) -> str:
    """清洗 HTML 并提取主正文文本"""
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(NOISE_TAGS):
        tag.decompose()

    # 优先选择主内容容器
    container = (
        soup.find("article")
        or soup.find("main")
        or soup.find(attrs={"role": "main"})
        or soup.body
        or soup
    )

    blocks: list[str] = []
    for node in container.find_all(["h1", "h2", "h3", "p", "li", "blockquote", "pre"]):
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if len(text) < 20:
            continue
        if blocks and blocks[-1] == text:
            continue
        blocks.append(text)
        if sum(len(b) for b in blocks) >= max_chars + 600:
            break

    if not blocks:
        raw = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
        return raw[:max_chars]

    joined = "\n".join(blocks)
    return joined[:max_chars].strip()


class ContentFetcher:
    """原文与技术证据抓取器"""

    GITHUB_API = "https://api.github.com"

    def __init__(
        self,
        http_client: Optional[RuleProxyHTTPClient] = None,
        github_token: str = "",
        timeout: float = 12.0,
    ):
        self.http = http_client or RuleProxyHTTPClient()
        self.github_token = (github_token or "").strip()
        self.timeout = timeout
        self._url_cache: dict[str, str] = {}

    def _github_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "TechDigestDaily/2.0",
        }
        if self.github_token:
            headers["Authorization"] = f"Bearer {self.github_token}"
        return headers

    def fetch_github_evidence(self, repo_url: str, item: Optional[NewsItem] = None) -> str:
        """抓取 GitHub 仓库 README、最新 Release、语言栈与近 5 条提交"""
        match = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", repo_url.strip())
        if not match:
            return ""
        owner, repo = match.group(1), match.group(2).removesuffix(".git")
        headers = self._github_headers()

        parts: list[str] = []
        # 1. README
        try:
            resp = self.http.get(
                f"{self.GITHUB_API}/repos/{owner}/{repo}/readme",
                headers=headers,
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                encoded = resp.json().get("content", "")
                if encoded:
                    readme = base64.b64decode(encoded).decode("utf-8", errors="ignore")
                    cleaned = clean_markdown(readme)[:GITHUB_README_LIMIT]
                    if len(cleaned) >= MIN_EXCERPT_CHARS:
                        parts.append(f"[README]\n{cleaned}")
                        if item is not None:
                            item.readme_summary = cleaned[:1500]
        except Exception:
            pass

        # 2. 最新 Release Notes
        try:
            resp = self.http.get(
                f"{self.GITHUB_API}/repos/{owner}/{repo}/releases/latest",
                headers=headers,
                timeout=min(self.timeout, 8.0),
            )
            if resp.status_code == 200:
                rel = resp.json()
                tag = rel.get("tag_name") or ""
                pub = (rel.get("published_at") or "")[:10]
                body = clean_markdown(rel.get("body") or "")[:1500]
                if tag or body:
                    parts.append(f"[Latest Release {tag} ({pub})]\n{body}")
        except Exception:
            pass

        # 3. 语言栈
        try:
            resp = self.http.get(
                f"{self.GITHUB_API}/repos/{owner}/{repo}/languages",
                headers=headers,
                timeout=min(self.timeout, 6.0),
            )
            if resp.status_code == 200:
                langs = sorted(resp.json().items(), key=lambda kv: -kv[1])
                top_langs = [lang for lang, _ in langs[:6]]
                if top_langs:
                    parts.append(f"[Languages] {', '.join(top_langs)}")
                    if item is not None:
                        item.tech_stack = top_langs
        except Exception:
            pass

        # 4. 近 5 条提交
        try:
            resp = self.http.get(
                f"{self.GITHUB_API}/repos/{owner}/{repo}/commits",
                headers=headers,
                params={"per_page": 5},
                timeout=min(self.timeout, 6.0),
            )
            if resp.status_code == 200:
                commits = resp.json()
                if isinstance(commits, list) and commits:
                    latest_date = (commits[0].get("commit", {}).get("committer", {}).get("date") or "")[:10]
                    msgs = [
                        (c.get("commit", {}).get("message") or "").splitlines()[0][:80]
                        for c in commits[:5]
                        if (c.get("commit", {}).get("message") or "").strip()
                    ]
                    if msgs:
                        summary = f"最近更新 {latest_date} | " + " / ".join(msgs)
                        parts.append(f"[Recent Commits] {summary}")
                        if item is not None:
                            item.recent_activity = summary
        except Exception:
            pass

        return "\n\n".join(parts)[:MAX_EXCERPT_CHARS]

    def fetch_arxiv_evidence(self, url: str) -> str:
        """抓取 arXiv / HF 论文的摘要与简介页文本"""
        arxiv_match = re.search(r"(\d{4}\.\d{4,5})", url)
        target_url = f"https://arxiv.org/abs/{arxiv_match.group(1)}" if arxiv_match else url
        try:
            resp = self.http.get(target_url, timeout=self.timeout)
            if resp.status_code != 200:
                return ""
            soup = BeautifulSoup(resp.text, "lxml")
            title_el = soup.select_one("h1.title")
            abs_el = soup.select_one("blockquote.abstract")
            authors_el = soup.select_one("div.authors")
            date_el = soup.select_one("div.dateline")
            parts = []
            if title_el:
                parts.append("Title: " + title_el.get_text(" ", strip=True).replace("Title:", "").strip())
            if authors_el:
                parts.append("Authors: " + authors_el.get_text(" ", strip=True).replace("Authors:", "").strip()[:400])
            if date_el:
                parts.append("Date: " + date_el.get_text(" ", strip=True))
            if abs_el:
                parts.append("Abstract: " + abs_el.get_text(" ", strip=True).replace("Abstract:", "").strip())
            if parts:
                return "\n".join(parts)[:MAX_EXCERPT_CHARS]
            return extract_readable_text(resp.text, max_chars=MAX_EXCERPT_CHARS)
        except Exception:
            return ""

    def fetch_url_excerpt(self, url: str, item: Optional[NewsItem] = None) -> str:
        """按 URL 类型分发抓取干净原文，带内存缓存"""
        clean_url = (url or "").strip()
        if not clean_url:
            return ""
        if clean_url in self._url_cache:
            return self._url_cache[clean_url]

        host = (urlparse(clean_url).hostname or "").lower()
        excerpt = ""
        if host == "github.com" and re.match(r"https?://github\.com/[^/]+/[^/#?]+/?$", clean_url):
            excerpt = self.fetch_github_evidence(clean_url, item=item)
        elif "arxiv.org" in host or ("huggingface.co" in host and "/papers/" in clean_url):
            excerpt = self.fetch_arxiv_evidence(clean_url)
        else:
            try:
                resp = self.http.get(clean_url, timeout=self.timeout)
                if resp.status_code == 200:
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "html" in ctype or "xml" in ctype or not ctype:
                        excerpt = extract_readable_text(resp.text, max_chars=MAX_EXCERPT_CHARS)
                    elif "text/plain" in ctype or "markdown" in ctype:
                        excerpt = clean_markdown(resp.text)[:MAX_EXCERPT_CHARS]
            except Exception:
                excerpt = ""

        self._url_cache[clean_url] = excerpt
        return excerpt

    def build_evidence_pack(
        self,
        cluster: EventCluster,
        extra_search_sources: Optional[list[SearchSource]] = None,
        fetch_extra_pages: int = 2,
    ) -> EvidencePack:
        """为单个重点事件簇组装 EvidencePack（含原文证据与 URL 白名单）"""
        pack = EvidencePack(cluster_id=cluster.cluster_id)

        # 1. 注册主条目与全部关联条目（全部 URL 进入白名单）
        items = cluster.all_items()
        for idx, item in enumerate(items):
            origin = "primary" if idx == 0 else "related"
            base_excerpt = item.raw_excerpt or item.readme_summary or item.description or item.title
            pack.add_source(
                EvidenceSource(
                    title=item.title,
                    url=item.url,
                    source_name=item.source_display,
                    author=item.author or "",
                    published_at=item.published_at.isoformat() if item.published_at else None,
                    excerpt=base_excerpt[:MAX_EXCERPT_CHARS],
                    origin=origin,
                )
            )
            if item.discussion_url:
                pack.allowed_urls.add(item.discussion_url)
            if item.canonical_url:
                pack.allowed_urls.add(item.canonical_url)

        # 2. 抓取主链接与最多 1 个关联链接的完整原文
        targets: list[tuple[str, Optional[NewsItem], str, str]] = []
        seen_urls = set()
        for item in items[:2]:
            if item.url and item.url not in seen_urls:
                seen_urls.add(item.url)
                targets.append((item.url, item, item.title, item.source_display))

        # 3. 合并搜索补充来源
        if extra_search_sources:
            fetched_extra = 0
            for src in extra_search_sources:
                pack.add_source(
                    EvidenceSource(
                        title=src.title or src.url,
                        url=src.url,
                        source_name=src.provider or "web_search",
                        published_at=src.published_at,
                        excerpt=src.snippet[:2000],
                        origin="search",
                    )
                )
                if fetched_extra < fetch_extra_pages and src.url not in seen_urls:
                    seen_urls.add(src.url)
                    targets.append((src.url, None, src.title or src.url, src.provider or "web_search"))
                    fetched_extra += 1

        # 并发抓取目标原文
        if targets:
            with ThreadPoolExecutor(max_workers=min(4, len(targets))) as executor:
                future_map = {
                    executor.submit(self.fetch_url_excerpt, url, item): (url, title, source_name)
                    for url, item, title, source_name in targets
                }
                for future in as_completed(future_map):
                    url, title, source_name = future_map[future]
                    try:
                        text = future.result()
                        if text and len(text) >= MIN_EXCERPT_CHARS:
                            pack.add_source(
                                EvidenceSource(
                                    title=title,
                                    url=url,
                                    source_name=source_name,
                                    excerpt=text,
                                    origin="primary",
                                )
                            )
                    except Exception:
                        continue

        return pack
