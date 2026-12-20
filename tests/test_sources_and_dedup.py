from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock
import json
import shutil
import tempfile
import unittest

import requests

from dedup.history import HistoryDedup
from dedup.memory import MemoryDedup, extract_entity_key, normalize_url
from models import EventCluster, NewsItem, SourceStatus, SourceType
from research.search import ChainedWebSearch, SearchResponse, SearchSource
from sources.linuxdo import LinuxDoSource
from sources.reddit import RedditSource
from sources.registry import apply_time_window
from sources.rss_feeds import RSSFeedsSource
from sources.x_source import XSource
from utils.http_client import RuleProxyHTTPClient


class _FakeResp:
    def __init__(self, status_code=200, text="", content=None, json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self.content = content if content is not None else text.encode("utf-8")
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class TestSourcesAndDedup(unittest.TestCase):
    def test_rule_proxy_routing_and_fallback(self):
        session = MagicMock()
        client = RuleProxyHTTPClient(
            proxy_url="http://127.0.0.1:7897",
            proxy_domains=["reddit.com", "linux.do"],
            session=session,
        )
        self.assertTrue(client.should_use_proxy("https://www.reddit.com/r/LocalLLaMA"))
        self.assertTrue(client.should_use_proxy("https://linux.do/latest.json"))
        self.assertFalse(client.should_use_proxy("https://api.github.com/repos/a/b"))

        # 代理不可达时自动熔断并回退直连
        session.request.side_effect = [
            requests.exceptions.ProxyError("proxy down"),
            _FakeResp(200, text="ok"),
        ]
        resp = client.get("https://linux.do/latest.json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.request.call_count, 2)
        self.assertIsNone(session.request.call_args_list[1].kwargs["proxies"])
        self.assertFalse(client.should_use_proxy("https://linux.do/latest.json"))

    def test_time_window_preserves_ranking_and_recent_streams(self):
        now = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        ranking_item = NewsItem(
            source=SourceType.GITHUB,
            title="owner / ai-agent",
            url="https://github.com/owner/ai-agent",
            description="Coding agent",
            published_at=None,
        )
        kept_ranking = apply_time_window([ranking_item], is_ranking_source=True, window_hours=36, now_utc=now)
        self.assertEqual(len(kept_ranking), 1)

        recent = NewsItem(
            source=SourceType.HACKERNEWS,
            title="Recent HN",
            url="https://example.com/recent",
            description="recent",
            published_at=now - timedelta(hours=12),
        )
        no_ts = NewsItem(
            source=SourceType.RSS,
            title="No Timestamp",
            url="https://example.com/nots",
            description="no ts",
            published_at=None,
        )
        stale = NewsItem(
            source=SourceType.HACKERNEWS,
            title="Stale HN",
            url="https://example.com/stale",
            description="stale",
            published_at=now - timedelta(hours=60),
        )
        kept_stream = apply_time_window([recent, no_ts, stale], is_ranking_source=False, window_hours=36, now_utc=now)
        self.assertEqual([i.title for i in kept_stream], ["Recent HN", "No Timestamp"])

    def test_reddit_403_degrades_to_search(self):
        http = MagicMock()
        http.get.return_value = _FakeResp(403, text="blocked")
        fake_search = MagicMock(spec=ChainedWebSearch)
        fake_search.search_available = True
        fake_search.search.return_value = SearchResponse(
            query="q",
            provider="tavily",
            sources=[
                SearchSource(
                    url="https://www.reddit.com/r/LocalLLaMA/comments/abc123/test/",
                    title="LocalLLaMA Test",
                    snippet="benchmark results",
                    provider="tavily",
                )
            ],
        )

        src = RedditSource(http_client=http, web_search=fake_search)
        res = src.fetch(limit=5)
        self.assertTrue(res.success)
        self.assertEqual(res.status, SourceStatus.DEGRADED)
        self.assertTrue(res.via_fallback)
        self.assertEqual(len(res.items), 1)

    def test_linuxdo_403_without_search_marks_failed(self):
        http = MagicMock()
        http.get.return_value = _FakeResp(403, text="cf blocked")
        src = LinuxDoSource(http_client=http, web_search=None)
        res = src.fetch(limit=5)
        self.assertFalse(res.success)
        self.assertEqual(res.status, SourceStatus.FAILED)

    def test_x_unconfigured_without_token_or_search(self):
        src = XSource(bearer_token="", enable_search_fallback=False, web_search=None)
        res = src.fetch(limit=5)
        self.assertFalse(res.success)
        self.assertEqual(res.status, SourceStatus.UNCONFIGURED)

    def test_rss_partial_failure_records_sub_statuses(self):
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Good</title>
        <item><title>AI Agent Engine</title><link>https://example.com/a1</link><description>Details</description></item>
        </channel></rss>"""
        with tempfile.TemporaryDirectory() as tmp:
            feeds_file = Path(tmp) / "feeds.json"
            feeds_file.write_text(
                json.dumps(
                    {
                        "feeds": [
                            {"id": "good", "name": "GoodFeed", "url": "https://good.test/rss", "type": "rss", "enabled": True},
                            {"id": "bad", "name": "BadFeed", "url": "https://bad.test/rss", "type": "rss", "enabled": True},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            http = MagicMock()

            def _side_effect(url, **kwargs):
                if "good.test" in url:
                    return _FakeResp(200, text=rss_xml)
                return _FakeResp(500, text="err")

            http.get.side_effect = _side_effect
            src = RSSFeedsSource(feeds_config_path=feeds_file, http_client=http)
            res = src.fetch(limit=10)
            self.assertTrue(res.success)
            self.assertEqual(res.status, SourceStatus.DEGRADED)
            self.assertEqual(len(res.items), 1)
            self.assertEqual(len(res.sub_statuses), 2)

    def test_memory_dedup_normalization_and_entities(self):
        self.assertEqual(
            normalize_url("http://www.Example.com/post/?utm_source=hn&ref=home&id=1#top"),
            "https://example.com/post?id=1",
        )
        self.assertEqual(extract_entity_key("https://github.com/OpenAI/Codex.git"), "github:openai/codex")
        self.assertEqual(extract_entity_key("https://huggingface.co/papers/2612.12345"), "arxiv:2612.12345")

        dedup = MemoryDedup()
        items = [
            NewsItem(SourceType.GITHUB, "openai / codex", "https://github.com/openai/codex", "a"),
            NewsItem(SourceType.HACKERNEWS, "Show HN: OpenAI Codex CLI", "https://github.com/OpenAI/codex?utm_source=hn", "b"),
            NewsItem(SourceType.HF_PAPERS, "Paper A", "https://arxiv.org/abs/2612.12345", "c"),
            NewsItem(SourceType.RSS, "Paper A blog", "https://huggingface.co/papers/2612.12345", "d"),
        ]
        out = dedup.filter_duplicates(items)
        self.assertEqual(len(out), 2)

    def test_history_dedup_preserves_real_v1_sample_and_marks_clusters(self):
        repo_history = Path(__file__).resolve().parent.parent / "data" / "history.json"
        self.assertTrue(repo_history.exists())

        with tempfile.TemporaryDirectory() as tmp:
            copy_path = Path(tmp) / "history.json"
            shutil.copy2(repo_history, copy_path)
            orig_data = json.loads(copy_path.read_text(encoding="utf-8"))
            orig_count = len(orig_data["sent_items"])

            # 用足够长的 retention_days 验证旧记录零丢失
            hd = HistoryDedup(history_file=str(copy_path), retention_days=3650, timezone_name="Asia/Shanghai")
            self.assertEqual(hd.total_sent, orig_count)

            primary = NewsItem(SourceType.GITHUB, "New AI Repo", "https://github.com/demo/new-repo", "desc")
            related = NewsItem(
                SourceType.HACKERNEWS,
                "HN Discussion on New AI Repo",
                "https://news.ycombinator.com/item?id=999999",
                "desc",
                discussion_url="https://news.ycombinator.com/item?id=999999",
            )
            cluster = EventCluster(cluster_id="deep-1", primary_item=primary, related_items=[related])
            hd.mark_clusters_sent([cluster], issue_date="2026-12-20")
            hd.save()

            reloaded = HistoryDedup(history_file=str(copy_path), retention_days=3650, timezone_name="Asia/Shanghai")
            self.assertGreaterEqual(reloaded.total_sent, orig_count + 2)
            self.assertTrue(reloaded.is_sent_before(primary))
            self.assertTrue(reloaded.is_sent_before(related))


if __name__ == "__main__":
    unittest.main()
