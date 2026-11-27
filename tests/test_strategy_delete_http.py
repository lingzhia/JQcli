"""回归测试：策略删除接口需要 CSRF token 与 ajax 标记

背景（2026-11-23 线上复现）：
- jqcli strategies delete 报「策略删除成功」但策略仍在列表里。
- 抓网页真实请求后发现，聚宽前端删除走的是：
    POST /algorithm/index/del?ajax=1
    body: token=<window.tokenData 里的 value>&algorithmId=<tr 上 _algorithmId>&ajax=1
    headers: X-Requested-With: XMLHttpRequest, Accept: application/json...
- 缺少 token 时接口返回 {"status":"2","code":"20000","msg":"系统繁忙，请稍后重试"}，
  而旧代码没检查返回值，所以永远报成功。
- 另注：删除要用行上的 _algorithmId（internal_id），不是编辑链接里的 algorithmId。

本测试锁定：
1. 删除请求携带 token、ajax=1、X-Requested-With
2. token 取自列表页 window.tokenData
3. 接口返回非 0 / 非 00000 时不再假成功，返回 ApiResult.err
4. 成功时返回 success
"""

import os
import sys
import types
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.http_transport import HttpTransport
from transport.strategy import delete_strategy


LIST_HTML = '''<html><body>
<script>
window.tokenData = {
    name: "token",
    value: "cafebabe1234"
};
</script>
<table id="algo_table"><tbody>
<tr class="algorithm_list">
<td class="un-selectbox select-box" _algorithmId="aid0001"><input type="checkbox"></td>
<td class="align-left name"><a href="/algorithm/index/edit?algorithmId=eid0001&amp;backtest=0">my_strategy</a></td>
<td class="iscode f12">Code</td>
<td>2026-11-23 10:00:00</td>
<td> 0 </td>
<td> 1 </td>
<td> </td>
</tr>
<tr class="algorithm_list">
<td class="un-selectbox select-box" _algorithmId="aid0002"><input type="checkbox"></td>
<td class="align-left name"><a href="/algorithm/index/edit?algorithmId=eid0002&amp;backtest=0">other_strategy</a></td>
<td class="iscode f12">Code</td>
<td>2026-11-22 10:00:00</td>
<td> 0 </td>
<td> 0 </td>
<td> </td>
</tr>
</tbody></table>
</body></html>'''


class FakeHttpClient:
    """只实现策略列表/删除用到的 ApiClient 表面"""

    def __init__(self, delete_payload):
        self.api_base = "https://www.joinquant.com"
        self.calls = []
        self.delete_payload = delete_payload
        # HttpTransport._ensure_xsrf 需要的表面：已有 _xsrf 时直接跳过 OAuth 链
        self._xsrf = "xsrf-ready"
        self._client = types.SimpleNamespace(
            cookies=types.SimpleNamespace(jar=[])
        )

    def get_text(self, path, params=None, **kwargs):
        assert path == "/algorithm/index/list", f"unexpected get {path}"
        return LIST_HTML

    def post(self, path, data=None, headers=None, **kwargs):
        self.calls.append({"path": path, "data": data or {}, "headers": headers or {}})
        return self.delete_payload


def _del_calls(http):
    return [c for c in http.calls if "index/del" in c["path"]]


def test_delete_sends_csrf_token_and_ajax_flag():
    http = FakeHttpClient({"data": [], "status": "0", "code": "00000", "msg": ""})
    result = delete_strategy(http, "aid0001")

    assert result["ok"] is True, result
    calls = _del_calls(http)
    assert calls, "应当向 /algorithm/index/del 发请求"
    call = calls[0]
    assert "ajax=1" in call["path"], "网页删除走 POST /algorithm/index/del?ajax=1"
    assert call["data"]["token"] == "cafebabe1234", "缺 token 会返回 20000 系统繁忙"
    assert call["data"]["algorithmId"] == "aid0001"
    assert call["headers"].get("X-Requested-With") == "XMLHttpRequest"
    print("  ✓ test_delete_sends_csrf_token_and_ajax_flag")


def test_delete_reports_failure_instead_of_fake_success():
    http = FakeHttpClient({"status": "2", "code": "20000", "msg": "系统繁忙，请稍后重试"})
    result = delete_strategy(http, "aid0001")

    assert result["ok"] is False
    assert "系统繁忙" in result["response"].get("msg", "")
    print("  ✓ test_delete_reports_failure_instead_of_fake_success")


def test_http_transport_delete_strategies_uses_internal_id_and_checks_response():
    """门面删除：匹配到策略后应成功；接口报错时必须返回 ApiResult.err"""
    ok_http = FakeHttpClient({"data": [], "status": "0", "code": "00000", "msg": ""})
    ok_result = HttpTransport(ok_http, MagicMock()).delete_strategies(["my_strategy"])
    assert ok_result.success is True, ok_result
    call = _del_calls(ok_http)[0]
    assert call["data"]["algorithmId"] == "aid0001", "删除必须用行上的 _algorithmId"
    assert call["data"]["token"] == "cafebabe1234"

    bad_http = FakeHttpClient({"status": "2", "code": "20000", "msg": "系统繁忙，请稍后重试"})
    bad_result = HttpTransport(bad_http, MagicMock()).delete_strategies(["my_strategy"])
    assert bad_result.success is False, "接口失败不得再报成功"
    assert "系统繁忙" in (bad_result.error or "")
    print("  ✓ test_http_transport_delete_strategies_uses_internal_id_and_checks_response")


def test_delete_prefers_exact_name_over_prefix():
    """精确匹配优先：删除不可逆，name 不能命中同前缀的其它策略"""
    http = FakeHttpClient({"data": [], "status": "0", "code": "00000", "msg": ""})
    result = HttpTransport(http, MagicMock()).delete_strategies(["other_strategy"])
    assert result.success is True, result
    assert _del_calls(http)[0]["data"]["algorithmId"] == "aid0002"
    call = _del_calls(http)[0]
    assert call["data"]["algorithmId"] != "aid0001", "不得误删前缀相同的 my_strategy"
    print("  ✓ test_delete_prefers_exact_name_over_prefix")


if __name__ == "__main__":
    test_delete_sends_csrf_token_and_ajax_flag()
    test_delete_reports_failure_instead_of_fake_success()
    test_http_transport_delete_strategies_uses_internal_id_and_checks_response()
    test_delete_prefers_exact_name_over_prefix()
    print("all passed")
