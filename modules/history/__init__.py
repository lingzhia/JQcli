"""回测历史模块

提供回测记录的 SQLite 存储和管理功能。
"""

from .db import (
    add_record,
    delete_record,
    get_db_path,
    get_record_by_backtest_id,
    get_records,
    get_stats,
    import_from_registry_json,
    init_db,
    set_db_path,
)
from .models import BacktestRecord

__all__ = [
    "BacktestRecord",
    "init_db",
    "add_record",
    "get_records",
    "get_record_by_backtest_id",
    "delete_record",
    "get_stats",
    "import_from_registry_json",
    "get_db_path",
    "set_db_path",
]
