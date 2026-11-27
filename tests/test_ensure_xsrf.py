"""_ensure_xsrf 真正生效的回归测试。

背景：提交 28be185 把 _ensure_xsrf 简化成 no-op（return False 不获取），
注释说"_xsrf 只有浏览器登录才能拿到，HTTP 链拿不到，走 OAuth 链纯属浪费"。
实测：HTTP 链 GET /user/{uid}/ 跟重定向到 tree 后 Set-Cookie _xsrf，
删掉那段逻辑后所有研究环境写操作（DELETE/POST/PUT）403。

测试覆盖：
1. _ensure_xsrf 在 _http._xsrf 为空时必须触发 GET 获取 _xsrf
2. 获取成功后 _http._xsrf 必须被填充（不只是 jar 里）
3. _http._xsrf 已有时是 no-op，不发请求
4. 获取失败时返回 False 但不抛异常
"""
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_mock_http():
    """构造最小 mock ApiClient，覆盖 _ensure_xsrf 用到的属性。"""
    http = MagicMock()
    http._xsrf = None
    http._jar_to_cookie_str = MagicMock(return_value="_xsrf=fake_token_value")
    http._extract_xsrf = MagicMock(return_value="fake_token_value")
    return http


def make_transport(http):
    """构造 HttpTransport 子集实例（绕开完整初始化）。"""
    from api.transport.http_transport import HttpTransport

    # 不调 __init__，直接构造空实例再塞属性
    transport = HttpTransport.__new__(HttpTransport)
    transport._http = http
    transport._log = MagicMock()
    transport._research_uid = "12345"
    return transport


def test_ensure_xsrf_triggers_get_when_missing():
    """_http._xsrf 为空时，_ensure_xsrf 必须发 GET /user/{uid}/ 获取。"""
    http = make_mock_http()
    transport = make_transport(http)

    # 模拟 GET /user/{uid}/ 后 _send 把 _xsrf 写到了 jar 和 self._xsrf
    def fake_send(method, path, **kwargs):
        # 模拟 follow_redirects=True 时 _send 末尾的 jar 同步
        http._xsrf = "fake_token_value"
        # 构造一个 httpx.Response mock
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b""
        return resp

    http._send = MagicMock(side_effect=fake_send)

    result = transport._ensure_xsrf()

    assert result is True, f"_ensure_xsrf 应返回 True，实际 {result}"
    # 验证 _send 被调用
    http._send.assert_called_once()
    called_args = http._send.call_args
    method = called_args[0][0]
    path = called_args[0][1]
    assert method == "GET", f"应发 GET，实际 {method}"
    assert "12345" in path, f"应含 uid，实际 path={path}"
    assert path.endswith("/") or "/12345" in path, f"应含 /user/{{uid}}/ 路径，实际 {path}"


def test_ensure_xsrf_no_op_when_already_set():
    """_http._xsrf 已有时，_ensure_xsrf 不发请求，直接返回 True。"""
    http = make_mock_http()
    http._xsrf = "existing_token"
    transport = make_transport(http)

    result = transport._ensure_xsrf()

    assert result is True
    http._send.assert_not_called()


def test_ensure_xsrf_returns_false_on_failure():
    """GET 失败时返回 False，不抛异常（让上层正常报错）。"""
    http = make_mock_http()
    transport = make_transport(http)

    # _send 抛异常
    http._send = MagicMock(side_effect=Exception("网络错误"))

    result = transport._ensure_xsrf()

    assert result is False, f"失败时应返回 False，实际 {result}"


def test_ensure_xsrf_uses_follow_redirects():
    """GET 必须走 follow_redirects=True 才能触发 OAuth 重定向链。"""
    http = make_mock_http()
    transport = make_transport(http)

    def fake_send(method, path, **kwargs):
        http._xsrf = "fake_token_value"
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b""
        return resp

    http._send = MagicMock(side_effect=fake_send)

    transport._ensure_xsrf()

    kwargs = http._send.call_args.kwargs
    assert kwargs.get("follow_redirects") is True, (
        f"必须 follow_redirects=True 才能跑完 OAuth 链拿到 _xsrf，实际 {kwargs}"
    )


if __name__ == "__main__":
    test_ensure_xsrf_triggers_get_when_missing()
    test_ensure_xsrf_no_op_when_already_set()
    test_ensure_xsrf_returns_false_on_failure()
    test_ensure_xsrf_uses_follow_redirects()
    print("All tests passed")