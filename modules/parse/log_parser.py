"""
本地日志文件解析器 — 按父项目策略目录 skill 的 references/code-format.md 规范提取数据

支持的行格式:
  [交易] 日期=YYYY-MM-DD 时间=HH:MM 方向={买入|卖出|止损|重试} 代码=... 价格=... 数量=... 收益率=... 持仓天数=... 原因=...
  [盘后] 日期=YYYY-MM-DD 持仓数=N 总资产=... 现金=... 当日收益=...
    代码: 成本=... 现价=... 浮盈=... 持仓=N天      ← 紧跟段头 N 行(2 空格缩进)

实际聚宽日志行会有时间戳前缀:`[2026-06-05 15:30:00] [INFO] [交易] ...`,
正则用 re.search,允许锚定在行中任意位置。
"""

import math
import re
from typing import Any

# 交易事件: 9 字段固定
_TRADE_RE = re.compile(
    r"\[交易\] 日期=(\S+) 时间=(\S+) 方向=(\S+) "
    r"代码=(\S+) 价格=(\S+) 数量=(\S+) "
    r"收益率=(\S+) 持仓天数=(\S+) 原因=(.+)"
)

# 盘后段头: 5 字段
_HEADER_RE = re.compile(
    r"\[盘后\] 日期=(\S+) 持仓数=(\d+(?:\.\d+)?) "
    r"总资产=(\S+) 现金=(\S+) 当日收益=(\S+)"
)

# 每只持仓: 5 字段(段头后紧跟 N 行,2 空格缩进)
_HOLD_RE = re.compile(
    r"  (\S+): 成本=(\S+) 现价=(\S+) 浮盈=(\S+) 持仓=(\S+)天"
)


def _to_float(s: str) -> float:
    """解析数字字段。失败抛 ValueError。"""
    return float(s)


def _to_int(s: str) -> int:
    """解析整数字段。

    兼容策略把整数写成浮点文本的历史日志（如 数量=11000.0、持仓数=1.0）：
    整数直接转换；浮点文本取整（有限值），其余非法值照常抛 ValueError。
    """
    s = s.strip()
    try:
        return int(s)
    except ValueError:
        f = float(s)
        if not math.isfinite(f):
            raise ValueError(f"非法整数字段: {s!r}")
        return int(f)


def _build_trade(m: re.Match) -> dict[str, Any]:
    g = m.groups()
    return {
        "date": g[0],
        "time": g[1],
        "direction": g[2],
        "code": g[3],
        "price": _to_float(g[4]),
        "quantity": _to_int(g[5]),
        "return_rate": g[6],
        "hold_days": _to_int(g[7]),
        "reason": g[8],
    }


def _build_position(m: re.Match) -> dict[str, Any]:
    g = m.groups()
    return {
        "code": g[0],
        "cost": _to_float(g[1]),
        "price": _to_float(g[2]),
        "pnl": g[3],
        "hold_days": _to_int(g[4]),
    }


def parse_trades(path: str) -> list[dict[str, Any]]:
    """从日志文件中提取所有 [交易] 行,返回 list[dict]。

    不规范的行自动跳过;全部行不规范时返回空列表(不报错)。
    """
    trades: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = _TRADE_RE.search(line)
            if m:
                trades.append(_build_trade(m))
    return trades


def parse_holdings(path: str) -> list[dict[str, Any]]:
    """从日志文件中提取所有 [盘后] 段,返回 list[DailySnapshot]。

    每个 snapshot 含段头字段 + `holdings` 子列表(持仓日非空,空仓日空列表)。
    不规范的行自动跳过。
    """
    snapshots: list[dict[str, Any]] = []
    pending_count: int | None = None  # 当前段头期望的持仓行数
    with open(path, encoding="utf-8") as f:
        for line in f:
            hm = _HEADER_RE.search(line)
            if hm:
                g = hm.groups()
                pending_count = _to_int(g[1])
                snapshots.append({
                    "date": g[0],
                    "positions_count": pending_count,
                    "total_value": _to_float(g[2]),
                    "cash": _to_float(g[3]),
                    "daily_return": g[4],
                    "holdings": [],
                })
                continue
            if pending_count is not None:
                pm = _HOLD_RE.search(line)
                if pm:
                    snapshots[-1]["holdings"].append(_build_position(pm))
                    if len(snapshots[-1]["holdings"]) >= pending_count:
                        pending_count = None
    return snapshots


def parse_all(path: str) -> dict[str, Any]:
    """一次性提取所有交易和持仓,返回 {"trades": [...], "holdings": [...]}。"""
    return {
        "trades": parse_trades(path),
        "holdings": parse_holdings(path),
    }
