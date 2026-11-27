"""state - 登录状态/UID 等持久化缓存的读写工具。

state 文件位于 ~/.jqcli/.jqcli_state.json，与登录态缓存共用。
schema 扩展示例：

    {
        "last_login_check": 1719456000,
        "username": "13800001111",
        "research_uids": {
            "13800001111": "10000000002",
            "13800002222": "10000000000"
        }
    }
"""

import json
import os
from typing import Any

STATE_FILE = os.path.join(os.path.expanduser("~/.jqcli"), ".jqcli_state.json")


def read_state() -> dict[str, Any]:
    """读取 state 文件，文件不存在或解析失败返回空 dict。

    返回的 dict 可直接 setdefault 写入新字段，旧文件无该字段时自动补充。
    """
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except (ValueError, IOError):
        pass
    return {}


def write_state(state: dict[str, Any]) -> None:
    """全量写入 state 文件。调用方需自行捕获 IOError。"""
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
