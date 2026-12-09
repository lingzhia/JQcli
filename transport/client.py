from __future__ import annotations

import logging
import platform
import random
import re
import time
from typing import Any, Callable

import httpx

from core.logger import get_logger
from transport.errors import (
    ApiError,
    NetworkError,
    NotAuthenticatedError,
    NotFoundError,
    ServiceNotReadyError,
)


# 真实浏览器 User-Agent 列表（Chrome 148+，与 Playwright Manager 保持一致）
# 分平台存储，避免 UA 中的 OS 与本地平台不一致导致指纹矛盾
USER_AGENTS_MAC = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
]
USER_AGENTS_WINDOWS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36 Edg/148.0.0.0",
]
# 兼容旧引用（保留 USER_AGENTS 别名）
USER_AGENTS = USER_AGENTS_MAC + USER_AGENTS_WINDOWS

# 按 UA 精确匹配的 Accept-Encoding（避免 zstd 等新特性出现在不支持的旧 UA 上）
_ACCEPT_ENCODING_BY_UA: dict[str, str] = {
    "Chrome/148": "gzip, deflate, br, zstd",
    "Chrome/147": "gzip, deflate, br",
    "Edg/148": "gzip, deflate, br, zstd",
    "Version/18.4": "gzip, deflate, br",  # Safari 不声明 zstd
}

_XSRF_RE = re.compile(r"(?:^|;\s*)_xsrf=([^;]+)")
# 日志脱敏：URL / form 里的 token 值不打出来
_TOKEN_QS_RE = re.compile(r"((?:^|[?&])token=)[^&]*")


def redact_url(text: str) -> str:
    """日志脱敏：把 token 查询参数的值替换成 ***。"""
    return _TOKEN_QS_RE.sub(r"\1***", str(text or ""))
_UA_VERSION_RE = re.compile(r"(?:Chrome|Edg)/(\d+)")

# 研究环境通道：JupyterHub 单用户 server 的路径。
# 这些路径上的 401/403、跳登录页、200+HTML 都可能只是 server 还没 spawn 完，
# 不能当作登录失效去清 cookie 重登（见 ServiceNotReadyError 文档）。
_RESEARCH_PATH_RE = re.compile(r"^(?:/user/\d+(?:/|$)|/hub(?:/|$)|/research(?:[/?]|$))")

# JupyterHub 写入的凭证 cookie：jupyter-hub-token 与 user-<uid>。
# 刷新主站 cookie 时必须原样保留，否则 OAuth 链会重新走一遍甚至彻底失联。
_JUPYTER_COOKIE_RE = re.compile(r"^(?:jupyter-hub-token|user-\d+)$")


def is_jupyter_cookie_name(name: str) -> bool:
    """判断 cookie 名是否属于 JupyterHub 凭证（主站刷新时不得清除）。"""
    return bool(_JUPYTER_COOKIE_RE.match(str(name or "")))


def is_research_path(path: str) -> bool:
    """判断请求路径是否走研究环境（JupyterHub）通道。

    同时接受相对路径（/user/1/...）与完整 URL（https://www.joinquant.com/user/1/...）。
    """
    raw = str(path or "")
    if "://" in raw:
        raw = re.sub(r"^https?://[^/]+", "", raw) or "/"
    return bool(_RESEARCH_PATH_RE.match(raw))


def merge_persisted_cookies(
    new_cookies: list[dict], existing_cookies: list[dict]
) -> list[dict]:
    """把新登录拿到的 cookie 与磁盘旧记录合并，保留 Jupyter 凭证。

    _do_http_login 是主站重新登录，只会拿到主站 cookie；磁盘上的
    jupyter-hub-token / user-<uid> 是研究环境的凭证，必须保留，
    否则每次重登都把研究环境打成未登录。
    """
    kept = [
        c
        for c in (existing_cookies or [])
        if is_jupyter_cookie_name(str(c.get("name", "")))
    ]
    new_names = {str(c.get("name", "")) for c in (new_cookies or [])}
    merged = list(new_cookies or [])
    merged.extend(c for c in kept if str(c.get("name", "")) not in new_names)
    return merged


def _pick_session_ua() -> str:
    """根据本地平台挑选匹配的 UA 列表，并随机选一个

    反检测要点：UA 中的 OS 必须与 sec-ch-ua-platform 一致、与客户端实际平台一致。
    真实用户不会出现「Mac 上的 Edge UA + Windows 平台 hint」这种矛盾组合。
    """
    system = platform.system()
    if system == "Windows":
        pool = USER_AGENTS_WINDOWS
    elif system == "Darwin":
        pool = USER_AGENTS_MAC
    else:
        # 其他平台（Linux 等）降级到 Mac UA 池，避免平台/UA 矛盾被识别
        pool = USER_AGENTS_MAC
    return random.choice(pool)


def _accept_encoding_for(ua: str) -> str:
    """根据 UA 选取匹配的 Accept-Encoding，避免版本不支持的算法被声明"""
    for key, enc in _ACCEPT_ENCODING_BY_UA.items():
        if key in ua:
            return enc
    return "gzip, deflate, br"


class ApiClient:
    def __init__(
        self,
        api_base: str,
        *,
        token: str | None = None,
        cookie: str | None = None,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
        cookie_refresher: Callable[[], str | None] | None = None,
        on_cookie_change: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.token = token
        self.cookie = cookie
        # 从 cookie 字符串中提取 _xsrf（用于 Jupyter CSRF 防护的 X-XSRFToken 标头）
        self._xsrf = self._extract_xsrf(cookie)
        # 反检测：会话级锁定 UA + 派生字段，避免同一会话内指纹漂移
        # （之前每请求 random.choice() 会让同一 cookie 携带不同指纹，是最大的机器人破绽）
        self._session_ua = _pick_session_ua()
        self._session_is_edge = "Edg/" in self._session_ua
        self._session_is_safari = "Safari/" in self._session_ua and "Chrome/" not in self._session_ua
        self._session_is_windows = "Windows" in self._session_ua
        self._session_platform_hint = '"Windows"' if self._session_is_windows else '"macOS"'
        version_match = _UA_VERSION_RE.search(self._session_ua)
        self._session_ua_version = version_match.group(1) if version_match else "148"
        if self._session_is_edge:
            self._session_sec_ch_ua = (
                f'"Microsoft Edge";v="{self._session_ua_version}", '
                f'"Chromium";v="{self._session_ua_version}", '
                f'"Not)A;Brand";v="24"'
            )
        elif self._session_is_safari:
            # Safari 不发送 Chromium 系列 sec-ch-ua（混用 UA + Chromium hints 是经典机器人破绽）
            self._session_sec_ch_ua = None
        else:
            # P2 反检测：HAR 实测 Chrome 149 真实格式
            # - 字段顺序：Google Chrome 在前
            # - Not)A;Brand（**右括号**），不是 Not-A.Brand（连字符）
            # - Brand 版本号用 24（不是 99）
            self._session_sec_ch_ua = (
                f'"Google Chrome";v="{self._session_ua_version}", '
                f'"Chromium";v="{self._session_ua_version}", '
                f'"Not)A;Brand";v="24"'
            )
        self._session_accept_encoding = _accept_encoding_for(self._session_ua)
        # P6：会话级最小请求间隔（毫秒），避免连续请求零间隔的机器人节奏
        self._min_request_interval = random.uniform(0.05, 0.15)
        self._last_send_time = 0.0
        # P7：会话级请求计数器（首请求 vs 后续）
        self._request_seq = 0
        # probe 对照用：可选回调 (method, path, data, params)，默认 None 零开销
        self._tap = None
        # P2：尝试启用 HTTP/2（匹配 Chrome 默认协议），h2 未安装时降级 HTTP/1.1
        use_http2 = True
        try:
            import h2  # noqa: F401  检查 h2 是否可用
        except ImportError:
            use_http2 = False
        self._client = httpx.Client(
            base_url=self.api_base,
            timeout=timeout,
            transport=transport,
            trust_env=False,
            http2=use_http2,
        )
        self._cookie_refresher = cookie_refresher
        self._on_cookie_change = on_cookie_change
        # 用于去重 on_cookie_change 回调：仅当 jar 中 cookie 集合变化时才通知
        self._last_jar_signature: tuple[tuple[str, str], ...] = ()
        # 走 JQLogger 挂文件 handler（console=False：请求日志不刷终端）。
        # 之前直接用 logging.getLogger，没挂 handler → 401/403、OAuth 链、
        # 探针与诊断这些关键日志一条都没进 jqbot_*.log，冷启动只能靠猜。
        self._log = get_logger("jqcli.http", console=False)
        # OAuth 链走到登录页 + 5xx 服务器冷启动 时的重试预算（sleep 秒数序列）
        # 默认 (3.0,) * 10 = 30s 等待 / 11 attempts：覆盖 30s 内核冷启动
        # max_attempts = len(self._retry_waits) + 1（最后一次失败不再 sleep）
        # 10 次失败后放弃并报错，不无限重试
        self._retry_waits: tuple[float, ...] = (3.0,) * 10
        # 把 self.cookie 字符串解析后塞到 jar，使 httpx 跟随重定向时也能带主站登录态
        # （之前仅作为 header 字符串发送，跟随时丢 cookie 导致 JupyterHub OAuth 链断）
        self._sync_jar_from_cookie_str()

    def _jar_names(self) -> list[str]:
        """当前 jar 里的 cookie 名（日志用，绝不打印值）。"""
        try:
            return sorted({c.name for c in self._client.cookies.jar})
        except Exception:
            return []

    def _log_outcome(self, seq: int, started: float, method: str, path: str,
                     status: int | None, note: str = "") -> None:
        """统一打印一次请求的结果行：序号/通道/状态/耗时。"""
        channel = "research" if is_research_path(path) else "main"
        elapsed = time.monotonic() - started
        result = f"HTTP {status}" if status is not None else (note or "失败")
        self._log.info(
            f"[http] #{seq} ← {method} {redact_url(path)} | {result} | "
            f"通道={channel} | {elapsed:.2f}s"
        )

    def _sync_jar_from_cookie_str(self) -> None:
        """把 self.cookie 字符串解析后写入 httpx cookie jar。

        仅设置 value + domain=.joinquant.com，不带 path / expires 等元数据（jar 默认值即可）。
        这样 Set-Cookie 也能在 jar 中累积，下次请求自动合并。
        """
        if not self.cookie:
            return
        # 多个 cookie 之间用 "; " 分隔；先按 ; 切，再按第一个 = 切 name/value
        for part in self.cookie.split("; "):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name or not value:
                continue
            # 用 www.joinquant.com（与原 cookie 文件一致，便于去重；cdn 子域的同名 cookie 由 on_cookie_change 合并保留）
            try:
                self._client.cookies.set(name, value, domain="www.joinquant.com")
            except Exception:
                pass

    def _jar_to_cookie_str(self) -> str:
        """从 httpx cookie jar 提取 www.joinquant.com 域的 cookie，拼成 "name=value; ..." 字符串。"""
        parts: list[str] = []
        seen: set[str] = set()
        for c in self._client.cookies.jar:
            # 仅取主域相关 cookie（path=/ 且 domain 含 joinquant）
            domain = c.domain or ""
            if "joinquant" not in domain:
                continue
            if c.name in seen:
                continue
            seen.add(c.name)
            parts.append(f"{c.name}={c.value}")
        return "; ".join(parts)

    def get_jar_cookies(self) -> list[dict[str, Any]]:
        """导出 jar 中的 cookie 列表（供调用方持久化到文件）。

        返回格式与 Playwright context.cookies() 兼容：name/value/domain/path/expires/httpOnly/secure/sameSite。
        """
        out: list[dict[str, Any]] = []
        for c in self._client.cookies.jar:
            out.append({
                "name": c.name,
                "value": c.value,
                "domain": c.domain or ".joinquant.com",
                "path": c.path or "/",
                "expires": c.expires if isinstance(c.expires, (int, float)) else -1,
                "httpOnly": bool(c._rest.get("httponly")) if hasattr(c, "_rest") else False,
                "secure": bool(getattr(c, "secure", False)),
                "sameSite": (c._rest.get("samesite") if hasattr(c, "_rest") else None) or "Lax",
            })
        return out

    def _jar_signature(self) -> tuple[tuple[str, str], ...]:
        """生成 jar 当前 cookie 集合的签名（用于去重通知）。"""
        sig = []
        for c in self._client.cookies.jar:
            sig.append((c.name, c.value))
        return tuple(sorted(sig))

    def _fix_jupyter_cookie_path(self) -> None:
        """修正 OAuth 链中 JupyterHub 设置的 cookie path。

        JupyterHub OAuth callback 把 jupyter-hub-token 的 path 设为 /hub/，
        但实际 Jupyter API 请求是 /user/{uid}/...（不在 /hub/ 下），
        导致 httpx 不发这个 cookie → 服务端又 302 → OAuth 链死循环。

        修正方式：把 path=/hub/ 的 jupyter-hub-token 替换为 path=/，
        并删除 path=/hub/ 的旧 cookie（避免 jar 中两个同名 cookie 导致路径匹配混乱）。
        """
        import http.cookiejar
        jar = self._client.cookies.jar
        to_add = []
        for c in list(jar):
            if c.name == "jupyter-hub-token" and c.path == "/hub/":
                rest = c._rest if hasattr(c, '_rest') else {}
                to_add.append(http.cookiejar.Cookie(
                    version=c.version,
                    name=c.name,
                    value=c.value,
                    port=c.port,
                    port_specified=c.port_specified,
                    domain=c.domain,
                    domain_specified=c.domain_specified,
                    domain_initial_dot=c.domain_initial_dot,
                    path="/",
                    path_specified=True,
                    secure=c.secure,
                    expires=c.expires,
                    discard=False,
                    comment=c.comment,
                    comment_url=c.comment_url,
                    rest=rest,
                ))
        # 先删除 path=/hub/ 的旧 cookie，再添加 path=/ 的新 cookie
        for c in to_add:
            jar.clear(domain=c.domain, path="/hub/", name=c.name)
            jar.set_cookie(c)

    def _invalidate_jupyter_credentials(self) -> None:
        """清掉失效的 JupyterHub 凭证，让下一次重试重新走完整 OAuth 链。

        冷启动时单用户 server 会重启，旧的 user-<uid>/jupyter-hub-token 已失效；
        留着它们会让 /user/{uid}/api/contents 一直 302 到 authorize，形成
        「authorize → callback → contents → authorize」死循环（2026-12-09 实测）。
        清掉后下一轮重试会走 /hub/login 拿到新 token，一次就能成功。
        """
        try:
            jar = self._client.cookies.jar
            removed: list[str] = []
            for c in list(jar):
                if is_jupyter_cookie_name(c.name):
                    jar.clear(c.domain, c.path, c.name)
                    removed.append(c.name)
            if removed:
                self._log.info(f"[http] 清理失效的 Jupyter 凭证: {sorted(set(removed))}")
                self.cookie = self._jar_to_cookie_str()
                self._xsrf = self._extract_xsrf(self.cookie)
                self._maybe_notify_cookie_change()
        except Exception as e:
            self._log.warning(f"[http] 清理 Jupyter 凭证失败: {e}")

    def _cleanup_oauth_state_cookies(self) -> None:
        """清掉 OAuth 链用过的 state cookie。

        每轮授权都会新增一条 `user-<uid>-oauth-state-<random>`，名字每次都不同，
        按 (name, domain) 去重对它们无效。不清理会在 jar 里累积几十条
        （2026-12-08 实测一次冷启动累积到 20+ 个），请求头被撑大后连接更容易被拒。
        """
        try:
            jar = self._client.cookies.jar
            for c in list(jar):
                if "oauth-state" in (c.name or "").lower():
                    jar.clear(c.domain, c.path, c.name)
        except Exception:
            pass

    def _manual_redirect_chain(
        self,
        method: str,
        path: str,
        *,
        headers: dict,
        skip_login_check: bool = False,
        probe: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        """手动跟随重定向链，在每步之间修正 JupyterHub cookie path。

        问题：JupyterHub OAuth callback 设的 jupyter-hub-token path=/hub/，
        而实际请求是 /user/{uid}/...，httpx 用 path 匹配时不发送 → 又 302 → 死循环。
        必须每步修正后再发下一步请求。

        流程：follow_redirects=False → 302 → 修正 path → 构造新 URL → 下一步

        重试：检测到登录页（NotAuthenticatedError）→ 等待后重试整个链，
        给服务端完成 jupyter-hub-token 刷新的时间（cookie 过期场景）。

        skip_login_check=True：跳过登录页检测。
        用于主动 GET 登录页（如 login_with_password 拿 CSRF token）的合法场景，
        此时响应本身就在 /user/login/index，不能误判为"未认证"。

        重试预算由 self._retry_waits 决定：max_attempts = len(_retry_waits) + 1，
        每个 attempt 失败后按 _retry_waits[attempt] 秒等待再重试。
        默认 (1.5, 3.0, 4.5) 总 9s；研究环境调用方临时切到 (5.0, 10.0, 15.0) 覆盖 30s+ 冷启动。
        """
        # 探针（probe）只问「登录还有效吗」，不能重试 11 次卡住 30 秒
        max_attempts = 1 if probe else len(self._retry_waits) + 1
        last_exc: NotAuthenticatedError | None = None
        for attempt in range(max_attempts):
            try:
                return self._run_redirect_chain(
                    method, path,
                    headers=dict(headers),
                    skip_login_check=skip_login_check,
                    **kwargs,
                )
            except NotAuthenticatedError as exc:
                last_exc = exc
                if not probe and attempt < len(self._retry_waits):
                    # 服务端完成 OAuth 链更新需要时间，按 self._retry_waits 序列递增等待
                    wait = self._retry_waits[attempt]
                    self._log.info(
                        f"[HttpTransport] OAuth 链走到登录页（attempt={attempt + 1}/{max_attempts}），"
                        f"等待 {wait:.1f}s 后重试: {exc}"
                    )
                    time.sleep(wait)
                    continue
                raise
        # 理论不会到这里（最后一次循环会 raise），但加一行兜底
        if last_exc:
            raise last_exc
        raise NotAuthenticatedError("登录已过期或凭据无效")

    def _request_with_retry(self, method: str, url: str, *, headers: dict, max_retries: int = 3, **kwargs: Any) -> httpx.Response | None:
        """单次 HTTP 请求 + NetworkError 本地重试，覆盖 OAuth 链中的网络瞬时抖动。

        研究通道不在这里重试：JupyterHub 未就绪时连接会被直接拒绝，本地重试
        只会把一次失败拉长成十几秒，真正的等待节奏由 research 层（5/10/15 秒）控制。
        """
        if is_research_path(url):
            max_retries = 0
        for attempt in range(max_retries + 1):
            try:
                return self._client.request(method, url, headers=headers, follow_redirects=False, **kwargs)
            except httpx.RequestError:
                if attempt < max_retries:
                    time.sleep(1.0)
                    continue
                return None
        return None

    def _run_redirect_chain(
        self,
        method: str,
        path: str,
        *,
        headers: dict,
        skip_login_check: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        """_manual_redirect_chain 的实际链实现（无重试），便于重试时复用。

        skip_login_check=True：跳过登录页检测（用于主动 GET 登录页等合法场景）。
        """
        current_url = path
        max_redirects = 20
        for hop in range(1, max_redirects + 1):
            response = self._request_with_retry(method, current_url, headers=headers, **kwargs)
            if response is None:
                self._log.info(
                    f"[http] 重定向链 {hop}/{max_redirects}：请求失败（网络层），"
                    f"当前={redact_url(current_url)}，起始={redact_url(path)}"
                )
                raise NetworkError()

            if response.status_code not in (301, 302, 303, 307, 308):
                is_login = (
                    not skip_login_check
                    and self._is_login_page_response(response, current_url)
                )
                self._log.info(
                    f"[http] 重定向链 {hop}/{max_redirects} 终止：HTTP {response.status_code} "
                    f"{redact_url(current_url)} | 登录页={is_login} | "
                    f"通道={'research' if is_research_path(path) or is_research_path(current_url) else 'main'}"
                )
                if is_login:
                    if is_research_path(path) or is_research_path(current_url):
                        # OAuth 链终点是登录页 = JupyterHub 的 server 没起来，
                        # 不是主站凭证失效，交给 research 层等待重试
                        raise ServiceNotReadyError(
                            "研究环境尚未就绪（重定向链终止于登录页），等待 server 启动"
                        )
                    raise NotAuthenticatedError(
                        "登录已过期或凭据无效，请先执行 jqcli auth login 刷新 cookie"
                    )
                # OAuth 链最终 200 响应同步：JupyterHub 的 _xsrf 等 cookie
                # 只在最终页 Set-Cookie（302 步骤不会），此处必须再同步一次
                # jar→string + 触发回调，否则 _xsrf 不会被持久化到文件，
                # 下次启动又得走一遍 OAuth 链。
                self._fix_jupyter_cookie_path()
                self._cleanup_oauth_state_cookies()
                self.cookie = self._jar_to_cookie_str()
                self._xsrf = self._extract_xsrf(self.cookie)
                headers["Cookie"] = self.cookie
                self._maybe_notify_cookie_change()
                return response

            # 修正 OAuth 链中 JupyterHub 设的 cookie path
            self._fix_jupyter_cookie_path()
            # 同步 cookie 到 self.cookie 和 headers
            self.cookie = self._jar_to_cookie_str()
            self._xsrf = self._extract_xsrf(self.cookie)
            headers["Cookie"] = self.cookie
            self._maybe_notify_cookie_change()

            # 解析新 URL
            loc = response.headers.get("Location", "")
            if not loc:
                if not skip_login_check and self._is_login_page_response(response, current_url):
                    if is_research_path(path) or is_research_path(current_url):
                        raise ServiceNotReadyError(
                            "研究环境尚未就绪（重定向链终止于登录页），等待 server 启动"
                        )
                    raise NotAuthenticatedError(
                        "登录已过期或凭据无效，请先执行 jqcli auth login 刷新 cookie"
                    )
                self._cleanup_oauth_state_cookies()
                return response
            prev_url = current_url
            if loc.startswith("/"):
                current_url = self.api_base + loc
            elif loc.startswith("http"):
                current_url = loc
            else:
                current_url = self.api_base + "/" + loc
            self._log.info(
                f"[http] 重定向 {hop}/{max_redirects}：{response.status_code} "
                f"{redact_url(prev_url)} → {redact_url(current_url)}"
            )

        self._log.warning(
            f"[http] 重定向链超过 {max_redirects} 跳，放弃：起始={redact_url(path)}"
        )
        if is_research_path(path):
            # 20 跳还没收敛 = 单用户 server 没起来 + 旧凭证让它一直转 OAuth。
            # 清掉 Jupyter 凭证，下一轮重试会重新走 /hub/login 拿新 token。
            self._invalidate_jupyter_credentials()
            raise ServiceNotReadyError(
                "研究环境 OAuth 链未收敛（server 未就绪或凭证已失效），已清理 Jupyter 凭证待重试"
            )
        raise NetworkError()

    @staticmethod
    def _is_login_page_response(response: httpx.Response, current_url: str) -> bool:
        """检测响应是否为聚宽/JupyterHub 登录页（而非预期的 Jupyter 内容）。

        触发场景：cookie 缺失/过期时，OAuth 链会走到 /user/login/index 或 /hub/login，
        链提前终止于 200 HTML 登录页。识别后抛 NotAuthenticatedError，让上层清晰报错。
        """
        url_path = ""
        try:
            url_path = str(response.url.path or "")
        except Exception:
            url_path = ""
        if not url_path:
            url_path = current_url.split("?")[0]
        if "/user/login" in url_path or "/hub/login" in url_path:
            return True
        ct = (response.headers.get("Content-Type") or "").lower()
        if "text/html" in ct:
            try:
                body = response.content[:2048].decode("utf-8", errors="ignore")
            except Exception:
                return False
            if "用户登录" in body:
                return True
        return False

    def _maybe_notify_cookie_change(self) -> None:
        """如果 jar 中 cookie 发生变化，触发 on_cookie_change 回调（让调用方持久化）。

        去重：相同 cookie 集合不重复通知，避免每次请求都写文件。
        """
        if not self._on_cookie_change:
            return
        sig = self._jar_signature()
        if sig == self._last_jar_signature:
            return
        self._last_jar_signature = sig
        try:
            self._on_cookie_change(self.get_jar_cookies())
        except Exception as e:
            self._log.warning(f"on_cookie_change 回调异常: {e}")

    @staticmethod
    def _extract_xsrf(cookie: str | None) -> str | None:
        if not cookie:
            return None
        m = _XSRF_RE.search(cookie)
        return m.group(1) if m else None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _headers(self, *, method: str = "GET", accept_kind: str = "json") -> dict[str, str]:
        # 使用会话级固定的 UA + 派生字段，避免同一会话内指纹漂移
        # （之前每请求 random.choice() 会让同一 cookie 携带不同指纹，是最大的机器人破绽）
        # Accept 按场景区分：HTML 页面导航 vs AJAX GET vs state-changing AJAX
        # HAR 实测聚宽前端：
        #   - AJAX GET: */*  (jQuery $.ajax 默认值)
        #   - AJAX POST/PUT/PATCH/DELETE: application/json, text/javascript, */*; q=0.01
        #     （jQuery $.ajax state-changing 默认值，HAR 实测 setName/save 等 POST 全部一致）
        #   - HTML 页面: 浏览器风格 Accept
        if accept_kind == "html":
            accept = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
        elif accept_kind == "axios":
            # 积分/验证码等新版 Vue 前端已从 jQuery 迁到 axios，实测其 XHR 一律带
            # accept: application/json, text/plain, */*（GET 与 POST 相同）
            accept = "application/json, text/plain, */*"
        elif method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            # P0 反检测：jQuery $.ajax state-changing 默认 Accept
            accept = "application/json, text/javascript, */*; q=0.01"
        else:
            # P1 反检测：jQuery ajax GET 默认 Accept 是 */*，HAR 实测聚宽前端所有 XHR GET 都是这个
            # 用 application/json 反而暴露非浏览器调用
            accept = "*/*"
        headers: dict[str, str] = {
            "User-Agent": self._session_ua,
            "Accept": accept,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            # 按 UA 实际支持声明编码（避免旧 Chrome 声明 zstd 等破绽）
            "Accept-Encoding": self._session_accept_encoding,
            # P1 反检测：jQuery ajax 不发送 Sec-Fetch-*，删除反而更像真实浏览器
            # HAR 实测聚宽前端所有 XHR 都没有 Sec-Fetch-* 头
        }
        # AJAX 特征：仅 XHR 请求带 X-Requested-With，页面导航（accept_kind="html"）不带
        # HAR 实测：浏览器页面导航（document type）不发此头，只有 XHR/fetch 才发
        if accept_kind != "html":
            headers["X-Requested-With"] = "XMLHttpRequest"
        # 浏览器安全特征头：仅 Chromium / Edge 系列带 sec-ch-ua，Safari 不发送
        # （混用 Safari UA + Chromium hints 是经典机器人破绽）
        if self._session_sec_ch_ua is not None:
            headers["sec-ch-ua"] = self._session_sec_ch_ua
            headers["sec-ch-ua-mobile"] = "?0"
            headers["sec-ch-ua-platform"] = self._session_platform_hint
        # 聚宽主站（含积分/验证码）走 cookie 认证，浏览器 XHR 从不带 Authorization。
        # 新版 Vue/axios 前端（accept_kind="axios"）必须保持一致，否则是明显的非浏览器特征
        if self.token and accept_kind != "axios":
            headers["Authorization"] = f"Bearer {self.token}"
        if self.cookie:
            headers["Cookie"] = self.cookie
            # Jupyter CSRF：仅 state-changing 请求带 X-XSRFToken
            # HAR 实测：浏览器 GET 请求不发此头，只有 POST/PUT/PATCH/DELETE 才发
            if self._xsrf and method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                headers["X-XSRFToken"] = self._xsrf
        # 浏览器同源 XHR 不发 Origin（只有跨域 CORS 才发），不加此头
        return headers

    @staticmethod
    def _is_cookie_expired_response(data: Any) -> bool:
        """检测聚宽业务层 Cookie 过期信号（HTTP 200 + JSON 错误）。

        聚宽 Cookie 过期不返回 HTTP 401/403，而是返回 200 + 业务错误码，
        如 {"code": "20000", "msg": "系统异常，请稍后重试"}。
        """
        if not isinstance(data, dict):
            return False
        code = data.get("code", "")
        msg = str(data.get("msg", ""))
        return (code == "20000" and "系统异常" in msg) or (
            code not in ("00000", "") and any(
                kw in msg for kw in ("Cookie 已过期", "Cookie 不可用", "Cookie 已失效")
            )
        )

    def _try_refresh_cookie(self) -> bool:
        """尝试通过 cookie_refresher 回调刷新 cookie，成功返回 True

        注意：刷新 cookie 时除了更新 self.cookie 字符串，还必须重建 jar。
        否则 follow_redirects=True 时 httpx 会从 jar 取旧 cookie，OAuth 链会失败。
        """
        # 诊断日志：谁调用了 refresh、当前 jar 状态
        jar_names = sorted({c.name for c in self._client.cookies.jar})
        self._log.info(
            f"[ApiClient] _try_refresh_cookie 调用, refresher={'有' if self._cookie_refresher else '无'}, "
            f"jar cookies: {jar_names}"
        )
        if not self._cookie_refresher:
            self._log.info("[http] 无 cookie_refresher，无法刷新")
            return False
        started = time.monotonic()
        try:
            new_cookie = self._cookie_refresher()
            if new_cookie:
                self.cookie = new_cookie
                self._xsrf = self._extract_xsrf(new_cookie)
                # 重建 jar：清空 .joinquant.com 域的旧 cookie，重新填充新值
                self._reset_joinquant_jar()
                self._sync_jar_from_cookie_str()
                self._last_jar_signature = self._jar_signature()
                self._log.info(
                    f"[http] Cookie 已通过 refresher 自动刷新，"
                    f"{time.monotonic() - started:.2f}s，jar={self._jar_names()}"
                )
                return True
            self._log.warning("[http] cookie_refresher 返回空，刷新失败")
        except Exception as e:
            self._log.warning(f"[http] Cookie 自动刷新异常: {e}")
        return False

    def _reset_joinquant_jar(self) -> None:
        """清空 jar 中 joinquant 相关的主站旧 cookie（用于 cookie 刷新后重建）。

        JupyterHub 凭证（jupyter-hub-token / user-<uid>）必须原样保留：
        主站重新登录只能换主站 cookie，拿不到也不该动 Jupyter 凭证。
        旧实现无差别清空所有 joinquant 域 cookie，导致每次重登都把研究环境
        的 token 删掉，OAuth 链要重走一遍甚至彻底不可用。
        """
        try:
            jar = self._client.cookies.jar
            # 收集需要保留的 cookie（非 joinquant 域，或 joinquant 域上的 Jupyter 凭证）
            keep: list = []
            for c in list(jar):
                domain = c.domain or ""
                if "joinquant" in domain and not is_jupyter_cookie_name(c.name):
                    continue
                keep.append(c)
            # 清空 jar，重新加入需要保留的 cookie
            # 注意：CookieJar 没有 append()，必须用 set_cookie()；
            # 旧代码的 append 一直是 AttributeError，被 except 吞掉后
            # 实际效果等于「无条件清空所有 joinquant cookie」。
            jar.clear()
            for c in keep:
                jar.set_cookie(c)
        except Exception as e:
            self._log.warning(f"清空 joinquant jar 失败: {e}")

    # ------------------------------------------------------------ 研究环境诊断

    def probe_main_site(self) -> bool | None:
        """探测主站登录态是否仍然有效（用于区分登录问题 vs 研究环境冷启动）。

        直接走 httpx，不经过 _send()：_send() 的 401/403 分支会触发 cookie
        刷新，探针一旦也刷新就会形成「探针 → 刷新 → 探针」的递归。

        Returns:
            True  主站有效（登录没问题，研究环境失败属于冷启动）
            False 主站登录已失效（需要重新登录）
            None  网络异常，无法判断（按冷启动处理，宁可多等也不清凭据）
        """
        started = time.monotonic()
        self._log.info(f"[http] 主站登录探针开始：GET /default/index/researchList")
        try:
            # 复用 _send 的 headers/token 注入逻辑（主站 AJAX 的 token 走 URL query，
            # 手工构造请求会漏掉，导致探针误判 401 → 白白重登一次）
            response = self._send(
                "GET",
                "/default/index/researchList",
                follow_redirects=True,
                _probe=True,
            )
        except NotAuthenticatedError as e:
            self._log.info(
                f"[http] 主站登录探针结论：失效（NotAuthenticatedError，"
                f"{time.monotonic() - started:.2f}s）: {e}"
            )
            return False
        except NetworkError as e:
            self._log.info(
                f"[http] 主站登录探针结论：网络异常，无法判断（{time.monotonic() - started:.2f}s）: {e}"
            )
            return None
        except Exception as e:
            self._log.warning(f"[http] 主站登录探针异常（按无法判断处理）: {e}")
            return None

        elapsed = time.monotonic() - started
        url_path = str(getattr(response.url, "path", "") or "")
        is_login = self._is_login_page_response(response, url_path)
        verdict, reason = True, "有效"
        if response.status_code in (401, 403):
            verdict, reason = False, f"HTTP {response.status_code}"
        elif is_login:
            verdict, reason = False, f"落到登录页 {url_path}"
        elif response.status_code != 200:
            verdict, reason = None, f"HTTP {response.status_code}"
        else:
            try:
                data = response.json()
            except ValueError:
                verdict, reason = False, "响应非 JSON"
            else:
                if self._is_cookie_expired_response(data):
                    verdict, reason = False, "业务层 Cookie 过期码"
        self._log.info(
            f"[http] 主站登录探针结论：{verdict}（{reason}），"
            f"HTTP {response.status_code}，{elapsed:.2f}s，jar={self._jar_names()}"
        )
        return verdict

    def has_jupyter_credentials(self) -> bool:
        """jar 中是否已有未过期的 JupyterHub 凭证。"""
        now = time.time()
        for c in self._client.cookies.jar:
            if not is_jupyter_cookie_name(c.name):
                continue
            expires = getattr(c, "expires", None)
            if expires is None or expires > now:
                return True
        return False

    def refresh_auth(self) -> bool:
        """重新登录主站并刷新主站 cookie（保留 Jupyter 凭证）。

        只有诊断出「登录问题」时才应调用；研究环境冷启动时绝不能走这里。
        """
        started = time.monotonic()
        self._log.info("[http] 重新登录主站（refresh_auth）开始：仅刷新主站 cookie，保留 Jupyter 凭证")
        ok = self._try_refresh_cookie()
        self._log.info(
            f"[http] 重新登录主站（refresh_auth）{'成功' if ok else '失败'}，"
            f"{time.monotonic() - started:.2f}s，jar={self._jar_names()}"
        )
        return ok

    def refresh_jupyter_auth(self) -> bool:
        """走一次 OAuth 链重新获取 JupyterHub 凭证（主站 cookie 不动）。"""
        started = time.monotonic()
        self._log.info("[http] 刷新 Jupyter 凭证（refresh_jupyter_auth）开始：走一次 OAuth 链")
        try:
            self._send(
                "GET",
                "/hub/home",
                follow_redirects=True,
                _skip_login_check=True,
                _accept_kind="html",
            )
        except Exception as e:
            self._log.warning(
                f"[http] 刷新 Jupyter 凭证失败（{time.monotonic() - started:.2f}s）: {e}"
            )
            return False
        self._fix_jupyter_cookie_path()
        self.cookie = self._jar_to_cookie_str()
        self._xsrf = self._extract_xsrf(self.cookie)
        self._maybe_notify_cookie_change()
        ok = self.has_jupyter_credentials()
        self._log.info(
            f"[http] 刷新 Jupyter 凭证{'成功' if ok else '未拿到凭证'}，"
            f"{time.monotonic() - started:.2f}s，jar={self._jar_names()}"
        )
        return ok

    def diagnose_research_failure(self) -> str:
        """研究请求失败后判别原因，返回 "login" / "jupyter" / "cold_start"。

        - login      : 主站登录已失效，需要重新登录
        - jupyter    : 主站正常但 Jupyter 凭证缺失/过期，需要走一次 OAuth 链
        - cold_start : 两者都正常，只是 server 没 spawn 完，等待即可
        """
        main_ok = self.probe_main_site()
        has_jupyter = self.has_jupyter_credentials()
        if main_ok is False:
            verdict, action = "login", "重新登录主站"
        elif main_ok is None:
            verdict, action = "cold_start", "主站探针不可用，按冷启动等待（不清凭据）"
        elif not has_jupyter:
            verdict, action = "jupyter", "走一次 OAuth 链刷新 Jupyter 凭证"
        else:
            verdict, action = "cold_start", "主站与 Jupyter 凭证均有效，等待 server 启动"
        self._log.info(
            f"[http] 研究请求失败诊断：主站探针={main_ok}，Jupyter 凭证={has_jupyter} "
            f"→ 结论={verdict}（{action}）"
        )
        return verdict

    def _send(self, method: str, path: str, *, follow_redirects: bool = False, **kwargs: Any) -> httpx.Response:
        seq = self._request_seq + 1
        started = time.monotonic()
        channel = "research" if is_research_path(path) else "main"
        self._log.debug(
            f"[http] #{seq} → {method} {redact_url(path)} | 通道={channel} | "
            f"follow={follow_redirects} | 探针={kwargs.get('_probe', False)} | "
            f"jar={self._jar_names()}"
        )
        # probe 对照（designs/11-browser-as-spec.md）：记录"要发的请求"，不关心响应。
        # 放在最前面是为了抓原始意图——后面会注入 token/ajax，归一化时这些都会被忽略。
        tap = self._tap
        if tap is not None:
            try:
                tap(method, path, kwargs.get("data"), kwargs.get("params"))
            except Exception:  # 录制异常绝不影响业务
                pass
        # P6：会话级最小请求间隔（毫秒），避免连续请求零间隔的机器人节奏
        # 真实用户操作之间有自然延迟（点击、滚动、读取响应）
        if self._last_send_time > 0:
            elapsed = time.monotonic() - self._last_send_time
            if elapsed < self._min_request_interval:
                time.sleep(self._min_request_interval - elapsed)
        # 反检测：request()/request_text() 通过 _accept_kind 注入场景类型
        accept_kind = kwargs.pop("_accept_kind", "json")
        # 内部 flag：是否跳过 OAuth 链的登录页检测
        # 主动 GET 登录页（如 login_with_password 拿 CSRF token）时必须 True，
        # 否则会被 _is_login_page_response 误判为"未认证响应"
        skip_login_check = kwargs.pop("_skip_login_check", False)
        # 内部 flag：登录态探针。命中 401/403 时不刷新 cookie（否则探针→刷新→探针
        # 会互相递归），直接把响应交回 probe_main_site 判定。
        probe = kwargs.pop("_probe", False)
        headers = {**self._headers(method=method, accept_kind=accept_kind), **kwargs.pop("headers", {})}
        # P0 反检测：浏览器 100% 自动带 Referer，缺失即爬虫
        # 默认设为 algorithm/index/list（HAR 实测：所有 XHR 的 referer 都指向策略列表页）
        # 调用方显式传 Referer 时保留调用方值
        if "Referer" not in headers:
            headers["Referer"] = f"{self.api_base}/algorithm/index/list"
        # P0 反检测：浏览器 token 传递方式按 method 区分
        # HAR 实测：GET token 走 URL query (?token=xxx)；
        #          POST/PUT/PATCH/DELETE token 走 form body，URL 完全没有 token
        # 之前一刀切两边都塞导致 POST 的 URL 也带 token，与浏览器行为不一致
        # _inject_token=False 时跳过注入（如 Jupyter API 不带 token）
        inject_token = kwargs.pop("_inject_token", True)
        is_state_changing = method.upper() in ("POST", "PUT", "PATCH", "DELETE")
        if self.token and inject_token:
            if not is_state_changing:
                # GET：token 走 URL query
                params = kwargs.pop("params", None) or {}
                if isinstance(params, dict) and "token" not in params:
                    params = {**params, "token": self.token}
                    kwargs["params"] = params
            # state-changing：token 走 form body
            if is_state_changing:
                data = kwargs.get("data")
                if isinstance(data, dict) and "token" not in data:
                    kwargs["data"] = {**data, "token": self.token}
        # P0 反检测：jQuery $.ajax POST form data 默认带 charset=UTF-8
        # httpx 默认只发 application/x-www-form-urlencoded（无 charset），与浏览器不一致
        if is_state_changing and isinstance(kwargs.get("data"), dict):
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        # P0 反检测：state-changing 请求自动加 ?ajax=1 URL 参数
        # HAR 实测聚宽前端所有 AJAX POST/PUT/PATCH/DELETE 都带 ajax=1（服务端用于识别 AJAX 调用）
        if is_state_changing:
            params = kwargs.get("params") or {}
            if isinstance(params, dict) and "ajax" not in params:
                params = {**params, "ajax": "1"}
                kwargs["params"] = params
        self._request_seq += 1
        # 5xx 冷启动重试：聚宽研究 Jupyter 长时间不用会关闭内核，
        # 首次 HTTP 请求触发启动期间会返回 503 Service Unavailable。
        # 用 self._retry_waits 控制预算（默认 1.5/3.0/4.5 = 9s；research 入口临时切到 5/10/15 = 30s）。
        response = None
        for attempt in range(len(self._retry_waits) + 1):
            if follow_redirects:
                # 手动跟重定向：JupyterHub OAuth 链会在过程中设 path=/hub/ 的 cookie，
                # 必须每步修正后才能发下一步请求，httpx 内部跟重定向时无法插入修正逻辑
                response = self._manual_redirect_chain(
                    method, path, headers=headers, skip_login_check=skip_login_check,
                    probe=probe, **kwargs
                )
            else:
                try:
                    response = self._client.request(method, path, headers=headers, follow_redirects=False, **kwargs)
                except httpx.RequestError as exc:
                    self._last_send_time = time.monotonic()
                    raise NetworkError() from exc
            self._last_send_time = time.monotonic()
            # 服务器冷启动：等待后重试整个请求
            if response.status_code in (502, 503, 504):
                if is_research_path(path):
                    # 研究环境的 5xx 由 research 层统一等待重试，
                    # 避免内外两层预算叠加成 30s × 30 次
                    self._log_outcome(seq, started, method, path, response.status_code,
                                      note="研究通道 5xx → ServiceNotReadyError")
                    raise ServiceNotReadyError(
                        f"研究环境服务未就绪（HTTP {response.status_code}），等待 server 启动"
                    )
                if attempt < len(self._retry_waits):
                    wait = self._retry_waits[attempt]
                    self._log.info(
                        f"[ApiClient] HTTP {response.status_code}（attempt={attempt + 1}/{len(self._retry_waits) + 1}，"
                        f"疑似服务器冷启动），等待 {wait:.1f}s 后重试"
                    )
                    time.sleep(wait)
                    continue
            break
        if response is None:
            # 防御：上面循环至少执行一次
            raise ApiError("请求未返回响应")
        if response.status_code in (401, 403):
            if probe:
                self._log_outcome(seq, started, method, path, response.status_code,
                                  note="登录探针 → 交回判定（不刷新）")
                return response
            if is_research_path(path):
                # 研究通道的 401/403 通常只是 JupyterHub 的 server 还没 spawn 完。
                # 这里绝不能走 _try_refresh_cookie()：刷新会清 joinquant jar，
                # 顺手把 jupyter-hub-token / user-<uid> 删掉，越刷新越不可用。
                self._log_outcome(seq, started, method, path, response.status_code,
                                  note="研究通道 → ServiceNotReadyError（不刷新 cookie）")
                raise ServiceNotReadyError(
                    f"研究环境尚未就绪（HTTP {response.status_code}），等待 server 启动"
                )
            # 诊断日志：哪个请求触发 auth refresh
            # 用于诊断"为何 HTTP 登录被反复触发"这类问题
            jar_names = sorted({c.name for c in self._client.cookies.jar})
            self._log.info(
                f"[ApiClient] 检测到 {response.status_code} → 触发 cookie refresh: "
                f"{method} {path}, 当前 jar: {jar_names}"
            )
            if self._try_refresh_cookie():
                # 重试一次（用新 cookie 重建 headers，保留原 accept_kind + 默认 Referer）
                # kwargs 已经在前面注入了 token（params 中），重试时无需再注入
                headers = {**self._headers(method=method, accept_kind=accept_kind)}
                if "Referer" not in headers:
                    headers["Referer"] = f"{self.api_base}/algorithm/index/list"
                try:
                    if follow_redirects:
                        response = self._manual_redirect_chain(method, path, headers=headers, probe=probe, **kwargs)
                    else:
                        response = self._client.request(method, path, headers=headers, follow_redirects=False, **kwargs)
                except httpx.RequestError as exc:
                    raise NetworkError() from exc
                if response.status_code not in (401, 403):
                    if follow_redirects:
                        self.cookie = self._jar_to_cookie_str()
                        self._xsrf = self._extract_xsrf(self.cookie)
                        self._maybe_notify_cookie_change()
                    if response.status_code == 404:
                        self._log_outcome(seq, started, method, path, 404, note="刷新后仍 404")
                        raise NotFoundError("资源不存在")
                    if response.status_code >= 400:
                        self._log_outcome(seq, started, method, path, response.status_code,
                                          note="刷新后仍失败")
                        raise ApiError(f"请求失败（HTTP {response.status_code}）", status_code=response.status_code)
                    self._log_outcome(seq, started, method, path, response.status_code,
                                      note="主站通道，cookie 刷新后成功")
                    return response
            self._log_outcome(seq, started, method, path, response.status_code,
                              note="主站通道 → 刷新后仍未认证")
            raise NotAuthenticatedError("登录已过期或凭据无效")
        if response.status_code == 404:
            self._log_outcome(seq, started, method, path, 404, note="资源不存在（不重试）")
            raise NotFoundError("资源不存在")
        if response.status_code >= 400:
            self._log_outcome(seq, started, method, path, response.status_code)
            raise ApiError(f"请求失败（HTTP {response.status_code}）", status_code=response.status_code)
        self._log_outcome(seq, started, method, path, response.status_code)
        return response

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        # AJAX API 请求：JSON Accept
        kwargs.setdefault("_accept_kind", "json")
        # 冷启动重试：聚宽 Jupyter 长时间不用会关闭内核，冷启动期间首次请求
        # 可能拿到 200 + HTML（loading 页/内部重定向页，body 不含"用户登录"）。
        # 这种情况下 _send 不会重试（仅 5xx/401/403 触发），
        # request() 层用 _retry_waits 控制预算持续重试，直到 JSON 解析成功。
        last_exc: ValueError | None = None
        for attempt in range(len(self._retry_waits) + 1):
            try:
                response = self._send(method, path, **kwargs)
            except NetworkError:
                if is_research_path(path):
                    # 研究通道的连接失败多半是 server 还没起来，用 research 层的
                    # 5/10/15 秒节奏等待；这里再叠 11 次 × 3 秒只会让单次尝试拖到 50 秒
                    raise
                # _send 内部已重试过 5xx，这里不二次重试，直接抛出
                if attempt < len(self._retry_waits):
                    wait = self._retry_waits[attempt]
                    self._log.info(
                        f"[ApiClient] 连接失败（attempt={attempt + 1}/"
                        f"{len(self._retry_waits) + 1}），等待 {wait:.1f}s 后重试"
                    )
                    time.sleep(wait)
                    continue
                raise
            if not response.content:
                return None
            try:
                data = response.json()
            except ValueError as exc:
                from_url = str(getattr(response.url, "path", "") or "")
                if is_research_path(path) or is_research_path(from_url):
                    # 研究通道拿到 HTML（登录页 / loading 页）都只说明 JupyterHub
                    # 的 server 还没就绪。交给 research 层统一等待重试，
                    # 不在这里刷新 cookie（刷新会删掉 Jupyter 凭证）。
                    # server 未就绪时它自己的 token 也可能已被重置，留着会让
                    # 下一轮重试陷入 OAuth 死循环，这里顺手清掉。
                    self._invalidate_jupyter_credentials()
                    raise ServiceNotReadyError(
                        f"研究环境返回了非 JSON 响应（status={response.status_code}，"
                        f"path={from_url or path}），等待 server 启动"
                    ) from exc
                # 登录页：刷 cookie 后重试一次（保留原行为）
                if self._is_login_page_response(response, from_url):
                    if self._try_refresh_cookie():
                        try:
                            response = self._send(method, path, **kwargs)
                            if response.content:
                                return response.json()
                        except ValueError:
                            pass
                    # 登录页 + refresh 失败 → 直接报错，不走冷启动重试
                    raise ApiError("服务端返回了无效 JSON") from exc
                # 非登录页的 HTML = 冷启动 loading 页，按 _retry_waits 持续重试
                if attempt < len(self._retry_waits):
                    wait = self._retry_waits[attempt]
                    self._log.info(
                        f"[ApiClient] 响应非 JSON（status={response.status_code}，"
                        f"path={from_url!r}），疑似冷启动 loading 页，"
                        f"attempt={attempt + 1}/{len(self._retry_waits) + 1}，"
                        f"等待 {wait:.1f}s 后重试"
                    )
                    time.sleep(wait)
                    last_exc = exc
                    continue
                # 预算耗尽
                raise ApiError(
                    f"服务端返回了无效 JSON（冷启动重试 {len(self._retry_waits)} 次后仍失败）"
                ) from exc
            # 业务层 Cookie 过期检测：聚宽返回 HTTP 200 + JSON 错误（非 401/403）
            if self._is_cookie_expired_response(data):
                self._log.info(f"[ApiClient] 检测到业务层 Cookie 过期: {method} {path}")
                if self._try_refresh_cookie():
                    try:
                        retry_resp = self._send(method, path, **kwargs)
                        if retry_resp.content:
                            return retry_resp.json()
                        return None
                    except Exception:
                        pass
                # refresh 失败 → 返回原始错误响应，让调用方自行处理
                return data
            return data
        # 理论不会到这里（最后一次循环会 raise），兜底
        raise ApiError("服务端返回了无效 JSON") from last_exc

    def request_text(self, method: str, path: str, **kwargs: Any) -> str:
        # HTML 页面请求：浏览器风格 Accept
        kwargs.setdefault("_accept_kind", "html")
        response = self._send(method, path, **kwargs)
        return response.text

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def get_text(self, path: str, **kwargs: Any) -> str:
        return self.request_text("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.request("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> Any:
        return self.request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.request("DELETE", path, **kwargs)
