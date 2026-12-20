"""
统一数据模型
定义多源采集、事件聚类、证据取证、深度成稿与事实核验的数据结构
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
import hashlib


class SourceType(Enum):
    """数据源类型"""
    GITHUB = "github"
    HACKERNEWS = "hackernews"
    PRODUCTHUNT = "producthunt"
    DEVTO = "devto"
    HF_PAPERS = "hf_papers"
    RSS = "rss"
    REDDIT = "reddit"
    V2EX = "v2ex"
    LINUXDO = "linuxdo"
    X = "x"
    SEARCH = "search"


class SourceStatus(Enum):
    """单个数据源采集状态"""
    OK = "ok"
    EMPTY = "empty"
    DEGRADED = "degraded"
    DISABLED = "disabled"
    UNCONFIGURED = "unconfigured"
    FAILED = "failed"


class ContentType(Enum):
    """内容类型（保留向后兼容）"""
    PROJECT = "project"
    ARTICLE = "article"
    PRODUCT = "product"
    PAPER = "paper"
    DISCUSSION = "discussion"


SOURCE_TO_CONTENT = {
    SourceType.GITHUB: ContentType.PROJECT,
    SourceType.HACKERNEWS: ContentType.DISCUSSION,
    SourceType.PRODUCTHUNT: ContentType.PRODUCT,
    SourceType.DEVTO: ContentType.ARTICLE,
    SourceType.HF_PAPERS: ContentType.PAPER,
    SourceType.RSS: ContentType.ARTICLE,
    SourceType.REDDIT: ContentType.DISCUSSION,
    SourceType.V2EX: ContentType.DISCUSSION,
    SourceType.LINUXDO: ContentType.DISCUSSION,
    SourceType.X: ContentType.DISCUSSION,
    SourceType.SEARCH: ContentType.ARTICLE,
}

SOURCE_DISPLAY = {
    SourceType.GITHUB: "GitHub Trending",
    SourceType.HACKERNEWS: "Hacker News",
    SourceType.PRODUCTHUNT: "Product Hunt",
    SourceType.DEVTO: "Dev.to",
    SourceType.HF_PAPERS: "HF Daily Papers",
    SourceType.RSS: "AI 博客与媒体",
    SourceType.REDDIT: "Reddit",
    SourceType.V2EX: "V2EX",
    SourceType.LINUXDO: "linux.do",
    SourceType.X: "X",
    SourceType.SEARCH: "联网补搜",
}

CONTENT_CONFIG = {
    ContentType.PROJECT: {
        "title": "开源项目",
        "icon": "",
        "description": "GitHub 热门与新晋 AI 开源项目",
    },
    ContentType.ARTICLE: {
        "title": "技术文章与动态",
        "icon": "",
        "description": "厂商博客、工程实践与行业报道",
    },
    ContentType.PRODUCT: {
        "title": "新品发布",
        "icon": "",
        "description": "Product Hunt 与新工具发布",
    },
    ContentType.PAPER: {
        "title": "前沿研究",
        "icon": "",
        "description": "Hugging Face Daily Papers 与 arXiv 论文",
    },
    ContentType.DISCUSSION: {
        "title": "社区实践与热议",
        "icon": "",
        "description": "HN / Reddit / V2EX / linux.do / X 一线讨论",
    },
}


def compute_url_id(url: str) -> str:
    """与旧版 data/history.json 完全兼容的 URL 唯一键（md5 前 16 位）"""
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:16]


@dataclass
class NewsItem:
    """统一的资讯项数据模型"""
    source: SourceType
    title: str
    url: str
    description: str

    # 兼容及扩展标识
    source_id: str = ""
    canonical_url: str = ""
    description_cn: str = ""
    image_url: Optional[str] = None
    score: Optional[int] = None
    comments: Optional[int] = None
    author: Optional[str] = None
    rank: Optional[int] = None
    created_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    discussion_url: Optional[str] = None
    raw_excerpt: str = ""

    # 深度信息（详情页/原文提取）
    readme_summary: Optional[str] = None
    tech_stack: list[str] = field(default_factory=list)
    recent_activity: Optional[str] = None

    # 数据源特有字段
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.source_id:
            self.source_id = self.source.value
        if not self.canonical_url:
            self.canonical_url = self.url.strip()
        # 统一时间字段互填并保证为 UTC aware
        dt = self.published_at or self.created_at
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            self.published_at = dt
            self.created_at = dt

    @property
    def content_type(self) -> ContentType:
        return SOURCE_TO_CONTENT.get(self.source, ContentType.ARTICLE)

    @property
    def source_display(self) -> str:
        custom = self.extra.get("feed_name") or self.extra.get("source_label")
        if custom:
            return str(custom)
        return SOURCE_DISPLAY.get(self.source, self.source.value)

    @property
    def unique_id(self) -> str:
        """基于原始 URL 生成唯一 ID，严格兼容旧 history.json"""
        return compute_url_id(self.url)

    def __hash__(self):
        return hash(self.unique_id)

    def __eq__(self, other):
        if not isinstance(other, NewsItem):
            return False
        return self.unique_id == other.unique_id

    def to_dict(self) -> dict:
        return {
            "source": self.source.value,
            "source_id": self.source_id,
            "source_display": self.source_display,
            "content_type": self.content_type.value,
            "title": self.title,
            "url": self.url,
            "canonical_url": self.canonical_url,
            "description": self.description,
            "description_cn": self.description_cn,
            "image_url": self.image_url,
            "score": self.score,
            "comments": self.comments,
            "author": self.author,
            "rank": self.rank,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "discussion_url": self.discussion_url,
            "raw_excerpt": self.raw_excerpt,
            "readme_summary": self.readme_summary,
            "tech_stack": self.tech_stack,
            "extra": self.extra,
        }


@dataclass
class SourceResult:
    """数据源返回结果"""
    source: SourceType
    items: list[NewsItem]
    success: bool
    error_message: Optional[str] = None
    source_id: str = ""
    source_name: str = ""
    status: Optional[SourceStatus] = None
    fetched_count: int = 0
    kept_count: int = 0
    via_fallback: bool = False
    sub_statuses: list[dict] = field(default_factory=list)

    def __post_init__(self):
        if not self.source_id:
            self.source_id = self.source.value
        if not self.source_name:
            self.source_name = SOURCE_DISPLAY.get(self.source, self.source.value)
        if self.fetched_count == 0 and self.items:
            self.fetched_count = len(self.items)
        if self.kept_count == 0 and self.items:
            self.kept_count = len(self.items)
        if self.status is None:
            if not self.success:
                self.status = SourceStatus.FAILED
            elif self.via_fallback:
                self.status = SourceStatus.DEGRADED
            elif len(self.items) == 0:
                self.status = SourceStatus.EMPTY
            else:
                self.status = SourceStatus.OK

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass
class EventCluster:
    """跨源合并后的事件簇"""
    cluster_id: str
    primary_item: NewsItem
    related_items: list[NewsItem] = field(default_factory=list)
    topic: str = "AI 工程与动态"
    priority_tier: str = "A"  # breakthrough | S | A
    is_followup: bool = False
    prior_summary: Optional[str] = None
    selection_reason: str = ""
    score: float = 0.0

    def all_items(self) -> list[NewsItem]:
        return [self.primary_item] + list(self.related_items)

    def all_urls(self) -> list[str]:
        urls = []
        seen = set()
        for item in self.all_items():
            for u in (item.url, item.canonical_url, item.discussion_url):
                if u and u not in seen:
                    seen.add(u)
                    urls.append(u)
        return urls


@dataclass
class EvidenceSource:
    """单条可追溯证据"""
    title: str
    url: str
    source_name: str = ""
    author: str = ""
    published_at: Optional[str] = None
    excerpt: str = ""
    origin: str = "primary"  # primary | related | search


@dataclass
class EvidencePack:
    """重点事件证据包与确定性 URL 白名单"""
    cluster_id: str
    sources: list[EvidenceSource] = field(default_factory=list)
    allowed_urls: set[str] = field(default_factory=set)
    search_queries: list[str] = field(default_factory=list)

    def add_source(self, source: EvidenceSource) -> None:
        if not source.url:
            return
        self.allowed_urls.add(source.url)
        for existing in self.sources:
            if existing.url == source.url:
                if len(source.excerpt) > len(existing.excerpt):
                    existing.excerpt = source.excerpt
                if source.title and not existing.title:
                    existing.title = source.title
                return
        self.sources.append(source)


@dataclass
class DigestBriefItem:
    """今日速览单条（固定 5 条）"""
    index: int
    title: str
    takeaway: str
    category: str
    url: str
    anchor_id: str = ""
    priority_tier: str = "S"


@dataclass
class DigestArticle:
    """精选情报条目（头条/看点/分栏正文通用）"""
    title: str
    topic: str
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    background: str = ""
    why_it_matters: str = ""
    impact: str = ""
    limitations: str = ""
    sources: list[dict] = field(default_factory=list)  # [{"title": ..., "url": ..., "source": ...}]
    is_deep_dive: bool = False
    priority_tier: str = "S"
    is_followup: bool = False
    cluster_id: str = ""
    anchor_id: str = ""
    key_metrics: str = ""
    score: Optional[int] = None
    first_hand: bool = False
    also_reported: int = 0
    metrics: dict = field(default_factory=dict)  # points / upvotes / comments / stars / starsToday
    source_family: str = ""
    source_label: str = ""
    discuss_url: str = ""
    related_sources: list[dict] = field(default_factory=list)
    item_kind: str = ""


@dataclass
class VerificationIssue:
    """事实核验发现与处理记录"""
    severity: str  # high | medium | low
    claim: str
    problem: str
    action_taken: str  # fixed | downgraded | removed
    article_title: str = ""


@dataclass
class DailyDigest:
    """最终成稿日报"""
    issue_date: str  # YYYY-MM-DD (in DIGEST_TIMEZONE)
    date_display: str  # YYYY年MM月DD日
    timezone_name: str
    headline: str
    editor_note: str
    brief_items: list[DigestBriefItem] = field(default_factory=list)
    deep_dives: list[DigestArticle] = field(default_factory=list)
    categorized_items: list[DigestArticle] = field(default_factory=list)
    source_results: list[SourceResult] = field(default_factory=list)
    verification_issues: list[VerificationIssue] = field(default_factory=list)
    search_providers_used: list[str] = field(default_factory=list)
    search_enabled: bool = False
    ai_enabled: bool = True
    model_info: str = ""
    stats: dict = field(default_factory=dict)
    selected_clusters: list[EventCluster] = field(default_factory=list)
    headline_article: Optional[DigestArticle] = None
    highlights: list[DigestBriefItem] = field(default_factory=list)
    quick_briefs: list[DigestBriefItem] = field(default_factory=list)
    window_label: str = ""


@dataclass
class AISummary:
    """向后兼容的旧版 AI 总结模型"""
    summary: str
    recommendations: list[dict]
    generated_at: datetime = field(default_factory=datetime.now)

    @classmethod
    def from_dict(cls, data: dict) -> "AISummary":
        return cls(
            summary=data.get("summary", ""),
            recommendations=data.get("recommendations", []),
        )


@dataclass
class UserProfile:
    """用户 GitHub 偏好数据（保留为可选关闭项）"""
    username: str
    starred_repos: list[dict]
    own_repos: list[dict]
    following: list[str]
    recent_activity: list[dict]

    def get_interests_summary(self) -> dict:
        languages = {}
        topics = []
        for repo in self.own_repos[:20]:
            lang = repo.get("language")
            if lang:
                languages[lang] = languages.get(lang, 0) + 3
            topics.extend(repo.get("topics", []))
        for repo in self.starred_repos[:30]:
            lang = repo.get("language")
            if lang:
                languages[lang] = languages.get(lang, 0) + 1
            topics.extend(repo.get("topics", []))
        top_languages = sorted(languages.items(), key=lambda x: -x[1])[:5]
        topic_counts = {}
        for t in topics:
            topic_counts[t] = topic_counts.get(t, 0) + 1
        top_topics = sorted(topic_counts.items(), key=lambda x: -x[1])[:10]
        return {
            "top_languages": [lang for lang, _ in top_languages],
            "top_topics": [topic for topic, _ in top_topics],
            "starred_count": len(self.starred_repos),
            "own_repos_count": len(self.own_repos),
            "following_count": len(self.following),
        }
