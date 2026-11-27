"""测试 http_transport.list_all_backtests HTTP 模式拉全量回测列表。

通过 mock ApiClient 的 get_text / post 验证:
- 第一步: GET /algorithm/backtest/all 拿 window.tokenData.value (token)
- 第二步: GET /algorithm/backtest/items?page=1&limit=10&token=... 拿基础列表
- 第三步: POST /algorithm/backtest/statsList?backtestIds=...&ajax=1 拿每条详细 stats
- 第四步: 合并返回 18 列 dict
"""

import json
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.http_transport import HttpTransport
from api.transport.base import ApiResult


def make_client(cookie=""):
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    client.cookie = cookie
    return client


def make_token_html(token: str = "1b69d6ef4689ba7f925334c56b2ce8abcdef") -> str:
    return f"""<html><body>
        <script>
        window.tokenData = {{ name: 'token', value: '{token}' }};
        </script>
    </body></html>"""


def make_items_response(items: list[dict], total: int = 3, page: int = 1) -> str:
    return json.dumps({
        "data": {
            "page": page,
            "keyword": None,
            "total": str(total),
            "list": items,
        },
        "status": "0",
        "code": "00000",
        "msg": "",
    })


def make_stats_response(stats_list: list[dict]) -> str:
    return json.dumps({"data": stats_list, "status": "0", "code": "00000", "msg": ""})


def test_list_all_backtests_parses_18_columns():
    """token + items + statsList 三阶段,合并返回 18 列字段"""
    client = make_client()
    token = "1b69d6ef4689ba7f925334c56b2ce8abcdef"

    # 编排 get_text / post 返回
    def fake_get_text(path, params=None, **kwargs):
        if path == "/algorithm/backtest/all":
            return make_token_html(token)
        if path == "/algorithm/backtest/items":
            return make_items_response([
                {
                    "backtestId": "bt_001", "name": "my_strategy", "baseCapital": "100000",
                    "addTime": "2026-07-14 22:12:39",
                    "startTime": "2024-01-01", "endTime": "2026-06-30",
                    "frequency": "每天", "status": "2", "statusText": "完成", "version": "3",
                },
                {
                    "backtestId": "bt_002", "name": "test_strat", "baseCapital": "200,000",
                    "addTime": "2026-07-14 21:00:00",
                    "startTime": "2025-01-01", "endTime": "2025-12-31",
                    "frequency": "每天", "status": "3", "statusText": "失败", "version": "3",
                },
            ], total=2)
        raise AssertionError(f"unexpected get_text path={path}")

    def fake_post(path, params=None, data=None, **kwargs):
        if path == "/algorithm/backtest/statsList":
            # 验证 backtestIds 在 params (query) 里,token 在 data (body) 里
            assert "backtestIds" in params, f"backtestIds 应在 params 里,实际 params={params}"
            assert "60179011" in params["backtestIds"] or "bt_001" in params["backtestIds"] or "60176405" in params["backtestIds"], (
                f"params.backtestIds 应含真实 id,实际: {params['backtestIds']}"
            )
            assert data.get("token") == token, f"token 缺失,实际 data={data}"
            return json.loads(make_stats_response([
                {
                    "backtestId": "bt_001",
                    "usedSec": "04分03秒",
                    "stat": {
                        "trading_days": 359,
                        "algorithm_return": 2.6815, "benchmark_return": 0.2086,
                        "sharpe": 8.262, "max_drawdown": 0.1643,
                        "excess_return": 2.0462, "avg_excess_return": "0.48%",
                        "excess_return_max_drawdown": "14.53%",
                        "excess_return_sharpe": "6.426",
                    },
                },
                {
                    "backtestId": "bt_002",
                    "usedSec": "00分03秒",
                    "stat": {
                        "trading_days": 8,
                        "algorithm_return": 0, "benchmark_return": -0.0399,
                        "sharpe": 0, "max_drawdown": 0,
                        "excess_return": 0.0415, "avg_excess_return": "0.52%",
                        "excess_return_max_drawdown": "2.48%",
                        "excess_return_sharpe": "9.592",
                    },
                },
            ]))
        raise AssertionError(f"unexpected post path={path}")

    client.get_text.side_effect = fake_get_text
    client.post.side_effect = fake_post

    transport = HttpTransport(client, log=MagicMock())
    result = transport.list_all_backtests()

    assert result.success, f"应成功,实际: {result.error}"
    items = result.data
    assert len(items) == 2

    # 第 1 条字段全
    i = items[0]
    assert i["backtest_id"] == "bt_001"
    assert i["strategy_name"] == "my_strategy"
    assert i["created_at"] == "2026-07-14 22:12:39"
    assert i["time_range"] == "2024-01-01 ~ 2026-06-30"
    assert i["capital"] == 100000  # "100000" → 100000
    assert i["duration"] == "04分03秒"
    assert i["frequency"] == "每天"
    assert i["algo_return"] == "+268.15%"  # 接口原值 × 100 + %
    assert i["max_drawdown"] == "16.43%"  # 0.1643 → 16.43%
    assert i["sharpe_ratio"] == "8.262"
    assert i["excess_return"] == "+204.62%"
    assert i["daily_excess"] == "0.48%"
    assert i["excess_to_maxdd"] == "14.53%"
    assert i["excess_to_sharpe"] == "6.426"
    assert i["status"] == "完成"
    assert i["python_version"] == "Python3"

    # 第 2 条 失败 status + 200,000 资金
    assert items[1]["status"] == "失败"
    assert items[1]["capital"] == 200000


def test_list_all_backtests_token_missing_fails():
    """token 提取失败时报清晰错误"""
    client = make_client()
    client.get_text.return_value = "<html>no token here</html>"
    transport = HttpTransport(client, log=MagicMock())
    result = transport.list_all_backtests()

    assert not result.success
    assert "token" in result.error.lower() or "token" in result.error


def test_list_all_backtests_default_limit_is_10():
    """默认 limit=10 (用户要求:默认最新 10 条)"""
    client = make_client()
    captured = {}

    def fake_get_text(path, params=None, **kwargs):
        captured.setdefault(path, []).append(params)
        if path == "/algorithm/backtest/all":
            return make_token_html("1b69d6ef4689ba7f925334c56b2ce8abcdef")
        if path == "/algorithm/backtest/items":
            return make_items_response([
                {"backtestId": "bt_001", "name": "my_strategy", "baseCapital": "100000",
                 "addTime": "2026-07-14 22:00:00", "startTime": "2026-01-01",
                 "endTime": "2026-06-30", "frequency": "每天", "status": "2",
                 "statusText": "完成", "version": "3"},
            ], total=1)
        raise AssertionError(path)

    client.get_text.side_effect = fake_get_text
    client.post.return_value = json.loads(make_stats_response([]))

    transport = HttpTransport(client, log=MagicMock())
    transport.list_all_backtests()

    # 验证传给 items 的 limit=10
    items_params_list = captured.get("/algorithm/backtest/items", [])
    assert items_params_list, "items 端点未被调用"
    items_params = items_params_list[0]
    assert items_params["limit"] == "10"
    assert items_params["page"] == "1"


if __name__ == "__main__":
    test_list_all_backtests_parses_18_columns()
    print("PASS test_list_all_backtests_parses_18_columns")
    test_list_all_backtests_token_missing_fails()
    print("PASS test_list_all_backtests_token_missing_fails")
    test_list_all_backtests_default_limit_is_10()
    print("PASS test_list_all_backtests_default_limit_is_10")