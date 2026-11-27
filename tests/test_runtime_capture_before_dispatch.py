"""验证 JQClient.run_backtest 的 runtime (YYYYMMDD_HHMM) 必须在 dispatch 之前捕获。

Bug 历史:
  旧实现 line 1670 有 `from datetime import datetime` 局部重导入 + 紧跟
  `runtime = datetime.now().strftime('%Y%m%d_%H%M')`,写在
  `_dispatch_run_backtest()` 返回之后。_dispatch_run_backtest 是同步阻塞到
  回测完成的,所以 runtime 抓到的是"完成时间",而非"启动时间"。
  jqtool 的 _generate_log_name 在策略 initialize(context) 第一次 log.info()
  时调用,对应"启动时间"。回测 > 1 分钟时两侧 minute 不同 → find_backtest_log
  严格语义返回 None。

修复方向:
  - 把 runtime = datetime.now().strftime('%Y%m%d_%H%M') 移到 dispatch 之前
  - 删除冗余的 `from datetime import datetime` 局部重导入(line 1670,
    模块顶部 line 16 已经导入过)
"""
import sys
import os
import tempfile
from unittest.mock import MagicMock
from datetime import datetime as real_datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import api.client as client_mod
from api.client import JQClient


def make_client():
    """构造一个不连网络的 JQClient."""
    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._mode = "browser"
    client._browser_transport = MagicMock()
    client._http_transport = MagicMock()
    client._dispatch_run_backtest = MagicMock(
        return_value=("bt_test_123", {"basic": {}, "timestamps": {}}, {"basic": {}, "timestamps": {}}, None)
    )
    client._validate_backtest_params = MagicMock(return_value=[])
    client._validate_strategy_file = MagicMock(return_value=[])
    client._find_backtest_log = MagicMock(return_value=(None, None))
    client._post_backtest_process = MagicMock(return_value=MagicMock())
    client._write_backtest_record = MagicMock()
    return client


def test_runtime_capture_happens_before_dispatch():
    """捕获的 runtime 必须等于 dispatch 之前的 datetime.now(),不能等于之后。

    实现思路:
      替换 api.client 模块命名空间里的 datetime 这个名字,让 datetime.now()
      第 1 次返回"启动时间 14:00"、之后返回"完成时间 14:10"。
      看 run_backtest 把哪个值传给了 _find_backtest_log。

      当前代码 (有 `from datetime import datetime` 局部重导入):
        局部 datetime 绑定到原始 datetime.datetime 类,模块级 monkey-patch
        被局部重导入遮蔽 → datetime.now() 永远是真实当前时间 → 测试 fail
      修复后 (删除局部重导入,改为在 dispatch 前抓):
        datetime.now() 走 monkey-patch → 第 1 次返 14:00 → 测试 pass

    这种"通过局部 import 遮蔽模块级 import"的模式正好是 bug 的根源 —— 测试
    顺带把"run_backtest 不能再有局部 `from datetime import datetime`"这个
    约束固化下来了。
    """
    client = make_client()

    captured_runtime = []
    def fake_find(*args, **kwargs):
        captured_runtime.append(kwargs.get('runtime'))
        return None, None
    client._find_backtest_log = fake_find

    # 在 api.client 模块级 datetime 这个名字上做替换。
    # 当前代码下,run_backtest 内部有 `from datetime import datetime`,
    # 会创建一个新的局部 datetime 绑定指向原始 datetime.datetime 类,
    # monkey-patch 失效。修复后 run_backtest 直接用模块级 datetime,
    # monkey-patch 生效。
    call_count = [0]
    class MockDatetime:
        @staticmethod
        def now():
            call_count[0] += 1
            if call_count[0] == 1:
                return real_datetime(2026, 7, 14, 14, 0, 0)
            return real_datetime(2026, 7, 14, 14, 10, 0)

    original_datetime = client_mod.datetime
    client_mod.datetime = MockDatetime
    try:
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as f:
            f.write("# stub\n")
            tmp = f.name
        try:
            client.run_backtest(file_path=tmp)
        finally:
            os.unlink(tmp)
    finally:
        client_mod.datetime = original_datetime

    assert len(captured_runtime) == 1, (
        f"expected 1 find call, got {len(captured_runtime)}"
    )
    runtime = captured_runtime[0]
    assert runtime == "20260714_1400", (
        f"runtime 应等于 dispatch 之前的时间 20260714_1400,实际拿到 {runtime!r}。\n"
        f"- 拿到 20260714_1410 或类似:runtime 是在 _dispatch_run_backtest "
        f"返回之后才抓的(要修的 bug)。\n"
        f"- 拿到真实当前时间 (如 20260714_2322):run_backtest 内部用了 "
        f"`from datetime import datetime` 局部重导入,绕过了模块级 monkey-patch "
        f"(要顺手清掉的坏味道)。"
    )


if __name__ == "__main__":
    test_runtime_capture_happens_before_dispatch()
    print("[OK] runtime 在 dispatch 之前捕获（与 jqtool 命名同 minute）")