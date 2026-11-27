"""验证 jqtool 能从 initialize(context) 调用栈自动找到 context。"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


def test_find_context_from_initialize_caller_frame():
    expected = SimpleNamespace(run_params=SimpleNamespace(type="full_backtest"))

    def setup_like_call():
        return jqtool._find_context_from_stack()

    def initialize(context):
        return setup_like_call()

    assert initialize(expected) is expected
