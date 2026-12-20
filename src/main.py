"""
Tech Digest Daily - 主程序入口
支持 PYTHONPATH=src python src/main.py 或 cd src && python main.py
流程：
1. 解析配置与规则代理 HTTP 客户端、多服务联网搜索降级链
2. 多源并发采集 + 分源时间窗口过滤 + 内存与历史去重
3. 六阶段 AI 深度编辑与事实核验流水线（默认 AI 不可用时严格失败退出，不发空壳邮件）
4. 温暖纸质杂志风 HTML 渲染（95 KB 防裁剪门禁）与预览保存
5. 非 dry_run 模式下发送邮件并持久化更新 data/history.json
"""

from pathlib import Path
import os
import sys

# 确保兼容 cd src && python main.py 以及 PYTHONPATH=src python src/main.py
SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ai.llm_client import LLMClient, LLMConfigError
from ai.summarizer import build_raw_fallback_digest, generate_daily_digest
from config import DigestConfig
from core.logger import logger
from dedup.history import HistoryDedup
from dedup.memory import MemoryDedup
from email_sender import render_daily_digest_html, save_preview_html, send_daily_digest
from models import SourceResult, SourceStatus
from research.content_fetcher import ContentFetcher
from research.search import build_web_search
from sources.depth_fetcher import enrich_results
from sources.registry import fetch_all_sources
from utils.http_client import RuleProxyHTTPClient


def apply_dedup(
    results: list[SourceResult],
    config: DigestConfig,
) -> tuple[list[SourceResult], HistoryDedup | None]:
    """应用跨源内存去重与持久化历史去重"""
    memory_dedup = MemoryDedup()
    history_dedup = None
    if config.enable_history_dedup:
        history_dedup = HistoryDedup(
            history_file=str(config.history_file),
            retention_days=config.history_retention_days,
            timezone_name=config.timezone_name,
        )

    deduped_results: list[SourceResult] = []
    for res in results:
        if not res.items:
            deduped_results.append(res)
            continue

        items = memory_dedup.filter_duplicates(res.items)
        if history_dedup:
            before = len(items)
            items = history_dedup.filter_sent(items)
            removed = before - len(items)
            if removed > 0:
                logger.info(f"历史去重 {res.source_name}: 过滤 {removed} 条已发内容")

        new_status = res.status
        if len(items) == 0 and new_status == SourceStatus.OK:
            new_status = SourceStatus.EMPTY

        deduped_results.append(
            SourceResult(
                source=res.source,
                items=items,
                success=res.success,
                error_message=res.error_message,
                source_id=res.source_id,
                source_name=res.source_name,
                status=new_status,
                fetched_count=res.fetched_count,
                kept_count=len(items),
                via_fallback=res.via_fallback,
                sub_statuses=res.sub_statuses,
            )
        )
    return deduped_results, history_dedup


def run_digest(config: DigestConfig) -> int:
    """主编排函数，返回进程退出码"""
    logger.header(f"Tech Digest Daily - {config.today_display()} ({config.timezone_name})")

    if not config.dry_run and not config.to_email:
        logger.error("非 dry_run 模式必须设置 TO_EMAIL 环境变量")
        return 1

    # 初始化规则代理 HTTP 客户端
    http_client = RuleProxyHTTPClient(
        proxy_url=config.source_proxy_url,
        proxy_domains=config.proxy_domains,
    )

    # 先初始化 LLM 客户端（若启用 AI）
    llm_client: LLMClient | None = None
    if config.enable_ai_summary:
        try:
            llm_client = LLMClient(
                api_key=config.llm_api_key,
                api_url=config.llm_api_url,
                model=config.llm_model,
                fast_model=config.llm_fast_model,
                max_calls=config.max_llm_calls,
                debug_log=config.llm_debug_log,
            )
        except LLMConfigError as exc:
            if config.allow_no_ai_fallback:
                logger.warning(f"LLM 配置缺失 ({exc})，按 ALLOW_NO_AI_FALLBACK=true 降级为纯采集模式")
                llm_client = None
            else:
                logger.error(f"启用 AI 但 LLM 配置无效: {exc}（若需无 AI 降级请显式设置 ALLOW_NO_AI_FALLBACK=true）")
                return 1

    # 初始化多服务联网搜索降级链
    web_search = build_web_search(
        config=config,
        http_client=http_client,
        native_search_fn=(llm_client.native_web_search if llm_client else None),
    )

    logger.info(f"运行模式: {'DRY_RUN 预览（不发件/不写历史）' if config.dry_run else '正式投递'}")
    logger.info(
        f"AI 流水线: {'启用 (' + llm_client.model + ' / fast=' + llm_client.fast_model + ')' if llm_client else '禁用'}"
    )
    logger.info(
        f"联网搜索链: {', '.join(web_search.configured_providers) if web_search.search_available else '未配置（仅直抓原文）'}"
    )
    logger.info(f"规则代理: {'已配置' if config.source_proxy_url else '未配置（直连）'}")

    # Step 1: 并发采集多源数据
    logger.section("正在并发采集多源资讯...")
    raw_results = fetch_all_sources(config, http_client=http_client, web_search=web_search)
    for r in raw_results:
        st = r.status.value if r.status else "unknown"
        msg = f" [{r.error_message}]" if r.error_message else ""
        logger.info(f"  - {r.source_name}: status={st}, fetched={r.fetched_count}, kept={r.kept_count}{msg}")

    if not any(r.kept_count > 0 for r in raw_results):
        logger.error("所有数据源均未获取到有效内容")
        return 1

    # Step 2: 内存与历史去重
    logger.section("正在执行跨源与历史去重...")
    results, history_dedup = apply_dedup(raw_results, config)
    total_candidates = sum(r.kept_count for r in results)
    logger.info(f"去重后可用候选总数: {total_candidates}")
    if total_candidates == 0:
        logger.warning("去重后无新内容，跳过生成与发送")
        return 0

    # 为榜单类/论文类补充基础元数据
    content_fetcher = ContentFetcher(http_client=http_client, github_token=config.github_token)
    try:
        enrich_results(results, github_token=config.github_token, http_client=http_client)
    except Exception as exc:
        logger.warning(f"基础原文预拉取出现异常（继续执行）: {exc}")

    # Step 3: 生成日报内容
    recent_events = history_dedup.get_recent_events() if history_dedup else []
    digest = None
    if config.enable_ai_summary and llm_client is not None:
        logger.section("正在运行六阶段 AI 深度编辑与事实核验流水线...")
        try:
            digest = generate_daily_digest(
                config=config,
                source_results=results,
                llm_client=llm_client,
                content_fetcher=content_fetcher,
                web_search=web_search,
                recent_events=recent_events,
            )
            logger.info(
                f"AI 成稿完成: 深度 {len(digest.deep_dives)} 篇, 分类 {len(digest.categorized_items)} 条, "
                f"约 {digest.stats.get('chinese_chars', 0)} 中文字, LLM 调用 {digest.stats.get('llm_calls', 0)} 次"
            )
        except Exception as exc:
            if config.allow_no_ai_fallback:
                logger.warning(f"AI 流水线失败 ({exc})，按 ALLOW_NO_AI_FALLBACK=true 降级为纯采集日报")
                digest = build_raw_fallback_digest(
                    config,
                    results,
                    reason=f"AI 流水线本次不可用（{type(exc).__name__}），按降级策略展示原始采集汇总。",
                )
            else:
                logger.error(f"AI 主链路失败，严格终止（不发送空壳降级邮件、不更新历史）: {exc}")
                return 1
    else:
        digest = build_raw_fallback_digest(config, results)

    # Step 4: 渲染温暖纸质杂志风 HTML 并输出本地预览
    logger.section("正在渲染 HTML 邮件模板...")
    html_content = render_daily_digest_html(digest)
    html_bytes = len(html_content.encode("utf-8"))
    preview_path = save_preview_html(html_content, config.output_dir)
    logger.info(f"HTML 渲染完成: {html_bytes:,} 字节 ({html_bytes / 1024:.1f} KB) -> {preview_path}")

    if config.dry_run:
        logger.info("DRY_RUN 模式完成：已保存预览 HTML，跳过发件与 history.json 更新")
        return 0

    # Step 5: 发送邮件并更新历史
    logger.section("正在发送日报邮件...")
    sent = send_daily_digest(digest, config, html_content=html_content)
    if not sent:
        logger.error("邮件发送失败，不更新 history.json")
        return 1

    if history_dedup:
        history_dedup.mark_clusters_sent(
            clusters=digest.selected_clusters,
            articles=digest.deep_dives + digest.categorized_items,
            issue_date=digest.issue_date,
        )
        history_dedup.save()

    logger.info("任务圆满完成！")
    return 0


def main() -> None:
    config = DigestConfig.from_env()
    sys.exit(run_digest(config))


if __name__ == "__main__":
    main()
