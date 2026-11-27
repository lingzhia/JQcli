"""poll_backtest 轮询看门狗单元测试

需求：只要轮询还能拿到合法状态（排队/运行/完成/失败）就一直等，不按墙钟超时；
只有轮询本身连续失败超过 poll_fail_grace 秒才判"连接中断"退出。

用假时钟（Clock）驱动 time.time / time.sleep，让测试瞬时且确定。
"""

import os
import sys
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.http_transport import HttpTransport
from transport.backtest import (
    get_backtest_result as http_get_backtest_result,
    get_backtest_runtime_info as http_get_backtest_runtime_info,
)
from transport.errors import NetworkError


class Clock:
    """假时钟：time() 读当前值，sleep(s) 推进当前值。"""

    def __init__(self, start=1000.0):
        self.t = start

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make_transport():
    return HttpTransport(http_client=MagicMock(), log=MagicMock())


def test_running_forever_then_complete_never_times_out():
    """连续 500 次"运行中"（模拟极慢回测）后完成 → 返回 None，绝不因墙钟超时。"""
    t = make_transport()
    seq = iter([{"data": {"state": "1"}}] * 500 + [{"data": {"state": "2"}}])

    def fake_request(func, *a, **k):
        if func is http_get_backtest_runtime_info:
            return {"data": {"untilNowSec": "1min"}}
        return next(seq)

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0)  # max_wait<=0 表示不限墙钟
    assert err is None
    # 假时钟已推进远超旧的 900s 上限，仍未超时
    assert clock.t - 1000.0 > 900


def test_persistent_poll_failure_returns_connection_lost():
    """轮询持续抛异常 → 过 poll_fail_grace 后判连接中断（而非"回测超时"）。"""
    t = make_transport()

    def fake_request(func, *a, **k):
        raise NetworkError("boom")

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0, poll_fail_grace=120)
    assert err is not None
    assert "中断" in err
    assert "超时" not in err  # 不再报"回测超时"


def test_intermittent_failure_recovers():
    """间歇失败后恢复 → 继续等到完成，返回 None。"""
    t = make_transport()
    calls = {"n": 0}

    def fake_request(func, *a, **k):
        if func is http_get_backtest_runtime_info:
            return {"data": {}}
        calls["n"] += 1
        if calls["n"] <= 3:
            raise NetworkError("temp")
        if calls["n"] < 8:
            return {"data": {"state": "1"}}
        return {"data": {"state": "2"}}

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0, poll_fail_grace=120)
    assert err is None


def test_optional_hard_cap_still_works():
    """显式设置 max_wait>0 时仍作为墙钟安全阀生效（一直"运行中"会超时）。"""
    t = make_transport()

    def fake_request(func, *a, **k):
        if func is http_get_backtest_runtime_info:
            return {"data": {}}
        return {"data": {"state": "1"}}  # 永远运行中

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=30)
    assert err is not None
    assert "超时" in err


def test_state_failed_returns_error():
    """state=3（失败）→ 返回错误日志。"""
    t = make_transport()

    def fake_request(func, *a, **k):
        if "logs" in getattr(func, "__name__", ""):
            return {"logs": ["boom line"]}
        return {"data": {"state": "3"}}

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0)
    assert err is not None
    assert "失败" in err


def test_state_cancelled_returns_cancelled():
    """state=4（用户在平台主动取消）→ 返回"已取消"文案，不当失败处理。"""
    t = make_transport()

    def fake_request(func, *a, **k):
        return {"data": {"state": "4"}}

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0)
    assert err is not None
    assert "已取消" in err
    assert "失败" not in err   # 不应是失败
    assert "中断" not in err   # 不应是连接中断
    assert "超时" not in err   # 不应是超时


def test_state_none_transient_recovers():
    """state=None（瞬态未知，如平台临时缺字段）→ 不退出，继续轮询到完成。"""
    t = make_transport()
    seq = iter(
        [{"data": {"state": None}}] * 5   # 5 次 None
        + [{"data": {"state": "1"}}, {"data": {"state": "2"}}]  # 恢复后完成
    )

    def fake_request(func, *a, **k):
        if func is http_get_backtest_runtime_info:
            return {"data": {}}
        return next(seq)

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0)
    assert err is None  # 不应报错，最终完成


def test_state_none_10_consecutive_returns_error():
    """state=None 连续 10 次 → 报错退出（避免无限重试）。"""
    t = make_transport()

    def fake_request(func, *a, **k):
        if func is http_get_backtest_runtime_info:
            return {"data": {}}
        return {"data": {"state": None}}  # 永远 None

    t._request = fake_request
    clock = Clock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        err = t.poll_backtest("bt", max_wait=0)
    assert err is not None
    assert "未知 state" in err  # 报错文案
    assert "10" in err          # 提到 10 次阈值


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
    print("ALL PASS")
