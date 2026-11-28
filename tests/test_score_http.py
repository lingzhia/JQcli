"""HTTP 积分任务与登录滑块补全的单元测试

覆盖：appSecret 派生、任务状态判定、签到/阅读领取流程（含滑块求解）、
登录 105 分支的求解重放。全部用假 client，不访问网络。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from api.transport.http_transport import HttpTransport  # noqa: E402


@pytest.fixture(autouse=True)
def _stub_slider(monkeypatch):
    """默认让滑块求解成功：领奖请求现在总是先解验证码（与浏览器同序）"""
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "")
    monkeypatch.setattr(
        slider,
        "solve",
        lambda *a, **k: slider.SolveResult(
            ok=True, token="vc-0", axis_x=1, score=0.99
        ),
    )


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
    # 浏览器实测：未签到时 login 键根本不存在（签到成功后才出现），缺失＝待办
    assert HttpTransport._task_pending(tasks, "unknown") is True


# ---------------------------------------------------------------- 签到 / 阅读


def test_run_checkin_claims_when_task_absent():
    """taskList 里没有 login 键 = 未签到，必须发起领取（不能谎报已完成）"""
    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "00000", "data": []},
        }
    )
    t = _transport(api)
    assert t._run_checkin({}) is True
    assert any(c[1] == "/credits/task/receiveCredits" for c in api.calls)


def test_run_checkin_skips_when_already_done():
    t = _transport(_FakeApi())
    assert t._run_checkin({"login": {"status": 1}}) is True


def test_claim_credits_sends_appkey_and_validecode():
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
    # 浏览器实测字段名是 appKey（不是 token），且与滑块 token 一次发出
    assert set(body) >= {"appKey", "appSecret", "ruleKey", "valideCode"}
    assert body["appKey"] == "t" * 64
    assert body["ruleKey"] == "login"
    assert body["valideCode"] == "vc-0"


def test_claim_credits_treats_already_signed_as_success():
    """重复签到返回「今日已签到!」是业务结果，不是失败"""
    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "20000", "msg": "今日已签到!"},
        }
    )
    t = _transport(api)
    ok, msg = t._claim_credits("login")
    assert ok is True
    assert "已签到" in msg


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


def test_run_reading_skips_browse_when_already_browsed(monkeypatch):
    """post_view.status==0 = 已浏览待领取，不应再浏览一遍"""
    api = _FakeApi(
        {
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "00000", "data": None},
        }
    )
    t = _transport(api)
    called = []
    monkeypatch.setattr(t, "_browse_community_article", lambda: called.append(1) or True)
    assert t._run_reading({"post_view": {"status": 0}}) is True
    assert called == []
    assert [c for c in api.calls if c[1] == "/credits/task/receiveCredits"]


def test_run_reading_browses_then_claims_when_absent(monkeypatch):
    """新的一天任务键缺失：必须浏览上报后再领取"""
    api = _FakeApi(
        {"/credits/task/receiveCredits": {"code": "00000", "data": None}}
    )
    t = _transport(api)
    order = []
    monkeypatch.setattr(t, "_browse_community_article", lambda: order.append("browse") or True)
    monkeypatch.setattr(
        t,
        "_claim_credits",
        lambda k: order.append(("claim", k)) or (True, ""),
    )
    assert t._run_reading({}) is True
    assert order == ["browse", ("claim", "post_view")]


def test_run_reading_skips_when_done(monkeypatch):
    """status==1 已领取：不发任何请求"""
    api = _FakeApi({})
    t = _transport(api)
    monkeypatch.setattr(
        t, "_browse_community_article", lambda: pytest.fail("不应浏览")
    )
    assert t._run_reading({"post_view": {"status": 1}}) is True
    assert api.calls == []


def test_browse_reports_post_view():
    """浏览文章必须上报 postView，否则服务端不会把 post_view 置为已完成"""
    api = _FakeApi(
        {
            "/community/post/listV2?limit=20&page=1&cate=3&type=isNew": {
                "code": "00000",
                "data": {"list": [{"postId": "a" * 32}, {"postId": "b" * 32}]},
            },
            "/user/account/getToken": {"code": "00000", "data": {"token": "k" * 64}},
            "/community/post/postView": {"code": "00000", "data": []},
        }
    )
    t = _transport(api)
    assert t._browse_community_article() is True
    body = [c[2].get("data") for c in api.calls if c[1] == "/community/post/postView"][0]
    assert set(body) >= {"appKey", "appSecret", "postId"}
    assert body["appKey"] == "k" * 64
    assert body["postId"] in ("a" * 32, "b" * 32)


def test_run_reading_skips_claim_when_browse_fails(monkeypatch):
    """上报失败时不能发领取请求：必然被拒，还多一条可疑流量"""
    api = _FakeApi({})
    t = _transport(api)
    monkeypatch.setattr(t, "_browse_community_article", lambda: False)
    assert t._run_reading({}) is False
    assert not [c for c in api.calls if c[1] == "/credits/task/receiveCredits"]


def test_run_score_task_full_flow(monkeypatch):
    """签到 + 阅读全流程：先建页面上下文，再读任务，最后领取"""
    from core import slider

    monkeypatch.setattr(slider, "check_dependencies", lambda: "")

    api = _FakeApi(
        {
            "/credits/task/getTaskInfo": {
                "code": "00000",
                "data": {"taskList": {}},
            },
            "/user/account/getUserInfo": {"code": "00000", "data": {"amount": 100}},
            "/user/account/getToken": {"code": "00000", "data": {"token": "t" * 64}},
            "/credits/task/receiveCredits": {"code": "00000", "data": None},
        }
    )
    t = _transport(api)
    monkeypatch.setattr(t, "_browse_community_article", lambda: True)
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
