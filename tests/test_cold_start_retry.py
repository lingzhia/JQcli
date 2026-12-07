"""request() 冷启动重试回归测试。

背景：聚宽 Jupyter 长时间不用会关闭内核，冷启动期间首次请求会拿到 200 + HTML
（loading 页或内部重定向页，body 不含"用户登录"）。

2026-12-07 结论修订：
- 研究通道（/user/<uid>/、/hub/、/research）的 HTML/登录页不再由 request()
  内层重试，也不刷新 cookie，统一抛 ServiceNotReadyError 交给 research 层
  （见 tests/test_research_cold_start_diagnosis.py）；
- 主站路径的冷启动内层重试行为保持不变，本文件保留这部分回归保护。
"""
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.client import ApiClient
from transport.errors import ApiError, ServiceNotReadyError


def make_loading_response(path="/default/index/researchList"):
    """构造 200 + HTML loading 页响应（模拟冷启动期间的服务端响应）。"""
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b"<html><body>Loading...</body></html>"
    resp.text = "<html><body>Loading...</body></html>"
    resp.url = MagicMock()
    resp.url.path = path
    resp.json = MagicMock(side_effect=ValueError("not JSON"))
    return resp


def make_json_response(payload: dict | None = None):
    """构造 200 + JSON 响应。"""
    import json
    resp = MagicMock()
    resp.status_code = 200
    if payload is None:
        payload = {"items": [{"name": "foo.log"}]}
    resp.content = json.dumps(payload).encode()
    resp.json = MagicMock(return_value=payload)
    return resp


def make_client(retry_waits=(0.01, 0.02)):
    """构造最小 client，关闭 sleep 让测试快。"""
    http = ApiClient("https://www.joinquant.com", cookie="PHPSESSID=abc; token=t; uid=u")
    http._retry_waits = retry_waits
    http._log = MagicMock()
    return http


def test_request_retries_on_cold_start_html():
    """主站路径首次返回 200+HTML（非登录页）应触发冷启动重试。"""
    http = make_client()
    loading = make_loading_response()
    ok = make_json_response()
    http._send = MagicMock(side_effect=[loading, ok])

    result = http.get("/default/index/researchList")

    assert result == {"items": [{"name": "foo.log"}]}, f"应返回 JSON 解析结果，实际: {result}"
    assert http._send.call_count == 2, f"_send 应被调 2 次，实际 {http._send.call_count}"


def test_request_exhausts_retry_budget_then_raises():
    """主站路径连续返回 HTML，重试用尽后抛 ApiError。"""
    http = make_client(retry_waits=(0.01, 0.01, 0.01))  # 3 waits → 4 attempts
    loading = make_loading_response()
    http._send = MagicMock(return_value=loading)

    try:
        http.get("/default/index/researchList")
        raise AssertionError("应抛 ApiError")
    except ApiError as e:
        assert "无效 JSON" in str(e) or "冷启动" in str(e), f"错误信息: {e}"


def test_request_no_retry_when_response_has_no_content():
    """204 No Content（response.content 为空）应直接返回 None，不重试。"""
    http = make_client()
    empty_resp = MagicMock()
    empty_resp.status_code = 204
    empty_resp.content = b""
    http._send = MagicMock(return_value=empty_resp)

    result = http.delete("/user/12345/api/contents/foo.log")

    assert result is None
    assert http._send.call_count == 1, f"空响应不应重试，实际 {http._send.call_count} 次"


def test_research_login_page_does_not_refresh_cookie():
    """研究通道的登录页 = JupyterHub 没起来，交回 research 层等待，不刷新 cookie。"""
    http = make_client()
    login_page = MagicMock()
    login_page.status_code = 200
    login_page.content = b"<html><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95</title></html>"
    login_page.text = "<html><title>用户登录</title></html>"
    login_page.url = MagicMock()
    login_page.url.path = "/hub/login"
    login_page.json = MagicMock(side_effect=ValueError("not JSON"))
    http._send = MagicMock(return_value=login_page)
    http._try_refresh_cookie = MagicMock(return_value=True)

    try:
        http.get("/user/12345/api/contents/logs")
        raise AssertionError("应抛 ServiceNotReadyError")
    except ServiceNotReadyError:
        pass
    assert http._try_refresh_cookie.call_count == 0, "冷启动不得触发重新登录"


def test_main_site_login_page_still_refreshes():
    """主站路径的登录页仍走原有 cookie 刷新逻辑（登录问题才刷新）。"""
    http = make_client()
    login_page = MagicMock()
    login_page.status_code = 200
    login_page.content = b"<html><title>\xe7\x94\xa8\xe6\x88\xb7\xe7\x99\xbb\xe5\xbd\x95</title></html>"
    login_page.text = "<html><title>用户登录</title></html>"
    login_page.url = MagicMock()
    login_page.url.path = "/user/login/index"
    login_page.json = MagicMock(side_effect=ValueError("not JSON"))
    ok = make_json_response()
    http._send = MagicMock(side_effect=[login_page, ok])
    http._try_refresh_cookie = MagicMock(return_value=True)

    result = http.get("/algorithm/index/list")

    assert result == {"items": [{"name": "foo.log"}]}
    assert http._send.call_count == 2
    assert http._try_refresh_cookie.call_count == 1


def test_request_immediate_success_no_retry():
    """首次就拿到 JSON 时不应重试。"""
    http = make_client()
    ok = make_json_response()
    http._send = MagicMock(return_value=ok)

    result = http.get("/user/12345/api/contents/logs")

    assert result == {"items": [{"name": "foo.log"}]}
    assert http._send.call_count == 1, f"首次成功不应重试，实际 {http._send.call_count} 次"


if __name__ == "__main__":
    test_request_retries_on_cold_start_html()
    test_request_exhausts_retry_budget_then_raises()
    test_request_no_retry_when_response_has_no_content()
    test_research_login_page_does_not_refresh_cookie()
    test_main_site_login_page_still_refreshes()
    test_request_immediate_success_no_retry()
    print("All tests passed")
