"""list_research_files HTTP 必须 navigate + retry contents until ready。

背景（2026-07-20）：
- JupyterHub 端用户 Notebook Server 可能 idle；如果直接调 contents API 503，
  必须先 navigate /research 触发 spawn，再 polling retry contents 直到 200。
- 浏览器模式的 _navigate_to_research + _wait_service_ready modules/research/files.py:96+
  走同样逻辑。HTTP 模式必须等价：navigate + retry，不 fallback 到浏览器。
- 用户原话"HTTP 模式应该跟浏览器一致，是最基本的要求"。

修复要求（list_research_files(client, uid, path)）：
1. 先 client._send navigate /research 触发 spawn
2. 反复调 client.get(contents API)，遇到非 dict 响应 / exception 时 sleep 短时间重试
3. 直到返回 dict 成功，或者超时（默认 60s）

测试覆盖：
1. contents 一次就 200 → 不重试，1 次 get 调用
2. contents 头两次抛异常 + 第三次 dict 成功 → 3 次 get 调用
3. contents 全部抛异常 → 最终 raise ApiError / Exception
4. navigate 必须在 contents get 之前调用（顺序）
5. retry 之间有 sleep
"""

import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_mock_client_html_200():
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []
    client._client = jar_holder
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    client._send = MagicMock(return_value=fake_resp)
    client.get = MagicMock(return_value={"path": "logs", "last_modified": "x", "content": []})
    return client


def test_list_research_files_succeeds_first_attempt_no_retry():
    """contents 一次就 200 → 只调用 1 次 get，不重试。"""
    client = make_mock_client_html_200()
    from transport.research import list_research_files
    with patch("time.sleep"):  # 即使 retry sleep 也被 patch
        result = list_research_files(client=client, uid="12345", path="logs")
    assert client.get.call_count == 1, f"期望 1 次 get, 实际 {client.get.call_count}"
    assert result["items"] == []


def test_list_research_files_retries_on_non_dict_then_succeeds():
    """contents 头 2 次抛异常 + 第 3 次返回 dict → 3 次 get 调用。"""
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []
    client._client = jar_holder
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    client._send = MagicMock(return_value=fake_resp)
    client.get = MagicMock(side_effect=[
        Exception("HTTP 503"),  # 第 1 次 retry 前
        Exception("HTTP 503"),  # 第 2 次 retry
        {"path": "logs", "last_modified": "x", "content": [{"name": "a.log"}]},  # 成功
    ])
    from transport.research import list_research_files
    with patch("time.sleep"):
        result = list_research_files(client=client, uid="12345", path="logs")
    assert client.get.call_count == 3, f"期望 3 次 get（2 retry + 1 success）, 实际 {client.get.call_count}"
    assert len(result["items"]) == 1
    assert result["items"][0]["name"] == "a.log"


def test_list_research_files_raises_when_all_retries_exhausted():
    """contents 全部抛异常 → 最终 raise（不要静默返回空 dict）。"""
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []
    client._client = jar_holder
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    client._send = MagicMock(return_value=fake_resp)
    client.get = MagicMock(side_effect=[Exception("503")] * 5)
    from transport.research import list_research_files
    from transport.errors import ApiError
    with patch("time.sleep"):
        try:
            list_research_files(client=client, uid="12345", path="logs", max_attempts=3)
        except (ApiError, Exception) as exc:
            # 应该 raise，且 get 应该被调 max_attempts 次（最后一次失败）
            assert client.get.call_count == 3, f"期望 get 调用 3 次, 实际 {client.get.call_count}"
            return
    raise AssertionError("期望 raise 但实际没 raise")


def test_list_research_files_navigates_before_contents():
    """navigate 必须在 contents 之前调用。"""
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []
    client._client = jar_holder
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    client._send = MagicMock(return_value=fake_resp)
    client.get = MagicMock(return_value={"path": "logs", "last_modified": "x", "content": []})

    from transport.research import list_research_files

    class _Proxy:
        def __init__(self):
            self.calls = []

        def _send(self, method, path, **kwargs):
            self.calls.append(("send", method, path))
            resp = MagicMock()
            resp.status_code = 200
            return resp

        def get(self, url, **kwargs):
            self.calls.append(("get", url))
            return {"path": "logs", "last_modified": "x", "content": []}

    proxy = _Proxy()
    client._send = proxy._send
    client.get = proxy.get

    with patch("time.sleep"):
        list_research_files(client=client, uid="12345", path="logs")

    ops = [c[0] for c in proxy.calls]
    assert ops[0] == "send", f"第一次操作应是 navigate( send), 实际 {ops}"
    assert all(op == "get" for op in ops[1:]), "后续所有调用都应是 get (contents)"


def test_list_research_files_calls_sleep_between_retries():
    """retry 之间必须 sleep（不能 burst CPU）。"""
    client = make_mock_client_html_200()
    client.get = MagicMock(side_effect=[
        Exception("503"),
        Exception("503"),
        {"path": "logs", "last_modified": "x", "content": []},
    ])

    sleeps = []
    from transport.research import list_research_files
    with patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
        list_research_files(client=client, uid="12345", path="logs", max_attempts=3)

    # 3 次 get 之间应 sleep 2 次
    assert len(sleeps) == 2, f"期望 2 次 sleep (3 attempts 间), 实际 {len(sleeps)}"
    # 至少 sleep > 0
    assert all(s > 0 for s in sleeps), f"sleep 应 > 0, 实际 {sleeps}"
