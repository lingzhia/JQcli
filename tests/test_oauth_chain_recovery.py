"""OAuth 链失败恢复测试。

回归 a497e34 之后出现的"research list HTTP 模式失败: 服务端返回了无效 JSON"问题。
三个修复点：
1. JqcliError.__str__ 返回 message（之前 dataclass 未传给 Exception，导致 str(e) 空字符串）
2. _manual_redirect_chain 走到聚宽登录页时抛 NotAuthenticatedError，而不是返回 HTML
3. _send 重试机制：OAuth 链走通后让重试几次，给服务端完成 Set-Cookie 的时间
"""

import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.client import ApiClient
from transport.errors import (
    ApiError,
    JqcliError,
    NetworkError,
    NotAuthenticatedError,
    ServiceNotReadyError,
)
from httpx import Response


# ===== 1. JqcliError __str__ 修复 =====

def test_jqcli_error_str_returns_message():
    """JqcliError 的 str() 必须返回 message（之前是空字符串）。"""
    err = ApiError("服务端返回了无效 JSON")
    assert str(err) == "服务端返回了无效 JSON", f"实际: {str(err)!r}"
    assert err.message == "服务端返回了无效 JSON"


def test_jqcli_error_str_in_subclasses():
    """所有子异常的 str() 都应返回 message。"""
    assert str(NotAuthenticatedError("登录已过期")) == "登录已过期"
    assert str(NotAuthenticatedError())  # 默认消息
    assert str(NetworkError())  # 默认消息
    assert str(NetworkError("自定义网络错误")) == "自定义网络错误"


def test_jqcli_error_str_in_str_format():
    """f-string 和 str.format 拼接的异常消息不为空。"""
    err = ApiError("OAuth 链未走通")
    msg = f"HTTP 请求失败: {err}"
    assert "OAuth 链未走通" in msg, f"实际: {msg!r}"


# ===== 2. _manual_redirect_chain 检测登录页 =====

def _make_client_with_redirects(redirect_responses: list[MagicMock]) -> ApiClient:
    """构造一个 ApiClient，把 _client.request 替换为预设响应序列（自动循环）。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    # 禁用 cookie refresher
    client._cookie_refresher = None
    responses = list(redirect_responses)
    call_idx = {"i": 0}

    def side_effect(*a, **kw):
        i = call_idx["i"]
        call_idx["i"] += 1
        # 循环使用响应（重试时从头走链）
        return responses[i % len(responses)]

    client._client.request = MagicMock(side_effect=side_effect)
    return client


def _make_response(status_code: int, url_path: str = "/", body: bytes = b"", headers: dict | None = None) -> MagicMock:
    """构造 httpx.Response 替身用于测试（用 MagicMock 而非真实 Response）。"""
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.content = body
    resp.url.path = url_path
    return resp


def test_manual_redirect_chain_detects_login_page():
    """研究通道走到登录页（200 HTML）→ 抛 ServiceNotReadyError。

    2026-12-07 行为变更：研究通道（/user/<uid>/、/hub/）的登录页只代表
    JupyterHub server 没 spawn 完，不是主站凭证失效，交回 research 层等待重试。
    主站路径走到登录页仍抛 NotAuthenticatedError（见 test_main_site_* 用例）。
    """
    # 模拟：302 -> /hub/api/oauth2/authorize -> 302 -> /hub/login -> 302 -> /user/login/index -> 200 HTML 登录页
    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95 - JoinQuant</title></head></html>'
    responses = [
        _make_response(302, headers={"Location": "/user/10000000000/tree?"}),
        _make_response(302, headers={"Location": "/hub/api/oauth2/authorize?client_id=x"}),
        _make_response(302, headers={"Location": "/hub/login?next=..."}),
        _make_response(302, headers={"Location": "/user/login/index?from_research=1"}),
        _make_response(200, url_path="/user/login/index", body=login_body, headers={"Content-Type": "text/html"}),
    ]
    client = _make_client_with_redirects(responses)
    with pytest.raises(ServiceNotReadyError) as exc_info:
        client._manual_redirect_chain("GET", "/user/10000000000/api/contents", headers={})
    msg = str(exc_info.value)
    assert any(kw in msg for kw in ("就绪", "启动", "登录")), \
        f"错误消息应提示环境未就绪，实际: {msg!r}"


def test_manual_redirect_chain_main_site_still_raises_not_authenticated():
    """主站路径走到登录页仍抛 NotAuthenticatedError（行为不变）。"""
    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95 - JoinQuant</title></head></html>'
    responses = [
        _make_response(302, headers={"Location": "/user/login/index?from=1"}),
        _make_response(200, url_path="/user/login/index", body=login_body, headers={"Content-Type": "text/html"}),
    ]
    client = _make_client_with_redirects(responses)
    with pytest.raises(NotAuthenticatedError):
        client._manual_redirect_chain("GET", "/algorithm/index/list", headers={})


def test_manual_redirect_chain_passes_through_real_response():
    """走到真正的 Jupyter contents 响应（200 JSON）→ 正常返回，不抛异常。"""
    json_body = b'{"name": "", "path": "", "content": []}'
    responses = [
        _make_response(200, url_path="/user/10000000000/api/contents", body=json_body, headers={"Content-Type": "application/json"}),
    ]
    client = _make_client_with_redirects(responses)
    response = client._manual_redirect_chain("GET", "/user/10000000000/api/contents", headers={})
    assert response.status_code == 200


# ===== 2.5. _skip_login_check 标志：主动 GET 登录页的合法场景 =====

def test_run_redirect_chain_skip_login_check_bypasses_detection():
    """主动 GET /user/login/index（拿 CSRF token）→ 传 skip_login_check=True，不抛 NotAuthenticatedError。

    回归保护：26dda68 引入的 _is_login_page_response 把 URL path 含 /user/login 视为登录页，
    但 login_with_password 第 1 步就是要主动 GET 登录页，被误伤后 HTTP 模式 login 永远卡住。
    """
    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95 - JoinQuant</title></head></html>'
    responses = [
        _make_response(200, url_path="/user/login/index", body=login_body, headers={"Content-Type": "text/html"}),
    ]
    client = _make_client_with_redirects(responses)
    # skip_login_check=True → 走到登录页不抛错，正常返回响应
    response = client._run_redirect_chain(
        "GET", "/user/login/index", headers={}, skip_login_check=True,
    )
    assert response.status_code == 200


def test_send_skip_login_check_kwarg_end_to_end():
    """_send 透传 _skip_login_check kwarg 到 _manual_redirect_chain / _run_redirect_chain。

    端到端验证：通过 _send("_skip_login_check=True") 调用，最终到达 _run_redirect_chain
    时 skip_login_check=True，跳过登录页检测。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None

    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95</title></head></html>'

    def fake_run(method, path, *, headers, skip_login_check=False, **kwargs):
        # 验证 _send 透传 skip_login_check=True 到了这里
        assert skip_login_check is True, f"skip_login_check 应为 True，实际: {skip_login_check}"
        return _make_response(200, url_path="/user/login/index", body=login_body, headers={"Content-Type": "text/html"})

    client._run_redirect_chain = fake_run

    # _send 通过 _skip_login_check=True kwarg 触发，整链不应抛错
    response = client._send(
        "GET", "/user/login/index",
        follow_redirects=True, _skip_login_check=True, _accept_kind="html",
    )
    assert response.status_code == 200


def test_send_default_still_detects_login_page():
    """回归：_send 不传 _skip_login_check 时，登录页检测照常生效。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None

    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95</title></head></html>'

    def fake_run(method, path, *, headers, skip_login_check=False, **kwargs):
        # 验证 _send 不传 _skip_login_check 时，传到这里是 False
        assert skip_login_check is False, f"默认应为 False，实际: {skip_login_check}"
        # 模拟 _run_redirect_chain 检测到登录页（默认行为）
        raise NotAuthenticatedError("登录已过期，请先执行 jqcli auth login 刷新 cookie")

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    _time.sleep = lambda *_: None
    try:
        with pytest.raises(NotAuthenticatedError):
            client._send("GET", "/user/login/index", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep


# ===== 3. _send 重试机制 =====

def test_send_retries_on_not_authenticated():
    """OAuth 链走到登录页时 _send 重试若干次，给服务端完成链更新的时间。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None

    # 模拟：前两次跑链抛 NotAuthenticatedError（走到登录页），
    # 重试若干次后最终成功（返回真实 200 JSON）
    real_json_body = b'{"content": []}'
    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        if call_count["n"] <= 2:
            raise NotAuthenticatedError("登录已过期，请先执行 jqcli auth login 刷新 cookie")
        return _make_response(200, url_path="/user/10000000000/api/contents", body=real_json_body, headers={"Content-Type": "application/json"})

    # 替换内层 _run_redirect_chain，外层 _manual_redirect_chain 的重试逻辑保留
    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    _time.sleep = lambda *_: None
    try:
        response = client._send("GET", "/user/10000000000/api/contents", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    assert response.status_code == 200, f"应最终成功，实际: {response.status_code}"
    assert call_count["n"] >= 2, f"应至少重试一次，实际调用 {call_count['n']} 次"


def test_send_gives_up_after_max_retries():
    """持续失败时 _send 抛 NotAuthenticatedError，不无限重试。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None

    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        raise NotAuthenticatedError("登录已过期")

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    _time.sleep = lambda *_: None
    try:
        with pytest.raises(NotAuthenticatedError):
            client._send("GET", "/user/10000000000/api/contents", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    # 应重试若干次后放弃，不超过 max_attempts
    # 默认 (3.0,) * 10 → 11 attempts
    assert 1 <= call_count["n"] <= 11, f"调用次数应在 1~11 之间，实际 {call_count['n']}"


# ===== 4. _retry_waits 实例属性控制重试预算 =====

def test_retry_waits_default_and_override():
    """_retry_waits 默认 (3.0,) * 10 = 30s 总等待 / 11 attempts；可被外部覆盖。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    # 默认值：3s × 10 = 30s 覆盖研究环境冷启动
    assert client._retry_waits == (3.0,) * 10
    # 外部可覆盖
    client._retry_waits = (5.0, 10.0)
    assert client._retry_waits == (5.0, 10.0)


def test_retry_waits_override_extends_budget():
    """_retry_waits 长度决定 max_attempts：N waits → N+1 attempts，N 个 sleep。

    默认 (3.0,) * 10 = 11 attempts + 10 个 3s sleep = 30s 总等待。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None
    # 默认 (3.0,) * 10 → 11 attempts + 10 个 3s sleep
    assert client._retry_waits == (3.0,) * 10

    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        raise NotAuthenticatedError("登录已过期")

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    sleeps: list[float] = []
    _time.sleep = lambda s: sleeps.append(s)
    try:
        with pytest.raises(NotAuthenticatedError):
            client._send("GET", "/x", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    # 验证默认 budget：11 attempts + 10 个 3s sleep
    assert call_count["n"] == 11, f"应调用 11 次，实际: {call_count['n']}"
    assert sleeps == [3.0] * 10, f"sleep 序列错误: {sleeps}"


# ===== 5. _send 5xx 冷启动重试（研究 Jupyter 服务器冷启动场景）=====

def test_send_retries_on_503_cold_start():
    """服务器 503 (冷启动) → _send 重试若干次，按 self._retry_waits 序列 sleep。

    聚宽研究 Jupyter 长时间不用会关闭内核，首次 HTTP 请求触发启动期间返回 503。
    客户端不应立即报错，应按 3s 等待后重试，给服务器完成冷启动的时间。
    10 次失败后放弃。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None
    # 默认预算 (3.0,) * 10
    assert client._retry_waits == (3.0,) * 10

    # 模拟：前 2 次 503 冷启动，第 3 次 200 OK
    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        return _make_response(
            503 if call_count["n"] <= 2 else 200,
            url_path="/default/index/researchList",
            body=b'{"content": []}',
            headers={"Content-Type": "application/json"},
        )

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    sleeps: list[float] = []
    _time.sleep = lambda s: sleeps.append(s)
    try:
        response = client._send("GET", "/default/index/researchList", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    assert response.status_code == 200, f"应最终成功，实际: {response.status_code}"
    assert call_count["n"] == 3, f"应调用 3 次（前 2 次 503 + 第 3 次 200），实际: {call_count['n']}"
    # 默认 (3.0,) * 10：第 1 次 503 后等 3s，第 2 次 503 后等 3s，第 3 次 200 不等
    assert sleeps == [3.0, 3.0], f"sleep 序列错误: {sleeps}"


def test_research_503_raises_service_not_ready_without_inner_retry():
    """研究通道的 503 直接交回 research 层，不在 _send 内层耗预算。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None
    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        return _make_response(503, url_path="/user/10000000000/api/contents", body=b"", headers={})

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    sleeps: list[float] = []
    _time.sleep = lambda s: sleeps.append(s)
    try:
        with pytest.raises(ServiceNotReadyError):
            client._send("GET", "/user/10000000000/api/contents", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    assert call_count["n"] == 1, f"内层不应重试，实际 {call_count['n']} 次"
    assert sleeps == [], f"内层不应 sleep，实际: {sleeps}"


def test_send_gives_up_on_503_after_max_retries():
    """持续 503 时 _send 最终抛 ApiError，10 次失败后放弃，不无限重试。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None
    # 默认预算 (3.0,) * 10 → 11 attempts
    assert client._retry_waits == (3.0,) * 10

    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        return _make_response(503, url_path="/x", body=b"", headers={})

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    sleeps: list[float] = []
    _time.sleep = lambda s: sleeps.append(s)
    try:
        with pytest.raises(ApiError) as exc_info:
            client._send("GET", "/x", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    assert "503" in str(exc_info.value), f"错误消息应包含 503，实际: {exc_info.value}"
    # 11 attempts + 10 个 3s sleep
    assert call_count["n"] == 11, f"应调用 11 次，实际: {call_count['n']}"
    assert sleeps == [3.0] * 10, f"sleep 序列错误: {sleeps}"


def test_send_does_not_retry_on_4xx():
    """4xx (业务错误) 不应被当作冷启动重试，只重试 5xx。"""
    client = ApiClient("https://www.joinquant.com", cookie="")
    client._cookie_refresher = None
    # 默认预算
    assert client._retry_waits == (3.0,) * 10

    call_count = {"n": 0}

    def fake_run(method, path, *, headers, **kwargs):
        call_count["n"] += 1
        return _make_response(400, url_path="/x", body=b"bad request", headers={})

    client._run_redirect_chain = fake_run

    import time as _time
    orig_sleep = _time.sleep
    sleeps: list[float] = []
    _time.sleep = lambda s: sleeps.append(s)
    try:
        with pytest.raises(ApiError):
            client._send("GET", "/x", follow_redirects=True)
    finally:
        _time.sleep = orig_sleep

    # 4xx 不重试，只调用 1 次
    assert call_count["n"] == 1, f"4xx 不应重试，实际调用 {call_count['n']} 次"
    assert sleeps == [], f"4xx 不应有 sleep，实际: {sleeps}"


# ===== 6. request() 收到 200 + 登录页 HTML 时触发 cookie 刷新 + 重试 =====

def _make_html_response(status_code, url_path, body, headers=None):
    """构造 HTML 响应 —— response.json() 显式抛 ValueError 模拟真实情况。"""
    resp = _make_response(status_code, url_path=url_path, body=body, headers=headers)
    resp.json = MagicMock(side_effect=ValueError("not json"))
    return resp


def _make_json_response(status_code, url_path, payload, headers=None):
    """构造 JSON 响应 —— response.json() 返回真实字典。"""
    resp = _make_response(status_code, url_path=url_path, body=payload, headers=headers)
    resp.json = MagicMock(return_value=payload)
    return resp


def test_request_retries_on_login_page_html():
    """request() 收到 200 + 登录页 HTML 时，触发 cookie 刷新并重试一次。

    真实场景：cookie 过期但服务端不重定向（URL 不在 auth 路径），
    直接 200 + HTML 返回登录页。_send 不会触发 401/403 刷新，
    但 response.json() 仍会因 body 不是 JSON 而失败。

    旧行为：json() 抛 ValueError → ApiError("服务端返回了无效 JSON")
    新行为：检测到登录页 → _try_refresh_cookie() + _send() 重试一次 → 返回 JSON

    回归目标：2026-07-06 某策略 v3_1 回测日志未找到问题 —— cookie 过期
    但 200 + HTML 时 HTTP 模式无法自助恢复。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    refresh_mock = MagicMock(return_value="new_cookie=abc; path=/")
    client._cookie_refresher = refresh_mock

    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95 - JoinQuant</title></head></html>'

    call_count = {"n": 0}

    def fake_send(method, path, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            # 第一次：cookie 过期，服务端返回 200 + 登录页 HTML（不重定向）
            # json() 抛 ValueError 模拟真实情况
            return _make_html_response(
                200, "/api/something", login_body,
                {"Content-Type": "text/html; charset=utf-8"},
            )
        # 第二次：用新 cookie 重试，返回真实 JSON
        return _make_json_response(
            200, "/api/something", {"result": "ok"},
            {"Content-Type": "application/json"},
        )

    client._send = fake_send

    result = client.request("GET", "/api/something")

    assert result == {"result": "ok"}, f"应返回 JSON 数据，实际: {result!r}"
    assert call_count["n"] == 2, f"应重试一次，实际调用 {call_count['n']} 次"
    assert refresh_mock.called, "应触发 cookie 刷新"


def test_request_no_retry_on_non_login_html():
    """request() 收到 200 + 非登录页 HTML（错误页/运维页）时不触发 cookie 刷新。

    区分：任何 HTML 错误页不应误触发 cookie 刷新循环。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    refresh_mock = MagicMock(return_value="new_cookie=abc; path=/")
    client._cookie_refresher = refresh_mock

    error_body = b'<!doctype html><html><body>500 Internal Server Error</body></html>'

    def fake_send(method, path, **kwargs):
        return _make_html_response(
            200, "/api/something", error_body,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    client._send = fake_send

    with pytest.raises(ApiError) as exc_info:
        client.request("GET", "/api/something")

    assert "无效 JSON" in str(exc_info.value), f"错误消息应保留，实际: {exc_info.value}"
    assert not refresh_mock.called, "非登录页 HTML 不应触发 cookie 刷新"


def test_request_no_retry_when_refresh_fails():
    """request() 检测到登录页但 cookie 刷新失败时直接抛错，不无限循环。

    失败路径兜底：refresh 失败不能导致再次刷新或再次重试。
    """
    client = ApiClient("https://www.joinquant.com", cookie="")
    # cookie refresher 返回 None 表示刷新失败
    refresh_mock = MagicMock(return_value=None)
    client._cookie_refresher = refresh_mock

    login_body = b'<!doctype html><html><head><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95</title></head></html>'

    call_count = {"n": 0}

    def fake_send(method, path, **kwargs):
        call_count["n"] += 1
        return _make_html_response(
            200, "/api/something", login_body,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    client._send = fake_send

    with pytest.raises(ApiError) as exc_info:
        client.request("GET", "/api/something")

    assert "无效 JSON" in str(exc_info.value), f"错误消息应保留，实际: {exc_info.value}"
    # refresh 失败：不应重试 _send
    assert call_count["n"] == 1, f"refresh 失败不应重试，实际调用 {call_count['n']} 次"
    assert refresh_mock.called, "应尝试刷新一次"


if __name__ == "__main__":
    # 不依赖 pytest 的简易运行模式
    print("test_jqcli_error_str_returns_message")
    test_jqcli_error_str_returns_message()
    print("test_jqcli_error_str_in_subclasses")
    test_jqcli_error_str_in_subclasses()
    print("test_jqcli_error_str_in_str_format")
    test_jqcli_error_str_in_str_format()
    print("test_manual_redirect_chain_detects_login_page")
    test_manual_redirect_chain_detects_login_page()
    print("test_manual_redirect_chain_passes_through_real_response")
    test_manual_redirect_chain_passes_through_real_response()
    print("test_run_redirect_chain_skip_login_check_bypasses_detection")
    test_run_redirect_chain_skip_login_check_bypasses_detection()
    print("test_send_skip_login_check_kwarg_end_to_end")
    test_send_skip_login_check_kwarg_end_to_end()
    print("test_send_default_still_detects_login_page")
    test_send_default_still_detects_login_page()
    print("test_send_retries_on_not_authenticated")
    test_send_retries_on_not_authenticated()
    print("test_send_gives_up_after_max_retries")
    test_send_gives_up_after_max_retries()
    print("test_retry_waits_default_and_override")
    test_retry_waits_default_and_override()
    print("test_retry_waits_override_extends_budget")
    test_retry_waits_override_extends_budget()
    print("test_send_retries_on_503_cold_start")
    test_send_retries_on_503_cold_start()
    print("test_send_gives_up_on_503_after_max_retries")
    test_send_gives_up_on_503_after_max_retries()
    print("test_send_does_not_retry_on_4xx")
    test_send_does_not_retry_on_4xx()
    print("test_request_retries_on_login_page_html")
    test_request_retries_on_login_page_html()
    print("test_request_no_retry_on_non_login_html")
    test_request_no_retry_on_non_login_html()
    print("test_request_no_retry_when_refresh_fails")
    test_request_no_retry_when_refresh_fails()
    print("\n所有测试通过 ✓")