"""
AI 日报生成兼容入口与无 AI 降级构造器
- 主流程代理至 ai.editorial_pipeline.EditorialPipeline
- 仅当显式关闭 AI 或 ALLOW_NO_AI_FALLBACK=true 时构造纯采集基础 DailyDigest
"""

from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai.editorial_pipeline import EditorialPipeline, classify_source_family, extract_item_metrics
from ai.llm_client import LLMClient
from config import DigestConfig
from models import (
    AISummary,
    DailyDigest,
    DigestArticle,
    DigestBriefItem,
    EventCluster,
    NewsItem,
    SourceResult,
    SourceStatus,
    SourceType,
)
from research.content_fetcher import ContentFetcher
from research.search import ChainedWebSearch


SOURCE_DEFAULT_TOPIC = {
    SourceType.GITHUB: "开源项目",
    SourceType.HACKERNEWS: "社区热议",
    SourceType.HF_PAPERS: "论文研究",
    SourceType.RSS: "模型与产品发布",
    SourceType.REDDIT: "社区热议",
    SourceType.V2EX: "社区热议",
    SourceType.LINUXDO: "社区热议",
    SourceType.X: "社区热议",
    SourceType.PRODUCTHUNT: "模型与产品发布",
    SourceType.DEVTO: "开源项目",
}


def build_raw_fallback_digest(
    config: DigestConfig,
    source_results: list[SourceResult],
    reason: str = "已按配置关闭 AI 深度分析，以下为原始多源采集汇总。",
) -> DailyDigest:
    """无 AI 模式下的纯采集降级日报（诚实标注无 AI 深度分析，绝不伪造观点）"""
    items: list[NewsItem] = []
    for res in source_results:
        if res.items:
            items.extend(res.items)

    categorized: list[DigestArticle] = []
    selected_clusters: list[EventCluster] = []
    for idx, item in enumerate(items[:20], 1):
        topic = SOURCE_DEFAULT_TOPIC.get(item.source, "行业动态")
        cid = f"raw-{idx}"
        selected_clusters.append(EventCluster(cluster_id=cid, primary_item=item, topic=topic, priority_tier="A"))
        sources = [{"title": item.title[:100], "url": item.url, "source": item.source_display}]
        if item.discussion_url and item.discussion_url != item.url:
            sources.append({"title": "社区讨论", "url": item.discussion_url, "source": item.source_display})
        fam = classify_source_family(item)
        categorized.append(
            DigestArticle(
                title=item.title,
                topic=topic,
                tags=[],
                summary=(item.description or item.title)[:220],
                sources=sources,
                is_deep_dive=False,
                priority_tier="A",
                cluster_id=cid,
                anchor_id=f"item-{idx}",
                source_family=fam,
                source_label=item.source_display,
                first_hand=(fam == "official"),
                discuss_url=item.discussion_url or "",
                metrics=extract_item_metrics(item),
            )
        )

    highlights = [
        DigestBriefItem(
            index=idx + 2,
            title=art.title[:60],
            takeaway=art.summary[:80],
            category=art.source_label or art.topic,
            url=art.sources[0]["url"] if art.sources else "",
            anchor_id=art.anchor_id,
            priority_tier="A",
        )
        for idx, art in enumerate(categorized[1:4])
    ]

    active_sources = sum(
        1 for r in source_results if r.status in (SourceStatus.OK, SourceStatus.DEGRADED) and r.kept_count > 0
    )

    return DailyDigest(
        issue_date=config.today_str(),
        date_display=config.today_display(),
        timezone_name=config.timezone_name,
        headline=categorized[0].title if categorized else f"{config.today_display()} 多源 AI 情报原始汇总",
        editor_note=reason,
        brief_items=highlights,
        deep_dives=categorized[:1],
        categorized_items=categorized,
        source_results=source_results,
        search_enabled=False,
        ai_enabled=False,
        model_info="disabled",
        stats={
            "total_candidates": len(items),
            "active_sources": active_sources,
            "total_sources": len(source_results),
            "deep_dive_count": 1 if categorized else 0,
            "categorized_count": len(categorized),
            "brief_count": 0,
            "chinese_chars": 0,
            "llm_calls": 0,
            "verification_fixes": 0,
        },
        selected_clusters=selected_clusters,
        headline_article=categorized[0] if categorized else None,
        highlights=highlights,
        quick_briefs=[],
        window_label=f"过去 {config.stream_window_hours} 小时（{config.timezone_name}）",
    )


def generate_daily_digest(
    config: DigestConfig,
    source_results: list[SourceResult],
    llm_client: LLMClient,
    content_fetcher: ContentFetcher,
    web_search: Optional[ChainedWebSearch] = None,
    recent_events: Optional[list[dict]] = None,
) -> DailyDigest:
    """新版六阶段 AI 编辑流水线主入口"""
    pipeline = EditorialPipeline(
        config=config,
        llm_client=llm_client,
        content_fetcher=content_fetcher,
        web_search=web_search,
    )
    return pipeline.run(source_results=source_results, recent_events=recent_events)


def generate_ai_summary(
    results: list[SourceResult],
    username: str = "",
    llm_api_key: Optional[str] = None,
    github_token: Optional[str] = None,
) -> Optional[AISummary]:
    """保留旧版函数签名以防外部脚本导入失败"""
    config = DigestConfig.from_env()
    if llm_api_key:
        config.llm_api_key = llm_api_key
    if github_token:
        config.github_token = github_token
    llm = LLMClient(
        api_key=config.llm_api_key,
        api_url=config.llm_api_url,
        model=config.llm_model,
        fast_model=config.llm_fast_model,
        max_calls=config.max_llm_calls,
    )
    digest = generate_daily_digest(
        config=config,
        source_results=results,
        llm_client=llm,
        content_fetcher=ContentFetcher(github_token=config.github_token),
    )
    recs = [
        {
            "title": art.title,
            "url": art.sources[0]["url"] if art.sources else "",
            "reason": art.summary,
            "category": art.topic,
        }
        for art in digest.deep_dives
    ]
    return AISummary(summary=digest.headline, recommendations=recs)
