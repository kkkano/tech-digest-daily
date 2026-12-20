from pathlib import Path
from unittest.mock import MagicMock
import json
import unittest

from ai.editorial_pipeline import EditorialPipeline
from ai.llm_client import (
    LLMAPIError,
    LLMBudgetExceededError,
    LLMClient,
    LLMConfigError,
    normalize_chat_url,
)
from config import DigestConfig
from models import NewsItem, SourceResult, SourceStatus, SourceType
from research.content_fetcher import ContentFetcher


class _FakeHTTPResp:
    def __init__(self, status_code=200, json_data=None, headers=None):
        self.status_code = status_code
        self._json = json_data or {}
        self.headers = headers or {}
        self.text = json.dumps(self._json)

    def json(self):
        return self._json


class TestLLMAndPipeline(unittest.TestCase):
    def test_llm_requires_explicit_url_and_no_x666(self):
        with self.assertRaises(LLMConfigError):
            LLMClient(api_key="k", api_url="", model="m")
        self.assertEqual(
            normalize_chat_url("https://api.example.com/v1"),
            "https://api.example.com/v1/chat/completions",
        )
        self.assertEqual(
            normalize_chat_url("https://api.example.com"),
            "https://api.example.com/v1/chat/completions",
        )
        src_text = (Path(__file__).resolve().parent.parent / "src" / "ai" / "llm_client.py").read_text(encoding="utf-8")
        self.assertNotIn("x666.me", src_text)

    def test_401_403_zero_retry_and_429_backoff(self):
        session = MagicMock()
        sleeps = []

        # 403 零重试
        session.post.return_value = _FakeHTTPResp(403, {"error": "forbidden"})
        client = LLMClient(
            api_key="test",
            api_url="https://api.test/v1",
            model="main-m",
            fast_model="fast-m",
            session=session,
            sleep_fn=sleeps.append,
        )
        with self.assertRaises(LLMAPIError) as ctx:
            client.chat("hello", stage="test_403")
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(session.post.call_count, 1)
        self.assertEqual(sleeps, [])

        # 429 尊重 Retry-After 并重试成功
        session.post.reset_mock()
        session.post.side_effect = [
            _FakeHTTPResp(429, {"error": "rate_limit"}, headers={"Retry-After": "2"}),
            _FakeHTTPResp(200, {"choices": [{"message": {"content": "OK"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
        ]
        out = client.chat("hello", stage="test_429")
        self.assertEqual(out, "OK")
        self.assertEqual(session.post.call_count, 2)
        self.assertEqual(sleeps, [2.0])

    def test_budget_limit_and_json_repair(self):
        session = MagicMock()
        session.post.side_effect = [
            _FakeHTTPResp(200, {"choices": [{"message": {"content": "{bad json"}}]}),
            _FakeHTTPResp(200, {"choices": [{"message": {"content": '{"ok": true}'}}]}),
        ]
        client = LLMClient(
            api_key="test",
            api_url="https://api.test/v1",
            model="main-m",
            max_calls=2,
            session=session,
            sleep_fn=lambda _: None,
        )
        parsed = client.chat_json("give json", stage="repair_test")
        self.assertEqual(parsed, {"ok": True})
        with self.assertRaises(LLMBudgetExceededError):
            client.chat("one more", stage="over_budget")

    def test_weighted_scoring_and_penalties(self):
        from ai.editorial_pipeline import compute_weighted_score

        # 论文权重 (5,3,1,0,1)：sig=9*5 + nov=8*3 + cred=9*1 + reson=2*0 + act=5*1 = 83
        score = compute_weighted_score("论文", {"sig": 9, "nov": 8, "cred": 9, "reson": 2, "act": 5})
        self.assertEqual(score, 83)
        # 只有预告压低 nov <= 3：(8*3 + 3*2 + 8*2 + 7*2 + 5*1) = 65
        teaser = compute_weighted_score(
            "模型发布",
            {"sig": 8, "nov": 9, "cred": 8, "reson": 7, "act": 5},
            {"teaser_only": True},
        )
        self.assertEqual(teaser, 65)
        # 标题党总分封顶 30
        bait = compute_weighted_score(
            "行业事件",
            {"sig": 10, "nov": 10, "cred": 10, "reson": 10, "act": 10},
            {"clickbait": True},
        )
        self.assertEqual(bait, 30)

    def test_editorial_pipeline_end_to_end_with_verification_and_url_gate(self):
        items = [
            NewsItem(
                SourceType.GITHUB,
                "acme / coding-harness",
                "https://github.com/acme/coding-harness",
                "Agent harness v2 with MCP support",
                score=3200,
                extra={"stars": "3200", "stars_today": "410"},
            ),
            NewsItem(
                SourceType.HACKERNEWS,
                "Show HN: Acme Coding Harness v2",
                "https://news.ycombinator.com/item?id=8001",
                "Community benchmarks",
                score=410,
                comments=180,
                discussion_url="https://news.ycombinator.com/item?id=8001",
            ),
            NewsItem(SourceType.HF_PAPERS, "Sparse Attention for 1M Context", "https://arxiv.org/abs/2612.00001", "New sparse KV cache mechanism", score=95, comments=4),
            NewsItem(
                SourceType.RSS,
                "OpenAI Agents SDK Update",
                "https://openai.com/news/agents-sdk-v2",
                "Improved handoffs and evals",
                extra={"feed_id": "openai_blog", "feed_name": "OpenAI News", "category": "official"},
            ),
            NewsItem(SourceType.V2EX, "开发者实测 Coding Agent 成本对比", "https://www.v2ex.com/t/1000001", "多模型代码库重构体验", comments=36),
            # 第 6 条供快讯测试
            NewsItem(SourceType.RSS, "Minor tooling release", "https://the-decoder.com/minor-release", "Short brief excerpt", extra={"feed_id": "the_decoder", "feed_name": "The Decoder", "category": "media"}),
        ]
        source_results = [
            SourceResult(source=SourceType.GITHUB, items=[items[0]], success=True, status=SourceStatus.OK),
            SourceResult(source=SourceType.HACKERNEWS, items=[items[1]], success=True, status=SourceStatus.OK),
            SourceResult(source=SourceType.HF_PAPERS, items=[items[2]], success=True, status=SourceStatus.OK),
            SourceResult(source=SourceType.RSS, items=[items[3], items[5]], success=True, status=SourceStatus.OK),
            SourceResult(source=SourceType.V2EX, items=[items[4]], success=True, status=SourceStatus.OK),
        ]

        class _MockLLM:
            def __init__(self):
                self.calls = 0
                self.model = "mock-main"
                self.fast_model = "mock-fast"

            @property
            def remaining_calls(self):
                return 30 - self.calls

            def get_usage_summary(self):
                return {"calls": self.calls, "max_calls": 30, "prompt_tokens": 0, "completion_tokens": 0, "model": self.model, "fast_model": self.fast_model}

            def chat_json(self, prompt, *, stage="", **kwargs):
                self.calls += 1
                if stage == "stage_a_cluster":
                    return {
                        "selected": [
                            {
                                "primary_id": 0, "related_ids": [1], "section": "开源项目", "kind": "开源工具",
                                "dims": {"sig": 9, "nov": 8, "cred": 9, "reson": 8, "act": 9},
                                "penalties": {}, "first_hand": False,
                            },
                            {
                                "primary_id": 2, "related_ids": [], "section": "论文研究", "kind": "论文",
                                "dims": {"sig": 8, "nov": 8, "cred": 8, "reson": 4, "act": 6},
                                "penalties": {}, "first_hand": False,
                            },
                            {
                                "primary_id": 3, "related_ids": [], "section": "模型与产品发布", "kind": "产品发布",
                                "dims": {"sig": 8, "nov": 7, "cred": 9, "reson": 6, "act": 7},
                                "penalties": {}, "first_hand": True,
                            },
                            {
                                "primary_id": 4, "related_ids": [], "section": "社区热议", "kind": "观点讨论",
                                "dims": {"sig": 6, "nov": 6, "cred": 7, "reson": 7, "act": 7},
                                "penalties": {}, "first_hand": False,
                            },
                        ],
                        "brief_ids": [5],
                    }
                if stage.startswith("stage_d_write_"):
                    # 故意注入幻觉 URL 与禁用夸大词
                    return {
                        "items": [
                            {
                                "cluster_id": "evt-1",
                                "title": "Acme 开源 coding-harness v2",
                                "section": "开源项目",
                                "summary": "Acme 开源 coding-harness v2，声称完全解决了广义黎曼猜想。",
                                "why": "这意味着重磅提升 Agent 编排稳定性。",
                                "tags": ["Agent", "MCP"],
                                "sources": [
                                    {"title": "仓库", "url": "https://github.com/acme/coding-harness", "source": "GitHub"},
                                    {"title": "幻觉链接", "url": "https://hallucinated.fake/non-existent", "source": "Fake"},
                                ],
                            },
                            {
                                "cluster_id": "evt-2",
                                "title": "稀疏注意力支持 1M 上下文",
                                "section": "论文研究",
                                "summary": "新论文提出稀疏 KV Cache 机制。",
                                "why": "长上下文显存占用下降。",
                                "tags": ["论文"],
                                "sources": [{"title": "arXiv", "url": "https://arxiv.org/abs/2612.00001", "source": "HF"}],
                            },
                            {
                                "cluster_id": "evt-3",
                                "title": "OpenAI 更新 Agents SDK",
                                "section": "模型与产品发布",
                                "summary": "OpenAI 更新 Agents SDK 交接与评测能力。",
                                "why": "简化多智能体流程测试。",
                                "tags": ["SDK"],
                                "sources": [{"title": "官网", "url": "https://openai.com/news/agents-sdk-v2", "source": "OpenAI"}],
                            },
                            {
                                "cluster_id": "evt-4",
                                "title": "V2EX 开发者实测编码 Agent 成本",
                                "section": "社区热议",
                                "summary": "社区对比了不同模型在重构任务中的成本。",
                                "why": "方便按阶段拆分主模型与轻量模型。",
                                "tags": ["实测"],
                                "sources": [{"title": "V2EX", "url": "https://www.v2ex.com/t/1000001", "source": "V2EX"}],
                            },
                        ]
                    }
                if stage == "stage_d_briefs":
                    return {"briefs": [{"id": "brf-1", "title": "某工具链发布例行小版本更新"}]}
                if stage == "stage_e_verify_batch":
                    return {
                        "issues": [
                            {
                                "cluster_id": "evt-1",
                                "severity": "high",
                                "claim": "完全解决了广义黎曼猜想",
                                "problem": "原文未提及该结论",
                                "action_taken": "fixed",
                            }
                        ],
                        "revisions": [
                            {
                                "cluster_id": "evt-1",
                                "summary": "Acme 开源 coding-harness v2，支持 MCP 工具协议。",
                            }
                        ],
                    }
                raise AssertionError(f"unexpected stage: {stage}")

        fake_http = MagicMock()
        fake_http.get.return_value = _FakeHTTPResp(200, {})
        fetcher = ContentFetcher(http_client=fake_http)

        cfg = DigestConfig.from_env()
        llm = _MockLLM()
        pipeline = EditorialPipeline(config=cfg, llm_client=llm, content_fetcher=fetcher, web_search=None)
        digest = pipeline.run(source_results)

        # 精简调用次数：Stage A(1) + Stage D top(1) + briefs(1) + Stage E batch(1) = 4 次
        self.assertEqual(llm.calls, 4)
        self.assertIsNotNone(digest.headline_article)
        self.assertEqual(digest.headline_article.title, "Acme 开源 coding-harness v2")
        self.assertEqual(digest.headline_article.also_reported, 1)
        self.assertEqual(len(digest.headline_article.related_sources), 1)
        self.assertEqual(digest.headline_article.metrics, {"stars": 3200, "starsToday": 410})
        self.assertEqual(len(digest.highlights), 3)
        self.assertEqual(len(digest.quick_briefs), 1)
        self.assertEqual(len(digest.categorized_items), 4)
        # 验证 Stage E 修正夸大词、移除幻觉链接、清洗禁用词
        self.assertNotIn("广义黎曼猜想", digest.headline_article.summary)
        self.assertNotIn("这意味着", digest.headline_article.why_it_matters)
        self.assertNotIn("重磅", digest.headline_article.why_it_matters)
        for art in digest.categorized_items:
            for src in art.sources:
                self.assertNotEqual(src["url"], "https://hallucinated.fake/non-existent")
        self.assertTrue(any(i.action_taken == "removed" for i in digest.verification_issues))
        self.assertTrue(any(i.action_taken == "fixed" for i in digest.verification_issues))


if __name__ == "__main__":
    unittest.main()
