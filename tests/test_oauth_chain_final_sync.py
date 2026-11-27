"""OAuth 链最终 200 响应也要同步 jar→cookie+回调（修复 _xsrf 不持久化的 bug）。

背景：研究环境 JupyterHub OAuth 链的最后一步是 GET /user/{uid}/tree，返回 200 +
Set-Cookie _xsrf。原 _run_redirect_chain 只在 302 重定向时同步 cookie + 触发
_on_cookie_change 回调，200 末尾直接 return。结果：
- jar 里有 _xsrf ✓（httpx 在响应处理时写入 jar）
- self._xsrf 还是 None ✗（jar→string 没同步）
- 文件里没 _xsrf ✗（_on_cookie_change 没触发）

下次启动 jqcli 时 _xsrf 缺失，_ensure_xsrf 又会主动 fetch 一次，浪费一次 OAuth 链。

测试覆盖：
1. OAuth 链最终 200 响应（Set-Cookie _xsrf 在此处）后 self._xsrf 必须从 jar 同步
2. OAuth 链最终 200 响应后 _on_cookie_change 回调必须触发（让 _xsrf 进文件）
3. 中间 302 步骤的同步行为不变（不回归）
"""
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.client import ApiClient


def make_302_response(location: str):
    """构造 302 重定向响应（中间步骤，无 Set-Cookie _xsrf）。"""
    resp = MagicMock()
    resp.status_code = 302
    resp.headers = {"Location": location}
    return resp


def make_200_with_xsrf_in_jar(jar, xsrf_value: str, body: str = '{"ok": true}'):
    """构造 200 响应 + 模拟 httpx 把 Set-Cookie 写入 jar（OAuth 链最终页面行为）。"""
    # 模拟 httpx 处理 Set-Cookie：先写入 jar 再返回响应
    jar.set("_xsrf", xsrf_value, domain="www.joinquant.com")
    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {}
    resp.content = body.encode()
    resp.text = body
    resp.json = MagicMock(return_value={"ok": True})
    return resp


def make_client_with_initial_jar(initial_cookies: list[dict]):
    """构造 ApiClient，预设 jar 含指定 cookies，初始 _xsrf 为 None。"""
    http = ApiClient("https://www.joinquant.com", cookie="")
    for c in list(http._client.cookies.jar):
        http._client.cookies.jar.clear()
    for c in initial_cookies:
        http._client.cookies.set(
            c["name"], c["value"], domain=c.get("domain", "www.joinquant.com")
        )
    http._xsrf = None
    http._on_cookie_change = MagicMock()
    return http


def test_oauth_chain_final_200_syncs_xsrf_to_string():
    """OAuth 链最终 200 响应（Set-Cookie _xsrf 在此处）后 self._xsrf 必须从 jar 提取。

    模拟真实时序：
    - 302 步骤：jar 里没有 _xsrf
    - 200 步骤：响应处理时 jar 写入 _xsrf
    - run_redirect_chain 返回前：self._xsrf 必须 = jar 里的 _xsrf
    """
    # OAuth 链开始时 jar 已有 jupyter-hub-token，但 _xsrf 还没有
    initial = [
        {"name": "PHPSESSID", "value": "x", "domain": "www.joinquant.com"},
        {"name": "jupyter-hub-token", "value": "ytoken", "domain": "www.joinquant.com"},
    ]
    http = make_client_with_initial_jar(initial)
    jar = http._client.cookies  # 句柄，方便闭包修改

    call_count = {"n": 0}
    def fake_request_with_retry(method, url, headers, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return make_302_response("/user/12345/tree")
        # 第二次：最终 200 响应，httpx 会把 Set-Cookie _xsrf 写入 jar
        return make_200_with_xsrf_in_jar(jar, "fake_xsrf_value")

    http._request_with_retry = fake_request_with_retry

    resp = http._run_redirect_chain("GET", "/user/12345/", headers={})

    assert resp.status_code == 200
    # 关键断言：self._xsrf 必须从 jar 同步到 string
    assert http._xsrf == "fake_xsrf_value", (
        f"OAuth 链最终 200 后 self._xsrf 应从 jar 同步，实际: {http._xsrf!r}"
    )


def test_oauth_chain_final_200_callback_includes_xsrf():
    """OAuth 链最终 200 响应后的回调必须包含 _xsrf（让 _xsrf 进文件）。

    模拟真实时序：302 步骤的回调不带 _xsrf（jar 里还没有），最终 200 步骤必须
    再触发一次回调，那时 jar 才有 _xsrf。
    """
    initial = [
        {"name": "PHPSESSID", "value": "x", "domain": "www.joinquant.com"},
    ]
    http = make_client_with_initial_jar(initial)
    jar = http._client.cookies

    # 记录每次回调收到的 cookies 列表
    callback_snapshots = []
    def capture_callback(cookies):
        callback_snapshots.append([c["name"] for c in cookies])
    http._on_cookie_change = MagicMock(side_effect=capture_callback)

    call_count = {"n": 0}
    def fake_request_with_retry(method, url, headers, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return make_302_response("/hub/login")  # 302 不设 _xsrf
        return make_200_with_xsrf_in_jar(jar, "final_xsrf")  # 200 才设 _xsrf

    http._request_with_retry = fake_request_with_retry

    http._run_redirect_chain("GET", "/user/12345/", headers={})

    # 至少有一次回调的 cookies 列表包含 _xsrf
    has_xsrf_callback = any("_xsrf" in snap for snap in callback_snapshots)
    assert has_xsrf_callback, (
        f"OAuth 链结束后，必须有至少一次回调包含 _xsrf 才能持久化到文件。"
        f"实际回调快照: {callback_snapshots}"
    )


def test_intermediate_302_step_still_syncs_and_callbacks():
    """中间 302 步骤仍触发同步 + 回调（不回归原行为）。"""
    initial = [{"name": "PHPSESSID", "value": "x", "domain": "www.joinquant.com"}]
    http = make_client_with_initial_jar(initial)

    def fake_request_with_retry(method, url, headers, **kwargs):
        return make_302_response("/hub/login")

    http._request_with_retry = fake_request_with_retry

    try:
        http._run_redirect_chain("GET", "/user/12345/", headers={})
    except Exception:
        pass

    assert http._on_cookie_change.called


if __name__ == "__main__":
    test_oauth_chain_final_200_syncs_xsrf_to_string()
    test_oauth_chain_final_200_callback_includes_xsrf()
    test_intermediate_302_step_still_syncs_and_callbacks()
    print("All tests passed")