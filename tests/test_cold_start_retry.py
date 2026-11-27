"""request() 冷启动重试回归测试。

背景：聚宽 Jupyter 长时间不用会关闭内核，冷启动期间首次请求会拿到 200 + HTML
（loading 页或内部重定向页，body 不含"用户登录"）。
原逻辑：response.json() 抛 ValueError → _is_login_page_response = False → 直接抛
"服务端返回了无效 JSON"，让上层重试整个调用。

期望：request() 在 200 + 非 JSON 时主动按 _retry_waits 间隔重试，直到
- JSON 解析成功，或
- _retry_waits 预算耗尽（默认 30s）

回归目标：2026-07-06 切账号后 research list logs 冷启动失败问题。
"""
import os
import sys
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.client import ApiClient
from transport.errors import ApiError


def make_loading_response():
    """构造 200 + HTML loading 页响应（模拟冷启动期间的服务端响应）。"""
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b"<html><body>Loading...</body></html>"
    resp.text = "<html><body>Loading...</body></html>"
    resp.url = MagicMock()
    resp.url.path = "/user/12345/api/contents/logs"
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
    """首次返回 200+HTML（非登录页）应触发冷启动重试。"""
    http = make_client()
    loading = make_loading_response()
    ok = make_json_response()
    # 第一次返回 loading，第二次返回 JSON
    http._send = MagicMock(side_effect=[loading, ok])

    result = http.get("/user/12345/api/contents/logs")

    assert result == {"items": [{"name": "foo.log"}]}, f"应返回 JSON 解析结果，实际: {result}"
    assert http._send.call_count == 2, f"_send 应被调 2 次，实际 {http._send.call_count}"


def test_request_exhausts_retry_budget_then_raises():
    """连续返回 HTML，重试用尽后抛 ApiError。"""
    http = make_client(retry_waits=(0.01, 0.01, 0.01))  # 3 waits → 4 attempts
    loading = make_loading_response()
    http._send = MagicMock(return_value=loading)

    try:
        http.get("/user/12345/api/contents/logs")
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


def test_request_login_page_takes_priority_over_cold_start():
    """登录页（body 含"用户登录"）走原有 cookie 刷新逻辑，不走冷启动重试。"""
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

    result = http.get("/user/12345/api/contents/logs")

    assert result == {"items": [{"name": "foo.log"}]}
    # 登录页逻辑：refresh cookie + retry 1 次（不进入冷启动重试循环）
    assert http._send.call_count == 2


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
    test_request_login_page_takes_priority_over_cold_start()
    test_request_immediate_success_no_retry()
    print("All tests passed")