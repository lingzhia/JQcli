"""登录态判定：用积分接口探针取代落地 URL / 昵称硬编码。

背景（2026-11-29 真机）：聚宽登录成功后的落地页不再是
`view/user/floor?type=mainFloor`，而 `core/login.py` 用 URL 精确相等判断登录
成功，于是「登录成功」被误判为「登录失败」；另有一处硬编码了某个用户昵称。
判据改为：带浏览器 cookie 请求一次 `/user/account/getUserInfo`，能拿到积分
数据就算登录成功（与用户口径一致）。
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.login import Login  # noqa: E402


OK_PAYLOAD = {"code": "00000", "data": {"amount": 74, "totalAmount": 84}}
UNAUTH_PAYLOAD = {"code": "401", "msg": "请登录", "data": None}


class _FakeResponse:
    def __init__(self, payload, ok=True):
        self._payload = payload
        self.ok = ok

    def json(self):
        return self._payload


class _FakeRequest:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


class _FakePage:
    def __init__(self, request=None, evaluate_result=None, url="https://www.joinquant.com/"):
        self.url = url
        self.context = SimpleNamespace(request=request) if request is not None else SimpleNamespace()
        self._evaluate_result = evaluate_result
        self.evaluate_calls = []

    def evaluate(self, script):
        self.evaluate_calls.append(script)
        if isinstance(self._evaluate_result, Exception):
            raise self._evaluate_result
        return self._evaluate_result


def _login(page):
    login = Login.__new__(Login)  # 不读 config，只测探测逻辑
    login.page = page
    login._log = SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None)
    return login


def test_probe_true_when_credits_available():
    req = _FakeRequest(response=_FakeResponse(OK_PAYLOAD))
    assert _login(_FakePage(request=req))._probe_logged_in() is True
    assert req.calls[0][0].endswith("/user/account/getUserInfo")


def test_probe_false_when_not_authenticated():
    req = _FakeRequest(response=_FakeResponse(UNAUTH_PAYLOAD))
    assert _login(_FakePage(request=req))._probe_logged_in() is False


def test_probe_false_when_response_not_ok():
    req = _FakeRequest(response=_FakeResponse(OK_PAYLOAD, ok=False))
    assert _login(_FakePage(request=req))._probe_logged_in() is False


def test_probe_false_when_data_empty():
    payload = {"code": "00000", "data": None}
    req = _FakeRequest(response=_FakeResponse(payload))
    assert _login(_FakePage(request=req))._probe_logged_in() is False


def test_probe_false_on_request_error():
    req = _FakeRequest(error=RuntimeError("network down"))
    assert _login(_FakePage(request=req))._probe_logged_in() is False


def test_probe_falls_back_to_page_fetch():
    page = _FakePage(request=None, evaluate_result=OK_PAYLOAD)
    login = _login(page)
    # 没有 context.request 时走页面内 fetch
    page.context = SimpleNamespace()
    assert login._probe_logged_in() is True
    assert page.evaluate_calls


def test_probe_false_when_fallback_returns_none():
    page = _FakePage(request=None, evaluate_result=None)
    assert _login(page)._probe_logged_in() is False


def test_probe_false_when_fallback_payload_unauthenticated():
    page = _FakePage(request=None, evaluate_result=UNAUTH_PAYLOAD)
    assert _login(page)._probe_logged_in() is False


def test_no_hardcoded_nickname_or_mainfloor_url_gate():
    """回归守护：登录成功判定不能再依赖昵称或 mainFloor 精确 URL。"""
    source = open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core", "login.py"),
        encoding="utf-8",
    ).read()
    assert "小雪菜菜子" not in source
    assert 'self.page.url == "https://www.joinquant.com/view/user/floor?type=mainFloor"' not in source
    assert "_probe_logged_in" in source
