"""
历史去重器（完全向后兼容 data/history.json v1）
- 保留原有 sent_items[md5(url)[:16]] 键结构，零丢失保留旧记录
- 所有日期与过期清理统一按 DIGEST_TIMEZONE（默认 Asia/Shanghai）计算
- 支持记录跨源合并事件簇的全部关联 URL，避免次日重复推送次级来源
- 向后兼容新增 sent_events 字段，供 AI 编辑流水线识别“旧事件实质性新进展”
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dedup.memory import normalize_url
from models import DigestArticle, EventCluster, NewsItem, compute_url_id


class HistoryDedup:
    """持久化历史去重器"""

    DEFAULT_RETENTION_DAYS = 30
    EVENT_RETENTION_DAYS = 14

    def __init__(
        self,
        history_file: Optional[str] = None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        timezone_name: str = "Asia/Shanghai",
    ):
        if history_file:
            self.history_file = Path(history_file)
        else:
            project_root = Path(__file__).resolve().parent.parent.parent
            self.history_file = project_root / "data" / "history.json"

        self.retention_days = retention_days
        self.timezone_name = timezone_name
        try:
            self._tz = ZoneInfo(timezone_name)
        except Exception:
            self._tz = ZoneInfo("Asia/Shanghai")

        self._history = self._load_history()

    def _now_local(self) -> datetime:
        return datetime.now(timezone.utc).astimezone(self._tz)

    def _today_str(self) -> str:
        return self._now_local().strftime("%Y-%m-%d")

    def _load_history(self) -> dict:
        default_data = {
            "version": 1,
            "last_updated": None,
            "sent_items": {},
            "sent_events": [],
        }
        if not self.history_file.exists():
            return default_data

        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return default_data
            data.setdefault("version", 1)
            if not isinstance(data.get("sent_items"), dict):
                data["sent_items"] = {}
            if not isinstance(data.get("sent_events"), list):
                data["sent_events"] = []
            return data
        except Exception as exc:
            print(f"加载历史数据失败: {exc}")
            return default_data

    def is_sent_before(self, item: NewsItem) -> bool:
        sent_items = self._history["sent_items"]
        if item.unique_id in sent_items:
            return True
        norm = normalize_url(item.url)
        if norm and compute_url_id(norm) in sent_items:
            return True
        if item.discussion_url and compute_url_id(item.discussion_url) in sent_items:
            return True
        return False

    def filter_sent(self, items: list[NewsItem]) -> list[NewsItem]:
        return [item for item in items if not self.is_sent_before(item)]

    def mark_sent(self, items: list[NewsItem], issue_date: Optional[str] = None) -> None:
        today = issue_date or self._today_str()
        sent_items = self._history["sent_items"]
        for item in items:
            entry = {
                "date": today,
                "title": item.title[:100],
                "source": item.source.value,
            }
            sent_items[item.unique_id] = entry
            norm = normalize_url(item.url)
            if norm and norm != item.url:
                sent_items[compute_url_id(norm)] = entry
            if item.discussion_url:
                sent_items[compute_url_id(item.discussion_url)] = entry

    def mark_clusters_sent(
        self,
        clusters: list[EventCluster],
        articles: Optional[list[DigestArticle]] = None,
        issue_date: Optional[str] = None,
    ) -> None:
        """
        将最终入选事件簇的全部关联 URL 写入 sent_items，并记录事件指纹到 sent_events
        避免次日重复推送同一事件的次级来源，同时支持后续追踪增量进展
        """
        today = issue_date or self._today_str()
        sent_items = self._history["sent_items"]

        for cluster in clusters:
            primary = cluster.primary_item
            base_entry = {
                "date": today,
                "title": primary.title[:100],
                "source": primary.source.value,
            }
            for raw_url in cluster.all_urls():
                if not raw_url:
                    continue
                sent_items[compute_url_id(raw_url)] = base_entry
                norm = normalize_url(raw_url)
                if norm and norm != raw_url:
                    sent_items[compute_url_id(norm)] = base_entry

        # 同时写入最终文章引用的主来源 URL 与近期事件摘要
        events = self._history.setdefault("sent_events", [])
        existing_urls = {e.get("url") for e in events if isinstance(e, dict)}

        if articles:
            for art in articles:
                primary_url = ""
                for src in art.sources:
                    u = (src.get("url") or "").strip() if isinstance(src, dict) else ""
                    if not u:
                        continue
                    if not primary_url:
                        primary_url = u
                    sent_items[compute_url_id(u)] = {
                        "date": today,
                        "title": art.title[:100],
                        "source": (src.get("source") or "digest")[:32],
                    }
                if primary_url and primary_url not in existing_urls:
                    events.append(
                        {
                            "date": today,
                            "title": art.title[:120],
                            "topic": art.topic[:40],
                            "url": primary_url,
                            "summary": (art.summary or "")[:240],
                        }
                    )
                    existing_urls.add(primary_url)

    def get_recent_events(self, days: int = EVENT_RETENTION_DAYS) -> list[dict]:
        """获取近期已入刊事件摘要，供 AI 识别旧事件的实质性新进展"""
        cutoff = (self._now_local() - timedelta(days=days)).strftime("%Y-%m-%d")
        recent: list[dict] = []
        for ev in self._history.get("sent_events", []):
            if isinstance(ev, dict) and ev.get("date", "2000-01-01") >= cutoff:
                recent.append(ev)
        return recent[-60:]

    def cleanup_old(self) -> None:
        cutoff_date = (self._now_local() - timedelta(days=self.retention_days)).strftime("%Y-%m-%d")
        old_count = len(self._history["sent_items"])
        self._history["sent_items"] = {
            k: v
            for k, v in self._history["sent_items"].items()
            if isinstance(v, dict) and v.get("date", "2000-01-01") >= cutoff_date
        }
        new_count = len(self._history["sent_items"])
        if old_count > new_count:
            print(f"清理了 {old_count - new_count} 条过期历史记录")

        event_cutoff = (self._now_local() - timedelta(days=self.EVENT_RETENTION_DAYS)).strftime("%Y-%m-%d")
        self._history["sent_events"] = [
            ev
            for ev in self._history.get("sent_events", [])
            if isinstance(ev, dict) and ev.get("date", "2000-01-01") >= event_cutoff
        ][-200:]

    def save(self) -> None:
        self.cleanup_old()
        self.history_file.parent.mkdir(parents=True, exist_ok=True)
        self._history["last_updated"] = self._now_local().isoformat()

        with open(self.history_file, "w", encoding="utf-8") as f:
            json.dump(self._history, f, ensure_ascii=False, indent=2)
        print(f"历史数据已保存: {len(self._history['sent_items'])} 条 URL 记录")

    @property
    def total_sent(self) -> int:
        return len(self._history["sent_items"])

    def get_stats(self) -> dict:
        items = self._history["sent_items"]
        by_source: dict[str, int] = {}
        by_date: dict[str, int] = {}
        for item in items.values():
            if isinstance(item, dict):
                source = item.get("source", "unknown")
                by_source[source] = by_source.get(source, 0) + 1
                date = item.get("date", "unknown")
                by_date[date] = by_date.get(date, 0) + 1
        return {
            "total": len(items),
            "events": len(self._history.get("sent_events", [])),
            "by_source": by_source,
            "by_date": dict(sorted(by_date.items(), reverse=True)[:7]),
        }
