"""HTTP 积分任务与登录滑块补全的单元测试

覆盖：appSecret 派生、任务状态判定、签到/阅读领取流程（含滑块求解）、
登录 105 分支的求解重放。全部用假 client，不访问网络。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.http_transport import HttpTransport  # noqa: E402


class _Log:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass


class _FakeApi:
    """假的 ApiClient：按路径返回预设响应，并记录调用"""

    api_base = "https://www.joinquant.com"

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict]] = []

    def _pick(self, method, path):
        value = self.responses.get(path)
        if callable(value):
            return value(method, path)
        return value if value is not None else {}

    def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        return self._pick("GET", path)

    def post(self, path, **kwargs):
        # 深拷贝 data：实现里可能复用同一个 form dict（后一次追加 valideCode）
        recorded = dict(kwargs)
        if isinstance(recorded.get("data"), dict):
            recorded["data"] = dict(recorded["data"])
        self.calls.append(("POST", path, recorded))
        return self._pick("POST", path)

    def get_text(self, path, **kwargs):
        self.calls.append(("GET_TEXT", path, kwargs))
        return ""


def _transport(api) -> HttpTransport:
    return HttpTransport(api, _Log())


# ---------------------------------------------------------------- appSecret


def test_derive_app_secret_matches_frontend_algorithm():
    """token 三段重排后取 md5（与前端 fetchSecret 一致）"""
    assert (
        HttpTransport._derive_app_secret("abcdefghij")
        == "f6c79754a93cb4932db87437f24179b6"
    )


def test_derive_app_secret_handles_short_token():
    secret = HttpTransport._derive_app_secret("ab")
    assert len(secret) == 32


# ---------------------------------------------------------------- 任务状态


def test_task_pending_reads_status():
    tasks = {"login": {"status": 1}, "post_view": {"status": 0}}
    assert HttpTransport._task_pending(tasks, "login") is False
    assert HttpTransport._task_pending(tasks, "post_view") is True
    assert HttpTransport._task_pending(tasks, "unknown") is False


# ---------------------------------------------------------------- 签到 / 阅读


def test_run_checkin_skips_when_task_absent():
    """没有 login 任务（如新账号）视为无需签到"""
    t = _transport(_FakeApi())
    assert t._run_checkin({}) is True


def test_run_checkin_skips_when_already_done():
    t = _transport(_FakeApi())
    assert t._run_checkin({"login": {"status": 1}}) is True


def test_claim_credits_success_without_slider():
    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "00000", "data": None},
        }
    )
    t = _transport(api)
    ok, msg = t._claim_credits("login")
    assert ok is True
    assert msg == "领取成功"
    # 请求体必须带 token / appSecret / ruleKey
    body = [c[2].get("data") for c in api.calls if c[1] == "/credits/task/receiveCredits"][0]
    assert set(body) >= {"token", "appSecret", "ruleKey"}
    assert body["ruleKey"] == "login"


def test_claim_credits_retries_with_validecode(monkeypatch):
    """首次返回需要验证码时，求解后带 valideCode 重试"""
    from core import slider

    calls = {"n": 0}

    def receive(method, path):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"code": "20000", "msg": "服务验证失败,请重新验证"}
        return {"code": "00000", "data": None}

    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": receive,
        }
    )
    monkeypatch.setattr(
        slider, "solve",
        lambda *a, **k: slider.SolveResult(ok=True, token="vc-1", axis_x=10, score=0.99),
    )
    t = _transport(api)
    ok, _ = t._claim_credits("login")
    assert ok is True
    posts = [c[2].get("data") for c in api.calls if c[1] == "/credits/task/receiveCredits"]
    assert "valideCode" not in posts[0]
    assert posts[1]["valideCode"] == "vc-1"


def test_claim_credits_fails_when_slider_fails(monkeypatch):
    from core import slider

    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "20000", "msg": "服务验证失败"},
        }
    )
    monkeypatch.setattr(
        slider, "solve",
        lambda *a, **k: slider.SolveResult(ok=False, message="您操作失误太多"),
    )
    t = _transport(api)
    ok, msg = t._claim_credits("login")
    assert ok is False
    assert "失误" in msg


def test_run_score_task_reports_missing_dependencies(monkeypatch):
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "缺少 opencv-python")
    t = _transport(_FakeApi())
    result = t.run_score_task()
    assert result.success is False
    assert "opencv" in result.error


def test_run_score_task_full_flow(monkeypatch):
    """签到 + 阅读全流程：先建页面上下文，再读任务，最后领取"""
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "")

    api = _FakeApi(
        {
            "/credits/task/getTaskInfo": {
                "code": "00000",
                "data": {"taskList": {"login": {"status": 0}}},
            },
            "/user/account/getUserInfo": {"code": "00000", "data": {"amount": 100}},
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "00000", "data": None},
        }
    )
    t = _transport(api)
    monkeypatch.setattr(t, "_browse_community_article", lambda: None)
    result = t.run_score_task()
    assert result.success is True
    assert result.data.checkin_done is True
    # 必须先访问积分页建立上下文，否则 getTaskInfo 会报"不合法的请求方式"
    assert api.calls[0][0] == "GET_TEXT"
    assert api.calls[0][1] == "/view/user/floor?type=creditsdesc"


# ---------------------------------------------------------------- 登录 105


def test_retry_login_with_slider_replays_once(monkeypatch):
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "")

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _LoginApi(_FakeApi):
        def _send(self, method, path, **kwargs):
            self.calls.append((method, path, kwargs))
            return _Resp({"code": "00000", "data": {"user": {"nickName": "n"}}})

    api = _LoginApi()
    monkeypatch.setattr(
        slider, "solve",
        lambda *a, **k: slider.SolveResult(ok=True, token="vc-9", axis_x=88, score=0.98),
    )
    t = _transport(api)
    payload = t._retry_login_with_slider(
        form={"username": "u", "pwd": "p", "token": "tk"},
        headers={"Referer": "https://www.joinquant.com/user/login/index"},
        payload={"code": "105", "msg": "登录次数过多"},
    )
    assert payload["code"] == "00000"
    sent = [c for c in api.calls if c[1] == "/user/login/doLoginByText"][0]
    assert sent[2]["data"]["valideCode"] == "vc-9"


def test_retry_login_with_slider_keeps_original_on_failure(monkeypatch):
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "")
    monkeypatch.setattr(
        slider, "solve",
        lambda *a, **k: slider.SolveResult(ok=False, message="匹配失败"),
    )
    original = {"code": "105", "msg": "登录次数过多"}
    t = _transport(_FakeApi())
    assert t._retry_login_with_slider(form={"a": 1}, headers={}, payload=original) is original
