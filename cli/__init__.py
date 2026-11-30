"""
jqcli CLI 模块

人类调试用命令行工具，底层调用 api.JQClient。
"""

__all__ = ["main"]


def __getattr__(name: str):
    """延迟导入 main。

    包初始化阶段不能 import cli.__main__：`python -m cli` 时 runpy 会把该模块
    预先放进 sys.modules，随后再执行就触发
    "found in sys.modules after import of package 'cli'" 的 RuntimeWarning。
    用模块级 __getattr__（PEP 562）让 `from cli import main` 仍然可用。
    """
    if name == "main":
        from cli.__main__ import main

        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
