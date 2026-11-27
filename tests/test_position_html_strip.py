"""回归测试：positionInfo 的现金行 HTML 标签泄漏到 CLI 输出

背景（2026-11-23 实测）：
`jqcli strategies history positions <id>` 输出里出现原始 HTML：
    <span class="label label-cash">Cash</span> -  -  -  31166.36
根因：positionInfo 返回的现金行 stock 字段是 HTML 片段（不含 "名称(代码)" 格式），
_extract_symbol/_extract_name 直接回填原字符串，标签直通终端。

本测试锁定：提取股票名/代码前先剥离 HTML 标签。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.http_transport import _extract_name, _extract_symbol

CASH_HTML = '<span class="label label-cash">Cash</span>'


def test_cash_row_html_stripped_from_symbol():
    assert _extract_symbol(CASH_HTML) == "Cash"
    print("  ✓ test_cash_row_html_stripped_from_symbol")


def test_cash_row_html_stripped_from_name():
    assert _extract_name(CASH_HTML) == "Cash"
    print("  ✓ test_cash_row_html_stripped_from_name")


def test_normal_stock_row_unaffected():
    stock = "移远通信(603236.XSHG)"
    assert _extract_symbol(stock) == "603236.XSHG"
    assert _extract_name(stock) == "移远通信"
    print("  ✓ test_normal_stock_row_unaffected")


if __name__ == "__main__":
    test_cash_row_html_stripped_from_symbol()
    test_cash_row_html_stripped_from_name()
    test_normal_stock_row_unaffected()
    print("all passed")
