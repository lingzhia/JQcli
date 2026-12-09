"""研究环境冷启动：登录问题 vs 冷启动问题的判别（回归测试）。

背景（2026-12-07）：
    研究环境（JupyterHub 单用户 server）冷启动时，contents API 会返回
    401/403、302→登录页、200+登录页 HTML 或 200+loading HTML。旧逻辑把这些
    信号一律当成「登录失效」，触发 `_try_refresh_cookie()`；刷新时会清空
    整个 joinquant jar，把刚拿到的 `jupyter-hub-token` / `user-<uid>` 一起
    删掉，于是越重试越回不去，30 次重登后报「登录已过期」。

期望：
    - 研究通道（/user/<uid>/、/hub/、/research）的未就绪信号不被当作
      登录失效，统一抛 ServiceNotReadyError，由 research 层决定是否等待；
    - 研究请求失败后先探测主站是否仍有效，以此区分「登录问题」和「冷启动」；
      只有登录问题才重新登录，冷启动只等待（5/10/15 秒，共 3 次）；
    - 刷新主站 cookie 时保留 Jupyter 凭证。
"""
import json
import os
import sys
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport import research as research_mod
from transport.client import ApiClient, is_research_path, merge_persisted_cookies
from transport.errors import (
    ApiError,
    NetworkError,
    NotFoundError,
    NotAuthenticatedError,
    ServiceNotReadyError,
)


# ---------------------------------------------------------------- helpers


def make_client(retry_waits=(0.01, 0.02)):
    http = ApiClient("https://www.joinquant.com", cookie="PHPSESSID=abc; token=t; uid=u")
    http._retry_waits = retry_waits
    http._log = MagicMock()
    return http


def make_response(status_code=200, body=b"{}", path="/user/12345/api/contents/logs", payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = body
    resp.text = body.decode("utf-8", "replace")
    resp.url = MagicMock()
    resp.url.path = path
    if payload is None:
        resp.json = MagicMock(side_effect=ValueError("not JSON"))
    else:
        resp.json = MagicMock(return_value=payload)
    return resp


def make_login_page_response(path="/hub/login"):
    body = "<html><title>用户登录</title></html>".encode("utf-8")
    return make_response(status_code=200, body=body, path=path)


# ---------------------------------------------------------------- 通道判定


def test_research_path_detection():
    assert is_research_path("/user/28164887661/api/contents/logs")
    assert is_research_path("/user/28164887661/tree")
    assert is_research_path("/hub/api/oauth2/authorize")
    assert is_research_path("/hub/login")
    assert is_research_path("/research?target=research&url=/user/1/tree/")
    # 主站路径不算研究通道
    assert not is_research_path("/default/index/researchList")
    assert not is_research_path("/user/login/index")
    assert not is_research_path("/algorithm/index/list")
    assert not is_research_path("/user/login/doLoginByText")


# ---------------------------------------------------------------- 401/403


def test_research_401_raises_service_not_ready_without_refresh():
    """研究通道 401 不应触发重新登录，只标记「未就绪」。"""
    http = make_client()
    http._client.request = MagicMock(return_value=make_response(status_code=401))
    http._try_refresh_cookie = MagicMock(return_value=True)

    try:
        http._send("GET", "/user/12345/api/contents/logs")
        raise AssertionError("应抛 ServiceNotReadyError")
    except ServiceNotReadyError:
        pass
    assert http._try_refresh_cookie.call_count == 0, "冷启动不得触发 cookie 刷新"


def test_main_site_401_still_refreshes():
    """主站路径 401 保持原有刷新行为（登录问题才刷新）。"""
    http = make_client()
    http._client.request = MagicMock(return_value=make_response(status_code=401))
    http._try_refresh_cookie = MagicMock(return_value=False)

    try:
        http._send("GET", "/algorithm/index/list")
        raise AssertionError("应抛 NotAuthenticatedError")
    except NotAuthenticatedError:
        pass
    assert http._try_refresh_cookie.call_count == 1


# ---------------------------------------------------------------- 登录页 / HTML


def test_research_login_page_raises_service_not_ready():
    """研究通道收到登录页（/hub/login）不刷新 cookie，抛未就绪。"""
    http = make_client()
    http._send = MagicMock(return_value=make_login_page_response("/hub/login"))
    http._try_refresh_cookie = MagicMock(return_value=True)

    try:
        http.get("/user/12345/api/contents/logs")
        raise AssertionError("应抛 ServiceNotReadyError")
    except ServiceNotReadyError:
        pass
    assert http._try_refresh_cookie.call_count == 0


def test_research_loading_html_raises_service_not_ready_immediately():
    """研究通道 200+非登录页 HTML 直接交回 research 层，不在 request() 内耗预算。"""
    http = make_client()
    loading = make_response(body=b"<html>Loading...</html>")
    http._send = MagicMock(return_value=loading)

    try:
        http.get("/user/12345/api/contents/logs")
        raise AssertionError("应抛 ServiceNotReadyError")
    except ServiceNotReadyError:
        pass
    assert http._send.call_count == 1, "内层不应重试，重试预算由 research 层统一控制"


def test_main_site_loading_html_keeps_inner_retry():
    """主站路径的冷启动 loading 页仍走 request() 内层重试（行为不变）。"""
    http = make_client()
    loading = make_response(body=b"<html>Loading...</html>", path="/default/index/researchList")
    ok = make_response(payload={"data": []}, path="/default/index/researchList")
    http._send = MagicMock(side_effect=[loading, ok])

    result = http.get("/default/index/researchList")
    assert result == {"data": []}
    assert http._send.call_count == 2


def test_research_network_error_not_retried_inner():
    """研究通道连接失败不在 request() 内层重试 11 次。

    2026-12-08 日志：一次冷启动被内层 11 次 × 3 秒放大成单次尝试 49 秒，
    research 层的 5/10/15 秒节奏完全被淹没。
    """
    http = make_client(retry_waits=(0.01,) * 10)
    http._send = MagicMock(side_effect=NetworkError())

    try:
        http.get("/user/12345/api/contents/logs")
        raise AssertionError("应抛 NetworkError")
    except NetworkError:
        pass
    assert http._send.call_count == 1, f"内层不应重试，实际 {http._send.call_count} 次"


def test_main_site_network_error_still_retries():
    """主站路径的连接失败保留内层重试（行为不变）。"""
    http = make_client(retry_waits=(0.01, 0.01))
    ok = make_response(payload={"items": [{"name": "foo.log"}]})
    http._send = MagicMock(side_effect=[NetworkError(), ok])

    result = http.get("/algorithm/index/list")
    assert http._send.call_count == 2
    assert result == {"items": [{"name": "foo.log"}]}


def test_request_with_retry_skips_research_path():
    """_request_with_retry 对研究通道不做本地重试（3 次 × 1 秒同样放大耗时）。"""
    import httpx

    http = make_client()
    http._client.request = MagicMock(side_effect=httpx.ConnectError("boom"))

    with patch.object(time, "sleep", return_value=None):
        resp = http._request_with_retry("GET", "/user/12345/api/contents", headers={})

    assert resp is None
    assert http._client.request.call_count == 1, (
        f"研究通道不应本地重试，实际 {http._client.request.call_count} 次"
    )


# ---------------------------------------------------------------- cookie 解耦


def _jar(client):
    return {c.name: c.value for c in client._client.cookies.jar}


def test_reset_joinquant_jar_keeps_jupyter_credentials():
    http = make_client()
    http._client.cookies.set("PHP1SESSID2026", "old", domain="www.joinquant.com")
    http._client.cookies.set("token", "old", domain="www.joinquant.com")
    http._client.cookies.set("jupyter-hub-token", "jwt", domain="www.joinquant.com")
    http._client.cookies.set("user-12345", "uid-cookie", domain="www.joinquant.com")

    http._reset_joinquant_jar()
    remaining = _jar(http)

    assert "jupyter-hub-token" in remaining, "刷新主站 cookie 不得删除 Jupyter 凭证"
    assert "user-12345" in remaining, "刷新主站 cookie 不得删除 Jupyter 用户 cookie"
    assert "token" not in remaining
    assert "PHP1SESSID2026" not in remaining


def test_merge_cookies_keeps_jupyter_credentials():
    """_do_http_login 写 cookie 文件时保留磁盘上的 Jupyter 凭证。"""
    old = [
        {"name": "token", "value": "stale", "domain": "www.joinquant.com"},
        {"name": "jupyter-hub-token", "value": "jwt", "domain": "www.joinquant.com"},
        {"name": "user-12345", "value": "uid-cookie", "domain": "www.joinquant.com"},
    ]
    new = [
        {"name": "token", "value": "fresh", "domain": "www.joinquant.com"},
        {"name": "uid", "value": "12345", "domain": "www.joinquant.com"},
    ]

    merged = merge_persisted_cookies(new, old)
    by_name = {c["name"]: c for c in merged}

    assert by_name["token"]["value"] == "fresh", "主站 cookie 用新登录结果"
    assert by_name["jupyter-hub-token"]["value"] == "jwt", "Jupyter 凭证必须保留"
    assert by_name["user-12345"]["value"] == "uid-cookie", "Jupyter 用户 cookie 必须保留"
    assert len(merged) == 4, f"不应重复堆积同名 cookie: {[c['name'] for c in merged]}"


# ---------------------------------------------------------------- 判别


def test_diagnose_main_site_valid_means_cold_start():
    http = make_client()
    http.probe_main_site = MagicMock(return_value=True)
    http.has_jupyter_credentials = MagicMock(return_value=True)

    assert http.diagnose_research_failure() == "cold_start"


def test_diagnose_main_site_invalid_means_login_problem():
    http = make_client()
    http.probe_main_site = MagicMock(return_value=False)

    assert http.diagnose_research_failure() == "login"


def test_diagnose_probe_network_error_treated_as_cold_start():
    """探针网络异常时宁可多等，也不能误判登录失效去清凭据。"""
    http = make_client()
    http.probe_main_site = MagicMock(return_value=None)

    assert http.diagnose_research_failure() == "cold_start"


def test_diagnose_missing_jupyter_credentials_triggers_jupyter_refresh():
    http = make_client()
    http.probe_main_site = MagicMock(return_value=True)
    http.has_jupyter_credentials = MagicMock(return_value=False)

    assert http.diagnose_research_failure() == "jupyter"


def test_probe_main_site_detects_login_page():
    http = make_client()
    http._client = MagicMock()
    http._client.request = MagicMock(return_value=make_login_page_response("/user/login/index"))

    assert http.probe_main_site() is False


def test_probe_main_site_network_error_returns_none():
    import httpx

    http = make_client()
    http._client = MagicMock()
    http._client.request = MagicMock(side_effect=httpx.ConnectError("boom"))

    assert http.probe_main_site() is None


# ---------------------------------------------------------------- research 层重试


class FakeResearchClient:
    """只实现 _retry_until_dict 需要的判别接口。"""

    def __init__(self, diagnosis="cold_start"):
        self.diagnosis = diagnosis
        self.reasons: list[str] = []
        self.refresh_auth_calls = 0
        self.refresh_jupyter_calls = 0

    def diagnose_research_failure(self):
        self.reasons.append(self.diagnosis)
        return self.diagnosis

    def refresh_auth(self):
        self.refresh_auth_calls += 1
        return True

    def refresh_jupyter_auth(self):
        self.refresh_jupyter_calls += 1
        return True


def test_default_retry_schedule_is_5_10_15():
    assert research_mod._RETRY_WAITS == (5.0, 10.0, 15.0)


def test_service_not_ready_retries_three_times_with_increasing_waits():
    client = FakeResearchClient()
    calls = []

    def fetch(_c):
        calls.append(1)
        raise ServiceNotReadyError()

    sleeps = []
    with patch.object(research_mod.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        try:
            research_mod._retry_until_dict(client, "list", fetch)
            raise AssertionError("应抛 ServiceNotReadyError")
        except ServiceNotReadyError:
            pass

    assert len(calls) == 4, f"1 次原始 + 3 次重试，实际 {len(calls)}"
    assert sleeps == [5.0, 10.0, 15.0], f"等待间隔应递增，实际 {sleeps}"
    # 冷启动只等待，不重新登录
    assert client.refresh_auth_calls == 0
    assert client.refresh_jupyter_calls == 0


def test_login_problem_triggers_refresh_auth_once():
    client = FakeResearchClient(diagnosis="login")
    calls = []

    def fetch(_c):
        calls.append(1)
        if len(calls) < 3:
            raise ServiceNotReadyError()
        return {"ok": True}

    with patch.object(research_mod.time, "sleep", return_value=None):
        result = research_mod._retry_until_dict(client, "list", fetch)

    assert result == {"ok": True}
    assert client.refresh_auth_calls == 1, "登录问题才重新登录"
    assert client.refresh_jupyter_calls == 0


def test_navigate_failure_does_not_abort_retry():
    """navigate 自身抛未就绪也必须继续重试。

    回归背景（2026-12-07 真实冷启动实测）：navigate /research 是触发 spawn 的
    动作，冷启动时它自己就会 302 到登录页并抛 ServiceNotReadyError。如果让它
    冒泡到 list_research_files 外面，重试循环一次都进不去，修复等于没生效。
    """
    client = FakeResearchClient()
    calls = []

    def navigate():
        raise ServiceNotReadyError("研究环境尚未就绪（重定向链终止于登录页）")

    def fetch(_c):
        calls.append(1)
        if len(calls) < 3:
            raise ServiceNotReadyError()
        return {"ok": True}

    with patch.object(research_mod.time, "sleep", return_value=None):
        result = research_mod._retry_until_dict(client, "list", fetch, navigate=navigate)

    assert result == {"ok": True}
    assert len(calls) == 3, f"navigate 失败不应打断重试，实际 fetch 调用 {len(calls)} 次"


def test_not_found_is_not_retried():
    """404 是确定性结果，重试 30 次只是白白浪费 60 秒。"""
    client = FakeResearchClient()
    calls = []

    def fetch(_c):
        calls.append(1)
        raise NotFoundError("资源不存在")

    with patch.object(research_mod.time, "sleep", return_value=None):
        try:
            research_mod._retry_until_dict(client, "list", fetch)
            raise AssertionError("应抛 NotFoundError")
        except NotFoundError:
            pass

    assert len(calls) == 1, f"404 不应重试，实际调用 {len(calls)} 次"


def test_non_idempotent_write_only_retries_not_ready():
    """POST 创建文件：网络/5xx 失败时不确定是否已创建，不重试。"""
    client = FakeResearchClient()
    calls = []

    def fetch(_c):
        calls.append(1)
        raise ApiError("HTTP 503", status_code=503)

    with patch.object(research_mod.time, "sleep", return_value=None):
        try:
            research_mod._retry_until_dict(client, "create", fetch, idempotent=False)
            raise AssertionError("应抛 ApiError")
        except ApiError:
            pass

    assert len(calls) == 1, "非幂等写操作不得重试"

    calls.clear()
    client2 = FakeResearchClient()

    def fetch2(_c):
        calls.append(1)
        raise ServiceNotReadyError()

    with patch.object(research_mod.time, "sleep", return_value=None):
        try:
            research_mod._retry_until_dict(client2, "create", fetch2, idempotent=False)
            raise AssertionError("应抛 ServiceNotReadyError")
        except ServiceNotReadyError:
            pass

    assert len(calls) == 4, "未就绪说明请求未到业务层，非幂等写也可重试"


def test_legacy_max_attempts_signature_still_works():
    """兼容旧调用方：显式传 max_attempts/retry_interval 时用固定间隔。"""
    client = FakeResearchClient()
    calls = []

    def fetch(_c):
        calls.append(1)
        raise ServiceNotReadyError()

    sleeps = []
    with patch.object(research_mod.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        try:
            research_mod._retry_until_dict(
                client, "list", fetch, max_attempts=3, retry_interval=2.0
            )
            raise AssertionError("应抛 ServiceNotReadyError")
        except ServiceNotReadyError:
            pass

    assert len(calls) == 3
    assert sleeps == [2.0, 2.0]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:
                failures += 1
                print(f"FAIL {name}: {e!r}")
    sys.exit(1 if failures else 0)


def test_redirect_loop_invalidates_jupyter_credentials():
    """OAuth 链 20 跳不收敛 → 清掉失效 Jupyter 凭证并报未就绪（不是网络错误）。

    回归 2026-12-09 实测：冷启动时旧的 user-<uid>/jupyter-hub-token 已失效，
    /user/{uid}/api/contents 会一直 302 到 authorize，形成死循环；不清凭证的话
    每次重试都在转圈，永远等不到就绪。
    """
    http = make_client()
    http._client.cookies.set("jupyter-hub-token", "stale", domain="www.joinquant.com")
    http._client.cookies.set("user-123", "stale", domain="www.joinquant.com")
    loop_resp = MagicMock()
    loop_resp.status_code = 302
    loop_resp.headers = {"Location": "/hub/api/oauth2/authorize?client_id=user-123"}
    http._request_with_retry = MagicMock(return_value=loop_resp)

    try:
        http._run_redirect_chain("GET", "/user/123/api/contents", headers={})
        raise AssertionError("应抛 ServiceNotReadyError")
    except ServiceNotReadyError:
        pass

    names = {c.name for c in http._client.cookies.jar}
    assert "jupyter-hub-token" not in names, "失效的 hub token 必须清掉"
    assert "user-123" not in names, "失效的 user cookie 必须清掉"


def test_redirect_loop_on_main_site_still_network_error():
    """主站路径的重定向循环仍按网络错误处理（行为不变）。"""
    http = make_client()
    loop_resp = MagicMock()
    loop_resp.status_code = 302
    loop_resp.headers = {"Location": "/hub/api/oauth2/authorize"}
    http._request_with_retry = MagicMock(return_value=loop_resp)

    try:
        http._run_redirect_chain("GET", "/algorithm/index/list", headers={})
        raise AssertionError("应抛 NetworkError")
    except NetworkError:
        pass
