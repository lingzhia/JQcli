"""
jqcli CLI 模块

人类调试用命令行工具，底层调用 api.JQClient。
"""

# 只有在作为库导入时才暴露 main，避免 -m 方式的模块加载警告
if __name__ != "__main__":
    from cli.__main__ import main
    __all__ = ["main"]
else:
    __all__ = []