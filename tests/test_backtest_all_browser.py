"""测试 BacktestReader.list_all_backtests 浏览器抓取全量回测列表的解析逻辑。

仅 mock Playwright page,不依赖真实 Chrome/登录态。
"""

import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.algorithm.backtest_reader import BacktestReader


def make_page_with_rows(rows: list[list[str]], total_count: int = 0):
    """构造 mock page:
    - page.locator('#backtestTotalCount').text_content() 返回 total_count
    - page.locator('table#backtest-feed-table tr.backtest-tr').all() 返回 mock rows
    - 每个 row.locator('td').all() 返回 mock cells
    """
    page = MagicMock()

    # mock 总条数
    total_locator = MagicMock()
    total_locator.text_content.return_value = str(total_count)
    page.locator.return_value = total_locator

    # mock 数据行
    row_mocks = []
    for row_cells in rows:
        cell_mocks = []
        for txt in row_cells:
            cell = MagicMock()
            cell.text_content.return_value = txt
            cell_mocks.append(cell)
        row = MagicMock()
        row.locator.return_value.all.return_value = cell_mocks
        row_mocks.append(row)

    # page.locator() 根据 selector 返回不同 mock
    def locator_side_effect(selector):
        if selector == "#backtestTotalCount":
            return total_locator
        if "tr.backtest-tr" in selector:
            mock = MagicMock()
            mock.all.return_value = row_mocks
            return mock
        return MagicMock()

    page.locator.side_effect = locator_side_effect
    return page


def test_list_all_backtests_parses_rows():
    """解析单页所有行的 18 列字段"""
    page = make_page_with_rows(
        rows=[
            [
                "",  # 0: 复选框
                "1",  # 1: index
                "my_strategy",  # 2: 策略名
                "2026-07-14 21:24:10",  # 3: 创建时间
                "2026-01-01\n      - 2026-06-30",  # 4: 时间范围
                "100000",  # 5: 初始资金
                "00分00秒",  # 6: 回测用时
                "每天",  # 7: 运行频率
                "--",  # 8: 策略收益
                "--",  # 9: 基准收益
                "--",  # 10: 最大回撤
                "--",  # 11: 夏普
                "--",  # 12: 超额收益
                "--",  # 13: 日均超额
                "--",  # 14: 超额/最大回撤
                "--",  # 15: 超额/夏普
                "未开始",  # 16: 状态
                "Python3",  # 17: Python 版本
            ],
            [
                "",
                "2",
                "test_strategy",
                "2026-07-13 10:00:00",
                "2025-01-01\n      - 2025-12-31",
                "200,000",
                "04分03秒",
                "每天",
                "268.15%",
                "20.86%",
                "16.43%",
                "8.262",
                "204.62%",
                "0.48%",
                "14.53%",
                "6.426",
                "完成",
                "Python3",
            ],
        ],
        total_count=2,
    )

    reader = BacktestReader(page)
    items = reader.list_all_backtests()

    assert len(items) == 2, f"应解析 2 条,实际 {len(items)}"

    # 第 1 条
    assert items[0]["index"] == "1"
    assert items[0]["strategy_name"] == "my_strategy"
    assert items[0]["created_at"] == "2026-07-14 21:24:10"
    # 时间范围应去除换行 + 空格
    assert items[0]["time_range"] == "2026-01-01 ~ 2026-06-30"
    # 初始资金应解析成 int(去除逗号)
    assert items[0]["capital"] == 100000
    assert items[0]["frequency"] == "每天"
    assert items[0]["status"] == "未开始"
    assert items[0]["python_version"] == "Python3"

    # 第 2 条
    assert items[1]["strategy_name"] == "test_strategy"
    assert items[1]["capital"] == 200000  # "200,000" → 200000
    assert items[1]["algo_return"] == "268.15%"
    assert items[1]["sharpe_ratio"] == "8.262"
    assert items[1]["status"] == "完成"


def test_list_all_backtests_total_zero_returns_empty():
    """总条数为 0 时不报错,返回 []"""
    page = make_page_with_rows(rows=[], total_count=0)
    reader = BacktestReader(page)
    items = reader.list_all_backtests()
    assert items == []


if __name__ == "__main__":
    test_list_all_backtests_parses_rows()
    print("PASS test_list_all_backtests_parses_rows")
    test_list_all_backtests_total_zero_returns_empty()
    print("PASS test_list_all_backtests_total_zero_returns_empty")