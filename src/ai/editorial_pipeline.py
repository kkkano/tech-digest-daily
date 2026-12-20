"""
精简高密度 AI 情报编辑与核验流水线（融合 EA ai-daily-digest 评分与写作规范）
Stage A: 候选初筛、去噪、跨源聚类、5 维加权评分（0–100）与单源限流（Fast Model, 1 次）
Stage B: 突发盲区补搜（Search Tool，若已启用）
Stage C: Top 4 重点事件原文取证与 EvidencePack 组装（ContentFetcher + Search Tool, 1 次规划）
Stage D: 分批精简撰稿（Top 4 带完整证据 + 其余分批 + 快讯标题，Main/Fast Model, 3–4 次）
Stage E: 批量事实核验（Fast Model, 1 次）+ 确定性 URL 白名单、metrics 注入与禁用词清洗
Stage F: 纯确定性组稿（0 次 LLM 调用）：第 1 名做头条、第 2–4 名做看点、按 5 栏输出
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
import json
import re

from ai.llm_client import LLMBudgetExceededError, LLMClient
from config import DigestConfig
from dedup.memory import normalize_url
from models import (
    DailyDigest,
    DigestArticle,
    DigestBriefItem,
    EventCluster,
    EvidencePack,
    EvidenceSource,
    NewsItem,
    SourceResult,
    SourceStatus,
    SourceType,
    VerificationIssue,
)
from research.content_fetcher import ContentFetcher
from research.search import ChainedWebSearch, is_valid_search_url


# 对齐 EA ai-daily-digest 固定 5 大栏目顺序（无内容栏目自动省略）
SECTION_ORDER = (
    "模型与产品发布",
    "开源项目",
    "论文研究",
    "行业动态",
    "社区热议",
)
TOPICS = SECTION_ORDER

# 7 类内容的 5 维权重：(sig, nov, cred, reson, act)，每组之和为 10
SCORE_WEIGHTS: dict[str, tuple[int, int, int, int, int]] = {
    "模型发布": (3, 2, 2, 2, 1),
    "产品发布": (2, 2, 1, 2, 3),
    "开源工具": (1, 2, 1, 2, 4),
    "论文": (5, 3, 1, 0, 1),
    "行业事件": (3, 1, 2, 4, 0),
    "观点讨论": (1, 3, 1, 4, 1),
    "教程": (1, 1, 1, 3, 4),
}

# 旧栏目别名映射（避免模型偶发输出旧名）
TOPIC_ALIASES = {
    "AI 编程": "开源项目",
    "Agent 工程": "开源项目",
    "社区实践": "社区热议",
    "大模型动态": "模型与产品发布",
    "前沿研究": "论文研究",
    "重大突破": "模型与产品发布",
    "行业与安全": "行业动态",
}

BANNED_WHY_PHRASES = (
    "重磅",
    "颠覆",
    "必读",
    "首个",
    "这意味着",
    "本文介绍了",
    "这篇文章介绍了",
)

OFFICIAL_FEED_IDS = {
    "openai_blog",
    "anthropic_news",
    "anthropic_engineering",
    "deepmind_blog",
    "google_ai_blog",
    "huggingface_blog",
    "github_blog",
}

MAX_PER_SOURCE_BODY = 4


def _count_chinese_chars(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", text or ""))


def _parse_int(val) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    cleaned = re.sub(r"[^\d]", "", str(val))
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def classify_source_family(item: NewsItem) -> str:
    """确定性归类来源家族，供模板色块与单源统计使用"""
    if item.source == SourceType.GITHUB:
        return "github"
    if item.source == SourceType.HACKERNEWS:
        return "hackernews"
    if item.source == SourceType.HF_PAPERS:
        return "huggingface"
    if item.source == SourceType.REDDIT:
        return "reddit"
    if item.source == SourceType.V2EX:
        return "v2ex"
    if item.source == SourceType.LINUXDO:
        return "linuxdo"
    if item.source == SourceType.X:
        return "x"
    if item.source == SourceType.RSS:
        feed_id = str(item.extra.get("feed_id") or "").lower()
        cat = str(item.extra.get("category") or "").lower()
        if cat == "official" or feed_id in OFFICIAL_FEED_IDS:
            return "official"
        if cat == "media":
            return "media"
        return "web"
    return "web"


def extract_item_metrics(item: NewsItem) -> dict:
    """仅从原始采集条目提取确定性指标，严禁依赖模型手填数字"""
    m: dict[str, int] = {}
    if item.source == SourceType.GITHUB:
        stars = _parse_int(item.extra.get("stars")) or item.score
        today = _parse_int(item.extra.get("stars_today"))
        if stars:
            m["stars"] = stars
        if today:
            m["starsToday"] = today
    elif item.source == SourceType.HF_PAPERS:
        if item.score:
            m["upvotes"] = int(item.score)
        if item.comments:
            m["comments"] = int(item.comments)
    elif item.source == SourceType.HACKERNEWS:
        if item.score:
            m["points"] = int(item.score)
        if item.comments:
            m["comments"] = int(item.comments)
    elif item.source == SourceType.V2EX:
        if item.comments:
            m["comments"] = int(item.comments)
    else:
        if item.score:
            m["points"] = int(item.score)
        if item.comments:
            m["comments"] = int(item.comments)
    return m


def _normalize_topic(raw: str, item: Optional[NewsItem] = None) -> str:
    t = (raw or "").strip()
    if t in SECTION_ORDER:
        return t
    if t in TOPIC_ALIASES:
        return TOPIC_ALIASES[t]
    if item is not None:
        if item.source == SourceType.GITHUB:
            return "开源项目"
        if item.source == SourceType.HF_PAPERS:
            return "论文研究"
        if item.source in (SourceType.V2EX, SourceType.LINUXDO, SourceType.REDDIT, SourceType.X):
            return "社区热议"
        if classify_source_family(item) == "official":
            return "模型与产品发布"
    return "行业动态"


def compute_weighted_score(
    kind: str,
    dims: Optional[dict],
    penalties: Optional[dict] = None,
    fallback_score: int = 65,
) -> int:
    """按 EA ai-daily-digest 5 维权重（sig/nov/cred/reson/act）计算 0–100 分并应用压分规则"""
    weights = SCORE_WEIGHTS.get((kind or "").strip(), SCORE_WEIGHTS["行业事件"])
    if not isinstance(dims, dict):
        return max(0, min(100, int(fallback_score)))

    def _clamp(key: str) -> float:
        raw = dims.get(key)
        try:
            return max(0.0, min(10.0, float(raw)))
        except (TypeError, ValueError):
            return 5.0

    sig = _clamp("sig")
    nov = _clamp("nov")
    cred = _clamp("cred")
    reson = _clamp("reson")
    act = _clamp("act")

    pen = penalties if isinstance(penalties, dict) else {}
    if pen.get("minor_version"):
        sig = min(sig, 3.0)
    if pen.get("marketing"):
        sig = min(sig, 2.0)
    if pen.get("teaser_only"):
        nov = min(nov, 3.0)

    ws, wn, wc, wr, wa = weights
    score = round(sig * ws + nov * wn + cred * wc + reson * wr + act * wa)
    if pen.get("clickbait"):
        score = min(score, 30)
    return max(0, min(100, int(score)))


def _clean_banned_phrases(text: str) -> tuple[str, list[str]]:
    """温和清理明显模板套话与禁用词，避免破坏正文语义"""
    cleaned = (text or "").strip()
    hits: list[str] = []
    if not cleaned:
        return "", hits
    for prefix in ("本文介绍了", "这篇文章介绍了", "这意味着，", "这意味着"):
        if cleaned.startswith(prefix):
            hits.append(prefix.rstrip("，"))
            cleaned = cleaned[len(prefix):].lstrip("，。：: ")
    for word in ("重磅", "颠覆性", "颠覆", "必读"):
        if word in cleaned:
            hits.append(word)
            cleaned = cleaned.replace(word, "")
    cleaned = re.sub(r"[，,]{2,}", "，", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ，,")
    return cleaned, hits


def _format_candidate_for_prompt(idx: int, item: NewsItem) -> dict:
    pub = item.published_at.strftime("%Y-%m-%d %H:%M UTC") if item.published_at else "ranking/unknown"
    metrics = extract_item_metrics(item)
    return {
        "id": idx,
        "source": item.source_display,
        "family": classify_source_family(item),
        "title": item.title[:180],
        "url": item.url,
        "published": pub,
        "metrics": metrics,
        "excerpt": (item.description or item.raw_excerpt or "")[:280],
    }


def _format_evidence_for_prompt(pack: EvidencePack, max_total_chars: int = 10000) -> str:
    blocks: list[str] = []
    used = 0
    for idx, src in enumerate(pack.sources, 1):
        budget = min(3500, max_total_chars - used)
        if budget < 250:
            break
        excerpt = (src.excerpt or "").strip()[:budget]
        block = (
            f"[证据 {idx}] ({src.origin} | {src.source_name or 'source'})\n"
            f"标题: {src.title}\n"
            f"URL: {src.url}\n"
            f"发布时间: {src.published_at or '未披露'}\n"
            f"摘录:\n{excerpt}\n"
        )
        blocks.append(block)
        used += len(excerpt)
    return "\n---\n".join(blocks)


def _extract_source_label_list(cluster: EventCluster) -> list[dict]:
    related: list[dict] = []
    seen = {normalize_url(cluster.primary_item.url)}
    for r in cluster.related_items[:4]:
        nu = normalize_url(r.url)
        if not r.url or not is_valid_search_url(r.url) or nu in seen:
            continue
        seen.add(nu)
        related.append(
            {
                "title": r.title[:120],
                "url": r.url,
                "source": r.source_display,
                "source_family": classify_source_family(r),
            }
        )
    return related


class EditorialPipeline:
    """对标 EA ai-daily-digest 编辑规范、保留证据取证与 URL 门禁的精简流水线"""

    def __init__(
        self,
        config: DigestConfig,
        llm_client: LLMClient,
        content_fetcher: ContentFetcher,
        web_search: Optional[ChainedWebSearch] = None,
    ):
        self.config = config
        self.llm = llm_client
        self.fetcher = content_fetcher
        self.web_search = web_search

    def run(
        self,
        source_results: list[SourceResult],
        recent_events: Optional[list[dict]] = None,
    ) -> DailyDigest:
        issue_date = self.config.today_str()
        date_display = self.config.today_display()
        recent_events = recent_events or []

        candidates: list[NewsItem] = []
        for res in source_results:
            if res.items:
                candidates.extend(res.items)

        if not candidates:
            raise RuntimeError("无可用候选资讯，无法生成日报")

        global_allowed_urls: set[str] = set()
        for item in candidates:
            for u in (item.url, item.canonical_url, item.discussion_url):
                if u and is_valid_search_url(u):
                    global_allowed_urls.add(u)

        # Stage A: 初筛、去重聚类、5 维加权评分与单源限流（<=4）
        print("  [Stage A] 候选初筛、跨源聚类与 5 维加权评分...", flush=True)
        body_clusters, brief_clusters, cluster_meta = self._stage_a_screen_and_score(
            candidates, recent_events, issue_date
        )

        # Stage B: 突发盲区补搜（权威域名）
        if self.web_search and self.web_search.search_available and self.llm.remaining_calls > 4:
            print("  [Stage B] 突发盲区补搜...", flush=True)
            extra_items = self._stage_b_breaking_gap_search(issue_date, global_allowed_urls)
            for idx, ex in enumerate(extra_items):
                global_allowed_urls.add(ex.url)
                if len(brief_clusters) < 10:
                    cid = f"breaking-{idx + 1}"
                    brief_clusters.append(
                        EventCluster(
                            cluster_id=cid,
                            primary_item=ex,
                            topic="行业动态",
                            priority_tier="A",
                            score=65,
                        )
                    )
                    cluster_meta[cid] = {
                        "item_kind": "行业事件",
                        "score": 65,
                        "first_hand": classify_source_family(ex) == "official",
                    }

        # 按分数降序，取 Top 4 作为头条 + 今日看点进入深度取证
        body_clusters.sort(key=lambda c: c.score, reverse=True)
        top_clusters = body_clusters[:4]
        rest_clusters = body_clusters[4:]

        # Stage C: 仅为 Top 4 直抓原文 + 1 次搜索规划组装 EvidencePack
        print(f"  [Stage C] 为 Top {len(top_clusters)} 重点事件拉取原文证据与补充检索...", flush=True)
        evidence_packs = self._stage_c_research_top_clusters(top_clusters, issue_date)
        for pack in evidence_packs.values():
            global_allowed_urls.update(pack.allowed_urls)

        per_cluster_urls: dict[str, set[str]] = {}
        for cluster in body_clusters:
            urls = {u for u in cluster.all_urls() if is_valid_search_url(u)}
            if cluster.cluster_id in evidence_packs:
                urls.update(evidence_packs[cluster.cluster_id].allowed_urls)
            per_cluster_urls[cluster.cluster_id] = urls
            global_allowed_urls.update(urls)

        # Stage D: 分批精简撰稿（Top 4 证据稿 + 其余分批 + 快讯标题）
        print(
            f"  [Stage D] 撰稿：{len(top_clusters)} 条重点 + {len(rest_clusters)} 条分栏 + {len(brief_clusters)} 条快讯...",
            flush=True,
        )
        top_articles = self._stage_d_write_articles(
            top_clusters,
            cluster_meta,
            issue_date,
            evidence_packs=evidence_packs,
            batch_label="top",
            use_fast_model=False,
        )
        rest_articles = self._stage_d_write_rest_batched(
            rest_clusters,
            cluster_meta,
            issue_date,
        )
        quick_briefs = self._stage_d_write_briefs(brief_clusters, issue_date)

        all_articles = top_articles + rest_articles
        if not all_articles:
            raise RuntimeError("AI 编辑流水线未产出任何有效正文条目")

        # Stage E: Top 4 批量事实核验（1 次 LLM）+ 确定性 URL 白名单 / metrics / 禁用词清洗
        print("  [Stage E] 批量事实核验与确定性 URL / 指标门禁...", flush=True)
        verification_issues: list[VerificationIssue] = []
        top_articles, verify_issues = self._stage_e_batch_verify(
            top_articles, evidence_packs
        )
        verification_issues.extend(verify_issues)

        all_articles = top_articles + rest_articles
        all_articles, gate_issues = self._enforce_deterministic_gates(
            all_articles,
            {c.cluster_id: c for c in body_clusters},
            cluster_meta,
            per_cluster_urls,
            global_allowed_urls,
        )
        verification_issues.extend(gate_issues)

        # 按最终分数降序并分配稳定锚点
        all_articles.sort(key=lambda a: (a.score if a.score is not None else 0), reverse=True)
        for idx, art in enumerate(all_articles, 1):
            art.anchor_id = f"item-{idx}"
            art.is_deep_dive = idx <= 4

        # Stage F: 纯确定性组稿（0 次 LLM 调用）
        headline_article = all_articles[0]
        headline_article.anchor_id = "lead"
        lead_cluster = next((c for c in body_clusters if c.cluster_id == headline_article.cluster_id), None)
        if lead_cluster:
            headline_article.related_sources = _extract_source_label_list(lead_cluster)

        highlights = [
            DigestBriefItem(
                index=idx + 2,
                title=art.title,
                takeaway=(art.why_it_matters or art.summary)[:80],
                category=art.source_label or art.topic,
                url=art.sources[0]["url"] if art.sources else "",
                anchor_id=art.anchor_id,
                priority_tier=art.priority_tier,
            )
            for idx, art in enumerate(all_articles[1:4])
        ]

        # 正文分栏条目包含除头条外的所有条目，或全部条目（这里把头条也保留进对应栏目吗？
        # 严格对照 EA render.mjs：headline 独立展示于头版，sections 中包含全量精选条目或不含重复头条。
        # 为避免同一篇读两遍且保持目录条数与 EA 一致，头条仍保留在对应栏目中仅限摘要，但其实 EA
        # 中 #2-#4 也在栏目卡片里，读者按栏目浏览时不会漏掉头版。这里保持与 EA 一致：
        # sections 包含 all_articles 全部，stats.categorized_count = len(all_articles)）
        total_cn_chars = sum(
            _count_chinese_chars(f"{a.title}{a.summary}{a.why_it_matters}")
            for a in all_articles
        ) + sum(_count_chinese_chars(b.title) for b in quick_briefs)

        usage = self.llm.get_usage_summary()
        active_sources = sum(
            1
            for r in source_results
            if r.status in (SourceStatus.OK, SourceStatus.DEGRADED) and r.kept_count > 0
        )

        # 如果头版之后还有正文条目，deep_dives 仅存 Top 4 以兼容旧调用（如 generate_ai_summary）
        deep_compat = all_articles[:4]
        selected_clusters = list(body_clusters) + list(brief_clusters)
        window_label = f"过去 {self.config.stream_window_hours} 小时（{self.config.timezone_name}）"

        return DailyDigest(
            issue_date=issue_date,
            date_display=date_display,
            timezone_name=self.config.timezone_name,
            headline=headline_article.title,
            editor_note="",
            brief_items=highlights,
            deep_dives=deep_compat,
            categorized_items=all_articles,
            source_results=source_results,
            verification_issues=verification_issues,
            search_providers_used=list(self.web_search.providers_used) if self.web_search else [],
            search_enabled=bool(self.web_search and self.web_search.search_available),
            ai_enabled=True,
            model_info=(
                f"{usage['model']}"
                if usage["model"] == usage["fast_model"]
                else f"{usage['model']} / {usage['fast_model']}"
            ),
            stats={
                "total_candidates": len(candidates),
                "active_sources": active_sources,
                "total_sources": len(source_results),
                "deep_dive_count": len(deep_compat),
                "categorized_count": len(all_articles),
                "brief_count": len(quick_briefs),
                "chinese_chars": total_cn_chars,
                "llm_calls": usage["calls"],
                "verification_fixes": len(verification_issues),
            },
            selected_clusters=selected_clusters,
            headline_article=headline_article,
            highlights=highlights,
            quick_briefs=quick_briefs,
            window_label=window_label,
        )

    # ==================== Stage A ====================

    def _stage_a_screen_and_score(
        self,
        candidates: list[NewsItem],
        recent_events: list[dict],
        issue_date: str,
    ) -> tuple[list[EventCluster], list[EventCluster], dict[str, dict]]:
        capped = self._balanced_cap(candidates, max_total=90)
        cand_dicts = [_format_candidate_for_prompt(i, item) for i, item in enumerate(capped)]
        target_body = min(max(self.config.max_categorized_items + 2, 12), 20)
        target_briefs = 8

        system_prompt = (
            "你是「每日AI情报站」主编，读者是一线软件工程师与 AI 实践者。"
            "你的任务是从多源候选中去噪、跨源合并同一事件，并严格按 5 维加权打分选出今日正文与快讯。"
        )

        prompt = f"""今日日期（{self.config.timezone_name}）：{issue_date}

【5 维评分规则（每项 0–10 整数）】
- sig 份量：影响面和重要性
- nov 新意：相对已有信息的增量
- cred 可信：证据是否扎实（官方一手/实测/开源代码 > 传闻）
- reson 共振：有多少独立来源和讨论热度
- act 可用：读者能否马上用上
类型 kind 取值之一：模型发布 | 产品发布 | 开源工具 | 论文 | 行业事件 | 观点讨论 | 教程
压分标记（boolean，若命中填 true）：
- minor_version（例行小版本，sig≤3）
- marketing（营销/课程/招聘，sig≤2）
- teaser_only（只有预告无实质发布，nov≤3）
- clickbait（标题党，总分≤30）

【栏目 section 取值（5 选 1）】
- 模型与产品发布
- 开源项目
- 论文研究
- 行业动态
- 社区热议

【近期已报道事件（纯复读则剔除；有实质新进展则标 is_followup=true）】
{json.dumps(recent_events[-20:], ensure_ascii=False)}

【今日候选（共 {len(cand_dicts)} 条）】
{json.dumps(cand_dicts, ensure_ascii=False)}

严格输出 JSON：
{{
  "selected": [
    {{
      "primary_id": 0,
      "related_ids": [1, 2],
      "section": "模型与产品发布|开源项目|论文研究|行业动态|社区热议",
      "kind": "模型发布|产品发布|开源工具|论文|行业事件|观点讨论|教程",
      "dims": {{"sig": 8, "nov": 7, "cred": 8, "reson": 7, "act": 5}},
      "penalties": {{"minor_version": false, "marketing": false, "teaser_only": false, "clickbait": false}},
      "first_hand": false,
      "is_followup": false,
      "selection_reason": "一句话说明入选理由"
    }}
  ],
  "brief_ids": [10, 12, 15]
}}

约束：
- selected 精选 12 到 {target_body} 个独立事件簇，同一件事务必合并进 related_ids，不要重复入选。
- 尽量均衡覆盖各栏目；同一来源（按 source 字段）在 selected 中最多 4 条。
- brief_ids 从未入选的候选中挑 5 到 {target_briefs} 条值得一句了解的快讯 id。
- 所有 id 必须是候选列表中的真实整数 id。"""

        data = self.llm.chat_json(
            prompt,
            system_prompt=system_prompt,
            temperature=0.2,
            max_tokens=4500,
            use_fast_model=True,
            stage="stage_a_cluster",
        )

        used_ids: set[int] = set()
        source_counts: dict[str, int] = {}
        body_clusters: list[EventCluster] = []
        overflow_brief_items: list[NewsItem] = []
        cluster_meta: dict[str, dict] = {}

        raw_selected = data.get("selected") if isinstance(data, dict) else []
        if isinstance(raw_selected, list):
            for idx, entry in enumerate(raw_selected):
                if not isinstance(entry, dict):
                    continue
                pid = entry.get("primary_id")
                if isinstance(pid, bool) or not isinstance(pid, int) or pid < 0 or pid >= len(capped) or pid in used_ids:
                    continue
                item = capped[pid]
                used_ids.add(pid)

                related: list[NewsItem] = []
                for rid in entry.get("related_ids") or []:
                    if not isinstance(rid, bool) and isinstance(rid, int) and 0 <= rid < len(capped) and rid not in used_ids:
                        used_ids.add(rid)
                        related.append(capped[rid])

                kind = str(entry.get("kind") or "行业事件").strip()
                score = compute_weighted_score(
                    kind,
                    entry.get("dims"),
                    entry.get("penalties"),
                    fallback_score=68,
                )
                section = _normalize_topic(str(entry.get("section") or ""), item=item)
                src_key = item.source_display.strip().lower()
                # 一手标记严格限定于官方博客/官方发布源，防止社区讨论帖误标
                first_hand = classify_source_family(item) == "official"
                tier = "breakthrough" if score >= 85 else ("S" if score >= 70 else "A")

                # 单源正文最多 4 条，超出部分顺延至快讯候选
                if len(body_clusters) >= target_body or source_counts.get(src_key, 0) >= MAX_PER_SOURCE_BODY:
                    overflow_brief_items.append(item)
                    continue

                source_counts[src_key] = source_counts.get(src_key, 0) + 1
                cid = f"evt-{idx + 1}"
                body_clusters.append(
                    EventCluster(
                        cluster_id=cid,
                        primary_item=item,
                        related_items=related,
                        topic=section,
                        priority_tier=tier,
                        is_followup=bool(entry.get("is_followup")),
                        selection_reason=str(entry.get("selection_reason") or "").strip(),
                        score=float(score),
                    )
                )
                cluster_meta[cid] = {
                    "item_kind": kind,
                    "score": score,
                    "first_hand": first_hand,
                }

        # 先解析模型明确挑选的快讯 id，避免被兜底补足误抢
        brief_clusters: list[EventCluster] = []
        raw_brief_ids = data.get("brief_ids") if isinstance(data, dict) else []
        if isinstance(raw_brief_ids, list):
            for bid in raw_brief_ids:
                if len(brief_clusters) >= 10:
                    break
                if not isinstance(bid, bool) and isinstance(bid, int) and 0 <= bid < len(capped) and bid not in used_ids:
                    used_ids.add(bid)
                    item = capped[bid]
                    cid = f"brf-{len(brief_clusters) + 1}"
                    brief_clusters.append(
                        EventCluster(
                            cluster_id=cid,
                            primary_item=item,
                            topic=_normalize_topic("", item=item),
                            priority_tier="A",
                            score=55.0,
                        )
                    )
                    cluster_meta[cid] = {
                        "item_kind": "快讯",
                        "score": 55,
                        "first_hand": classify_source_family(item) == "official",
                    }

        # 兜底：仅当模型返回严重不足（< 3 条）时从剩余候选补足，不强行注水
        min_body = min(3, len(capped))
        if len(body_clusters) < min_body:
            for idx, item in enumerate(capped):
                if idx in used_ids:
                    continue
                src_key = item.source_display.strip().lower()
                if source_counts.get(src_key, 0) >= MAX_PER_SOURCE_BODY:
                    continue
                used_ids.add(idx)
                source_counts[src_key] = source_counts.get(src_key, 0) + 1
                cid = f"evt-fb-{len(body_clusters) + 1}"
                section = _normalize_topic("", item=item)
                body_clusters.append(
                    EventCluster(
                        cluster_id=cid,
                        primary_item=item,
                        topic=section,
                        priority_tier="A",
                        score=60.0,
                    )
                )
                cluster_meta[cid] = {
                    "item_kind": "行业事件",
                    "score": 60,
                    "first_hand": classify_source_family(item) == "official",
                }
                if len(body_clusters) >= min_body:
                    break

        for item in overflow_brief_items:
            if len(brief_clusters) >= 10:
                break
            cid = f"brf-ov-{len(brief_clusters) + 1}"
            brief_clusters.append(
                EventCluster(
                    cluster_id=cid,
                    primary_item=item,
                    topic=_normalize_topic("", item=item),
                    priority_tier="A",
                    score=58.0,
                )
            )
            cluster_meta[cid] = {
                "item_kind": "快讯",
                "score": 58,
                "first_hand": classify_source_family(item) == "official",
            }

        return body_clusters, brief_clusters, cluster_meta

    @staticmethod
    def _balanced_cap(candidates: list[NewsItem], max_total: int) -> list[NewsItem]:
        if len(candidates) <= max_total:
            return candidates
        by_source: dict[str, list[NewsItem]] = {}
        for item in candidates:
            by_source.setdefault(item.source.value, []).append(item)
        picked: list[NewsItem] = []
        round_idx = 0
        while len(picked) < max_total:
            added = False
            for src_items in by_source.values():
                if round_idx < len(src_items):
                    picked.append(src_items[round_idx])
                    added = True
                    if len(picked) >= max_total:
                        break
            if not added:
                break
            round_idx += 1
        return picked

    # ==================== Stage B ====================

    def _stage_b_breaking_gap_search(self, issue_date: str, existing_urls: set[str]) -> list[NewsItem]:
        """用 1 次宽泛检索排查重磅官方发布遗漏"""
        queries = [
            f"OpenAI OR Anthropic OR Google DeepMind OR xAI model release coding agent {issue_date[:7]}",
        ]
        norm_existing = {normalize_url(u) for u in existing_urls}
        found: list[NewsItem] = []
        allowed_domains = (
            "openai.com", "anthropic.com", "deepmind.google", "blog.google",
            "github.com", "github.blog", "huggingface.co", "arxiv.org",
            "simonwillison.net", "techcrunch.com", "the-decoder.com", "x.ai",
        )
        for q in queries:
            resp = self.web_search.search(q, max_results=5)
            for src in resp.sources:
                norm_u = normalize_url(src.url)
                if norm_u in norm_existing:
                    continue
                if not any(dom in src.url.lower() for dom in allowed_domains):
                    continue
                norm_existing.add(norm_u)
                found.append(
                    NewsItem(
                        source=SourceType.SEARCH,
                        source_id="search:breaking",
                        title=src.title or src.url,
                        url=src.url,
                        description=src.snippet or src.title,
                        raw_excerpt=src.snippet,
                        extra={"source_label": f"联网补搜 ({src.provider})"},
                    )
                )
                if len(found) >= 2:
                    return found
        return found

    # ==================== Stage C ====================

    def _stage_c_research_top_clusters(
        self,
        top_clusters: list[EventCluster],
        issue_date: str,
    ) -> dict[str, EvidencePack]:
        """仅为 Top 4（头条 + 看点）并发直抓原文并做 1 轮补充搜索规划"""
        packs: dict[str, EvidencePack] = {}
        if not top_clusters:
            return packs

        with ThreadPoolExecutor(max_workers=min(4, len(top_clusters))) as executor:
            fmap = {executor.submit(self.fetcher.build_evidence_pack, c): c for c in top_clusters}
            for future in as_completed(fmap):
                cluster = fmap[future]
                try:
                    packs[cluster.cluster_id] = future.result()
                except Exception:
                    pack = EvidencePack(cluster_id=cluster.cluster_id)
                    pack.add_source(
                        EvidenceSource(
                            title=cluster.primary_item.title,
                            url=cluster.primary_item.url,
                            source_name=cluster.primary_item.source_display,
                            excerpt=cluster.primary_item.description or cluster.primary_item.title,
                        )
                    )
                    packs[cluster.cluster_id] = pack

        if not (self.web_search and self.web_search.search_available):
            return packs
        if self.llm.remaining_calls <= 5:
            return packs

        try:
            plan_items = [
                {
                    "cluster_id": c.cluster_id,
                    "title": c.primary_item.title[:160],
                    "source": c.primary_item.source_display,
                    "current_evidence_chars": sum(len(s.excerpt) for s in packs[c.cluster_id].sources),
                    "snippet": (packs[c.cluster_id].sources[0].excerpt[:320] if packs[c.cluster_id].sources else ""),
                }
                for c in top_clusters
            ]
            plan = self.llm.chat_json(
                prompt=(
                    f"今日日期：{issue_date}。请为以下头条/看点事件判断是否需要补充搜索"
                    "（仅在关键细节或社区反馈不足时给出 1 条精准查询词；证据充足则给空数组）。\n"
                    f"事件：\n{json.dumps(plan_items, ensure_ascii=False)}\n\n"
                    '输出 JSON：{"plans": [{"cluster_id": "evt-1", "queries": ["query1"]}]}'
                ),
                system_prompt="你是严谨的技术情报研究助手，擅长设计精准补充检索词。",
                temperature=0.1,
                max_tokens=1500,
                use_fast_model=True,
                stage="stage_c_plan_search",
            )
            query_map: dict[str, list[str]] = {}
            for row in (plan.get("plans") or []) if isinstance(plan, dict) else []:
                if isinstance(row, dict) and row.get("cluster_id") in packs:
                    qs = [str(q).strip() for q in (row.get("queries") or []) if str(q).strip()][:1]
                    if qs:
                        query_map[row["cluster_id"]] = qs

            def _enrich(cid: str, queries: list[str]) -> None:
                pack = packs[cid]
                for q in queries:
                    pack.search_queries.append(q)
                    resp = self.web_search.search(q, max_results=3)
                    fetched = 0
                    for src in resp.sources:
                        pack.add_source(
                            EvidenceSource(
                                title=src.title or src.url,
                                url=src.url,
                                source_name=src.provider or "web_search",
                                published_at=src.published_at,
                                excerpt=src.snippet[:1600],
                                origin="search",
                            )
                        )
                        if fetched < 1 and len(src.snippet) < 700:
                            full_text = self.fetcher.fetch_url_excerpt(src.url)
                            if full_text and len(full_text) > len(src.snippet):
                                pack.add_source(
                                    EvidenceSource(
                                        title=src.title or src.url,
                                        url=src.url,
                                        source_name=src.provider or "web_search",
                                        excerpt=full_text[:3000],
                                        origin="search",
                                    )
                                )
                                fetched += 1

            if query_map:
                with ThreadPoolExecutor(max_workers=min(4, len(query_map))) as executor:
                    futures = [executor.submit(_enrich, cid, qs) for cid, qs in query_map.items()]
                    for f in as_completed(futures):
                        try:
                            f.result()
                        except Exception:
                            continue
        except LLMBudgetExceededError:
            pass
        except Exception as exc:
            print(f"  [Stage C] 补充搜索规划异常（回退直抓证据）: {exc}")

        return packs

    # ==================== Stage D ====================

    def _stage_d_write_rest_batched(
        self,
        rest_clusters: list[EventCluster],
        cluster_meta: dict[str, dict],
        issue_date: str,
    ) -> list[DigestArticle]:
        if not rest_clusters:
            return []
        chunk_size = 7
        batches = [rest_clusters[i : i + chunk_size] for i in range(0, len(rest_clusters), chunk_size)]
        ordered: dict[int, list[DigestArticle]] = {}
        with ThreadPoolExecutor(max_workers=min(2, len(batches))) as executor:
            fmap = {
                executor.submit(
                    self._stage_d_write_articles,
                    batch,
                    cluster_meta,
                    issue_date,
                    evidence_packs=None,
                    batch_label=f"rest_{idx + 1}",
                    use_fast_model=False,
                ): idx
                for idx, batch in enumerate(batches)
            }
            for f in as_completed(fmap):
                ordered[fmap[f]] = f.result()
        out: list[DigestArticle] = []
        for idx in range(len(batches)):
            out.extend(ordered.get(idx, []))
        return out

    def _stage_d_write_articles(
        self,
        clusters: list[EventCluster],
        cluster_meta: dict[str, dict],
        issue_date: str,
        *,
        evidence_packs: Optional[dict[str, EvidencePack]] = None,
        batch_label: str = "batch",
        use_fast_model: bool = False,
    ) -> list[DigestArticle]:
        if not clusters:
            return []
        cluster_map = {c.cluster_id: c for c in clusters}
        payload_items = []
        for c in clusters:
            item = c.primary_item
            meta = cluster_meta.get(c.cluster_id, {})
            entry: dict = {
                "cluster_id": c.cluster_id,
                "section": c.topic,
                "kind": meta.get("item_kind", "行业事件"),
                "score": int(meta.get("score", c.score)),
                "source": item.source_display,
                "title": item.title,
                "url": item.url,
                "discuss_url": item.discussion_url or "",
                "metrics": extract_item_metrics(item),
                "related_urls": [r.url for r in c.related_items[:3]],
            }
            if evidence_packs and c.cluster_id in evidence_packs:
                entry["evidence"] = _format_evidence_for_prompt(
                    evidence_packs[c.cluster_id], max_total_chars=3600
                )
            else:
                entry["excerpt"] = (item.raw_excerpt or item.description or "")[:900]
            payload_items.append(entry)

        prompt = f"""今日日期：{issue_date}
请按「每日AI情报站」报刊标准，为以下 {len(payload_items)} 条情报撰写中文标题、摘要和推荐理由。

【写法硬规范】
1. title：中文、主语完整（如「OpenAI 发布 GPT-6 Cyber，自主发现并修复内核漏洞」），专有名词保留原文，<= 42 字。
2. summary：第一句直接给答案（谁做了什么、结果如何），2–3 句，**60–120 中文字**，事实与数字在前、影响在后；禁用「本文介绍了」开头。
3. why：45–70 中文字，直说它对一线开发者/读者为什么重要；**禁用「重磅」「颠覆」「必读」「首个」「这意味着」**；素材不足以支撑时留空 ""。
4. 严格忠实于给定 evidence / excerpt / metrics；未出现的数据绝对不要编造，也不要写「（原文未披露）」类括号注水废话。
5. tags：1–3 个简短中文或技术标签。
6. sources：只填输入中真实出现的 url / discuss_url / related_urls。

【输入条目】
{json.dumps(payload_items, ensure_ascii=False)}

严格输出 JSON：
{{
  "items": [
    {{
      "cluster_id": "{clusters[0].cluster_id}",
      "title": "主语完整的中文标题",
      "section": "模型与产品发布|开源项目|论文研究|行业动态|社区热议",
      "summary": "60–120 字，第一句给答案",
      "why": "45–70 字，禁用夸大词",
      "tags": ["标签1", "标签2"],
      "sources": [
        {{"title": "来源标题", "url": "真实URL", "source": "来源名"}}
      ]
    }}
  ]
}}"""

        try:
            data = self.llm.chat_json(
                prompt,
                system_prompt=(
                    "你是克制、精准的中文 AI 情报主笔，擅长用短小高密度的报刊体直陈事实与判断，绝不编造数字或链接。"
                ),
                temperature=0.25,
                max_tokens=5000,
                use_fast_model=use_fast_model,
                stage=f"stage_d_write_{batch_label}",
            )
            results: list[DigestArticle] = []
            seen_cids: set[str] = set()
            for row in (data.get("items") or []) if isinstance(data, dict) else []:
                if not isinstance(row, dict):
                    continue
                cid = str(row.get("cluster_id") or "").strip()
                cluster = cluster_map.get(cid)
                if not cluster or cid in seen_cids:
                    continue
                seen_cids.add(cid)
                meta = cluster_meta.get(cid, {})
                results.append(
                    DigestArticle(
                        title=str(row.get("title") or cluster.primary_item.title).strip(),
                        topic=_normalize_topic(str(row.get("section") or cluster.topic), item=cluster.primary_item),
                        tags=[str(t).strip() for t in (row.get("tags") or []) if str(t).strip()][:3],
                        summary=str(row.get("summary") or "").strip(),
                        why_it_matters=str(row.get("why") or "").strip(),
                        sources=row.get("sources") if isinstance(row.get("sources"), list) else [],
                        priority_tier=cluster.priority_tier,
                        is_followup=cluster.is_followup,
                        cluster_id=cid,
                        score=int(meta.get("score", cluster.score)),
                        first_hand=bool(meta.get("first_hand", False)),
                        also_reported=len(cluster.related_items),
                        item_kind=str(meta.get("item_kind") or ""),
                    )
                )
            return results
        except LLMBudgetExceededError:
            return []
        except Exception as exc:
            print(f"  [Stage D] 批次 {batch_label} 撰稿异常（跳过该批）: {exc}")
            return []

    def _stage_d_write_briefs(
        self,
        brief_clusters: list[EventCluster],
        issue_date: str,
    ) -> list[DigestBriefItem]:
        if not brief_clusters:
            return []
        payload = [
            {
                "id": c.cluster_id,
                "source": c.primary_item.source_display,
                "title": c.primary_item.title[:160],
                "excerpt": (c.primary_item.description or "")[:200],
            }
            for c in brief_clusters
        ]
        title_map: dict[str, str] = {}
        if self.llm.remaining_calls > 1:
            try:
                res = self.llm.chat_json(
                    prompt=(
                        f"今日日期：{issue_date}。请将以下全部 {len(payload)} 条快讯逐一改写为简洁的一句话中文标题"
                        "（必须返回全部 id，不得遗漏；每条 16–40 字，主语完整、专有名词保留原文；"
                        "若原标题是 URL/域名路径，请依据 excerpt 提炼人类可读中文标题；禁用夸大词与未出现数字）。\n"
                        f"{json.dumps(payload, ensure_ascii=False)}\n"
                        '输出严格 JSON：{"briefs": [{"id": "brf-1", "title": "..."}]}'
                    ),
                    system_prompt="你是简洁的技术快讯编辑，必须逐条返回全部输入 id，忠实原文，不编造。",
                    temperature=0.2,
                    max_tokens=2500,
                    use_fast_model=True,
                    stage="stage_d_briefs",
                )
                for row in (res.get("briefs") or []) if isinstance(res, dict) else []:
                    if isinstance(row, dict) and row.get("id") and row.get("title"):
                        title_map[str(row["id"]).strip()] = str(row["title"]).strip()
            except Exception as exc:
                print(f"  [Stage D] 快讯标题生成异常（使用原标题兜底）: {exc}")

        briefs: list[DigestBriefItem] = []
        for idx, c in enumerate(brief_clusters, 1):
            item = c.primary_item
            raw_title = title_map.get(c.cluster_id) or item.title
            if re.match(r"^(?:https?://|reddit\.com/|x\.com/|twitter\.com/)", raw_title.strip(), flags=re.IGNORECASE):
                fallback = (item.description or "").strip().splitlines()[0][:48] if item.description else ""
                if fallback and not re.match(r"^https?://", fallback, flags=re.IGNORECASE):
                    raw_title = fallback
            clean_title, _ = _clean_banned_phrases(raw_title)
            briefs.append(
                DigestBriefItem(
                    index=idx,
                    title=clean_title or item.title,
                    takeaway=item.source_display,
                    category=classify_source_family(item),
                    url=item.url,
                    priority_tier="A",
                )
            )
        return briefs

    # ==================== Stage E ====================

    def _stage_e_batch_verify(
        self,
        top_articles: list[DigestArticle],
        evidence_packs: dict[str, EvidencePack],
    ) -> tuple[list[DigestArticle], list[VerificationIssue]]:
        """合并成 1 次 Fast Model 批量核验 Top 4 草稿，兼顾质量与调用成本"""
        issues: list[VerificationIssue] = []
        pairs = []
        for art in top_articles:
            pack = evidence_packs.get(art.cluster_id)
            if not pack:
                continue
            pairs.append(
                {
                    "cluster_id": art.cluster_id,
                    "draft": {
                        "title": art.title,
                        "summary": art.summary,
                        "why": art.why_it_matters,
                    },
                    "evidence": _format_evidence_for_prompt(pack, max_total_chars=2400),
                }
            )
        if not pairs or self.llm.remaining_calls <= 0:
            return top_articles, issues

        prompt = f"""请逐条对照【evidence】核验【draft】（共 {len(pairs)} 条重点稿件）。
检查：
1. 数字、参数、日期、专有名词、开源协议是否与证据一致；
2. 是否把社区猜测写成官方定论；
3. 是否出现禁用词（重磅/颠覆/必读/首个/这意味着）。

若某条全部准确，不要放进 revisions；仅对有偏差的条目输出 revised 字段（保持 60–120 字摘要和 45–70 字 why，禁止括号注水废话）。

【待核验条目】
{json.dumps(pairs, ensure_ascii=False)}

输出严格 JSON：
{{
  "issues": [
    {{"cluster_id": "evt-1", "severity": "high|medium|low", "claim": "原表述", "problem": "偏差说明", "action_taken": "fixed|downgraded|removed"}}
  ],
  "revisions": [
    {{"cluster_id": "evt-1", "title": "...", "summary": "...", "why": "..."}}
  ]
}}"""

        try:
            res = self.llm.chat_json(
                prompt,
                system_prompt="你是冷峻的事实核查编辑，宁可删去无据细节也绝不放行夸大或失实数字。",
                temperature=0.0,
                max_tokens=3600,
                use_fast_model=True,
                stage="stage_e_verify_batch",
            )
            art_map = {a.cluster_id: a for a in top_articles}
            for rev in (res.get("revisions") or []) if isinstance(res, dict) else []:
                if not isinstance(rev, dict):
                    continue
                art = art_map.get(str(rev.get("cluster_id") or "").strip())
                if not art:
                    continue
                if isinstance(rev.get("title"), str) and rev["title"].strip():
                    art.title = rev["title"].strip()
                if isinstance(rev.get("summary"), str) and rev["summary"].strip():
                    art.summary = rev["summary"].strip()
                if isinstance(rev.get("why"), str):
                    art.why_it_matters = rev["why"].strip()

            for raw_iss in (res.get("issues") or []) if isinstance(res, dict) else []:
                if not isinstance(raw_iss, dict):
                    continue
                cid = str(raw_iss.get("cluster_id") or "").strip()
                art = art_map.get(cid)
                issues.append(
                    VerificationIssue(
                        severity=str(raw_iss.get("severity") or "medium"),
                        claim=str(raw_iss.get("claim") or "")[:160],
                        problem=str(raw_iss.get("problem") or "")[:200],
                        action_taken=str(raw_iss.get("action_taken") or "fixed"),
                        article_title=art.title if art else cid,
                    )
                )
        except LLMBudgetExceededError:
            pass
        except Exception as exc:
            print(f"  [Stage E] 批量事实核验异常（继续执行确定性 URL 门禁）: {exc}")

        return top_articles, issues

    @staticmethod
    def _enforce_deterministic_gates(
        articles: list[DigestArticle],
        cluster_map: dict[str, EventCluster],
        cluster_meta: dict[str, dict],
        per_cluster_allowed: dict[str, set[str]],
        global_allowed: set[str],
    ) -> tuple[list[DigestArticle], list[VerificationIssue]]:
        """确定性代码校验：URL 白名单过滤、原始指标直填、来源归类与禁用词清洗"""
        issues: list[VerificationIssue] = []
        norm_global = {normalize_url(u): u for u in global_allowed if u}
        cleaned: list[DigestArticle] = []

        for art in articles:
            cluster = cluster_map.get(art.cluster_id)
            meta = cluster_meta.get(art.cluster_id, {})
            local_allowed = set(per_cluster_allowed.get(art.cluster_id, set()))
            if cluster:
                local_allowed.update(u for u in cluster.all_urls() if is_valid_search_url(u))
            norm_local = {normalize_url(u): u for u in local_allowed if u}

            valid_sources: list[dict] = []
            seen_norm: set[str] = set()
            for src in art.sources or []:
                if not isinstance(src, dict):
                    continue
                raw_url = str(src.get("url") or "").strip()
                norm_u = normalize_url(raw_url)
                matched = (
                    raw_url if raw_url in local_allowed
                    else norm_local.get(norm_u)
                    or (raw_url if raw_url in global_allowed else norm_global.get(norm_u))
                )
                if matched:
                    if norm_u not in seen_norm:
                        seen_norm.add(norm_u)
                        valid_sources.append(
                            {
                                "title": str(src.get("title") or art.title).strip()[:120],
                                "url": matched,
                                "source": str(src.get("source") or "").strip()[:40],
                            }
                        )
                elif raw_url:
                    issues.append(
                        VerificationIssue(
                            severity="high",
                            claim=raw_url[:160],
                            problem="引用链接不在证据白名单中，疑似模型编造 URL",
                            action_taken="removed",
                            article_title=art.title,
                        )
                    )

            if cluster:
                primary = cluster.primary_item
                if not valid_sources:
                    valid_sources.append(
                        {
                            "title": primary.title[:120],
                            "url": primary.url,
                            "source": primary.source_display,
                        }
                    )
                # 确定性填充来源元信息与真实指标，防止模型虚构 Star/得分/评论数
                art.source_family = classify_source_family(primary)
                art.source_label = primary.source_display
                art.discuss_url = (
                    primary.discussion_url
                    if primary.discussion_url and is_valid_search_url(primary.discussion_url) and primary.discussion_url != primary.url
                    else ""
                )
                art.metrics = extract_item_metrics(primary)
                art.also_reported = len(cluster.related_items)
                art.first_hand = art.source_family == "official"
                art.score = int(meta.get("score", cluster.score))
                art.priority_tier = "breakthrough" if art.score >= 85 else ("S" if art.score >= 70 else "A")
                if not art.title:
                    art.title = primary.title
                if not art.summary:
                    art.summary = (primary.description or primary.title)[:160]
                # 确保主来源链接排在第一位（点击标题直达原文）
                pnorm = normalize_url(primary.url)
                if not any(normalize_url(s["url"]) == pnorm for s in valid_sources):
                    valid_sources.insert(
                        0,
                        {"title": primary.title[:120], "url": primary.url, "source": primary.source_display},
                    )
                else:
                    valid_sources.sort(key=lambda s: 0 if normalize_url(s["url"]) == pnorm else 1)

            art.sources = valid_sources[:4]

            # 轻量清理禁用套话
            clean_why, why_hits = _clean_banned_phrases(art.why_it_matters)
            if why_hits:
                art.why_it_matters = clean_why
                issues.append(
                    VerificationIssue(
                        severity="low",
                        claim="、".join(why_hits),
                        problem="推荐理由命中禁用夸大词/套话，已自动清理",
                        action_taken="fixed",
                        article_title=art.title,
                    )
                )
            clean_sum, _ = _clean_banned_phrases(art.summary)
            art.summary = clean_sum

            cleaned.append(art)

        return cleaned, issues
