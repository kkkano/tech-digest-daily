from pathlib import Path
import json
import unittest

from models import (
    DailyDigest,
    DigestArticle,
    DigestBriefItem,
    SourceResult,
    SourceStatus,
    SourceType,
)
from templates.email_template import EditorialEmailTemplate, MAX_HTML_BYTES


def _make_sample_digest(char_multiplier: int = 1) -> DailyDigest:
    para = (
        "该开源项目在多智能体任务编排中引入了确定性状态机与分层上下文压缩策略，"
        "在 200 个真实软件仓库的回归测试中将平均失败重试次数降低了 34%，并原生支持 MCP 工具协议与结构化证据追溯。"
    ) * char_multiplier

    deep_dives = [
        DigestArticle(
            title=f"深度专题 {i}：AI 编程与 Agent Harness 架构演进 <script>alert(1)</script>",
            topic="Agent 工程" if i % 2 else "AI 编程",
            tags=["Agent", "MCP", "评测"],
            key_metrics="Apache-2.0 · 128K Context · -34% Retries",
            summary=para[:320],
            background=para[:450],
            why_it_matters=para[:320],
            impact=para[:260],
            limitations="目前对超大规模 Monorepo 的增量索引仍有冷启动开销，跨团队权限治理尚待验证。",
            sources=[
                {"title": "项目仓库", "url": f"https://github.com/example/repo-{i}", "source": "GitHub"},
                {"title": "恶意注入链接测试", "url": "javascript:alert(1)", "source": "Bad"},
            ],
            is_deep_dive=True,
            priority_tier="breakthrough" if i == 1 else "S",
            is_followup=(i == 2),
            anchor_id=f"deep-{i}",
        )
        for i in range(1, 5)
    ]

    categorized = [
        DigestArticle(
            title=f"分类动态 {i}：工具链与模型工程实测",
            topic=["模型与产品发布", "开源项目", "论文研究", "行业动态", "社区热议"][i % 5],
            tags=["Agent", "MCP"],
            key_metrics="v2.1 · +420 Stars today",
            summary=para[:120],
            why_it_matters="适合作为日常研发流水线的轻量模型补充节点。",
            sources=[{"title": "原文", "url": f"https://example.com/news/{i}", "source": "The Decoder"}],
            is_deep_dive=(i <= 4),
            anchor_id=f"item-{i}",
            score=92 - i * 2,
            first_hand=(i == 1),
            also_reported=2 if i == 1 else 0,
            metrics={"points": 319, "comments": 131} if i == 1 else {"stars": 15200, "starsToday": 420},
            source_family="official" if i == 1 else "github",
            source_label="OpenAI" if i == 1 else "GitHub Trending",
            discuss_url=f"https://news.ycombinator.com/item?id={8000 + i}" if i == 1 else "",
            related_sources=(
                [{"title": "关联报道示例", "url": "https://the-decoder.com/related", "source": "The Decoder", "source_family": "media"}]
                if i == 1
                else []
            ),
        )
        for i in range(1, 15)
    ]

    highlights = [
        DigestBriefItem(
            index=i + 2,
            title=f"今日看点 {i + 2}",
            takeaway="一句话看点，直达正文条目。",
            category="GitHub Trending",
            url=f"https://github.com/example/repo-{i}",
            anchor_id=f"item-{i + 1}",
            priority_tier="S",
        )
        for i in range(3)
    ]

    quick_briefs = [
        DigestBriefItem(
            index=i,
            title=f"一句话快讯 {i}：某开源项目发布新版本",
            takeaway="The Decoder",
            category="media",
            url=f"https://the-decoder.com/brief-{i}",
            priority_tier="A",
        )
        for i in range(1, 6)
    ]

    source_results = [
        SourceResult(SourceType.GITHUB, [], True, source_name="GitHub Trending", status=SourceStatus.OK, fetched_count=18, kept_count=15),
        SourceResult(SourceType.REDDIT, [], True, error_message="直连 403，已切换搜索兜底", source_name="Reddit", status=SourceStatus.DEGRADED, fetched_count=10, kept_count=8, via_fallback=True),
        SourceResult(SourceType.V2EX, [], True, source_name="V2EX", status=SourceStatus.EMPTY, fetched_count=5, kept_count=0),
        SourceResult(SourceType.PRODUCTHUNT, [], False, error_message="配置已禁用", source_name="Product Hunt", status=SourceStatus.DISABLED),
        SourceResult(SourceType.X, [], False, error_message="未配置 X_BEARER_TOKEN", source_name="X (Twitter)", status=SourceStatus.UNCONFIGURED),
        SourceResult(SourceType.LINUXDO, [], False, error_message="Cloudflare 403", source_name="linux.do", status=SourceStatus.FAILED),
    ]

    return DailyDigest(
        issue_date="2026-12-20",
        date_display="2026年12月20日",
        timezone_name="Asia/Shanghai",
        headline=deep_dives[0].title,
        editor_note="",
        brief_items=highlights,
        deep_dives=deep_dives,
        categorized_items=categorized,
        source_results=source_results,
        search_providers_used=["keenable", "tavily"],
        search_enabled=True,
        ai_enabled=True,
        stats={
            "active_sources": 2,
            "total_sources": 6,
            "deep_dive_count": 4,
            "categorized_count": 14,
            "brief_count": 5,
            "chinese_chars": 2400,
        },
        headline_article=categorized[0],
        highlights=highlights,
        quick_briefs=quick_briefs,
        window_label="过去 36 小时（Asia/Shanghai）",
    )


class TestEmailTemplateAndConfigFiles(unittest.TestCase):
    def test_template_security_compatibility_and_size_budget(self):
        tpl = EditorialEmailTemplate()
        html = tpl.render(_make_sample_digest(char_multiplier=2))

        # 无 script 与恶意注入，XSS 完整转义（头条/条目均安全）
        self.assertNotIn("<script>", html.lower())
        self.assertNotIn("javascript:alert", html.lower())

        # 无外链字体、外链图片、Flex/Grid、CSS 变量、color-mix 或伪元素依赖
        self.assertNotIn("<img ", html.lower())
        self.assertNotIn("display:flex", html.lower())
        self.assertNotIn("display:grid", html.lower())
        self.assertNotIn("color-mix(", html.lower())
        self.assertNotIn("var(--", html.lower())
        self.assertNotIn("position:sticky", html.lower())
        self.assertIn("<!--[if mso]>", html)

        # 环境变量名被清洗，不泄露进邮件
        self.assertNotIn("X_BEARER_TOKEN", html)

        # 报刊式固定栏目、指标胶囊、来源状态胶囊完整
        for marker in (
            "AI 情报日报",
            "今日头条",
            "今日看点",
            "模型与产品发布",
            "开源项目",
            "论文研究",
            "行业动态",
            "社区热议",
            "快讯",
            "来源与缺失",
            "一手",
            "重要度",
            "另有 2 个来源提到",
            "降级覆盖",
            "未配置",
            "已禁用可选信源",
            "未取到",
        ):
            self.assertIn(marker, html)

        # UTF-8 体积严格 <= 95 KB
        self.assertLessEqual(len(html.encode("utf-8")), MAX_HTML_BYTES)

    def test_template_escapes_xss_in_titles_and_links(self):
        digest = _make_sample_digest(char_multiplier=1)
        digest.headline_article.title = "测试 <script>alert(1)</script>"
        digest.headline_article.sources = [{"title": "坏链接", "url": "javascript:alert(1)", "source": "Bad"}]
        html = EditorialEmailTemplate().render(digest)
        self.assertNotIn("<script>", html.lower())
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("javascript:alert", html.lower())

    def test_oversized_digest_triggers_compaction_under_95kb(self):
        tpl = EditorialEmailTemplate()
        huge_digest = _make_sample_digest(char_multiplier=18)
        html = tpl.render(huge_digest)
        self.assertLessEqual(len(html.encode("utf-8")), MAX_HTML_BYTES)

    def test_feeds_json_and_workflow_valid(self):
        root = Path(__file__).resolve().parent.parent
        feeds = json.loads((root / "config" / "feeds.json").read_text(encoding="utf-8"))
        self.assertIn("feeds", feeds)
        self.assertGreaterEqual(len(feeds["feeds"]), 8)

        wf = (root / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '37 22 * * *'", wf)
        self.assertIn("dry_run:", wf)
        self.assertIn("LLM_API_URL", wf)
        self.assertNotIn("x666.me", wf)


if __name__ == "__main__":
    unittest.main()
