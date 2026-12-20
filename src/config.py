"""
配置管理模块
统一解析环境变量、时区、信息源开关、规则代理、多搜索服务与 LLM 预算配置
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo
import os


DEFAULT_PROXY_DOMAINS = (
    "reddit.com",
    "old.reddit.com",
    "oauth.reddit.com",
    "linux.do",
    "x.com",
    "twitter.com",
    "api.twitter.com",
    "api.x.com",
    "v2ex.com",
    "huggingface.co",
    "deepmind.google",
    "openai.com",
    "anthropic.com",
    "api.tavily.com",
    "api.keenable.ai",
    "api.search.tinyfish.ai",
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_list(name: str, default: tuple[str, ...] = ()) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return list(default)
    return [part.strip() for part in raw.split(",") if part.strip()]


def _collect_numbered_keys(base_name: str, max_suffix: int = 6) -> list[str]:
    """支持单变量逗号分隔及 BASE_2..BASE_N 编号的多 Key 收集"""
    keys: list[str] = []
    primary = os.environ.get(base_name, "")
    for part in primary.split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in keys:
            keys.append(cleaned)
    for idx in range(2, max_suffix + 1):
        val = os.environ.get(f"{base_name}_{idx}", "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys


@dataclass
class DigestConfig:
    """运行期总配置"""
    project_root: Path
    output_dir: Path
    feeds_config_path: Path
    history_file: Path

    # 时区与时间窗口
    timezone_name: str = "Asia/Shanghai"
    stream_window_hours: int = 36

    # 发件配置
    to_email: str = ""
    resend_api_key: str = ""
    resend_from_email: str = "Tech Digest <onboarding@resend.dev>"
    smtp_server: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    dry_run: bool = False

    # LLM 配置（严禁硬编码第三方默认地址）
    enable_ai_summary: bool = True
    allow_no_ai_fallback: bool = False
    llm_api_key: str = ""
    llm_api_url: str = ""
    llm_model: str = ""
    llm_fast_model: str = ""
    llm_native_web_search: bool = False
    llm_debug_log: bool = False
    max_llm_calls: int = 30
    max_deep_dive_items: int = 5
    max_categorized_items: int = 15

    # 搜索服务配置
    tavily_api_keys: list[str] = field(default_factory=list)
    keenable_api_keys: list[str] = field(default_factory=list)
    tinyfish_api_keys: list[str] = field(default_factory=list)
    step_search_api_keys: list[str] = field(default_factory=list)
    search_provider_order: list[str] = field(default_factory=lambda: ["tavily", "keenable", "tinyfish", "stepfun"])

    # 规则代理配置
    source_proxy_url: str = ""
    proxy_domains: list[str] = field(default_factory=lambda: list(DEFAULT_PROXY_DOMAINS))

    # 信息源凭据（全部可选）
    github_token: str = ""
    github_username: str = ""
    enable_github_profile: bool = False
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    v2ex_api_token: str = ""
    linuxdo_cookie: str = ""
    x_bearer_token: str = ""
    enable_x_search_fallback: bool = True

    # 去重开关
    enable_history_dedup: bool = True
    history_retention_days: int = 30

    # 各数据源开关与上限
    source_enabled: dict[str, bool] = field(default_factory=dict)
    source_limits: dict[str, int] = field(default_factory=dict)

    def get_timezone(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name)
        except Exception:
            return ZoneInfo("Asia/Shanghai")

    def now_local(self) -> datetime:
        return datetime.now(timezone.utc).astimezone(self.get_timezone())

    def today_str(self) -> str:
        return self.now_local().strftime("%Y-%m-%d")

    def today_display(self) -> str:
        return self.now_local().strftime("%Y年%m月%d日")

    @property
    def has_search_provider(self) -> bool:
        return bool(
            self.tavily_api_keys
            or self.keenable_api_keys
            or self.tinyfish_api_keys
            or self.step_search_api_keys
            or self.llm_native_web_search
        )

    @classmethod
    def from_env(cls, project_root: Optional[Path] = None) -> "DigestConfig":
        root = project_root or Path(__file__).resolve().parent.parent
        output_dir = Path(os.environ.get("OUTPUT_DIR", str(root / "output")))
        feeds_path = Path(os.environ.get("FEEDS_CONFIG_PATH", str(root / "config" / "feeds.json")))
        history_file = Path(os.environ.get("HISTORY_FILE", str(root / "data" / "history.json")))

        llm_api_key = (
            os.environ.get("LLM_API_KEY", "").strip()
            or os.environ.get("LLM_PM_API_KEY", "").strip()
        )
        llm_api_url = (
            os.environ.get("LLM_API_URL", "").strip()
            or os.environ.get("LLM_BASE_URL", "").strip()
        )
        llm_model = os.environ.get("LLM_MODEL", "").strip()
        llm_fast_model = os.environ.get("LLM_FAST_MODEL", "").strip() or llm_model

        source_proxy_url = (
            os.environ.get("SOURCE_PROXY_URL", "").strip()
            or os.environ.get("WEB_PROXY_URL", "").strip()
            or os.environ.get("PROXY_URL", "").strip()
            or os.environ.get("HTTPS_PROXY", "").strip()
            or os.environ.get("HTTP_PROXY", "").strip()
        )

        step_keys = _collect_numbered_keys("STEP_SEARCH_API_KEY")
        if not step_keys:
            fallback_step = os.environ.get("STEP_API_KEY", "").strip()
            if fallback_step:
                step_keys = [fallback_step]

        default_sources = {
            "github": (True, 18),
            "hackernews": (True, 20),
            "hf_papers": (True, 15),
            "rss": (True, 35),
            "v2ex": (True, 15),
            "reddit": (True, 15),
            "linuxdo": (True, 12),
            "x": (True, 12),
            "producthunt": (False, 8),
            "devto": (False, 10),
        }

        source_enabled: dict[str, bool] = {}
        source_limits: dict[str, int] = {}
        for key, (default_on, default_limit) in default_sources.items():
            upper = key.upper()
            source_enabled[key] = _env_bool(f"ENABLE_{upper}", default_on)
            source_limits[key] = _env_int(f"{upper}_LIMIT", default_limit, minimum=1)

        return cls(
            project_root=root,
            output_dir=output_dir,
            feeds_config_path=feeds_path,
            history_file=history_file,
            timezone_name=os.environ.get("DIGEST_TIMEZONE", "Asia/Shanghai").strip() or "Asia/Shanghai",
            stream_window_hours=_env_int("STREAM_WINDOW_HOURS", 36, minimum=6),
            to_email=os.environ.get("TO_EMAIL", "").strip(),
            resend_api_key=os.environ.get("RESEND_API_KEY", "").strip(),
            resend_from_email=(
                os.environ.get("RESEND_FROM_EMAIL", "").strip()
                or "Tech Digest <onboarding@resend.dev>"
            ),
            smtp_server=os.environ.get("SMTP_SERVER", "").strip(),
            smtp_port=_env_int("SMTP_PORT", 465, minimum=1),
            smtp_user=os.environ.get("SMTP_USER", "").strip(),
            smtp_password=os.environ.get("SMTP_PASSWORD", "").strip(),
            dry_run=_env_bool("DRY_RUN", False),
            enable_ai_summary=_env_bool("ENABLE_AI_SUMMARY", True),
            allow_no_ai_fallback=_env_bool("ALLOW_NO_AI_FALLBACK", False),
            llm_api_key=llm_api_key,
            llm_api_url=llm_api_url,
            llm_model=llm_model,
            llm_fast_model=llm_fast_model,
            llm_native_web_search=_env_bool("LLM_NATIVE_WEB_SEARCH", False),
            llm_debug_log=_env_bool("LLM_DEBUG_LOG", False),
            max_llm_calls=_env_int("MAX_LLM_CALLS", 30, minimum=1),
            max_deep_dive_items=_env_int("MAX_DEEP_DIVE_ITEMS", 5, minimum=1),
            max_categorized_items=_env_int("MAX_CATEGORIZED_ITEMS", 15, minimum=3),
            tavily_api_keys=_collect_numbered_keys("TAVILY_API_KEY"),
            keenable_api_keys=_collect_numbered_keys("KEENABLE_API_KEY"),
            tinyfish_api_keys=_collect_numbered_keys("TINYFISH_API_KEY"),
            step_search_api_keys=step_keys,
            search_provider_order=_env_list(
                "SEARCH_PROVIDER_ORDER",
                ("keenable", "tavily", "tinyfish", "stepfun"),
            ),
            source_proxy_url=source_proxy_url,
            proxy_domains=_env_list("PROXY_DOMAINS", DEFAULT_PROXY_DOMAINS),
            github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
            github_username=os.environ.get("GITHUB_USERNAME", "").strip(),
            enable_github_profile=_env_bool("ENABLE_GITHUB_PROFILE", False),
            reddit_client_id=os.environ.get("REDDIT_CLIENT_ID", "").strip(),
            reddit_client_secret=os.environ.get("REDDIT_CLIENT_SECRET", "").strip(),
            v2ex_api_token=os.environ.get("V2EX_API_TOKEN", "").strip(),
            linuxdo_cookie=os.environ.get("LINUXDO_COOKIE", "").strip(),
            x_bearer_token=os.environ.get("X_BEARER_TOKEN", "").strip(),
            enable_x_search_fallback=_env_bool("ENABLE_X_SEARCH_FALLBACK", True),
            enable_history_dedup=_env_bool("ENABLE_HISTORY_DEDUP", True),
            history_retention_days=_env_int("HISTORY_RETENTION_DAYS", 30, minimum=1),
            source_enabled=source_enabled,
            source_limits=source_limits,
        )
