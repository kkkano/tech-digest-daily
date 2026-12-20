"""
规则代理 HTTP 客户端
按域名规则决定是否走代理；代理本身不可达时短时熔断并自动回退直连，不拖垮整体任务
"""

from typing import Optional
from urllib.parse import urlparse
import time
import requests


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class RuleProxyHTTPClient:
    """支持域名规则路由与代理失败优雅降级的 HTTP 客户端"""

    PROXY_COOLDOWN_SECONDS = 60.0

    def __init__(
        self,
        proxy_url: str = "",
        proxy_domains: Optional[list[str]] = None,
        session: Optional[requests.Session] = None,
        user_agent: str = DEFAULT_USER_AGENT,
    ):
        self.proxy_url = (proxy_url or "").strip()
        self.proxy_domains = [d.strip().lower().lstrip(".") for d in (proxy_domains or []) if d.strip()]
        self.user_agent = user_agent
        self._proxy_degraded_until: float = 0.0
        self._session = session or requests.Session()
        # 显式配置了规则代理时由本客户端精细分流；未配置时尊重环境代理（无环境代理时等效直连）
        self._session.trust_env = not bool(self.proxy_url)

    def should_use_proxy(self, url: str) -> bool:
        """判断目标 URL 是否命中代理域名规则"""
        if not self.proxy_url:
            return False
        if time.monotonic() < self._proxy_degraded_until:
            return False
        if not self.proxy_domains or "*" in self.proxy_domains:
            return True
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return False
        for rule in self.proxy_domains:
            if host == rule or host.endswith(f".{rule}"):
                return True
        return False

    def _build_proxies(self, url: str, force_proxy: Optional[bool] = None) -> Optional[dict[str, str]]:
        use = self.should_use_proxy(url) if force_proxy is None else (bool(force_proxy) and bool(self.proxy_url))
        if not use:
            return None
        return {"http": self.proxy_url, "https": self.proxy_url}

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
        data=None,
        timeout: float = 15.0,
        force_proxy: Optional[bool] = None,
    ) -> requests.Response:
        merged_headers = {
            "User-Agent": self.user_agent,
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        }
        if headers:
            merged_headers.update(headers)

        proxies = self._build_proxies(url, force_proxy=force_proxy)
        try:
            return self._session.request(
                method=method.upper(),
                url=url,
                headers=merged_headers,
                params=params,
                json=json_body,
                data=data,
                timeout=timeout,
                proxies=proxies,
            )
        except (requests.exceptions.ProxyError, requests.exceptions.SSLError):
            if not proxies:
                raise
            # 代理自身不可达或握手失败时进入短时冷却并自动回退直连
            self._proxy_degraded_until = time.monotonic() + self.PROXY_COOLDOWN_SECONDS
            return self._session.request(
                method=method.upper(),
                url=url,
                headers=merged_headers,
                params=params,
                json=json_body,
                data=data,
                timeout=timeout,
                proxies=None,
            )
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
            # 未走规则代理但直连超时时，若已配规则代理且未熔断，自动尝试通过代理补救一次
            if not proxies and self.proxy_url and force_proxy is not False and time.monotonic() >= self._proxy_degraded_until:
                return self._session.request(
                    method=method.upper(),
                    url=url,
                    headers=merged_headers,
                    params=params,
                    json=json_body,
                    data=data,
                    timeout=timeout,
                    proxies={"http": self.proxy_url, "https": self.proxy_url},
                )
            raise

    def get(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict] = None,
        timeout: float = 15.0,
        force_proxy: Optional[bool] = None,
    ) -> requests.Response:
        return self.request(
            "GET",
            url,
            headers=headers,
            params=params,
            timeout=timeout,
            force_proxy=force_proxy,
        )

    def post(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
        data=None,
        timeout: float = 15.0,
        force_proxy: Optional[bool] = None,
    ) -> requests.Response:
        return self.request(
            "POST",
            url,
            headers=headers,
            params=params,
            json_body=json_body,
            data=data,
            timeout=timeout,
            force_proxy=force_proxy,
        )
