"""验证 strategies run 路径不会触发研究环境日志查询。

回测 API run_backtest 的日志查找（_find_backtest_log）应只在 one-click
backtest <file> 路径下执行，因为只有它需要把日志落盘到 result_jq/ 与 SQLite。
strategies run 仅打印回测结果，不应查询研究环境。
"""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient


def make_client():
    """构造一个不连网络的 JQClient，注入 mock 传输层。"""
    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._mode = "browser"
    client._browser_transport = MagicMock()
    client._http_transport = MagicMock()
    # 调度层：直接返回成功结果，跳过真实 HTTP/浏览器
    client._dispatch_run_backtest = MagicMock(
        return_value=("bt_test_123", {"basic": {}, "timestamps": {}}, {"basic": {}, "timestamps": {}}, None)
    )
    # 跳过文件内容校验与参数校验，只测日志查询分支
    client._validate_backtest_params = MagicMock(return_value=[])
    client._validate_strategy_file = MagicMock(return_value=[])
    client._find_backtest_log = MagicMock(return_value=(None, None))
    client._post_backtest_process = MagicMock(return_value=MagicMock())
    client._write_backtest_record = MagicMock()
    return client


def test_strategies_run_does_not_query_research_log():
    """strategies run（只传 name）不应调用 _find_backtest_log。"""
    client = make_client()

    result = client.run_backtest(name="my_strategy")

    client._find_backtest_log.assert_not_called()
    client._write_backtest_record.assert_not_called()
    assert result.success, f"expected success, got error: {result.error}"
    print("[OK] strategies run 路径未触发研究环境日志查询")


def test_backtest_one_click_queries_research_log():
    """backtest <file>（传 file_path）仍应触发研究环境日志查询。"""
    client = make_client()

    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as f:
        f.write("# stub\n")
        tmp = f.name

    try:
        result = client.run_backtest(file_path=tmp)
        client._find_backtest_log.assert_called_once()
        client._write_backtest_record.assert_called_once()
        assert result.success, f"expected success, got error: {result.error}"
        print("[OK] backtest one-click 路径触发研究环境日志查询")
    finally:
        os.unlink(tmp)


if __name__ == "__main__":
    test_strategies_run_does_not_query_research_log()
    test_backtest_one_click_queries_research_log()
    print("\nAll tests passed.")