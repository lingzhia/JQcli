"""BacktestReader.get_backtest_status 识别 cancelled 状态测试。

回归：BrowserTransport.poll_backtest 已有 cancelled_statuses = ["已取消", "取消"] 列表（api/transport/browser_transport.py:413），
但 BacktestReader.get_backtest_status 历史上不返回 cancelled，导致该分支成为死代码。

修复：get_backtest_status 在主方案（硬编码 XPath，line 45-66）识别 "已取消" / "取消" 字样，返回 status="已取消"。

测试策略：mock page 让 page.locator(xpath).text_content() 返回 "已取消，实际耗时03分07秒"，
验证 reader 返回 {"status": "已取消", ...}。
"""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.algorithm.backtest_reader import BacktestReader


def make_reader_with_status_text(status_text: str):
    """构造 BacktestReader，mock page 让 status xpath 返回指定文本。"""
    reader = BacktestReader.__new__(BacktestReader)
    reader.page = MagicMock()
    reader.timeout = 30
    reader._log = MagicMock()

    # mock page.locator(xpath=...).text_content() 返回 status_text
    status_locator = MagicMock()
    status_locator.text_content.return_value = status_text

    # 让所有 locator 都返回这个 mock（方法 0 主方案）
    def locator_factory(selector):
        loc = MagicMock()
        if "span" in selector or "xpath" in selector:
            loc.text_content.return_value = status_text
        else:
            loc.text_content.return_value = ""
        return loc

    reader.page.locator = MagicMock(side_effect=locator_factory)
    return reader


def test_get_backtest_status_recognizes_cancelled():
    """主方案：xpath 拿到 "已取消，实际耗时03分07秒" → status="已取消" """
    reader = make_reader_with_status_text("已取消，实际耗时03分07秒")
    result = reader.get_backtest_status("bt_123", refresh=False)
    assert result["status"] == "已取消", f"期望 '已取消'，实际 '{result['status']}'"
    print("[OK] xpath 拿到 '已取消，实际耗时...' → status='已取消'")


def test_get_backtest_status_recognizes_cancelled_via_shorter_text():
    """变体：xpath 拿到 "已取消" 短文本（无"实际耗时"）也应识别。"""
    reader = make_reader_with_status_text("已取消")
    result = reader.get_backtest_status("bt_123", refresh=False)
    assert result["status"] == "已取消", f"期望 '已取消'，实际 '{result['status']}'"
    print("[OK] xpath 拿到 '已取消' 短文本 → status='已取消'")


def test_get_backtest_status_does_not_break_completed():
    """回归：识别 cancelled 不能破坏"回测完成"识别。"""
    reader = make_reader_with_status_text("回测完成，实际耗时05分00秒")
    result = reader.get_backtest_status("bt_123", refresh=False)
    assert result["status"] == "回测完成", f"期望 '回测完成'，实际 '{result['status']}'"
    print("[OK] '回测完成' 仍正确识别（cancelled 识别不破坏回归）")


def test_get_backtest_status_does_not_break_running():
    """回归：识别 cancelled 不能破坏"运行中"识别。"""
    reader = make_reader_with_status_text("运行中，实际耗时02分30秒")
    result = reader.get_backtest_status("bt_123", refresh=False)
    assert result["status"] == "运行中", f"期望 '运行中'，实际 '{result['status']}'"
    print("[OK] '运行中' 仍正确识别（cancelled 识别不破坏回归）")


if __name__ == "__main__":
    test_get_backtest_status_recognizes_cancelled()
    test_get_backtest_status_recognizes_cancelled_via_shorter_text()
    test_get_backtest_status_does_not_break_completed()
    test_get_backtest_status_does_not_break_running()
    print("\nAll tests passed.")
