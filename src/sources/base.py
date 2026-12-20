"""
数据源基类
定义所有数据源必须实现的统一接口与状态构建辅助方法
"""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import NewsItem, SourceResult, SourceStatus, SourceType
from utils.http_client import RuleProxyHTTPClient


def parse_datetime_utc(raw: Optional[str]) -> Optional[datetime]:
    """将常见 ISO 8601 / RFC 2822 时间字符串解析为 UTC aware datetime"""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class BaseSource(ABC):
    """数据源抽象基类"""

    # 榜单类数据源（如 GitHub Trending、HF Daily Papers）不做硬性时间窗口裁切
    is_ranking_source: bool = False

    def __init__(self, http_client: Optional[RuleProxyHTTPClient] = None):
        self.http = http_client or RuleProxyHTTPClient()

    @property
    @abstractmethod
    def source_type(self) -> SourceType:
        """返回数据源类型"""
        pass

    @property
    def source_id(self) -> str:
        return self.source_type.value

    @property
    @abstractmethod
    def display_name(self) -> str:
        """显示名称"""
        pass

    @property
    def icon(self) -> str:
        return ""

    @property
    def color(self) -> str:
        return "#A64B2A"

    @abstractmethod
    def fetch(self, limit: int = 10) -> SourceResult:
        """获取数据并返回统一 SourceResult"""
        pass

    def _create_success_result(
        self,
        items: list[NewsItem],
        *,
        status: Optional[SourceStatus] = None,
        via_fallback: bool = False,
        error_message: Optional[str] = None,
        sub_statuses: Optional[list[dict]] = None,
    ) -> SourceResult:
        resolved_status = status
        if resolved_status is None:
            if via_fallback and items:
                resolved_status = SourceStatus.DEGRADED
            elif items:
                resolved_status = SourceStatus.OK
            else:
                resolved_status = SourceStatus.EMPTY
        return SourceResult(
            source=self.source_type,
            items=items,
            success=resolved_status in (SourceStatus.OK, SourceStatus.EMPTY, SourceStatus.DEGRADED),
            error_message=error_message,
            source_id=self.source_id,
            source_name=self.display_name,
            status=resolved_status,
            fetched_count=len(items),
            kept_count=len(items),
            via_fallback=via_fallback,
            sub_statuses=sub_statuses or [],
        )

    def _create_error_result(
        self,
        error_message: str,
        *,
        status: SourceStatus = SourceStatus.FAILED,
        sub_statuses: Optional[list[dict]] = None,
    ) -> SourceResult:
        return SourceResult(
            source=self.source_type,
            items=[],
            success=False,
            error_message=error_message,
            source_id=self.source_id,
            source_name=self.display_name,
            status=status,
            fetched_count=0,
            kept_count=0,
            via_fallback=False,
            sub_statuses=sub_statuses or [],
        )
