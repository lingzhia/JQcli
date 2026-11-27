"""回测历史 SQLite 数据库管理"""

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from .models import BacktestRecord

_DB_PATH: Optional[str] = None


def get_db_path() -> str:
    """获取数据库路径"""
    global _DB_PATH
    if _DB_PATH:
        return _DB_PATH
    return os.path.expanduser("~/.jqcli/backtest_history.db")


def set_db_path(path: str) -> None:
    """设置数据库路径"""
    global _DB_PATH
    _DB_PATH = path


def _get_connection() -> sqlite3.Connection:
    """获取数据库连接"""
    db_path = get_db_path()
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_record(row: sqlite3.Row) -> BacktestRecord:
    """将数据库行转换为 BacktestRecord"""
    return BacktestRecord(
        id=row["id"],
        strategy_name=row["strategy_name"],
        local_file_path=row["local_file_path"],
        backtest_id=row["backtest_id"],
        start_time=datetime.fromisoformat(row["start_time"]) if row["start_time"] else None,
        end_time=datetime.fromisoformat(row["end_time"]) if row["end_time"] else None,
        capital=row["capital"],
        frequency=row["frequency"],
        status=row["status"],
        total_return=row["total_return"],
        annualized_return=row["annualized_return"],
        excess_return=row["excess_return"],
        benchmark_return=row["benchmark_return"],
        alpha=row["alpha"],
        beta=row["beta"],
        sharpe_ratio=row["sharpe_ratio"],
        sortino_ratio=row["sortino_ratio"],
        volatility=row["volatility"],
        max_drawdown=row["max_drawdown"],
        win_rate=row["win_rate"],
        result_dir=row["result_dir"],
        log_path=row["log_path"],
        created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
    )


def init_db() -> None:
    """初始化数据库"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS backtest_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_name TEXT NOT NULL,
                local_file_path TEXT NOT NULL,
                backtest_id TEXT UNIQUE NOT NULL,
                start_time TEXT,
                end_time TEXT,
                capital REAL DEFAULT 0.0,
                frequency TEXT DEFAULT '',
                status TEXT DEFAULT '',
                total_return REAL DEFAULT 0.0,
                annualized_return REAL DEFAULT 0.0,
                excess_return REAL DEFAULT 0.0,
                benchmark_return REAL DEFAULT 0.0,
                alpha REAL DEFAULT 0.0,
                beta REAL DEFAULT 0.0,
                sharpe_ratio REAL DEFAULT 0.0,
                sortino_ratio REAL DEFAULT 0.0,
                volatility REAL DEFAULT 0.0,
                max_drawdown REAL DEFAULT 0.0,
                win_rate REAL DEFAULT 0.0,
                result_dir TEXT DEFAULT '',
                log_path TEXT DEFAULT '',
                created_at TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_strategy_name ON backtest_records(strategy_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_created_at ON backtest_records(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_status ON backtest_records(status)")
        conn.commit()
    finally:
        conn.close()


def _normalize_datetime(value) -> Optional[datetime]:
    """将 datetime 或 ISO 字符串转换为 datetime 对象"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    return None


def add_record(record: BacktestRecord) -> int:
    """添加回测记录，返回新记录ID"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        start_time = _normalize_datetime(record.start_time)
        end_time = _normalize_datetime(record.end_time)
        created_at = _normalize_datetime(record.created_at) or datetime.now()
        cursor.execute("""
            INSERT OR REPLACE INTO backtest_records (
                strategy_name, local_file_path, backtest_id, start_time, end_time,
                capital, frequency, status, total_return, annualized_return,
                excess_return, benchmark_return, alpha, beta, sharpe_ratio,
                sortino_ratio, volatility, max_drawdown, win_rate, result_dir,
                log_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            record.strategy_name,
            record.local_file_path,
            record.backtest_id,
            start_time.isoformat() if start_time else None,
            end_time.isoformat() if end_time else None,
            record.capital,
            record.frequency,
            record.status,
            record.total_return,
            record.annualized_return,
            record.excess_return,
            record.benchmark_return,
            record.alpha,
            record.beta,
            record.sharpe_ratio,
            record.sortino_ratio,
            record.volatility,
            record.max_drawdown,
            record.win_rate,
            record.result_dir,
            record.log_path,
            created_at.isoformat() if created_at else datetime.now().isoformat(),
        ))
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def get_records(
    strategy_name: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    sort_by: str = "created_at",
    sort_order: str = "desc",
) -> List[BacktestRecord]:
    """获取回测记录，支持筛选和排序"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        conditions = []
        params = []
        if strategy_name:
            conditions.append("strategy_name = ?")
            params.append(strategy_name)
        if status:
            conditions.append("status = ?")
            params.append(status)
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        # 验证排序字段，防止 SQL 注入
        valid_sort_fields = {"created_at", "start_time", "end_time", "total_return", "sharpe_ratio", "max_drawdown", "annualized_return"}
        if sort_by not in valid_sort_fields:
            sort_by = "created_at"
        sort_order = "DESC" if sort_order.lower() == "desc" else "ASC"
        query = f"SELECT * FROM backtest_records WHERE {where_clause} ORDER BY {sort_by} {sort_order} LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        return [_row_to_record(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_record_by_backtest_id(backtest_id: str) -> Optional[BacktestRecord]:
    """根据回测ID获取记录"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM backtest_records WHERE backtest_id = ?", (backtest_id,))
        row = cursor.fetchone()
        return _row_to_record(row) if row else None
    finally:
        conn.close()


def delete_record(backtest_id: str) -> bool:
    """删除回测记录"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM backtest_records WHERE backtest_id = ?", (backtest_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def get_stats() -> dict:
    """获取统计信息"""
    conn = _get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total FROM backtest_records")
        total = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) as total FROM backtest_records WHERE status = '回测完成'")
        success = cursor.fetchone()["total"]

        cursor.execute("SELECT AVG(total_return) as avg_return FROM backtest_records WHERE status = '回测完成' AND total_return IS NOT NULL")
        avg_return = cursor.fetchone()["avg_return"] or 0.0

        cursor.execute("SELECT MAX(total_return) as max_return FROM backtest_records WHERE total_return IS NOT NULL")
        max_return = cursor.fetchone()["max_return"] or 0.0

        cursor.execute("SELECT MIN(total_return) as min_return FROM backtest_records WHERE total_return IS NOT NULL")
        min_return = cursor.fetchone()["min_return"] or 0.0

        success_rate = (success / total * 100) if total > 0 else 0.0

        return {
            "total": total,
            "success": success,
            "avg_return": avg_return,
            "max_return": max_return,
            "min_return": min_return,
            "success_rate": success_rate,
        }
    finally:
        conn.close()


def import_from_registry_json(registry_path: str) -> int:
    """从 registry JSON 文件导入记录

    支持两种格式:
    1. records 格式 (扁平结构): {"records": [{strategy_name, backtest_id, ...}, ...]}
    2. index 格式 (嵌套 basic): {"index": [{strategy_name, backtest_id, basic: {...}}, ...]}
    """
    with open(registry_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # 兼容两种格式: records 或 index
    items = data.get("records") or data.get("index") or []
    if not items and "records" not in data and "index" not in data:
        # 空文件或未知格式
        return 0

    conn = _get_connection()
    try:
        cursor = conn.cursor()
        count = 0
        for item in items:
            # 处理嵌套的 basic 对象 (index 格式)
            basic = item.get("basic", {})

            # 处理 result_dir (index 格式用 dir)
            result_dir = item.get("result_dir") or item.get("dir", "")
            # 构建 result_dir 路径
            # 策略根目录名可能是 strategies（现名）或 jqstrategies（旧名，是其子串，一并覆盖）
            if result_dir and "strategies" not in str(item.get("local_file_path", "")):
                result_dir = str(Path(registry_path).parent / result_dir)

            # 处理时间格式 (index 格式可能为空字符串)
            start_time_str = item.get("start_time", "")
            end_time_str = item.get("end_time", "")
            start_time = None
            end_time = None
            if start_time_str and start_time_str.strip():
                try:
                    start_time = datetime.fromisoformat(start_time_str)
                except ValueError:
                    pass
            if end_time_str and end_time_str.strip():
                try:
                    end_time = datetime.fromisoformat(end_time_str)
                except ValueError:
                    pass

            # 处理波动率 (index 格式用 benchmark_volatility)
            volatility = item.get("volatility") or basic.get("benchmark_volatility", 0.0)

            record = BacktestRecord(
                strategy_name=item.get("strategy_name", ""),
                local_file_path=item.get("local_file_path", ""),
                backtest_id=item.get("backtest_id", ""),
                start_time=start_time,
                end_time=end_time,
                capital=item.get("capital", 0.0) or 100000.0,
                frequency=item.get("frequency", "") or "每天",
                status=item.get("status", ""),
                total_return=item.get("total_return", 0.0) or basic.get("total_return", 0.0),
                annualized_return=item.get("annualized_return", 0.0) or basic.get("annualized_return", 0.0),
                excess_return=item.get("excess_return", 0.0) or basic.get("excess_return", 0.0),
                benchmark_return=item.get("benchmark_return", 0.0) or basic.get("benchmark_return", 0.0),
                alpha=item.get("alpha", 0.0) or basic.get("alpha", 0.0),
                beta=item.get("beta", 0.0) or basic.get("beta", 0.0),
                sharpe_ratio=item.get("sharpe_ratio", 0.0),
                sortino_ratio=item.get("sortino_ratio", 0.0),
                volatility=volatility,
                max_drawdown=item.get("max_drawdown", 0.0) or basic.get("max_drawdown", 0.0),
                win_rate=item.get("win_rate", 0.0) or basic.get("profit_loss_ratio", 0.0),
                result_dir=result_dir,
                log_path=item.get("log_path", ""),
                created_at=datetime.fromisoformat(item["created_at"]) if item.get("created_at") else None,
            )
            try:
                cursor.execute("""
                    INSERT INTO backtest_records (
                        strategy_name, local_file_path, backtest_id, start_time, end_time,
                        capital, frequency, status, total_return, annualized_return,
                        excess_return, benchmark_return, alpha, beta, sharpe_ratio,
                        sortino_ratio, volatility, max_drawdown, win_rate, result_dir,
                        log_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    record.strategy_name,
                    record.local_file_path,
                    record.backtest_id,
                    record.start_time.isoformat() if record.start_time else None,
                    record.end_time.isoformat() if record.end_time else None,
                    record.capital,
                    record.frequency,
                    record.status,
                    record.total_return,
                    record.annualized_return,
                    record.excess_return,
                    record.benchmark_return,
                    record.alpha,
                    record.beta,
                    record.sharpe_ratio,
                    record.sortino_ratio,
                    record.volatility,
                    record.max_drawdown,
                    record.win_rate,
                    record.result_dir,
                    record.log_path,
                    record.created_at.isoformat() if record.created_at else datetime.now().isoformat(),
                ))
                count += 1
            except sqlite3.IntegrityError:
                # 记录已存在，跳过
                pass
        conn.commit()
        return count
    finally:
        conn.close()
