"""回归测试：聚宽 HTTP 密码登录端点已迁移

背景（2026-11-23 线上复现）：
- 旧端点 POST /user/login/doLogin 与 GET/PUT/OPTIONS 全部返回 405，
  响应头 Server: Tengine、body 为阿里云盾"访问被阻断"页 → 该路径整体被 WAF 拦截。
- 聚宽前端已改为 POST /user/login/doLoginByText（密码登录），
  表单字段从 CyLoginForm[username]/CyLoginForm[pwd] 改为 username/pwd，
  token 仍来自登录页 window.tokenData。
- 实测新端点 + username/pwd/token 返回 code=00000 且会话有效（isLogin=1）。

本测试锁定：
1. POST 目标是 /user/login/doLoginByText，不再打 /user/login/doLogin
2. 表单字段为 username/pwd/token
3. code=00000 时返回成功并带上 cookies
4. 非 00000 时返回 is_user_error（不触发无意义 fallback）
"""

import os
import sys
import types
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.result import ApiResult
from api.transport.http_transport import HttpTransport


LOGIN_HTML = '''<script>
window.tokenData={name:"token",value:"deadbeefcafe1234"};
</script>'''


class FakeCookie:
    def __init__(self, name, value):
        self.name = name
        self.value = value
        self.domain = ".joinquant.com"
        self.path = "/"
        self.expires = None
        self.secure = True
        self._rest = {"httponly": True}


class FakeResponse:
    def __init__(self, text="", payload=None):
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeHttpClient:
    """只实现 login_with_password 用到的 ApiClient 表面"""

    def __init__(self, login_payload, status_code=None):
        self.api_base = "https://www.joinquant.com"
        self.cookie = ""
        self.calls = []
        self.login_payload = login_payload
        self.status_code = status_code
        self._client = types.SimpleNamespace(
            cookies=types.SimpleNamespace(jar=[FakeCookie("PHP1SESSID2026", "sess")])
        )

    def _send(self, method, path, **kwargs):
        self.calls.append({"method": method, "path": path, "kwargs": kwargs})
        if path == "/user/login/index":
            return FakeResponse(text=LOGIN_HTML)
        if path in ("/user/login/doLoginByText", "/user/login/doLogin"):
            if self.status_code and self.status_code >= 400:
                from transport.errors import ApiError
                raise ApiError(f"请求失败（HTTP {self.status_code}）", status_code=self.status_code)
            return FakeResponse(payload=self.login_payload)
        raise AssertionError(f"unexpected path {path}")

    def _extract_xsrf(self, cookie):
        return None


def _make_transport(http):
    return HttpTransport(http, MagicMock())


def test_login_posts_to_new_endpoint_with_new_field_names():
    http = FakeHttpClient({
        "data": {"redirect": "/", "user": {"user": "123456", "mobile": "13800000000"}},
        "status": "0",
        "code": "00000",
        "msg": "",
    })
    result = _make_transport(http).login_with_password("13800000000", "secret")

    assert result.success is True, result
    paths = [c["path"] for c in http.calls]
    assert "/user/login/index" in paths
    assert "/user/login/doLoginByText" in paths
    assert "/user/login/doLogin" not in paths, "旧端点已被 WAF 拦截(405)，不得再调用"

    post = next(c for c in http.calls if c["path"] == "/user/login/doLoginByText")
    data = post["kwargs"]["data"]
    assert data["username"] == "13800000000"
    assert data["pwd"] == "secret"
    assert data["token"] == "deadbeefcafe1234"
    assert "CyLoginForm[username]" not in data

    assert result.data["username"] == "13800000000"
    assert result.data["cookies"], "成功后应返回 cookies"
    print("  ✓ test_login_posts_to_new_endpoint_with_new_field_names")


def test_login_non_zero_code_is_user_error():
    http = FakeHttpClient({"data": None, "status": "2", "code": "10000", "msg": "密码错误"})
    result = _make_transport(http).login_with_password("13800000000", "wrong")

    assert result.success is False
    assert "密码错误" in (result.error or "")
    assert result.metadata.get("is_user_error") is True
    print("  ✓ test_login_non_zero_code_is_user_error")


if __name__ == "__main__":
    test_login_posts_to_new_endpoint_with_new_field_names()
    test_login_non_zero_code_is_user_error()
    print("all passed")
