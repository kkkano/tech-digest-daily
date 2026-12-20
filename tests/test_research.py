from unittest.mock import MagicMock
import unittest

from models import EventCluster, NewsItem, SourceType
from research.content_fetcher import ContentFetcher, extract_readable_text
from research.search import (
    ChainedWebSearch,
    SearchSource,
    TavilyProvider,
    TinyFishProvider,
    is_valid_search_url,
)


class _FakeResp:
    def __init__(self, status_code=200, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data or {}
        self.headers = headers or {"content-type": "text/html"}

    def json(self):
        return self._json


class TestResearch(unittest.TestCase):
    def test_valid_search_url_filter(self):
        self.assertTrue(is_valid_search_url("https://openai.com/news/test"))
        self.assertFalse(is_valid_search_url("javascript:alert(1)"))
        self.assertFalse(is_valid_search_url("https://user:pass@example.com/a"))
        self.assertFalse(is_valid_search_url("not-a-url"))

    def test_chained_search_failover_and_key_rotation(self):
        http = MagicMock()
        # Tavily 第 1 个 key 432 耗尽，第 2 个 key 429 限流 -> 自动降级到 TinyFish 成功
        http.post.side_effect = [
            _FakeResp(432, json_data={}),
            _FakeResp(429, json_data={}),
        ]
        http.get.return_value = _FakeResp(
            200,
            json_data={
                "results": [
                    {"url": "https://example.com/paper", "title": "Paper", "snippet": "Key result 92%"},
                    {"url": "javascript:bad()", "title": "Bad", "snippet": "bad"},
                ]
            },
        )
        tavily = TavilyProvider(["k1", "k2"], http)
        tinyfish = TinyFishProvider(["tf1"], http)
        chain = ChainedWebSearch([tavily, tinyfish])

        resp = chain.search("AI agent benchmark", max_results=5)
        self.assertTrue(resp.search_available)
        self.assertEqual(resp.provider, "tinyfish")
        self.assertEqual(len(resp.sources), 1)
        self.assertEqual(resp.sources[0].url, "https://example.com/paper")
        self.assertIn("tinyfish", chain.providers_used)

    def test_chained_search_graceful_degrade_when_unconfigured(self):
        chain = ChainedWebSearch([])
        self.assertFalse(chain.search_available)
        resp = chain.search("anything")
        self.assertFalse(resp.search_available)
        self.assertEqual(resp.sources, [])

    def test_extract_readable_text_strips_noise(self):
        html = """
        <html>
          <head><style>.a{color:red}</style><script>window.evil=1;</script></head>
          <body>
            <nav>Home Pricing Login</nav>
            <article>
              <h1>New Agent Harness Architecture</h1>
              <p>We introduce a deterministic verification layer that reduces hallucinated URLs to zero in production.</p>
              <p>Benchmarks across 200 engineering repositories demonstrate a 31% reduction in retry latency.</p>
            </article>
            <footer>Copyright 2026</footer>
          </body>
        </html>
        """
        cleaned = extract_readable_text(html)
        self.assertIn("New Agent Harness Architecture", cleaned)
        self.assertIn("deterministic verification layer", cleaned)
        self.assertNotIn("window.evil", cleaned)
        self.assertNotIn("Home Pricing Login", cleaned)
        self.assertNotIn("Copyright 2026", cleaned)

    def test_build_evidence_pack_whitelist(self):
        http = MagicMock()
        http.get.return_value = _FakeResp(
            200,
            text="<article><p>This article explains the complete technical architecture of our coding agent runtime in detail.</p></article>",
            headers={"content-type": "text/html; charset=utf-8"},
        )
        fetcher = ContentFetcher(http_client=http)
        item = NewsItem(
            source=SourceType.RSS,
            title="Agent Runtime Architecture",
            url="https://blog.example.com/agent-runtime",
            description="Short summary",
            discussion_url="https://news.ycombinator.com/item?id=12345",
        )
        cluster = EventCluster(cluster_id="deep-1", primary_item=item)
        extra = [SearchSource(url="https://docs.example.com/bench", title="Bench", snippet="Latency 120ms", provider="keenable")]
        pack = fetcher.build_evidence_pack(cluster, extra_search_sources=extra, fetch_extra_pages=1)

        self.assertIn("https://blog.example.com/agent-runtime", pack.allowed_urls)
        self.assertIn("https://news.ycombinator.com/item?id=12345", pack.allowed_urls)
        self.assertIn("https://docs.example.com/bench", pack.allowed_urls)
        self.assertTrue(any("complete technical architecture" in s.excerpt for s in pack.sources))


if __name__ == "__main__":
    unittest.main()
