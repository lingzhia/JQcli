"""结果目录命名：backtest_<策略名>_<YYYYMMDD_HHMMSS>_<起>_<止>_<资金>。

与 LingRun 的 result_ling 目录名同构，策略名取策略目录名（不带 jq_/lq_ 前缀）。
历史背景：旧目录名只有 `backtest_<时间>_<起>_<止>_<资金>`，不带策略名，多个策略
落在同一 result_jq 下时无法从目录名分辨归属。
"""
import os
import re
import sys
import tempfile
from datetime import datetime
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient


def make_client():
    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    return client


def test_result_dir_name_matches_spec():
    client = make_client()
    with tempfile.TemporaryDirectory() as tmp:
        strategy_dir = os.path.join(tmp, "ling_multi_strategies")
        os.makedirs(strategy_dir)
        name = client._result_dir_name(
            strategy_dir,
            "backtest_20261216_1502_2021-01-01_2026-11-30_100000.log",
            started_at=datetime(2026, 12, 16, 15, 2, 7),
        )
    assert name == (
        "backtest_ling_multi_strategies_20261216_150207_20210101_20261130_100000"
    )
    assert re.fullmatch(r"backtest_.+_\d{8}_\d{6}_\d{8}_\d{8}_\d+", name)


def test_result_dir_name_ignores_type_prefix():
    client = make_client()
    with tempfile.TemporaryDirectory() as tmp:
        strategy_dir = os.path.join(tmp, "wufu")
        os.makedirs(strategy_dir)
        name = client._result_dir_name(
            strategy_dir,
            "backtest_20261215_0900_2025-01-01_2025-06-30_100000.log",
            started_at=datetime(2026, 12, 15, 9, 0, 0),
        )
    assert name.startswith("backtest_wufu_")


def test_result_dir_name_falls_back_without_dates():
    client = make_client()
    with tempfile.TemporaryDirectory() as tmp:
        name = client._result_dir_name(
            tmp, "odd-name.log", started_at=datetime(2026, 12, 15, 9, 0, 0)
        )
    assert name == "backtest_" + os.path.basename(tmp) + "_20261215_090000"
