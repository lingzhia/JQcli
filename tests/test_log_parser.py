"""
modules/parse/log_parser 单元测试
对应规范: 父项目策略目录 skill 的 references/code-format.md
"""
import os
import tempfile
import textwrap
import unittest

from modules.parse.log_parser import parse_trades, parse_holdings, parse_all


# 与聚宽平台实际日志行格式一致: 时间戳 + [INFO] + 2 空格缩进
PREFIX = "[2026-06-01 15:30:00] [INFO] "


def _tradeln(**kwargs) -> str:
    return (
        PREFIX
        + f"[交易] 日期={kwargs['date']} 时间={kwargs['time']} "
        + f"方向={kwargs['direction']} 代码={kwargs['code']} "
        + f"价格={kwargs['price']} 数量={kwargs['quantity']} "
        + f"收益率={kwargs['ret']} 持仓天数={kwargs['days']} "
        + f"原因={kwargs['reason']}"
        + "\n"
    )


def _headerln(date: str, n: int, value: float, cash: float, dret: str) -> str:
    return (
        PREFIX
        + f"[盘后] 日期={date} 持仓数={n} 总资产={value:.2f} 现金={cash:.2f} 当日收益={dret}"
        + "\n"
    )


def _holdln(code: str, cost: float, price: float, pnl: str, days: int) -> str:
    return PREFIX + f"  {code}: 成本={cost:.2f} 现价={price:.2f} 浮盈={pnl} 持仓={days}天\n"


SAMPLE_LOG = (
    _tradeln(date="2026-06-01", time="09:31", direction="买入",
             code="601702.XSHG", price="21.00", quantity="4400",
             ret="+0.00%", days="0", reason="接力战法通过")
    + _headerln("2026-06-01", 1, 96716.28, 7572.28, "+0.00%")
    + _holdln("601702.XSHG", 21.00, 20.26, "-3.52%", 0)
    + PREFIX + "[阶梯档位] {'601702.XSHG': 5}\n"
    + PREFIX + "[订单检查] 全部成交\n"
    + _tradeln(date="2026-06-08", time="09:25", direction="卖出",
             code="601702.XSHG", price="18.18", quantity="4400",
             ret="-2.42%", days="5", reason="MA5跌破清仓")
    + _headerln("2026-06-10", 0, 87533.39, 87533.39, "-9.28%")  # 空仓日,无持仓行
    + PREFIX + "[订单检查] 全部成交\n"
)


class TestParseTrades(unittest.TestCase):
    def test_basic(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(SAMPLE_LOG)
            path = f.name
        try:
            trades = parse_trades(path)
            self.assertEqual(len(trades), 2)

            t = trades[0]
            self.assertEqual(t["date"], "2026-06-01")
            self.assertEqual(t["time"], "09:31")
            self.assertEqual(t["direction"], "买入")
            self.assertEqual(t["code"], "601702.XSHG")
            self.assertEqual(t["price"], 21.00)
            self.assertEqual(t["quantity"], 4400)
            self.assertEqual(t["return_rate"], "+0.00%")
            self.assertEqual(t["hold_days"], 0)
            self.assertEqual(t["reason"], "接力战法通过")

            self.assertEqual(trades[1]["direction"], "卖出")
            self.assertEqual(trades[1]["price"], 18.18)
            self.assertEqual(trades[1]["hold_days"], 5)
        finally:
            os.unlink(path)

    def test_empty_log(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write("[2026-06-01 09:00:00] [INFO] 策略启动\n")
            path = f.name
        try:
            self.assertEqual(parse_trades(path), [])
        finally:
            os.unlink(path)

    def test_malformed_lines_skipped(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(PREFIX + "[交易] 日期=2026-06-01 字段不全\n")
            f.write(PREFIX + "[交易] 这不是规范格式\n")
            path = f.name
        try:
            self.assertEqual(parse_trades(path), [])
        finally:
            os.unlink(path)

    def test_float_text_integer_fields(self):
        """历史策略曾把数量写成浮点文本（如 数量=11000.0），解析需兼容取整。"""
        line = _tradeln(date="2021-03-03", time="11:25", direction="卖出",
                         code="600292.XSHG", price="10.86", quantity="11000.0",
                         ret="-0.97%", days="3.0", reason="尾盘卖出")
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(line)
            path = f.name
        try:
            trades = parse_trades(path)
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["quantity"], 11000)
            self.assertEqual(trades[0]["hold_days"], 3)
            self.assertIsInstance(trades[0]["quantity"], int)
            self.assertIsInstance(trades[0]["hold_days"], int)
        finally:
            os.unlink(path)


class TestParseHoldings(unittest.TestCase):
    def test_basic(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(SAMPLE_LOG)
            path = f.name
        try:
            snaps = parse_holdings(path)
            self.assertEqual(len(snaps), 2)  # 6/1 + 6/10

            # 6/1: 1 持仓
            s1 = snaps[0]
            self.assertEqual(s1["date"], "2026-06-01")
            self.assertEqual(s1["positions_count"], 1)
            self.assertEqual(s1["total_value"], 96716.28)
            self.assertEqual(s1["cash"], 7572.28)
            self.assertEqual(s1["daily_return"], "+0.00%")
            self.assertEqual(len(s1["holdings"]), 1)
            pos = s1["holdings"][0]
            self.assertEqual(pos["code"], "601702.XSHG")
            self.assertEqual(pos["cost"], 21.00)
            self.assertEqual(pos["price"], 20.26)
            self.assertEqual(pos["pnl"], "-3.52%")
            self.assertEqual(pos["hold_days"], 0)

            # 6/10: 空仓日,holdings = []
            s2 = snaps[1]
            self.assertEqual(s2["positions_count"], 0)
            self.assertEqual(s2["holdings"], [])
        finally:
            os.unlink(path)

    def test_multiple_positions(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(_headerln("2026-06-05", 2, 100000.0, 50000.0, "+1.00%"))
            f.write(_holdln("600000.XSHG", 10.00, 10.50, "+5.00%", 2))
            f.write(_holdln("000001.XSHE", 5.00, 4.80, "-4.00%", 1))
            f.write(PREFIX + "[订单检查] 全部成交\n")
            path = f.name
        try:
            snaps = parse_holdings(path)
            self.assertEqual(len(snaps[0]["holdings"]), 2)
            self.assertEqual(snaps[0]["holdings"][0]["code"], "600000.XSHG")
            self.assertEqual(snaps[0]["holdings"][1]["code"], "000001.XSHE")
        finally:
            os.unlink(path)

    def test_float_text_positions_count(self):
        """盘后持仓数写成浮点文本时同样兼容，且仍能读出持仓明细。"""
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(_headerln("2026-06-05", 1, 100000.0, 50000.0, "+1.00%").replace("持仓数=1", "持仓数=1.0"))
            f.write(_holdln("600000.XSHG", 10.00, 10.50, "+5.00%", 2))
            path = f.name
        try:
            snaps = parse_holdings(path)
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0]["positions_count"], 1)
            self.assertEqual(len(snaps[0]["holdings"]), 1)
        finally:
            os.unlink(path)


class TestParseAll(unittest.TestCase):
    def test_returns_both(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(SAMPLE_LOG)
            path = f.name
        try:
            r = parse_all(path)
            self.assertIn("trades", r)
            self.assertIn("holdings", r)
            self.assertEqual(len(r["trades"]), 2)
            self.assertEqual(len(r["holdings"]), 2)
        finally:
            os.unlink(path)


class TestFileOutput(unittest.TestCase):
    """验证 _write_json / _count_entries 辅助函数(用于 CLI 的默认同目录写文件行为)。"""

    def test_write_and_count(self):
        import json
        from cli._formatters import write_json as _write_json, count_entries as _count_entries
        data = [{"a": 1}, {"a": 2}, {"a": 3}]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            path = f.name
        try:
            written = _write_json(path, data)
            self.assertTrue(os.path.exists(written))
            self.assertEqual(_count_entries(written), 3)
            with open(written, encoding="utf-8") as f:
                roundtrip = json.load(f)
            self.assertEqual(roundtrip, data)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
