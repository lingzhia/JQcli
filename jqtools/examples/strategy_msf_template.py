# -*- coding: utf-8 -*-
"""
聚宽策略侧示例：jqtool + jqmsf（多策略容器）。

上传研究环境：
  - jqtool.py   ← jqtools/jqtool.py
  - jqtrade.py  ← jqtools/jqtrade_qmt.py 或 jqtrade_mini.py（要下单才传）
  - jqmsf.py    ← jqtools/jqtool_msf.py

本文件仅作接入模板，子策略信号请换成你的逻辑。
"""
from jqtool import *   # noqa: F403  日志/QMT（回测约定）
from jqmsf import *    # noqa: F403  多策略资金容器


def initialize(context):
    set_benchmark("000300.XSHG")
    set_option("avoid_future_data", True)
    set_option("use_real_price", True)

    # jqtool：生产开 live，回测默认 off
    try:
        enable_trade_mode("live")
    except Exception:
        pass

    # jqmsf：注册子策略 sid / 名义比例 / 优先级
    msf_init(
        context,
        strategies=[
            ("S1", 0.5, 2),  # 高优先级：如抄底/稀缺信号
            ("S2", 0.5, 1),  # 低优先级：如日常轮动
        ],
        min_open_grant=5000,
        allow_shared=False,
        max_total_exposure_ratio=1.0,
    )
    msf_router_init("rot", {"rot": 1, "bottom": 2})

    run_daily(job_morning, "09:00")
    run_daily(job_s1, "09:35")
    run_daily(job_s2, "13:30")
    run_daily(job_record, "15:01")


def process_initialize(context):
    # 模拟盘每日/每次 reload 必做
    try:
        enable_trade_mode("live")
    except Exception:
        pass
    msf_rebind(context)


def job_morning(context):
    msf_rebind(context)
    log.info(f"[MSF] idle={msf_idle():.2f} snapshot={msf_snapshot()['_container']}")


def job_s1(context):
    """示例：S1 高优先级信号 → 可抢占。"""
    msf_rebind(context)
    if msf_router_mode() == "bottom":
        return
    # TODO: 换成真实抄底信号
    signal = False
    if signal:
        msf_router_request("bottom")
        # 业务上通常先清 S2，再买 S1
        snap = msf_snapshot()
        for sec in list(snap.get("S2", {}).get("holdings") or []):
            msf_close(sec)
        msf_buy("518880.XSHG", context.portfolio.total_value * 0.95, "S1")


def job_s2(context):
    """示例：S2 日常轮动，仅在 rot 模式工作。"""
    msf_rebind(context)
    if msf_router_mode() != "rot":
        return
    # TODO: 换成真实动量/轮动信号
    target = "513100.XSHG"
    value = context.portfolio.total_value * 0.4
    msf_buy(target, value, "S2")


def job_record(context):
    msf_record(context)
