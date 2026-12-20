"""
OpenAI 兼容 LLM 客户端
安全与可靠性约定：
- 彻底移除任何第三方硬编码默认 URL；启用 AI 时必须显式配置 LLM_API_URL / LLM_BASE_URL
- 支持主模型（LLM_MODEL）与轻量模型（LLM_FAST_MODEL）分层调用
- 401/403/404 零重试快速失败；429/5xx/超时采用指数退避（最多 3 次，尊重 Retry-After）
- 全局调用预算硬上限（MAX_LLM_CALLS）保护，脱敏日志不输出任何 Key/Headers
"""

from typing import Any, Callable, Optional
from urllib.parse import urlparse
import json
import os
import re
import threading
import time

import requests

from research.search import SearchSource, is_valid_search_url


class LLMConfigError(ValueError):
    """LLM 必填配置缺失或非法"""


class LLMBudgetExceededError(RuntimeError):
    """超过单次运行 MAX_LLM_CALLS 硬上限"""


class LLMAPIError(RuntimeError):
    """LLM 接口返回不可恢复错误"""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def normalize_chat_url(raw_url: str) -> str:
    """将 Base URL 或完整 URL 规范化为 OpenAI 兼容 /chat/completions 端点"""
    url = (raw_url or "").strip()
    if not url:
        raise LLMConfigError("未配置 LLM_API_URL（或 LLM_BASE_URL），拒绝使用第三方默认地址")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LLMConfigError(f"LLM_API_URL 格式无效: {url}")

    trimmed = url.rstrip("/")
    if trimmed.endswith("/chat/completions"):
        return trimmed
    if trimmed.endswith("/v1"):
        return f"{trimmed}/chat/completions"
    return f"{trimmed}/v1/chat/completions"


def extract_json_object(raw_text: str) -> Any:
    """从模型响应中容错提取 JSON 对象或数组"""
    text = (raw_text or "").strip()
    if not text:
        raise json.JSONDecodeError("empty response", "", 0)

    # 1. 直接解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 2. 提取 ```json ... ``` 或 ``` ... ``` 代码块
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            text = candidate

    # 3. 定位最外层 { ... } 或 [ ... ]
    first_brace = text.find("{")
    first_bracket = text.find("[")
    starts = [i for i in (first_brace, first_bracket) if i != -1]
    if starts:
        start = min(starts)
        end_char = "}" if text[start] == "{" else "]"
        end = text.rfind(end_char)
        if end > start:
            return json.loads(text[start : end + 1])

    raise json.JSONDecodeError("unable to extract valid JSON", text, 0)


class LLMClient:
    """OpenAI 兼容分层 LLM 客户端"""

    NO_RETRY_STATUSES = {400, 401, 403, 404, 422}
    RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        model: Optional[str] = None,
        fast_model: Optional[str] = None,
        max_calls: int = 30,
        timeout: float = 120.0,
        max_retries: int = 3,
        debug_log: bool = False,
        session: Optional[requests.Session] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.api_key = (api_key if api_key is not None else os.environ.get("LLM_API_KEY", "")).strip()
        raw_url = (
            api_url
            if api_url is not None
            else (os.environ.get("LLM_API_URL") or os.environ.get("LLM_BASE_URL") or "")
        ).strip()
        self.model = (model if model is not None else os.environ.get("LLM_MODEL", "")).strip()
        self.fast_model = (
            (fast_model if fast_model is not None else os.environ.get("LLM_FAST_MODEL", "")).strip()
            or self.model
        )

        if not self.api_key:
            raise LLMConfigError("未配置 LLM_API_KEY")
        if not self.model:
            raise LLMConfigError("未配置 LLM_MODEL")

        self.api_url = normalize_chat_url(raw_url)
        self.max_calls = max(1, int(max_calls))
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self.debug_log = bool(debug_log)
        self._sleep = sleep_fn
        self._session = session or requests.Session()
        self._lock = threading.Lock()
        self._tls = threading.local()
        self.call_count = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0

    @property
    def remaining_calls(self) -> int:
        with self._lock:
            return max(0, self.max_calls - self.call_count)

    def _consume_budget(self, stage: str) -> int:
        with self._lock:
            if self.call_count >= self.max_calls:
                raise LLMBudgetExceededError(
                    f"已达到 MAX_LLM_CALLS 上限 ({self.max_calls})，停止阶段 {stage}"
                )
            self.call_count += 1
            return self.call_count

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        }

    def chat(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        max_tokens: int = 3000,
        use_fast_model: bool = False,
        stage: str = "chat",
        json_mode: bool = False,
        extra_payload: Optional[dict] = None,
    ) -> str:
        """发送一次聊天补全请求并返回文本内容"""
        call_no = self._consume_budget(stage)
        chosen_model = self.fast_model if use_fast_model else self.model

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": chosen_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if extra_payload:
            payload.update(extra_payload)

        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            t0 = time.monotonic()
            try:
                resp = self._session.post(
                    self.api_url,
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout,
                )
                elapsed = time.monotonic() - t0
                status = resp.status_code

                if status == 200:
                    data = resp.json()
                    usage = data.get("usage") if isinstance(data, dict) else {}
                    p_tok = int((usage or {}).get("prompt_tokens") or 0)
                    c_tok = int((usage or {}).get("completion_tokens") or 0)
                    with self._lock:
                        self.total_prompt_tokens += p_tok
                        self.total_completion_tokens += c_tok

                    content = self._extract_content(data)
                    finish_reason = ""
                    choices = data.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        finish_reason = str(choices[0].get("finish_reason") or "")
                    self._tls.last_finish_reason = finish_reason
                    fr_note = f" finish={finish_reason}" if finish_reason and finish_reason != "stop" else ""
                    print(
                        f"  [LLM] stage={stage} model={chosen_model} status=200 "
                        f"elapsed={elapsed:.1f}s chars={len(content)} tokens={p_tok}+{c_tok} "
                        f"calls={call_no}/{self.max_calls}{fr_note}",
                        flush=True,
                    )
                    if self.debug_log:
                        print(f"  [LLM-DEBUG] stage={stage} output_len={len(content)}", flush=True)
                    return content

                # 如果服务端不支持 response_format=json_object 导致 400，回退一次不带 response_format
                if status == 400 and "response_format" in payload:
                    payload.pop("response_format", None)
                    print(f"  [LLM] stage={stage} status=400 尝试移除 response_format 重试", flush=True)
                    continue

                if status in self.NO_RETRY_STATUSES:
                    print(
                        f"  [LLM] stage={stage} model={chosen_model} status={status} "
                        f"elapsed={elapsed:.1f}s (不可重试，立即失败)",
                        flush=True,
                    )
                    raise LLMAPIError(f"LLM API 返回 HTTP {status}（鉴权/模型/请求错误）", status_code=status)

                if status in self.RETRYABLE_STATUSES and attempt < self.max_retries:
                    delay = self._compute_backoff(attempt, resp.headers.get("Retry-After"))
                    print(
                        f"  [LLM] stage={stage} model={chosen_model} status={status} "
                        f"retry={attempt + 1}/{self.max_retries} wait={delay:.1f}s",
                        flush=True,
                    )
                    self._sleep(delay)
                    continue

                raise LLMAPIError(f"LLM API 请求失败: HTTP {status}", status_code=status)

            except LLMAPIError:
                raise
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    delay = self._compute_backoff(attempt, None)
                    print(
                        f"  [LLM] stage={stage} network_error={type(exc).__name__} "
                        f"retry={attempt + 1}/{self.max_retries} wait={delay:.1f}s",
                        flush=True,
                    )
                    self._sleep(delay)
                    continue
                raise LLMAPIError(f"LLM 网络请求失败: {type(exc).__name__}") from exc
            except Exception as exc:
                last_err = exc
                raise LLMAPIError(f"LLM 调用异常: {type(exc).__name__}: {exc}") from exc

        raise LLMAPIError(f"LLM 重试耗尽: {last_err}")

    def chat_json(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        temperature: float = 0.25,
        max_tokens: int = 3200,
        use_fast_model: bool = False,
        stage: str = "json",
        repair_on_error: bool = True,
    ) -> Any:
        """调用模型并解析结构化 JSON，支持一次自动格式修复重试"""
        raw = self.chat(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            use_fast_model=use_fast_model,
            stage=stage,
            json_mode=True,
        )
        try:
            return extract_json_object(raw)
        except json.JSONDecodeError:
            if not repair_on_error or self.remaining_calls <= 0:
                raise
            last_fr = getattr(self._tls, "last_finish_reason", "")
            # 若输出为空或因 max_tokens 截断（常见于思考模型耗尽配额），重跑原请求而非修补残缺 JSON
            if not (raw or "").strip() or last_fr == "length":
                fallback_fast = (not use_fast_model) and (self.fast_model != self.model)
                retried = self.chat(
                    prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=min(max(max_tokens + 2000, 4096), 8192),
                    use_fast_model=fallback_fast or use_fast_model,
                    stage=f"{stage}_length_retry",
                    json_mode=True,
                )
                return extract_json_object(retried)
            repair_prompt = (
                "请将下面这段未完全合规的文本修复为严格合法的 JSON（只输出纯 JSON，不要任何说明或 Markdown 代码块）：\n\n"
                + raw[:12000]
            )
            repaired = self.chat(
                repair_prompt,
                system_prompt="你是严谨的 JSON 语法修复器，保持原语义不变，只输出严格合法的 JSON。",
                temperature=0.0,
                max_tokens=max_tokens,
                use_fast_model=True,
                stage=f"{stage}_json_repair",
                json_mode=True,
            )
            return extract_json_object(repaired)

    def native_web_search(self, query: str, max_results: int = 5) -> list[SearchSource]:
        """
        模型原生联网搜索兜底：
        仅提取响应中结构化的 citations / annotations URL，绝不从自由文本中正则猜链接
        """
        if self.remaining_calls <= 1:
            return []
        call_no = self._consume_budget("native_web_search")
        payload = {
            "model": self.fast_model,
            "messages": [
                {
                    "role": "user",
                    "content": f"Search the web for recent developments about: {query}",
                }
            ],
            "max_tokens": 800,
            "temperature": 0.1,
            "web_search_options": {"search_context_size": "medium"},
        }
        try:
            resp = self._session.post(
                self.api_url,
                headers=self._headers(),
                json=payload,
                timeout=min(self.timeout, 40.0),
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            print(f"  [LLM] stage=native_web_search status=200 calls={call_no}/{self.max_calls}")
            return self._extract_structured_citations(data, max_results=max_results)
        except Exception:
            return []

    @staticmethod
    def _extract_content(data: dict) -> str:
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise LLMAPIError("LLM 响应缺少 choices")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            return "\n".join(parts)
        return ""

    @staticmethod
    def _extract_structured_citations(data: dict, max_results: int) -> list[SearchSource]:
        results: list[SearchSource] = []
        seen = set()

        def _add(url: str, title: str = "", snippet: str = ""):
            if not is_valid_search_url(url) or url in seen or len(results) >= max_results:
                return
            seen.add(url)
            results.append(SearchSource(url=url, title=title or url, snippet=snippet, provider="llm_native"))

        # 兼容 Perplexity/OpenAI-compatible citations 字段
        for cite in data.get("citations") or []:
            if isinstance(cite, str):
                _add(cite)
            elif isinstance(cite, dict):
                _add(str(cite.get("url") or ""), str(cite.get("title") or ""), str(cite.get("snippet") or ""))

        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            for ann in msg.get("annotations") or []:
                if not isinstance(ann, dict):
                    continue
                url_cite = ann.get("url_citation") if isinstance(ann.get("url_citation"), dict) else ann
                _add(
                    str(url_cite.get("url") or ""),
                    str(url_cite.get("title") or ""),
                    str(url_cite.get("content") or url_cite.get("snippet") or ""),
                )
        return results

    @staticmethod
    def _compute_backoff(attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                val = float(retry_after.strip())
                return min(max(val, 1.0), 20.0)
            except ValueError:
                pass
        return min(2.0 ** (attempt + 1), 16.0)

    def get_usage_summary(self) -> dict:
        with self._lock:
            return {
                "calls": self.call_count,
                "max_calls": self.max_calls,
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
                "model": self.model,
                "fast_model": self.fast_model,
            }
