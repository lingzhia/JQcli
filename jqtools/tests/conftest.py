"""让 jqtools 的单元测试在仓库根下直接跑。

这些测试原本在 LingJQcli 的 tests/ 下,靠 `from jqtools import jqtool` 导入
被测试模块。jqtools 目录搬过几次(LingJQcli -> LingStrategies -> jqcli),
这里把仓库根塞进 sys.path,测试文件本身不需要改导入语句。
"""
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import pytest


@pytest.fixture(autouse=True)
def _restore_jqtool_module_globals():
    """测试里「挂桥」会就地改写 jqtool 的模块级名字。

    `jqtool._inject_trade_api(桥)` 把桥的 `enable_trade_mode` 写进 globals、
    把桥 __all__ 的名字注入模块,这个动作没有回滚路径。一旦某个用例调了它,
    后续用例调到的就都是桥版本,出现「单跑通过、全量失败」的顺序依赖。
    这里在每个用例前后快照并恢复被改动的已有名字(不删测试新引入的名字)。
    """
    import jqtools.jqtool as jqtool_module

    snapshot = dict(jqtool_module.__dict__)
    yield
    for name, value in snapshot.items():
        if jqtool_module.__dict__.get(name) is not value:
            jqtool_module.__dict__[name] = value
