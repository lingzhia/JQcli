"""验证 _adjust_buy_to_cash 金额预检函数。

背景：同花顺跟单器只接受具体股数。
jqtool 把 JQ 的 order_value 算成股数后,如果超过账户 cash,客户端会拒单。

本函数在 buy 时查同花顺可用资金,把 amount 缩到"cash 能买的股数"再下发;
A 股 1 手 = 100 股,缩到 100 的整倍数。

行为:
  cash 充足     → amount 不变
  cash 不足     → amount = (cash × 0.995 / price) // 100 * 100
  cash 太少     → amount = 0
  查不到账户    → amount 不变(让客户端拒单处理)
  amount<=0 或 price<=0 → 不查账户
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade


# ============================================================
# 单元测试：_adjust_buy_to_cash
# ============================================================

class TestAdjustBuyToCash(unittest.TestCase):

    def _adjust(self, amount, actual_price, cash, *, lot_size=100, buffer=0.005):
        """标准 mock 配置：ths_query_account 返回固定 cash,buffer/lot_size 可覆盖。"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account", return_value={"cash": cash}), \
             patch("jqtools.jqtrade_ths.BUY_CASH_BUFFER", buffer), \
             patch("jqtools.jqtrade_ths.LOT_SIZE", lot_size):
            return jqtrade._adjust_buy_to_cash("000001.SZ", amount, actual_price)

    # --- 1. cash 充足 ---

    def test_no_adjust_when_sufficient(self):
        """cash 充足(可买 1000+ 股) → amount 不变"""
        adjusted, was_adjusted = self._adjust(
            amount=500, actual_price=10.0, cash=20000.0,
        )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 500)

    # --- 2. cash 不足 → 缩股数 + 整手化 ---

    def test_adjust_when_insufficient_round_down_to_lot(self):
        """cash 不足,缩到 100 整倍数"""
        # cash × 0.995 / 10.5 = 5779.75 * 0.995 / 10.5 ≈ 547.78 → 547
        # 547 // 100 * 100 = 500
        # 952 > 500 → 调整到 500 (5 手)
        adjusted, was_adjusted = self._adjust(
            amount=952, actual_price=10.5, cash=5779.75,
        )
        self.assertTrue(was_adjusted)
        self.assertEqual(adjusted, 500,
                         f"应缩到 500 (5 手), got {adjusted}")

    def test_adjust_to_exact_lot_size(self):
        """刚好凑出 3 手的边界"""
        # affordable_raw = 300 需要 cash * 0.995 / 10 >= 300 → cash >= 3015.08
        # 用 cash=3016: 3016*0.995/10 = 300.092 → int=300 → 整手化 300
        adjusted, was_adjusted = self._adjust(
            amount=500, actual_price=10.0, cash=3016.0,
        )
        self.assertTrue(was_adjusted)
        self.assertEqual(adjusted, 300)

    def test_adjust_to_zero_when_cash_less_than_one_lot(self):
        """cash 不足 1 手(100 股) → 调整为 0"""
        # 50 元买不起 100 × 10 = 1000 元
        adjusted, was_adjusted = self._adjust(
            amount=500, actual_price=10.0, cash=50.0,
        )
        self.assertTrue(was_adjusted)
        self.assertEqual(adjusted, 0)

    def test_adjust_with_custom_lot_size(self):
        """LOT_SIZE 可配置(科创板 200、债券 10)"""
        # 科创板 1 手 = 200,affordable_raw=550 → 200 整倍数 = 400
        adjusted, was_adjusted = self._adjust(
            amount=600, actual_price=10.0, cash=5779.75,
            lot_size=200,
        )
        self.assertTrue(was_adjusted)
        self.assertEqual(adjusted, 400,
                         f"200 整倍数应得 400,got {adjusted}")

    # --- 3. buffer 验证 ---

    def test_buffer_applied(self):
        """buffer=0.5% 时,affordable 略小于 cash/price"""
        # 10000 * 0.995 / 10 = 995 → 整手化 900
        adjusted, was_adjusted = self._adjust(
            amount=1000, actual_price=10.0, cash=10000.0,
        )
        self.assertTrue(was_adjusted)
        self.assertEqual(adjusted, 900,
                         f"buffer 0.5% 应让 affordable < 1000,got {adjusted}")

    # --- 4. 查不到账户 / 异常 → 不动 ---

    def test_query_asset_returns_none_passthrough(self):
        """ths_query_account 返回 None → amount 不变"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account", return_value=None):
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, 10.5,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952,
                         "查不到 cash 应保持原 amount,让客户端拒单处理")

    def test_query_asset_no_cash_field_passthrough(self):
        """ths_query_account 返回 dict 但无 cash 字段 → amount 不变"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account", return_value={"frozen_cash": 0}):
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, 10.5,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952)

    def test_cash_zero_passthrough(self):
        """cash=0 → amount 不变(账户异常,让客户端拒单)"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account", return_value={"cash": 0}):
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, 10.5,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952)

    def test_cash_negative_passthrough(self):
        """cash<0 → amount 不变(异常状态)"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account", return_value={"cash": -100}):
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, 10.5,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952)

    # --- 5. 异常输入 → 不查账户 ---

    def test_zero_amount_skips_query(self):
        """amount=0 → 不查账户(没必要)"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account") as mock_query:
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 0, 10.5,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 0)
        mock_query.assert_not_called()

    def test_zero_price_skips_query(self):
        """actual_price=0 → 不查(无法算 amount)"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account") as mock_query:
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, 0,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952)
        mock_query.assert_not_called()

    def test_negative_price_skips_query(self):
        """actual_price<0 → 不查"""
        with patch("jqtools.jqtrade_ths.THS_BUY_CASH_PRECHECK", True), \
             patch("jqtools.jqtrade_ths.ths_query_account") as mock_query:
            adjusted, was_adjusted = jqtrade._adjust_buy_to_cash(
                "000001.SZ", 952, -10.0,
            )
        self.assertFalse(was_adjusted)
        self.assertEqual(adjusted, 952)
        mock_query.assert_not_called()


if __name__ == "__main__":
    unittest.main()