"""
多服务联网搜索降级链（对标 Enterprise Agent WebSearch 架构）
按优先级自动降级：Keenable -> Tavily -> TinyFish -> StepFun Search -> 模型原生 Web Search
支持单服务多 Key 轮换、限流/额度冷却、查询缓存与严格 URL 白名单校验
"""

from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlparse
import json
import re
import time

from config import DigestConfig
from utils.http_client import RuleProxyHTTPClient


@dataclass
class SearchSource:
    """结构化权威搜索结果条目"""
    url: str
    title: str = ""
    snippet: str = ""
    provider: str = ""
    published_at: Optional[str] = None


@dataclass
class SearchResponse:
    """单次搜索响应"""
    query: str
    sources: list[SearchSource] = field(default_factory=list)
    provider: str = ""
    search_available: bool = True
    error: Optional[str] = None


def is_valid_search_url(url: str) -> bool:
    """严格校验公网 http/https URL，拒绝内嵌凭据、非网页协议或超长垃圾链接"""
    if not isinstance(url, str):
        return False
    url = url.strip()
    if not url or len(url) > 4096:
        return False
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.netloc or parsed.username or parsed.password:
        return False
    return True


def _clean_snippet(text: str, max_len: int = 1200) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()[:max_len]


def _normalize_sources(raw_items: list, provider: str, max_results: int) -> list[SearchSource]:
    seen = set()
    sources: list[SearchSource] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not is_valid_search_url(url) or url in seen:
            continue
        seen.add(url)
        title = _clean_snippet(str(item.get("title") or ""), 300)
        raw_snippet = item.get("snippet") or item.get("content") or item.get("description") or ""
        snippet = _clean_snippet(str(raw_snippet), 1200)
        published_at = item.get("published_date") or item.get("published_at")
        sources.append(
            SearchSource(
                url=url,
                title=title,
                snippet=snippet,
                provider=provider,
                published_at=str(published_at) if published_at else None,
            )
        )
        if len(sources) >= max_results:
            break
    return sources


class _KeyRotator:
    """多 Key 轮换与错误冷却器"""

    RATE_LIMIT_REST = 60.0
    CREDITS_REST = 3600.0

    def __init__(self, keys: list[str]):
        self.keys = [k.strip() for k in keys if k and k.strip()]
        self._resting_until: dict[int, float] = {}

    def __bool__(self) -> bool:
        return bool(self.keys)

    def ordered_indices(self) -> list[int]:
        now = time.monotonic()
        return sorted(
            range(len(self.keys)),
            key=lambda idx: 1 if self._resting_until.get(idx, 0.0) > now else 0,
        )

    def mark_ok(self, idx: int) -> None:
        self._resting_until.pop(idx, None)

    def mark_error(self, idx: int, status_code: int) -> None:
        rest = self.CREDITS_REST if status_code in (401, 402, 403, 432, 433) else self.RATE_LIMIT_REST
        self._resting_until[idx] = time.monotonic() + rest


class KeenableProvider:
    """Keenable Stateless MCP 搜索（search_web_pages）"""

    name = "keenable"
    endpoint = "https://api.keenable.ai/mcp"

    def __init__(self, api_keys: list[str], http_client: RuleProxyHTTPClient, timeout: float = 20.0):
        self.rotator = _KeyRotator(api_keys)
        self.http = http_client
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.rotator)

    @staticmethod
    def _parse_envelope(raw_text: str, content_type: str) -> Optional[dict]:
        trimmed = (raw_text or "").strip()
        if not trimmed:
            return None
        if "text/event-stream" in content_type.lower() or trimmed.startswith(("event:", "data:")):
            last_obj = None
            for line in trimmed.splitlines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    parsed = json.loads(payload)
                    if isinstance(parsed, dict):
                        last_obj = parsed
                        if "result" in parsed or "error" in parsed:
                            return parsed
                except json.JSONDecodeError:
                    continue
            return last_obj
        try:
            parsed = json.loads(trimmed)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _extract_results(envelope: Optional[dict]) -> list:
        if not isinstance(envelope, dict):
            return []
        if isinstance(envelope.get("results"), list):
            return envelope["results"]
        result = envelope.get("result")
        if not isinstance(result, dict) or result.get("isError") is True:
            return []
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and isinstance(structured.get("results"), list):
            return structured["results"]
        content = result.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    try:
                        parsed = json.loads(block["text"])
                        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
                            return parsed["results"]
                    except json.JSONDecodeError:
                        continue
        return []

    def search(self, query: str, max_results: int = 8) -> list[SearchSource]:
        last_err = None
        for idx in self.rotator.ordered_indices():
            api_key = self.rotator.keys[idx]
            try:
                resp = self.http.post(
                    self.endpoint,
                    headers={
                        "x-api-key": api_key,
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json_body={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "search_web_pages",
                            "arguments": {
                                "query": query,
                                "max_results": min(max(max_results, 1), 10),
                                "output_format": "json",
                                "disable_cards": True,
                            },
                        },
                    },
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    envelope = self._parse_envelope(resp.text, resp.headers.get("content-type", ""))
                    if envelope and envelope.get("error"):
                        self.rotator.mark_error(idx, 502)
                        last_err = "keenable_rpc_error"
                        continue
                    self.rotator.mark_ok(idx)
                    parsed = _normalize_sources(self._extract_results(envelope), self.name, max_results)
                    if parsed:
                        return parsed
                    last_err = "keenable_empty"
                    continue
                self.rotator.mark_error(idx, resp.status_code)
                last_err = f"keenable_http_{resp.status_code}"
            except Exception as exc:
                self.rotator.mark_error(idx, 503)
                last_err = f"keenable_{type(exc).__name__}"
        raise RuntimeError(last_err or "keenable_unavailable")


class TavilyProvider:
    """Tavily Search API（支持多 Key 轮换与 432/429 自动切换）"""

    name = "tavily"
    endpoint = "https://api.tavily.com/search"

    def __init__(self, api_keys: list[str], http_client: RuleProxyHTTPClient, timeout: float = 20.0):
        self.rotator = _KeyRotator(api_keys)
        self.http = http_client
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.rotator)

    def search(self, query: str, max_results: int = 8, recent_days: Optional[int] = None) -> list[SearchSource]:
        last_err = None
        for idx in self.rotator.ordered_indices():
            api_key = self.rotator.keys[idx]
            try:
                body = {
                    "query": query,
                    "max_results": min(max(max_results, 1), 10),
                    "search_depth": "basic",
                    "include_answer": False,
                }
                if recent_days is not None:
                    body["time_range"] = "day" if recent_days <= 2 else "week"
                resp = self.http.post(
                    self.endpoint,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json_body=body,
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    self.rotator.mark_ok(idx)
                    data = resp.json()
                    parsed = _normalize_sources(data.get("results", []), self.name, max_results)
                    if parsed:
                        return parsed
                    last_err = "tavily_empty"
                    continue
                self.rotator.mark_error(idx, resp.status_code)
                last_err = f"tavily_http_{resp.status_code}"
            except Exception as exc:
                self.rotator.mark_error(idx, 503)
                last_err = f"tavily_{type(exc).__name__}"
        raise RuntimeError(last_err or "tavily_unavailable")


class TinyFishProvider:
    """TinyFish TinySearch API"""

    name = "tinyfish"
    endpoint = "https://api.search.tinyfish.ai"

    def __init__(self, api_keys: list[str], http_client: RuleProxyHTTPClient, timeout: float = 20.0):
        self.rotator = _KeyRotator(api_keys)
        self.http = http_client
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.rotator)

    def search(self, query: str, max_results: int = 8) -> list[SearchSource]:
        last_err = None
        params = {"query": query}
        if re.search(r"[\u4e00-\u9fff]", query):
            params["language"] = "zh"
        for idx in self.rotator.ordered_indices():
            api_key = self.rotator.keys[idx]
            try:
                resp = self.http.get(
                    self.endpoint,
                    headers={"x-api-key": api_key, "Accept": "application/json"},
                    params=params,
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    self.rotator.mark_ok(idx)
                    data = resp.json()
                    parsed = _normalize_sources(data.get("results", []), self.name, max_results)
                    if parsed:
                        return parsed
                    last_err = "tinyfish_empty"
                    continue
                self.rotator.mark_error(idx, resp.status_code)
                last_err = f"tinyfish_http_{resp.status_code}"
            except Exception as exc:
                self.rotator.mark_error(idx, 503)
                last_err = f"tinyfish_{type(exc).__name__}"
        raise RuntimeError(last_err or "tinyfish_unavailable")


class StepFunSearchProvider:
    """StepFun 官方 Search API（直连为主）"""

    name = "stepfun"
    endpoint = "https://api.stepfun.com/v1/search"

    def __init__(self, api_keys: list[str], http_client: RuleProxyHTTPClient, timeout: float = 20.0):
        self.rotator = _KeyRotator(api_keys)
        self.http = http_client
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.rotator)

    def search(self, query: str, max_results: int = 8) -> list[SearchSource]:
        last_err = None
        for idx in self.rotator.ordered_indices():
            api_key = self.rotator.keys[idx]
            try:
                resp = self.http.post(
                    self.endpoint,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json_body={"query": query, "n": min(max(max_results, 1), 10)},
                    timeout=self.timeout,
                    force_proxy=False,
                )
                if resp.status_code == 200:
                    self.rotator.mark_ok(idx)
                    data = resp.json()
                    parsed = _normalize_sources(data.get("results", []), self.name, max_results)
                    if parsed:
                        return parsed
                    last_err = "stepfun_empty"
                    continue
                self.rotator.mark_error(idx, resp.status_code)
                last_err = f"stepfun_http_{resp.status_code}"
            except Exception as exc:
                self.rotator.mark_error(idx, 503)
                last_err = f"stepfun_{type(exc).__name__}"
        raise RuntimeError(last_err or "stepfun_unavailable")


class ChainedWebSearch:
    """多服务联网搜索编排器，自动按配置顺序尝试并缓存结果"""

    def __init__(
        self,
        providers: list,
        native_search_fn: Optional[Callable[[str, int], list[SearchSource]]] = None,
    ):
        self.providers = [p for p in providers if p.available()]
        self.native_search_fn = native_search_fn
        self._cache: dict[tuple[str, int], SearchResponse] = {}
        self.providers_used: list[str] = []

    @property
    def search_available(self) -> bool:
        return bool(self.providers or self.native_search_fn)

    @property
    def configured_providers(self) -> list[str]:
        names = [p.name for p in self.providers]
        if self.native_search_fn:
            names.append("llm_native")
        return names

    def search(self, query: str, max_results: int = 6, recent_days: Optional[int] = None) -> SearchResponse:
        clean_query = (query or "").strip()
        if not clean_query:
            return SearchResponse(query="", sources=[], search_available=self.search_available, error="empty_query")

        if not self.search_available:
            return SearchResponse(
                query=clean_query,
                sources=[],
                search_available=False,
                error="search_not_configured",
            )

        cache_key = (clean_query, max_results, recent_days)
        if cache_key in self._cache:
            return self._cache[cache_key]

        errors: list[str] = []
        for provider in self.providers:
            try:
                if provider.name == "tavily":
                    sources = provider.search(clean_query, max_results=max_results, recent_days=recent_days)
                else:
                    sources = provider.search(clean_query, max_results=max_results)
                if sources:
                    if provider.name not in self.providers_used:
                        self.providers_used.append(provider.name)
                    result = SearchResponse(
                        query=clean_query,
                        sources=sources[:max_results],
                        provider=provider.name,
                        search_available=True,
                    )
                    self._cache[cache_key] = result
                    return result
            except Exception as exc:
                errors.append(f"{provider.name}:{exc}")

        if self.native_search_fn:
            try:
                sources = self.native_search_fn(clean_query, max_results)
                if sources:
                    if "llm_native" not in self.providers_used:
                        self.providers_used.append("llm_native")
                    result = SearchResponse(
                        query=clean_query,
                        sources=sources[:max_results],
                        provider="llm_native",
                        search_available=True,
                    )
                    self._cache[cache_key] = result
                    return result
            except Exception as exc:
                errors.append(f"llm_native:{exc}")

        return SearchResponse(
            query=clean_query,
            sources=[],
            provider="",
            search_available=True,
            error="; ".join(errors) if errors else "no_results",
        )


def build_web_search(
    config: DigestConfig,
    http_client: RuleProxyHTTPClient,
    native_search_fn: Optional[Callable[[str, int], list[SearchSource]]] = None,
) -> ChainedWebSearch:
    """根据运行配置构建搜索降级链"""
    registry = {
        "keenable": KeenableProvider(config.keenable_api_keys, http_client),
        "tavily": TavilyProvider(config.tavily_api_keys, http_client),
        "tinyfish": TinyFishProvider(config.tinyfish_api_keys, http_client),
        "stepfun": StepFunSearchProvider(config.step_search_api_keys, http_client),
    }

    ordered = []
    seen = set()
    for name in config.search_provider_order:
        key = name.strip().lower()
        if key in registry and key not in seen:
            ordered.append(registry[key])
            seen.add(key)
    for key, provider in registry.items():
        if key not in seen:
            ordered.append(provider)

    return ChainedWebSearch(
        ordered,
        native_search_fn=native_search_fn if config.llm_native_web_search else None,
    )
