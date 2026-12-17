# -*- coding: utf-8 -*-
"""jqtool_msf 冒烟测试：Mock portfolio，不依赖聚宽。"""
import os
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import jqtool_msf as msf


class FakePos(SimpleNamespace):
    pass


class FakePortfolio:
    def __init__(self, cash):
        self.starting_cash = float(cash)
        self.available_cash = float(cash)
        self.positions = {}

    @property
    def total_value(self):
        return self.available_cash + sum(p.value for p in self.positions.values())


class FakeContext:
    def __init__(self, cash=100000):
        self.portfolio = FakePortfolio(cash)
        self.current_dt = None


def _patch_order(ctx):
    """内存撮合：目标市值调仓，价格固定 10。"""
    price = 10.0

    def order_target_value(security, value, style=None):
        ctx.last_target_value = (security, float(value))
        pf = ctx.portfolio
        pos = pf.positions.get(security)
        cur_val = pos.value if pos else 0.0
        cur_amt = pos.total_amount if pos else 0.0
        delta = float(value) - cur_val
        if delta > 0:
            afford = min(delta, pf.available_cash)
            amount = int(afford / price)
            if amount <= 0:
                return SimpleNamespace(filled=0, amount=0, price=price)
            filled_val = amount * price
            pf.available_cash -= filled_val
            new_amt = cur_amt + amount
            pf.positions[security] = FakePos(
                value=new_amt * price,
                total_amount=float(new_amt),
                closeable_amount=float(new_amt),
                price=price,
                avg_cost=price,
            )
            return SimpleNamespace(filled=amount, amount=amount, price=price)
        if delta < 0:
            sell_val = min(-delta, cur_val)
            amount = min(int(sell_val / price), int(cur_amt))
            if amount <= 0:
                return SimpleNamespace(filled=0, amount=0, price=price)
            pf.available_cash += amount * price
            new_amt = cur_amt - amount
            if new_amt <= 0:
                pf.positions.pop(security, None)
            else:
                pos.value = new_amt * price
                pos.total_amount = float(new_amt)
                pos.closeable_amount = float(new_amt)
            return SimpleNamespace(filled=-amount, amount=-amount, price=price)
        return SimpleNamespace(filled=0, amount=0, price=price)

    msf._order_target_value = order_target_value
    msf._log = lambda level, msg: None  # 静默


class TestJqtoolMsf(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeContext(100000)
        import datetime
        self.ctx.current_dt = datetime.datetime(2026, 1, 6, 9, 30)
        _patch_order(self.ctx)
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "S2", "ratio": 0.5, "priority": 1},
                       {"sid": "S1", "ratio": 0.5, "priority": 2}],
            allow_shared=False,
        )

    def test_all_exports(self):
        for name in msf.__all__:
            self.assertTrue(hasattr(msf, name), name)

    def test_init_and_idle(self):
        self.assertAlmostEqual(msf.msf_idle(), 100000)
        self.assertAlmostEqual(msf.msf_usable("S2"), 100000)  # 可借满

    def test_buy_and_owner(self):
        o = msf.msf_buy("510300.XSHG", 40000, "S2")
        self.assertIsNotNone(o)
        self.assertGreater(msf.msf_used("S2"), 0)
        self.assertEqual(msf._ctx.owner.get("510300.XSHG"), "S2")

    def test_sell_proceeds_compensates_stale_cash(self):
        """同一 bar 内先卖后买：引擎 portfolio 未反映回款时，容器用当天回款补上。

        2026-11-28 线上复现：2021-11-01 宏观调仓换出 159949 后买第二个标的，
        available_cash 只剩 1547.80，40% 仓位被迫变现金闲置到下次调仓。
        """
        msf.msf_buy("510300.XSHG", 40000, "S2")
        msf.msf_close("510300.XSHG")
        self.assertGreater(sum(msf._ctx.sell_proceeds.values()), 0.0, "卖出应当记下回款")
        # 人为制造「回款没进 portfolio」的滞后态：现金和总资产都停在卖出前
        self.ctx.portfolio.available_cash = 1500.0
        msf.msf_buy("159915.XSHE", 30000, "S2")  # 同一腿：它自己的回款自己用
        sec, sent = self.ctx.last_target_value
        self.assertEqual(sec, "159915.XSHE")
        self.assertGreaterEqual(sent, 20000.0,
                                "容器下发的额度应当补上当天回款，而不是被夹成 1500 的零头")
        self.assertGreater(sum(msf._ctx.sell_proceeds.values()), 0.0,
                           "回款是当天累计值，用完不清零（跨日才清）")

    def test_sell_proceeds_reset_on_new_day(self):
        """跨日清零：T+0 回款只当天用于买入夹紧。"""
        msf.msf_buy("510300.XSHG", 40000, "S2")
        msf.msf_close("510300.XSHG")
        self.assertGreater(sum(msf._ctx.sell_proceeds.values()), 0.0)
        import datetime
        self.ctx.current_dt = datetime.datetime(2026, 1, 7, 9, 30)
        msf.msf_ask("S1")  # 任意 API 入口都会触发 _ensure
        self.assertEqual(msf._ctx.sell_proceeds, {}, "换日后应当清零")

    def test_auto_preempt_on_buy(self):
        """S1(pri 2) 买 S2(pri 1) 已持有的标的：容器先抢 S2 再买，S2 当天被 detain。

        2026-11-28 起抢占内建进 msf_buy —— 策略只发买入信号，不关心谁占着资金。
        """
        msf.msf_buy("510300.XSHG", 40000, "S2")
        self.assertTrue(msf.msf_occupied("S2"))
        o = msf.msf_buy("510300.XSHG", 30000, "S1")
        self.assertIsNotNone(o, "容器应当先抢占 S2 再买成功")
        self.assertFalse(msf.msf_occupied("S2"), "S2 被抢后不应再有持仓")
        self.assertTrue(msf.msf_occupied("S1"))
        ask = msf.msf_ask("S2")
        self.assertFalse(ask["run"])
        self.assertIn("S1", str(ask["detained"]))

    def test_same_priority_not_preempted(self):
        """同级不抢：两条腿同优先级时，先买的那条不会被后来者清掉。"""
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "S2", "ratio": 0.5, "priority": 1},
                      {"sid": "S1", "ratio": 0.5, "priority": 1}],
            allow_shared=False,
        )
        msf.msf_buy("510300.XSHG", 40000, "S2")
        before = list(msf.msf_holdings("S2"))
        msf.msf_buy("159915.XSHE", 10000, "S1")
        self.assertEqual(before, list(msf.msf_holdings("S2")), "同级腿的持仓不该被清")

    def test_same_priority_conflict(self):
        """同级腿不抢占：同一标的已被同级占用时，另一条腿的买入被拒。"""
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "A", "ratio": 0.5, "priority": 1},
                       {"sid": "B", "ratio": 0.5, "priority": 1}],
            allow_shared=False,
        )
        self.assertIsNotNone(msf.msf_buy("510300.XSHG", 40000, "A"))
        o = msf.msf_buy("510300.XSHG", 30000, "B")
        self.assertIsNone(o, "同级之间不抢占，冲突检查必须拦住")
        self.assertEqual(msf._ctx.owner.get("510300.XSHG"), "A")

    def test_close_clears_owner(self):
        msf.msf_buy("510300.XSHG", 40000, "S2")
        msf.msf_close("510300.XSHG")
        self.assertIsNone(msf._ctx.owner.get("510300.XSHG"))
        self.assertAlmostEqual(msf.msf_used("S2"), 0)

    def test_priority_reclaim_on_high_pri_buy(self):
        """高优先级腿先显式抢占、再买入：低优先级持仓被清掉。"""
        msf.msf_buy("513100.XSHG", 90000, "S2")  # 低优先级占着资金
        self.assertTrue(msf.msf_holdings("S2"))
        msf.msf_preempt("S1", reason="高优先级让位")   # 策略在独立时点清场
        self.assertFalse(msf.msf_holdings("S2"), "抢占后低优先级持仓必须清空")
        o = msf.msf_buy("518880.XSHG", 40000, "S1")
        self.assertIsNotNone(o)
        self.assertEqual(msf._ctx.owner.get("518880.XSHG"), "S1")

    def test_router(self):
        msf.msf_router_init("rot", {"rot": 1, "bottom": 2})
        self.assertTrue(msf.msf_is_mode("rot"))
        self.assertTrue(msf.msf_router_request("bottom"))
        self.assertTrue(msf.msf_is_mode("bottom"))
        self.assertFalse(msf.msf_router_request("rot"))
        msf.msf_router_release("bottom")
        self.assertTrue(msf.msf_is_mode("rot"))

    def test_record(self):
        msf.msf_buy("513100.XSHG", 40000, "S2")
        snap = msf.msf_record(self.ctx)
        self.assertIn("S2", snap)
        self.assertIn("return_pct", snap["S2"])

    def test_snapshot(self):
        msf.msf_buy("513100.XSHG", 40000, "S2")
        s = msf.msf_snapshot()
        self.assertIn("S2", s)
        self.assertIn("_container", s)
        self.assertLess(s["_container"]["idle_pool"], 100000)

    def test_rebind_rebuilds_owner(self):
        # 直接塞持仓再 rebind
        self.ctx.portfolio.positions["X1"] = FakePos(
            value=30000, total_amount=3000, closeable_amount=3000, price=10.0, avg_cost=10.0
        )
        self.ctx.portfolio.available_cash = 70000
        msf._ctx.owner = {}
        for a in msf._ctx.accounts.values():
            a["holdings"] = []
        msf.msf_rebind(self.ctx)
        self.assertEqual(msf._ctx.owner.get("X1"), "S1")  # 无规则时兜底=优先级最高

    # ---------- 新增：自愈 / 归属规则 / 新 API ----------
    def _init_rules(self):
        """带 sid_rules 的双腿容器：ETF 前缀归 BOTTOM，其余归 DABAN。"""
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "DABAN", "ratio": 0.5, "priority": 1},
                       {"sid": "BOTTOM", "ratio": 0.5, "priority": 2}],
            sid_rules={"by_prefix": {"51": "BOTTOM", "15": "BOTTOM"}, "default": "DABAN"},
        )

    def test_reload_restores_config_and_owner(self):
        """模拟进程重启：_ctx 清空后 msf_rebind 从 g 恢复配置并重建归属。"""
        self._init_rules()
        msf.msf_buy("513100.XSHG", 40000, "BOTTOM")
        msf.msf_buy("600000.XSHG", 40000, "DABAN")
        msf._ctx.reset_config()  # 等价于重新 import 本库（g 里的 spec 仍在）
        self.assertEqual(msf._ctx.accounts, {})
        self.assertTrue(msf.msf_rebind(self.ctx))
        self.assertEqual(sorted(msf._ctx.accounts), ["BOTTOM", "DABAN"])
        self.assertEqual(msf._ctx.owner.get("513100.XSHG"), "BOTTOM")  # 前缀 51 -> BOTTOM
        self.assertEqual(msf._ctx.owner.get("600000.XSHG"), "DABAN")
        self.assertGreater(msf.msf_used("BOTTOM"), 0)
        # 恢复后仍可正常下单
        self.assertIsNotNone(msf.msf_buy("159915.XSHE", 10000, "BOTTOM"))

    def test_rebind_false_without_spec(self):
        """无持久化配置时 rebind 返回 False（策略据此判断容器未启用）。"""
        msf._ctx.reset_config()
        msf._SPEC_FALLBACK.clear()
        self.assertFalse(msf.msf_rebind(self.ctx))

    def test_rebind_failure_warns_only_once(self):
        """容器不可用时只打 1 条 WARNING（every_bar 每分钟调用本函数，逐次告警会刷屏）。"""
        lines = []
        saved_log = msf._log
        try:
            msf._log = lambda level, msg: lines.append((level, msg))
            msf._ctx.reset_config()
            msf._SPEC_FALLBACK.clear()
            msf._NO_SPEC_WARNED = False
            for _ in range(5):
                self.assertFalse(msf.msf_rebind(self.ctx))
        finally:
            msf._log = saved_log
        self.assertEqual(sum(1 for lv, _ in lines if lv == "warn"), 1)

    def test_spec_slot_persists_through_real_g(self):
        """模拟盘回归（2026-09-23 事故）：

        1) g 的持久化槽位名**不能以 ``__`` 开头** —— 聚宽 pickle 会忽略这类变量；
        2) ``g`` 是平台注入策略 globals 的对象、不是模块，必须能沿调用栈找到它，
           否则配置只活在进程内存里，重启即丢。
        """
        self.assertFalse(msf._G_SPEC_KEY.startswith("__"))

        fake_g = SimpleNamespace()
        ns = {"g": fake_g, "msf": msf, "ctx": self.ctx, "msf_init": msf.msf_init}
        exec(
            "def setup():\n"
            "    msf_init(ctx, strategies=[('DABAN', 0.5, 1), ('BOTTOM', 0.5, 2)])\n"
            "def restart_rebind():\n"
            "    return msf.msf_rebind(ctx)\n",
            ns,
        )
        saved_cache = msf._G_CACHE
        try:
            msf._G_CACHE = None
            msf._ctx.reset_config()
            msf._SPEC_FALLBACK.clear()
            ns["setup"]()  # 调用栈里才有 g，配置应落到 fake_g
            self.assertTrue(hasattr(fake_g, msf._G_SPEC_KEY), "配置未写入 g 的新槽位")
            self.assertFalse(hasattr(fake_g, msf._G_SPEC_KEY_LEGACY))
            self.assertEqual(
                sorted(s["sid"] for s in getattr(fake_g, msf._G_SPEC_KEY)["strategies"]),
                ["BOTTOM", "DABAN"],
            )
            # 模拟进程重启：模块级状态全清，只剩 g
            msf._ctx.reset_config()
            msf._SPEC_FALLBACK.clear()
            msf._G_CACHE = None
            self.assertTrue(ns["restart_rebind"]())
            self.assertEqual(sorted(msf._ctx.accounts), ["BOTTOM", "DABAN"])
        finally:
            msf._G_CACHE = saved_cache

    def test_orphan_position_adopted(self):
        """账户里出现无主持仓：API 入口按 sid_rules 收养，不丢额度。"""
        self._init_rules()
        self.ctx.portfolio.positions["601988.XSHG"] = FakePos(
            value=20000, total_amount=2000, closeable_amount=2000, price=10.0, avg_cost=10.0
        )
        self.ctx.portfolio.available_cash = 80000
        self.assertAlmostEqual(msf.msf_used("DABAN"), 20000)
        self.assertEqual(msf.msf_owner("601988.XSHG"), "DABAN")
        self.assertAlmostEqual(msf.msf_idle(), 80000)

    def test_buy_amount_is_incremental(self):
        """msf_buy_amount 用 order_value 增量语义：两次买入应累加而非覆盖。"""
        calls = []

        def order_value(security, amount, style=None):
            calls.append((security, amount, style))
            pf = self.ctx.portfolio
            pos = pf.positions.get(security)
            cur_val = pos.value if pos else 0.0
            afford = min(float(amount), pf.available_cash)
            amt = int(afford / 10.0)
            if amt <= 0:
                return SimpleNamespace(filled=0, amount=0, price=10.0)
            pf.available_cash -= amt * 10.0
            new_val = cur_val + amt * 10.0
            pf.positions[security] = FakePos(
                value=new_val, total_amount=new_val / 10.0, closeable_amount=new_val / 10.0,
                price=10.0, avg_cost=10.0,
            )
            return SimpleNamespace(filled=amt, amount=amt, price=10.0)

        msf._order_value = order_value
        msf.msf_buy_amount("600000.XSHG", 20000, "S1")
        msf.msf_buy_amount("600000.XSHG", 10000, "S1")
        self.assertEqual([c[1] for c in calls], [20000.0, 10000.0])
        self.assertAlmostEqual(self.ctx.portfolio.positions["600000.XSHG"].value, 30000)
        self.assertEqual(msf._ctx.owner.get("600000.XSHG"), "S1")

    def test_style_passthrough(self):
        """style 必须原样透传到平台下单函数（打板腿用 MarketOrderStyle）。"""
        seen = {}

        def order_target_value(security, value, style=None):
            seen["style"] = style
            return SimpleNamespace(filled=0, amount=0, price=10.0)

        msf._order_target_value = order_target_value
        self.assertIsNotNone(msf.msf_buy("600000.XSHG", 20000, "S1", style="STYLE_X"))
        self.assertEqual(seen["style"], "STYLE_X")

    def test_fill_result_full(self):
        """v0.2.5：成交校验上移。仓位已清零 + filled>0 → is_full。"""
        msf.msf_buy("510300.XSHG", 40000, "S2")
        o = msf.msf_close("510300.XSHG")
        r = msf.msf_fill_result(o, "510300.XSHG")
        self.assertTrue(r["is_fill"])
        self.assertTrue(r["is_full"])
        self.assertFalse(r["is_partial"])
        self.assertEqual(r["remaining"], 0)

    def test_fill_result_limit_down(self):
        """跌停卖不掉：filled=0 且仓位还在 → 三个标志全 False（2026-11 假成交事故的核心）。"""
        fake = SimpleNamespace(filled=0, amount=-62300, price=0.0)
        self.ctx.portfolio.positions["000811.XSHE"] = FakePos(
            value=62300, total_amount=62300, closeable_amount=62300, price=1.0, avg_cost=1.0
        )
        r = msf.msf_fill_result(fake, "000811.XSHE")
        self.assertFalse(r["is_fill"])
        self.assertFalse(r["is_full"])
        self.assertFalse(r["is_partial"])
        self.assertEqual(r["remaining"], 62300)

    def test_fill_result_partial(self):
        """部分成交：filled>0 但未达委托且仓位还在 → is_partial。"""
        fake = SimpleNamespace(filled=32300, amount=-62300, price=1.0)
        self.ctx.portfolio.positions["000811.XSHE"] = FakePos(
            value=30000, total_amount=30000, closeable_amount=30000, price=1.0, avg_cost=1.0
        )
        r = msf.msf_fill_result(fake, "000811.XSHE")
        self.assertTrue(r["is_fill"])
        self.assertFalse(r["is_full"])
        self.assertTrue(r["is_partial"])

    def test_fill_result_none_order(self):
        r = msf.msf_fill_result(None, "000811.XSHE")
        self.assertEqual(r["filled"], 0.0)
        self.assertFalse(r["is_fill"])
        self.assertFalse(r["is_full"])

    def test_fill_result_no_security(self):
        """不传 security 时只看订单本身：filled>=amount 即算成交完。"""
        r = msf.msf_fill_result(SimpleNamespace(filled=100, amount=100, price=2.0))
        self.assertTrue(r["is_full"])
        self.assertEqual(r["price"], 2.0)

    def test_record_return_pct_uses_cost_basis(self):
        """v0.2.5 修分母：收益率 = 浮盈 / 该腿持仓成本，不是 / 初始本金。

        旧口径在互斥腿（ratio 全 1.0）下会打出 BOTTOM=-258.93% 这类不可能的数字。
        """
        msf.msf_buy("513100.XSHG", 40000, "S2")
        pos = self.ctx.portfolio.positions["513100.XSHG"]
        pos.avg_cost = 8.0      # 成本 8 → 现价 10，浮盈 +25%
        snap = msf.msf_record(self.ctx)
        row = snap["S2"]
        # 4000 股 × 成本 8 = 32000 是成本基准；现价 10 → 市值 40000、浮盈 8000
        self.assertAlmostEqual(row["cost_basis"], 32000.0, places=2)
        self.assertAlmostEqual(row["pnl"], 8000.0, places=2)
        self.assertAlmostEqual(row["return_pct"], 25.0, places=4)
        # 旧口径（浮盈 / 该腿名义初始资金 50000）仍保留，便于与历史日志对照
        self.assertAlmostEqual(row["pnl_pct_of_start"], 16.0, places=2)

    def test_record_return_pct_never_absurd(self):
        """互斥腿 ratio=1.0 时，收益率必须落在该腿自己的成本尺度上。"""
        msf._ctx.reset_config()
        msf.msf_init(self.ctx, register=[{"sid": "ONLY", "ratio": 1.0, "priority": 0}])
        msf.msf_buy("510300.XSHG", 100000, "ONLY")
        pos = self.ctx.portfolio.positions["510300.XSHG"]
        pos.avg_cost = 20.0     # 成本 20 → 现价 10，浮亏 -50%
        row = msf.msf_record(self.ctx)["ONLY"]
        self.assertAlmostEqual(row["return_pct"], -50.0, places=4)
        self.assertLess(abs(row["return_pct"]), 100.0)

    def test_router_guard(self):
        """guard 返回 False 时拒绝切换（如持有期锁）。"""
        msf.msf_router_init("rot", {"rot": 1, "bottom": 2})
        self.assertFalse(msf.msf_router_request("bottom", guard=lambda: False))
        self.assertTrue(msf.msf_is_mode("rot"))
        self.assertTrue(msf.msf_router_request("bottom", guard=lambda: True))
        self.assertTrue(msf.msf_is_mode("bottom"))

    # ---------- v0.2.6：by_code 精确归属（2026-11-05 三腿事故） ----------
    def _init_three_legs(self, rules):
        """三腿容器：宏观腿与抄底腿的标的都是 ETF，前缀完全重叠。"""
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "MACRO", "ratio": 1.0, "priority": 0},
                       {"sid": "DABAN", "ratio": 1.0, "priority": 1},
                       {"sid": "BOTTOM", "ratio": 1.0, "priority": 2}],
            sid_rules=rules,
        )

    def test_by_code_beats_by_prefix(self):
        """by_code 必须压过 by_prefix：同前缀的两条腿，精确表要能抢先判定。

        若顺序反了，精确表等于白写 —— 宏观持仓会被前缀规则判给抄底腿。
        """
        self._init_three_legs({
            "by_code": {"512890.XSHG": "MACRO"},
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        })
        self.assertEqual(msf._resolve_sid("512890.XSHG"), "MACRO")
        self.assertEqual(msf._resolve_sid("515880.XSHG"), "BOTTOM")   # 未点名 → 前缀
        self.assertEqual(msf._resolve_sid("600000.XSHG"), "DABAN")    # 未命中 → default

    def test_by_code_accepts_bare_key(self):
        """by_code 键可只写纯代码（不带交易所后缀）。"""
        self._init_three_legs({"by_code": {"512890": "MACRO"},
                               "by_prefix": {"51": "BOTTOM"}, "default": "DABAN"})
        self.assertEqual(msf._resolve_sid("512890.XSHG"), "MACRO")

    def test_by_code_ignores_unknown_sid(self):
        """by_code 指向未注册的腿 → 视为未命中，继续往下判，不能返回无效腿。"""
        self._init_three_legs({"by_code": {"512890.XSHG": "NOPE"},
                               "by_prefix": {"51": "BOTTOM"}, "default": "DABAN"})
        self.assertEqual(msf._resolve_sid("512890.XSHG"), "BOTTOM")

    def test_rebuild_uses_by_code_across_restart(self):
        """进程重启后按 by_code 重建：宏观 ETF 归属 MACRO，不再被判给抄底腿。"""
        rules = {"by_code": {"512890.XSHG": "MACRO", "513100.XSHG": "MACRO"},
                 "by_prefix": {"51": "BOTTOM"}, "default": "DABAN"}
        self._init_three_legs(rules)
        # 先买高优先级的 BOTTOM、再买最低的 MACRO：v0.4.0 起高优先级买入会抢占
        # 低优先级占用，反过来买会让 512890 在重启前就被清掉，测不到解析规则。
        msf.msf_buy("515880.XSHG", 30000, "BOTTOM")
        msf.msf_buy("512890.XSHG", 40000, "MACRO")
        msf._ctx.reset_config()          # 进程重启（g 里的 spec 仍在）
        self.assertTrue(msf.msf_rebind(self.ctx))
        self.assertEqual(msf._ctx.owner.get("512890.XSHG"), "MACRO",
                         "宏观持仓重启后被前缀规则抢走 → by_code 没生效")
        self.assertEqual(msf._ctx.owner.get("515880.XSHG"), "BOTTOM")

    def test_set_sid_rules_overrides_stale_persisted_rules(self):
        """msf_set_sid_rules：用新规则覆盖 g 里的旧规则，并立即重判已有持仓。

        这是最容易漏的一环：msf_rebind 恢复的是 g 里持久化的旧规则，只改源码不覆盖，
        重启后行为一点没变。
        """
        old = {"by_prefix": {"51": "BOTTOM"}, "default": "DABAN"}
        self._init_three_legs(old)
        msf.msf_buy("512890.XSHG", 40000, "MACRO")
        msf._ctx.reset_config()
        self.assertTrue(msf.msf_rebind(self.ctx))
        self.assertEqual(msf._ctx.owner.get("512890.XSHG"), "BOTTOM",
                         "回归：旧规则下应误判为 BOTTOM（事故可复现）")

        new = {"by_code": {"512890.XSHG": "MACRO"},
               "by_prefix": {"51": "BOTTOM"}, "default": "DABAN"}
        changes = msf.msf_set_sid_rules(new)
        self.assertEqual(msf._ctx.owner.get("512890.XSHG"), "MACRO",
                         "覆盖规则后未按新规则重判 → 僵尸仓照旧")
        self.assertIn(("512890.XSHG", "BOTTOM", "MACRO"), changes,
                      "改判结果应被报告，便于日志留痕")
        self.assertEqual(msf.msf_holdings("BOTTOM"), [],
                         "旧腿的持有列表应被清空")
        self.assertEqual(msf.msf_holdings("MACRO"), ["512890.XSHG"])
        # 落盘：下一次重启直接按新规则
        spec = msf._spec_from_state()
        self.assertEqual(spec["config"]["sid_rules"]["by_code"], {"512890.XSHG": "MACRO"})


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestAuditOwner(unittest.TestCase):
    """msf_audit_owner：by_code 点名的标的，重建后归属必须与规则一致。

    背景 2026-11-05：宏观腿与抄底腿标的都是 ETF、前缀完全重叠，重启后若按
    by_prefix 判会把宏观持仓判给抄底腿，三条腿全停且日志无报错（静默卡死三天）。
    """

    def setUp(self):
        self.ctx = FakeContext(100000)
        _patch_order(self.ctx)
        msf._ctx.reset_config()

    def _init_with_rules(self, rules):
        msf.msf_init(
            self.ctx,
            register=[{"sid": "MACRO", "ratio": 1.0, "priority": 0},
                       {"sid": "DABAN", "ratio": 1.0, "priority": 1},
                       {"sid": "BOTTOM", "ratio": 1.0, "priority": 2}],
            allow_shared=False,
            default_rebuild_sid="DABAN",
            sid_rules=rules,
        )

    def test_rule_hit_exact_code_is_consistent(self):
        """by_code 点名后，买入的标的归属与规则一致 → ok=True。"""
        self._init_with_rules({
            "by_code": {"512890.XSHG": "MACRO"},
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        })
        msf.msf_buy("512890.XSHG", 30000, "MACRO")
        r = msf.msf_audit_owner()
        self.assertTrue(r["ok"])
        self.assertEqual(r["checked"], 1)
        self.assertEqual(r["wrong"], [])

    def test_wrong_owner_detected(self):
        """归属被前缀规则误判到别的腿 → ok=False，并列出 (代码, 应为, 实为)。"""
        # 先只配前缀规则（模拟 g 里遗留的旧规则），建出错误归属
        self._init_with_rules({
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        })
        msf.msf_buy("512890.XSHG", 30000, "BOTTOM")
        # 再覆盖成正确规则（含 by_code），但**不重建**归属，模拟「改了源码没生效」
        msf.msf_set_sid_rules({
            "by_code": {"512890.XSHG": "MACRO"},
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        }, rebuild=False)
        r = msf.msf_audit_owner()
        self.assertFalse(r["ok"])
        self.assertEqual(r["checked"], 1)
        self.assertEqual(len(r["wrong"]), 1)
        sec, expected, actual = r["wrong"][0]
        self.assertEqual(sec, "512890.XSHG")
        self.assertEqual(expected, "MACRO")
        self.assertEqual(actual, "BOTTOM")

    def test_rebuild_after_set_rules_fixes_owner(self):
        """调 msf_set_sid_rules(rebuild=True) 后归属被纠正，自检回到 ok。"""
        self._init_with_rules({
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        })
        msf.msf_buy("512890.XSHG", 30000, "BOTTOM")
        msf.msf_set_sid_rules({
            "by_code": {"512890.XSHG": "MACRO"},
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        }, rebuild=True)
        r = msf.msf_audit_owner()
        self.assertTrue(r["ok"], r)
        self.assertEqual(msf.msf_owner("512890.XSHG"), "MACRO")

    def test_missing_codes_reported_but_not_error(self):
        """by_code 配了但没持仓 → 记在 missing，不算错。"""
        self._init_with_rules({
            "by_code": {"512890.XSHG": "MACRO", "518880.XSHG": "MACRO"},
            "by_prefix": {"51": "BOTTOM"},
            "default": "DABAN",
        })
        msf.msf_buy("512890.XSHG", 30000, "MACRO")
        r = msf.msf_audit_owner()
        self.assertTrue(r["ok"])
        missing_codes = [c for c, _ in r["missing"]]
        self.assertIn("518880", missing_codes)

    def test_no_rules_returns_ok(self):
        """没配 by_code → 无从断言，直接 ok（不误报）。"""
        self._init_with_rules({"by_prefix": {"51": "BOTTOM"}, "default": "DABAN"})
        msf.msf_buy("512890.XSHG", 30000, "BOTTOM")
        r = msf.msf_audit_owner()
        self.assertTrue(r["ok"])
        self.assertEqual(r["checked"], 0)


class TestReservePrimitives(unittest.TestCase):
    """msf_reserve / msf_reserved / msf_clear_reserve / msf_holds。

    语义：一条腿「有持仓」与「有待执行信号」在互斥门控上等价，
    所以必须由容器统一表达，否则每个策略各写一遍、漏一处就资金错配。
    """

    def setUp(self):
        self.ctx = FakeContext(100000)
        _patch_order(self.ctx)
        msf._ctx.reset_config()
        msf.msf_init(
            self.ctx,
            register=[{"sid": "MACRO", "ratio": 1.0, "priority": 0},
                       {"sid": "DABAN", "ratio": 1.0, "priority": 1},
                       {"sid": "BOTTOM", "ratio": 1.0, "priority": 2}],
            allow_shared=False,
        )

    def test_reserve_roundtrip(self):
        msf.msf_reserve("DABAN", ["600000.XSHG"], day="20261104")
        self.assertEqual(msf.msf_reserved("DABAN", day="20261104"), ["600000.XSHG"])

    def test_reserve_day_scoped(self):
        """带日期的信号只在当天命中，隔日视为过期。"""
        msf.msf_reserve("DABAN", ["600000.XSHG"], day="20261104")
        self.assertIsNone(msf.msf_reserved("DABAN", day="20261105"))
        # 不带 day 查则不看日期，返回原值
        self.assertEqual(msf.msf_reserved("DABAN"), ["600000.XSHG"])

    def test_clear_reserve(self):
        msf.msf_reserve("DABAN", ["600000.XSHG"], day="20261104")
        msf.msf_clear_reserve("DABAN")
        self.assertIsNone(msf.msf_reserved("DABAN"))

    def test_holds_covers_holding_and_reserve(self):
        """msf_holds = 有持仓 OR 有待信号 —— 门控唯一判据。"""
        self.assertFalse(msf.msf_holds("BOTTOM"))
        msf.msf_reserve("BOTTOM", "512890.XSHG", day="20261104")
        self.assertTrue(msf.msf_holds("BOTTOM", day="20261104"),
                        '有待执行信号必须算「占用」，否则低优先级腿会抢资金')
        self.assertFalse(msf.msf_holds("BOTTOM", day="20261105"),
                         '信号过期后不应再算占用')
        msf.msf_clear_reserve("BOTTOM")
        self.assertFalse(msf.msf_holds("BOTTOM"))

    def test_holds_true_when_position_exists(self):
        msf.msf_buy("512890.XSHG", 30000, "BOTTOM")
        self.assertTrue(msf.msf_holds("BOTTOM"))

    def test_next_free_sid_prefers_low_priority(self):
        """没有任何腿占用时，返回优先级最低的腿（宏观）。"""
        self.assertEqual(msf.msf_next_free_sid(), "MACRO")
        msf.msf_reserve("MACRO", "518880.XSHG", day="20261104")
        self.assertEqual(msf.msf_next_free_sid(day="20261104"), "DABAN")

    def test_reserve_survives_reload(self):
        """信号随 spec 持久化，重启（_ctx 清空 + rebind）后仍在。"""
        msf.msf_reserve("DABAN", ["600000.XSHG"], day="20261104")
        saved = dict(msf._ctx.reserves)
        msf._ctx.reset_config()
        self.assertTrue(msf.msf_rebind(self.ctx))
        self.assertEqual(msf.msf_reserved("DABAN", day="20261104"), ["600000.XSHG"],
                         '重启后待执行信号丢失 → 09:30 让位当天失效')


class TestSecTradableNow(unittest.TestCase):
    """msf_sec_tradable_now：未复牌标的不能发单。

    无平台函数注入时一律判 True（本地测试/回测引擎缺 API 时不能冻住策略）。
    """

    def setUp(self):
        self.ctx = FakeContext(100000)
        msf._ctx.reset_config()

    def test_returns_true_without_platform_api(self):
        self.assertTrue(msf.msf_sec_tradable_now("513100.XSHG", context=self.ctx),
                        '取不到 get_current_data/attribute_history 时应判 True，不冻住策略')

    def test_returns_true_without_context(self):
        msf._ctx.context = None
        self.assertTrue(msf.msf_sec_tradable_now("513100.XSHG"))


class TestAskAndPreempt(unittest.TestCase):
    """msf_ask 统一查询 + msf_buy 内建抢占（v0.4.0）。

    子策略只问一次容器（``msf_ask``）就知道该不该跑、手里有什么；「谁给谁让路」
    由 ``msf_buy`` 自己做，策略侧不再手写抢占。
    """

    def setUp(self):
        import datetime
        self.ctx = FakeContext(100000)
        self.ctx.current_dt = datetime.datetime(2026, 1, 6, 10, 0)
        msf._ctx.reset_config()
        msf._SPEC_FALLBACK.clear()
        _patch_order(self.ctx)
        msf.msf_init(self.ctx, register=[
            {"sid": "MACRO", "priority": 0},
            {"sid": "DABAN", "priority": 1},
            {"sid": "MOMENTUM", "priority": 1},
            {"sid": "BOTTOM", "priority": 2},
        ], parallel_groups=[1])

    def test_holdings_view_follows_parallel_group(self):
        """并行组用账本、非并行组用真实持仓 —— 由框架按 parallel_groups 推导。"""
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        st = msf.msf_ask("DABAN")
        self.assertTrue(st["phantom_mode"], "同级并行组应按账本口径")
        self.assertEqual(st["holdings"], ["600000.XSHG"])
        self.assertFalse(msf.msf_ask("MACRO")["phantom_mode"],
                         "不在并行组的腿必须按真实持仓，账本只是信号视图")

    def test_same_priority_group_runs_in_parallel(self):
        # 占用身份在**成交**时登记（2026-12-04 起 msf_can_open 只看占用腿）：
        # 只有账本记录（委托没成交）不占真实资金，不该挡住低优先级腿。
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        self.assertTrue(msf.msf_ask("MACRO")["run"], "纯账本记录不占用资金，低优先级可进场")
        msf.msf_buy("600000.XSHG", 30000, "DABAN")
        self.assertTrue(msf.msf_ask("MOMENTUM")["run"], "并行组内互不挡住")
        self.assertFalse(msf.msf_ask("MACRO")["run"], "低优先级必须被更高优先级挡住")
        self.assertIn("600000.XSHG", msf.msf_vbook_codes("DABAN"), "账本口径的腿买入即记账")

    def test_buy_preempts_lower_priority_and_detains_today(self):
        msf.msf_buy("510300.XSHG", 50000, "MACRO")
        self.assertTrue(msf.msf_holdings("MACRO") or msf.msf_owner("510300.XSHG"))
        msf.msf_preempt("DABAN", reason="高优先级让位")
        msf.msf_buy("600000.XSHG", 30000, "DABAN")
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        self.assertFalse(msf.msf_holdings("MACRO"), "抢占后低优先级持仓必须清空")
        st = msf.msf_ask("MACRO")
        self.assertFalse(st["run"])
        self.assertIn("抢占", st["reason"])
        self.assertEqual(st["detained"]["by"], "DABAN")
        # 跨日自动失效（不写清理任务，比日期）
        self.assertIsNone(msf.msf_ask("MACRO", day="20260107")["detained"],
                          "隔天还生效的话，被抢的腿会永久停摆")

    def test_does_not_preempt_same_priority(self):
        msf.msf_buy("159915.XSHE", 20000, "MOMENTUM")
        msf.msf_vbook_add("MOMENTUM", "159915.XSHE", "20260106", 10.0)
        msf.msf_buy("600000.XSHG", 20000, "DABAN")
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        self.assertIn("159915.XSHE", msf.msf_vbook_codes("MOMENTUM"),
                      "同级不抢：清同级等于推翻并行设计")

    def test_bottom_preempts_both_lower_legs(self):
        msf.msf_buy("600000.XSHG", 20000, "DABAN")
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        msf.msf_buy("159915.XSHE", 20000, "MOMENTUM")
        msf.msf_vbook_add("MOMENTUM", "159915.XSHE", "20260106", 10.0)
        msf.msf_preempt("BOTTOM", reason="抄底腾空全场")
        msf.msf_buy("510500.XSHG", 30000, "BOTTOM")
        msf.msf_vbook_add("BOTTOM", "510500.XSHG", "20260106", 5.0)
        self.assertEqual(msf.msf_vbook_codes("DABAN"), [])
        self.assertEqual(msf.msf_vbook_codes("MOMENTUM"), [])
        self.assertFalse(msf.msf_ask("DABAN")["run"])

    def test_must_close_when_blocked_with_position(self):
        msf.msf_buy("510300.XSHG", 50000, "MACRO")
        msf.msf_buy("600000.XSHG", 10000, "DABAN")
        msf.msf_vbook_add("DABAN", "600000.XSHG", "20260106", 10.0)
        st = msf.msf_ask("MACRO")
        self.assertFalse(st["run"])
        self.assertTrue(st["must_close"] or not st["real_holdings"],
                        "被挡且还有仓时 must_close 必须为真，策略才知道要清")
