"""
极简现代报刊风 HTML 邮件模板（对齐 EA ai-daily-digest 视觉语言，100% 邮箱兼容）
兼容 QQ 邮箱、Gmail、Outlook（Desktop MSO + Web + Mobile）：
- 纯 table 单栏布局 + <!--[if mso]> 680px 居中，无 Flexbox / Grid / JS / CSS 变量 / color-mix / 外链资源
- 纸感报头 + 一行统计 -> 今日头条 + 今日看点 + 版面导航 -> 01–05 分栏正文 -> 快讯 -> 来源健康胶囊与脚注
- 全部内容严格 html.escape(..., quote=True) 与安全 URL 校验
- 严格 95 KB (95,000 bytes) UTF-8 体积门禁，防止 Gmail 102 KB 硬裁剪
"""

from datetime import date
from html import escape
from typing import Optional
import re

from models import (
    DailyDigest,
    DigestArticle,
    DigestBriefItem,
    SourceResult,
    SourceStatus,
)


MAX_HTML_BYTES = 95_000

SECTION_ORDER = (
    "模型与产品发布",
    "开源项目",
    "论文研究",
    "行业动态",
    "社区热议",
)

# 兼容旧栏目归并到 5 大报刊栏目
_TOPIC_MAP = {
    "AI 编程": "开源项目",
    "Agent 工程": "开源项目",
    "社区实践": "社区热议",
    "大模型动态": "模型与产品发布",
    "前沿研究": "论文研究",
    "重大突破": "模型与产品发布",
}

# 来源家族固定十六进制色（文字色, 浅底色），零 color-mix / CSS 变量
SOURCE_COLORS: dict[str, tuple[str, str]] = {
    "github": ("#24292F", "#ECEFF2"),
    "hackernews": ("#C75116", "#FCF0E8"),
    "huggingface": ("#9B6A00", "#FBF4E2"),
    "reddit": ("#C23E1A", "#FBEDE8"),
    "v2ex": ("#324E6A", "#ECF1F6"),
    "linuxdo": ("#266B4D", "#E9F4EF"),
    "x": ("#2B3238", "#EEF0F2"),
    "official": ("#176B75", "#E8F3F4"),
    "media": ("#5B4D91", "#F0EEF8"),
    "web": ("#4F5A60", "#EFF2F3"),
}

_WEEKDAY_CN = ("一", "二", "三", "四", "五", "六", "日")


def _esc(text: Optional[str]) -> str:
    return escape(str(text or ""), quote=True)


def _safe_href(url: Optional[str]) -> str:
    raw = (url or "").strip()
    if raw.startswith("#") and re.match(r"^#[A-Za-z0-9_-]+$", raw):
        return raw
    if raw.startswith(("http://", "https://")):
        return escape(raw, quote=True)
    return "#"


def _is_valid_http(url: Optional[str]) -> bool:
    return (url or "").strip().startswith(("http://", "https://"))


def _format_date_with_weekday(issue_date: str, fallback: str) -> str:
    try:
        d = date.fromisoformat((issue_date or "").strip()[:10])
        return f"{d.year} 年 {d.month} 月 {d.day} 日 · 星期{_WEEKDAY_CN[d.weekday()]}"
    except Exception:
        return fallback


def _fmt_num(val) -> str:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return ""
    if n >= 10000:
        return f"{n / 1000:.1f}k"
    return f"{n:,}"


def _sanitize_status_note(note: str) -> str:
    """清洗冗长底层异常栈与环境变量名，保留清晰简短说明"""
    text = (note or "").strip()
    if not text:
        return ""
    if "HTTPSConnectionPool" in text or "HTTPConnectionPool" in text:
        if "timed out" in text.lower() or "ConnectTimeout" in text or "ReadTimeout" in text:
            return "请求超时（目标站点连接受限）"
        if "SSLError" in text or "SSL" in text:
            return "TLS 握手失败（代理或目标站点异常）"
        return "网络连接失败"
    text = re.sub(r"\b[A-Z][A-Z0-9_]*_(?:TOKEN|KEY|SECRET|COOKIE|PASSWORD)\b", "接口凭据", text)
    return (text[:86].rstrip() + "…") if len(text) > 88 else text


def _infer_family(label_or_family: str) -> str:
    raw = (label_or_family or "").strip().lower()
    if raw in SOURCE_COLORS:
        return raw
    if "github" in raw:
        return "github"
    if "hacker news" in raw or raw == "hn":
        return "hackernews"
    if "hugging" in raw or raw.startswith("hf"):
        return "huggingface"
    if "reddit" in raw:
        return "reddit"
    if "v2ex" in raw:
        return "v2ex"
    if "linux" in raw:
        return "linuxdo"
    if raw in ("x", "twitter") or "x (" in raw:
        return "x"
    if any(k in raw for k in ("openai", "anthropic", "deepmind", "google ai")):
        return "official"
    if any(k in raw for k in ("decoder", "techcrunch", "量子位", "qbitai", "willison", "latent")):
        return "media"
    return "web"


def _source_badge(family: str, label: str, first_hand: bool = False) -> str:
    key = family if family in SOURCE_COLORS else _infer_family(family or label)
    fg, bg = SOURCE_COLORS.get(key, SOURCE_COLORS["web"])
    badge = (
        f'<span style="display:inline-block;padding:1px 7px;font-size:11.5px;font-weight:700;'
        f'line-height:1.45;color:{fg};background-color:{bg};border-radius:4px;vertical-align:middle;">'
        f'{_esc(label or key)}</span>'
    )
    if first_hand:
        badge += (
            ' <span style="display:inline-block;padding:0 5px;font-size:10.5px;font-weight:600;'
            'line-height:1.5;color:#2F7D5C;border:1px solid #2F7D5C;border-radius:3px;'
            'vertical-align:middle;">一手</span>'
        )
    return badge


def _score_pill(score: Optional[int]) -> str:
    if score is None:
        return ""
    if score >= 85:
        fg, bg = "#B3402A", "#F8ECE9"
    elif score >= 70:
        fg, bg = "#176B75", "#EDF4F5"
    else:
        fg, bg = "#657176", "#F1F3F2"
    return (
        f'<span style="display:inline-block;padding:1px 8px;font-size:11.5px;font-weight:700;'
        f'line-height:1.45;color:{fg};background-color:{bg};border-radius:999px;white-space:nowrap;">'
        f'<span style="font-weight:500;font-size:10.5px;">重要度 </span>{_esc(score)}</span>'
    )


def _metrics_html(art: DigestArticle) -> str:
    m = art.metrics or {}
    parts: list[str] = []
    if m.get("points"):
        parts.append(f'<span>&#9650; {_fmt_num(m["points"])}</span>')
    if m.get("upvotes"):
        parts.append(f'<span>&#9650; {_fmt_num(m["upvotes"])}</span>')
    if m.get("comments"):
        parts.append(f'<span>{_fmt_num(m["comments"])} 评论</span>')
    if m.get("stars"):
        parts.append(f'<span>&#9733; {_fmt_num(m["stars"])}</span>')
    if m.get("starsToday"):
        parts.append(
            f'<span style="color:#2F7D5C;font-weight:700;">+{_fmt_num(m["starsToday"])} 今日</span>'
        )
    if not parts and art.key_metrics:
        parts.append(f'<span>{_esc(art.key_metrics[:40])}</span>')
    return "&nbsp;&nbsp;".join(parts)


def _links_html(primary_url: str, discuss_url: str) -> str:
    parts: list[str] = []
    if _is_valid_http(primary_url):
        parts.append(
            f'<a href="{_safe_href(primary_url)}" target="_blank" '
            f'style="color:#176B75;font-weight:700;text-decoration:none;white-space:nowrap;">原文</a>'
        )
    if _is_valid_http(discuss_url) and discuss_url.strip() != primary_url.strip():
        parts.append(
            f'<a href="{_safe_href(discuss_url)}" target="_blank" '
            f'style="color:#176B75;font-weight:700;text-decoration:none;white-space:nowrap;">讨论</a>'
        )
    return "&nbsp;&nbsp;".join(parts)


def _compact_html(html: str) -> str:
    html = re.sub(r">\s+<", "><", html)
    html = re.sub(r"[ \t]{2,}", " ", html)
    return html.strip()


class EditorialEmailTemplate:
    """极简现代报刊风 HTML 邮件模板（100% 邮箱客户端兼容）"""

    def render(self, digest: DailyDigest) -> str:
        html = self._build_html(digest, compact_level=0)
        size = len(html.encode("utf-8"))
        if size <= MAX_HTML_BYTES:
            return html

        html_c1 = _compact_html(self._build_html(digest, compact_level=1))
        if len(html_c1.encode("utf-8")) <= MAX_HTML_BYTES:
            print(
                f"  [Template] 邮件体积超 95KB ({size}B)，已触发轻量紧凑化 -> {len(html_c1.encode('utf-8'))}B",
                flush=True,
            )
            return html_c1

        html_c2 = _compact_html(self._build_html(digest, compact_level=2))
        final_size = len(html_c2.encode("utf-8"))
        print(f"  [Template] 邮件体积触发深度紧凑化: {size}B -> {final_size}B", flush=True)
        return html_c2

    def _collect_sections(self, digest: DailyDigest) -> tuple[Optional[DigestArticle], list[tuple[str, list[DigestArticle]]], list[DigestBriefItem], list[DigestBriefItem]]:
        """统一整理头版头条、看点、分栏正文与快讯（兼容新版和旧版 DailyDigest 构造）"""
        all_items: list[DigestArticle] = list(digest.categorized_items or [])
        if not all_items and digest.deep_dives:
            all_items = list(digest.deep_dives)
        elif digest.deep_dives and digest.headline_article is None:
            seen_ids = {id(a) for a in all_items}
            existing_titles = {a.title for a in all_items}
            merged = list(all_items)
            for d in digest.deep_dives:
                if id(d) not in seen_ids and d.title not in existing_titles:
                    merged.insert(0, d)
            all_items = merged

        lead = digest.headline_article
        if lead is None and all_items:
            lead = all_items[0]

        highlights = list(digest.highlights or [])
        if not highlights and digest.brief_items:
            highlights = list(digest.brief_items)[:4]

        quick_briefs = list(digest.quick_briefs or [])

        grouped: dict[str, list[DigestArticle]] = {}
        for art in all_items:
            norm_topic = _TOPIC_MAP.get(art.topic, art.topic) or "行业动态"
            grouped.setdefault(norm_topic, []).append(art)

        ordered: list[tuple[str, list[DigestArticle]]] = []
        for name in SECTION_ORDER:
            if grouped.get(name):
                ordered.append((name, grouped.pop(name)))
        for name, items in grouped.items():
            if items:
                ordered.append((name, items))

        return lead, ordered, highlights, quick_briefs

    def _build_html(self, digest: DailyDigest, compact_level: int = 0) -> str:
        lead, sections, highlights, quick_briefs = self._collect_sections(digest)
        item_count = sum(len(items) for _, items in sections)
        brief_count = len(quick_briefs)
        est_minutes = max(3, round((item_count * 40 + brief_count * 8) / 60))

        header_html = self._render_masthead(digest, item_count, brief_count, est_minutes)
        front_html = self._render_front(digest, lead, highlights, sections, brief_count, compact_level=compact_level)
        sections_html = self._render_sections(sections, compact_level=compact_level)
        briefs_html = self._render_briefs(quick_briefs) if compact_level < 2 else ""
        sources_html = self._render_sources_and_footer(digest)

        preheader = _esc(f"{digest.date_display} AI 情报日报：{digest.headline[:90]}")

        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="X-UA-Compatible" content="IE=edge">
<title>AI 情报日报 · {_esc(digest.issue_date)}</title>
<style type="text/css">
@media only screen and (max-width:480px){{
  .td-outer{{padding:0 !important;}}
  .td-pad{{padding-left:16px !important;padding-right:16px !important;}}
  .td-title{{font-size:26px !important;}}
  .td-lead-h{{font-size:21px !important;line-height:1.3 !important;}}
  .td-sec-h{{font-size:19px !important;}}
}}
</style>
</head>
<body style="margin:0;padding:0;background-color:#F3F1EC;color:#202A30;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','HarmonyOS Sans SC','Hiragino Sans GB','Microsoft YaHei','Noto Sans CJK SC',Arial,sans-serif;-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;font-size:1px;line-height:1px;">{preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#F3F1EC;width:100%;">
<tr>
<td align="center" class="td-outer" style="padding:18px 10px;">
<!--[if mso]><table role="presentation" width="680" cellpadding="0" cellspacing="0" border="0" align="center"><tr><td><![endif]-->
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:680px;width:100%;background-color:#FAF9F6;">
{header_html}
{front_html}
{sections_html}
{briefs_html}
{sources_html}
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td>
</tr>
</table>
</body>
</html>"""

    def _render_masthead(
        self,
        digest: DailyDigest,
        item_count: int,
        brief_count: int,
        est_minutes: int,
    ) -> str:
        date_label = _format_date_with_weekday(digest.issue_date, digest.date_display)
        ok_cnt = sum(
            1
            for r in digest.source_results
            if (r.status or SourceStatus.OK) in (SourceStatus.OK, SourceStatus.DEGRADED, SourceStatus.EMPTY)
        )
        bad_cnt = sum(
            1
            for r in digest.source_results
            if (r.status or SourceStatus.OK) in (SourceStatus.FAILED, SourceStatus.UNCONFIGURED)
        )

        stat_parts = [
            f'<span style="display:inline-block;white-space:nowrap;margin-right:14px;"><b style="font-size:15.5px;color:#202A30;">{item_count}</b> 条精选</span>',
        ]
        if brief_count:
            stat_parts.append(f'<span style="display:inline-block;white-space:nowrap;margin-right:14px;"><b style="font-size:15.5px;color:#202A30;">{brief_count}</b> 条快讯</span>')
        stat_parts.append(f'<span style="display:inline-block;white-space:nowrap;margin-right:14px;"><b style="font-size:15.5px;color:#202A30;">{ok_cnt}</b> 个来源可用</span>')
        if bad_cnt:
            stat_parts.append(f'<span style="display:inline-block;white-space:nowrap;margin-right:14px;"><b style="font-size:15.5px;color:#B3402A;">{bad_cnt}</b> 个来源缺失</span>')
        stat_parts.append(f'<span style="display:inline-block;white-space:nowrap;">约 {est_minutes} 分钟读完</span>')

        note_html = (
            f'<div style="margin-top:8px;font-size:13px;line-height:1.55;color:#657176;">{_esc(digest.editor_note)}</div>'
            if digest.editor_note
            else ""
        )

        return f"""<tr>
<td class="td-pad" style="padding:26px 28px 14px 28px;border-bottom:2px solid #202A30;background-color:#FAF9F6;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
<tr>
<td valign="bottom" style="padding:0;">
<h1 class="td-title" style="margin:0;font-size:30px;line-height:1.12;font-weight:900;letter-spacing:-0.4px;color:#202A30;">AI 情报日报</h1>
</td>
<td valign="bottom" align="right" style="padding:0 0 2px 12px;font-size:12.5px;color:#657176;white-space:nowrap;">{_esc(date_label)}</td>
</tr>
</table>
<div style="margin-top:11px;font-size:12.5px;line-height:1.75;color:#3D4A51;">{"".join(stat_parts)}</div>
{note_html}
</td>
</tr>"""

    def _render_front(
        self,
        digest: DailyDigest,
        lead: Optional[DigestArticle],
        highlights: list[DigestBriefItem],
        sections: list[tuple[str, list[DigestArticle]]],
        brief_count: int,
        compact_level: int = 0,
    ) -> str:
        parts: list[str] = []

        if lead is not None:
            lead_url = lead.sources[0].get("url", "") if lead.sources else ""
            lead_label = lead.source_label or (lead.sources[0].get("source", "") if lead.sources else "")
            lead_summary = (lead.summary[:220].rstrip() + "…") if compact_level and len(lead.summary) > 220 else lead.summary
            lead_why = lead.why_it_matters
            title_inner = (
                f'<a href="{_safe_href(lead_url)}" target="_blank" style="color:#202A30;text-decoration:none;">{_esc(lead.title)}</a>'
                if _is_valid_http(lead_url)
                else _esc(lead.title)
            )
            badge_html = _source_badge(lead.source_family, lead_label, lead.first_hand)
            score_html = _score_pill(lead.score)
            metrics_str = _metrics_html(lead)
            links_str = _links_html(lead_url, lead.discuss_url)

            related_html = ""
            if lead.related_sources and compact_level == 0:
                rel_rows = []
                for rel in lead.related_sources[:4]:
                    ru = rel.get("url", "")
                    rt = rel.get("title") or ru
                    rs = rel.get("source") or ""
                    rf = rel.get("source_family") or rs
                    link_part = (
                        f'<a href="{_safe_href(ru)}" target="_blank" style="color:#3D4A51;text-decoration:none;">{_esc(rt)}</a>'
                        if _is_valid_http(ru)
                        else _esc(rt)
                    )
                    rel_rows.append(
                        f'<div style="padding:6px 0;border-top:1px dashed #DFE4E1;font-size:13px;line-height:1.5;word-break:break-word;">'
                        f'{_source_badge(rf, rs)}&nbsp;&nbsp;{link_part}</div>'
                    )
                related_html = f'<div style="margin-top:12px;">{"".join(rel_rows)}</div>'

            why_block = (
                f'<div style="margin:0 0 11px 0;padding:2px 0 2px 12px;border-left:3px solid #176B75;'
                f'font-size:14.5px;line-height:1.68;color:#202A30;word-break:break-word;">{_esc(lead_why)}</div>'
                if lead_why
                else ""
            )

            foot_block = ""
            if metrics_str or links_str:
                foot_block = (
                    f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:4px;">'
                    f'<tr>'
                    f'<td style="font-size:12.5px;color:#657176;line-height:1.5;">{metrics_str}</td>'
                    f'<td align="right" style="font-size:12.5px;line-height:1.5;white-space:nowrap;padding-left:10px;">{links_str}</td>'
                    f'</tr></table>'
                )

            parts.append(
                f"""<div style="font-size:12.5px;font-weight:700;color:#B3402A;margin-bottom:6px;">今日头条</div>
<h2 class="td-lead-h" style="margin:0 0 10px 0;font-size:24px;line-height:1.28;font-weight:900;letter-spacing:-0.2px;color:#202A30;word-break:break-word;">{title_inner}</h2>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:10px;">
<tr>
<td style="line-height:1.5;">{badge_html}</td>
<td align="right" style="padding-left:8px;white-space:nowrap;">{score_html}</td>
</tr>
</table>
<p style="margin:0 0 10px 0;font-size:15px;line-height:1.72;color:#3D4A51;word-break:break-word;">{_esc(lead_summary)}</p>
{why_block}
{foot_block}
{related_html}"""
            )

        if highlights:
            hl_rows = []
            for idx, hl in enumerate(highlights[:3]):
                num = hl.index if hl.index >= 2 else idx + 2
                num_color = "#B3402A" if idx == 0 else "#657176"
                href = _safe_href(f"#{hl.anchor_id}" if hl.anchor_id else hl.url)
                sub_parts = [p for p in (hl.category, hl.takeaway) if p]
                sub_text = " · ".join(sub_parts)
                hl_rows.append(
                    f"""<tr>
<td valign="top" width="32" style="padding:9px 4px 9px 0;border-top:1px solid #DFE4E1;font-size:22px;line-height:1.05;font-weight:900;color:{num_color};">{num}</td>
<td valign="top" style="padding:9px 0;border-top:1px solid #DFE4E1;">
<a href="{href}" style="font-size:14.5px;line-height:1.45;font-weight:700;color:#202A30;text-decoration:none;word-break:break-word;">{_esc(hl.title)}</a>
{f'<div style="margin-top:3px;font-size:12px;line-height:1.55;color:#657176;word-break:break-word;">{_esc(sub_text)}</div>' if sub_text else ''}
</td>
</tr>"""
                )
            parts.append(
                f"""<div style="margin-top:20px;padding-top:14px;border-top:1px solid #DFE4E1;">
<div style="font-size:12.5px;font-weight:700;color:#657176;margin-bottom:6px;">今日看点</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{''.join(hl_rows)}
</table>
</div>"""
            )

        # 本期版面胶囊导航（纯 inline-block，手机自动换行，点击锚点跳转）
        toc_pills = [
            f'<a href="#sec-{i}" style="display:inline-block;margin:0 6px 6px 0;padding:3px 10px;font-size:12px;'
            f'color:#3D4A51;background-color:#FFFFFF;border:1px solid #DFE4E1;border-radius:999px;text-decoration:none;">'
            f'{i:02d} {_esc(name)} <span style="color:#657176;">{len(items)}</span></a>'
            for i, (name, items) in enumerate(sections, 1)
        ]
        if brief_count and compact_level < 2:
            toc_pills.append(
                f'<a href="#briefs" style="display:inline-block;margin:0 6px 6px 0;padding:3px 10px;font-size:12px;'
                f'color:#3D4A51;background-color:#FFFFFF;border:1px solid #DFE4E1;border-radius:999px;text-decoration:none;">'
                f'快讯 <span style="color:#657176;">{brief_count}</span></a>'
            )
        toc_pills.append(
            '<a href="#sources" style="display:inline-block;margin:0 0 6px 0;padding:3px 10px;font-size:12px;'
            'color:#3D4A51;background-color:#FFFFFF;border:1px solid #DFE4E1;border-radius:999px;text-decoration:none;">'
            '来源与缺失</a>'
        )
        parts.append(
            f'<div style="margin-top:16px;padding-top:12px;border-top:1px solid #DFE4E1;font-size:0;line-height:1.4;">'
            f'{"".join(toc_pills)}</div>'
        )

        return f"""<tr>
<td class="td-pad" style="padding:22px 28px 16px 28px;border-bottom:1px solid #DFE4E1;background-color:#FAF9F6;">
{''.join(parts)}
</td>
</tr>"""

    def _render_sections(
        self,
        sections: list[tuple[str, list[DigestArticle]]],
        compact_level: int = 0,
    ) -> str:
        if not sections:
            return ""

        max_sum = 0 if compact_level == 0 else (140 if compact_level == 1 else 90)
        blocks: list[str] = []

        for sec_idx, (sec_name, items) in enumerate(sections, 1):
            item_rows: list[str] = []
            for art in items:
                anchor = f' id="{_esc(art.anchor_id)}"' if art.anchor_id else ""
                primary_url = art.sources[0].get("url", "") if art.sources else ""
                src_label = art.source_label or (art.sources[0].get("source", "") if art.sources else "")
                title_inner = (
                    f'<a href="{_safe_href(primary_url)}" target="_blank" style="color:#202A30;text-decoration:none;">{_esc(art.title)}</a>'
                    if _is_valid_http(primary_url)
                    else _esc(art.title)
                )

                summary = art.summary or ""
                if max_sum and len(summary) > max_sum:
                    summary = summary[:max_sum].rstrip() + "…"

                why_html = ""
                if art.why_it_matters and compact_level < 2:
                    why_text = art.why_it_matters
                    if compact_level == 1 and len(why_text) > 80:
                        why_text = why_text[:80].rstrip() + "…"
                    why_html = (
                        f'<div style="margin:0 0 9px 0;padding:7px 11px;background-color:#EDF4F5;'
                        f'border-radius:7px;font-size:13.5px;line-height:1.62;color:#202A30;word-break:break-word;">'
                        f'{_esc(why_text)}</div>'
                    )

                meta_left_parts = []
                m_str = _metrics_html(art)
                if m_str:
                    meta_left_parts.append(m_str)
                if art.also_reported > 0:
                    meta_left_parts.append(f'<span>另有 {_esc(art.also_reported)} 个来源提到</span>')
                if compact_level == 0:
                    for tag in (art.tags or [])[:3]:
                        meta_left_parts.append(
                            f'<span style="display:inline-block;padding:0 6px;font-size:11px;color:#657176;'
                            f'background-color:#FFFFFF;border:1px solid #DFE4E1;border-radius:4px;">{_esc(tag)}</span>'
                        )
                links_str = _links_html(primary_url, art.discuss_url)

                foot_html = ""
                if meta_left_parts or links_str:
                    foot_html = (
                        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
                        f'<tr>'
                        f'<td style="font-size:12px;color:#657176;line-height:1.6;word-break:break-word;">{"&nbsp;&nbsp;".join(meta_left_parts)}</td>'
                        f'<td align="right" valign="bottom" style="font-size:12.5px;line-height:1.6;white-space:nowrap;padding-left:10px;">{links_str}</td>'
                        f'</tr></table>'
                    )

                item_rows.append(
                    f"""<tr>
<td{anchor} style="padding:15px 0;border-top:1px solid #DFE4E1;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:6px;">
<tr>
<td style="line-height:1.5;">{_source_badge(art.source_family, src_label, art.first_hand)}</td>
<td align="right" style="padding-left:8px;white-space:nowrap;">{_score_pill(art.score)}</td>
</tr>
</table>
<h3 style="margin:0 0 6px 0;font-size:17px;line-height:1.45;font-weight:700;color:#202A30;word-break:break-word;">{title_inner}</h3>
{f'<p style="margin:0 0 8px 0;font-size:14.5px;line-height:1.7;color:#3D4A51;word-break:break-word;">{_esc(summary)}</p>' if summary else ''}
{why_html}
{foot_html}
</td>
</tr>"""
                )

            blocks.append(
                f"""<tr>
<td id="sec-{sec_idx}" class="td-pad" style="padding:22px 28px 6px 28px;background-color:#FAF9F6;">
<div style="margin-bottom:8px;line-height:1.15;">
<span style="font-size:28px;font-weight:900;color:#CFD6D3;margin-right:10px;vertical-align:baseline;">{sec_idx:02d}</span>
<span class="td-sec-h" style="font-size:20px;font-weight:800;color:#202A30;vertical-align:baseline;">{_esc(sec_name)}</span>
<span style="font-size:12px;color:#657176;margin-left:8px;vertical-align:baseline;">{len(items)} 条</span>
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{''.join(item_rows)}
</table>
</td>
</tr>"""
            )

        return "\n".join(blocks)

    def _render_briefs(self, briefs: list[DigestBriefItem]) -> str:
        if not briefs:
            return ""
        rows = []
        for b in briefs[:10]:
            link_inner = (
                f'<a href="{_safe_href(b.url)}" target="_blank" style="color:#202A30;text-decoration:none;">{_esc(b.title)}</a>'
                if _is_valid_http(b.url)
                else _esc(b.title)
            )
            rows.append(
                f'<tr><td style="padding:8px 0;border-top:1px solid #DFE4E1;font-size:14px;line-height:1.6;word-break:break-word;">'
                f'{_source_badge(b.category, b.takeaway or b.category)}&nbsp;&nbsp;{link_inner}</td></tr>'
            )

        return f"""<tr>
<td id="briefs" class="td-pad" style="padding:22px 28px 6px 28px;background-color:#FAF9F6;">
<div style="margin-bottom:8px;line-height:1.15;">
<span class="td-sec-h" style="font-size:20px;font-weight:800;color:#202A30;">快讯</span>
<span style="font-size:12px;color:#657176;margin-left:8px;">一句话了解</span>
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{''.join(rows)}
</table>
</td>
</tr>"""

    def _render_sources_and_footer(self, digest: DailyDigest) -> str:
        pills: list[str] = []
        notes: list[str] = []
        disabled_names: list[str] = []

        for res in digest.source_results:
            st = res.status or (SourceStatus.OK if res.success else SourceStatus.FAILED)
            if st == SourceStatus.DISABLED:
                disabled_names.append(res.source_name)
                continue

            if st == SourceStatus.OK:
                dot = "#2F7D5C"
                tail = f" {res.kept_count}"
            elif st == SourceStatus.DEGRADED:
                dot = "#B7791F"
                tail = f" {res.kept_count}"
                reason = _sanitize_status_note(res.error_message or "已切换备用检索覆盖")
                notes.append(f"{res.source_name}（降级覆盖）：{reason}")
            elif st == SourceStatus.EMPTY:
                dot = "#8D999C"
                tail = " 0"
            elif st == SourceStatus.UNCONFIGURED:
                dot = "#B3402A"
                tail = " 未配置"
                reason = _sanitize_status_note(res.error_message or "未配置可选访问凭据")
                notes.append(f"{res.source_name}：{reason}")
            else:
                dot = "#B3402A"
                tail = " 未取到"
                reason = _sanitize_status_note(res.error_message or "拉取失败")
                notes.append(f"{res.source_name}：{reason}")

            pills.append(
                f'<span style="display:inline-block;margin:0 6px 6px 0;padding:3px 10px;font-size:12px;'
                f'line-height:1.45;color:#202A30;background-color:#FFFFFF;border:1px solid #DFE4E1;border-radius:999px;">'
                f'<span style="color:{dot};font-size:11px;margin-right:5px;">&#9679;</span>'
                f'{_esc(res.source_name)}<span style="color:#657176;">{_esc(tail)}</span></span>'
            )

        notes_html = ""
        if notes:
            li_html = "".join(
                f'<div style="margin:3px 0;font-size:12.5px;line-height:1.55;color:#657176;word-break:break-word;">&#8226;&nbsp;{_esc(n)}</div>'
                for n in notes
            )
            notes_html = f'<div style="margin-top:6px;">{li_html}</div>'

        window_text = digest.window_label or f"过去 36 小时（{digest.timezone_name}）"
        meta_lines: list[str] = []
        if disabled_names:
            meta_lines.append(f"已禁用可选信源：{'、'.join(disabled_names)}")
        if digest.search_enabled:
            used = "、".join(digest.search_providers_used) if digest.search_providers_used else "已就绪"
            meta_lines.append(f"联网补充检索：{used}")
        if digest.ai_enabled:
            fixes = len(digest.verification_issues)
            meta_lines.append(f"事实核验与 URL 白名单门禁已执行（修正/剔除 {fixes} 处）")
        else:
            meta_lines.append("当前为无 AI 纯采集汇总模式")

        meta_html = "<br>".join(_esc(line) for line in meta_lines)

        return f"""<tr>
<td id="sources" class="td-pad" style="padding:22px 28px 18px 28px;background-color:#FAF9F6;">
<div style="margin-bottom:10px;line-height:1.15;">
<span class="td-sec-h" style="font-size:20px;font-weight:800;color:#202A30;">来源与缺失</span>
<span style="font-size:12px;color:#657176;margin-left:8px;">时间窗：{_esc(window_text)}</span>
</div>
<div style="font-size:0;line-height:1.4;">{''.join(pills)}</div>
{notes_html}
</td>
</tr>
<tr>
<td class="td-pad" style="padding:18px 28px 26px 28px;border-top:2px solid #202A30;background-color:#FAF9F6;font-size:12px;line-height:1.7;color:#657176;word-break:break-word;">
<div>{meta_html}</div>
<div style="margin-top:6px;">Tech Digest Daily · 根据公开来源整理，摘要为机器归纳，请以原文为准 · 每日北京时间 06:37 自动投递</div>
</td>
</tr>"""


class EmailTemplate(EditorialEmailTemplate):
    """向后兼容别名"""

    def generate(self, results: list[SourceResult], date_str: str, ai_summary=None) -> str:
        from config import DigestConfig
        from ai.summarizer import build_raw_fallback_digest

        cfg = DigestConfig.from_env()
        digest = build_raw_fallback_digest(cfg, results)
        digest.date_display = date_str
        if ai_summary and getattr(ai_summary, "summary", None):
            digest.headline = ai_summary.summary
        return self.render(digest)
