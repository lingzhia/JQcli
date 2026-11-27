"""
回测结果注册表管理器
负责维护 <结果目录>/_registry.md 和 _registry.json
结果目录由调用方传入（一键回测时为 ~/.jqcli/result_jq）
"""

import os
import json
import logging
from datetime import datetime


_logger = logging.getLogger(__name__)


class BacktestRegistry:
    """回测结果注册表"""

    REGISTRY_DIR = None

    @classmethod
    def set_registry_dir(cls, registry_dir):
        cls.REGISTRY_DIR = registry_dir

    @classmethod
    def _registry_path(cls, fmt="md"):
        if cls.REGISTRY_DIR is None:
            raise ValueError("Registry directory not set. Call set_registry_dir() first.")
        if fmt == "md":
            return os.path.join(cls.REGISTRY_DIR, "_registry.md")
        return os.path.join(cls.REGISTRY_DIR, "_registry.json")

    @classmethod
    def load(cls):
        """加载现有注册表数据"""
        json_path = cls._registry_path(fmt="json")
        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except json.JSONDecodeError as e:
                _logger.warning(f"[Registry] 注册表 JSON 格式损坏 ({json_path}): {e}，将重新创建")
            except OSError as e:
                _logger.warning(f"[Registry] 注册表读取失败 ({json_path}): {e}，将重新创建")
            except Exception as e:
                _logger.warning(f"[Registry] 注册表加载失败 ({json_path}): {e}，将重新创建")
        return {"updated_at": "", "total_count": 0, "index": []}

    @classmethod
    def save(cls, data):
        """保存注册表（同时写 md 和 json）"""
        json_path = cls._registry_path(fmt="json")
        md_path = cls._registry_path(fmt="md")
        os.makedirs(cls.REGISTRY_DIR, exist_ok=True)

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        cls._save_markdown(data, md_path)

    @classmethod
    def add_entry(cls, entry_data):
        """追加一条新记录到注册表"""
        data = cls.load()
        if data.get("index") is None:
            data["index"] = []

        existing_ids = {e.get("backtest_id") for e in data["index"]}
        bt_id = entry_data.get("backtest_id", "")
        if bt_id and bt_id in existing_ids:
            for i, e in enumerate(data["index"]):
                if e.get("backtest_id") == bt_id:
                    data["index"][i] = entry_data
                    break
        else:
            data["index"].insert(0, entry_data)

        data["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        data["total_count"] = len(data["index"])
        cls.save(data)

    @classmethod
    def _save_markdown(cls, data, md_path):
        lines = [
            "# JQCLI 回测结果注册表",
            "",
            "## 统计",
            f"- 总回测数: {data['total_count']}",
            f"- 最后更新: {data['updated_at']}",
            "",
            "## 索引",
            "",
            "| 策略名 | 回测ID | 时间范围 | 策略收益 | 年化收益 | 最大回撤 | 夏普比率 | 目录 |",
            "|--------|--------|----------|----------|----------|----------|----------|------|",
        ]
        for e in data["index"]:
            basic = e.get("basic", {})
            start = e.get("start_time", "")
            end = e.get("end_time", "")
            time_range = f"{start}~{end}" if start and end else ""
            total_return = basic.get("total_return", "")
            annualized_return = basic.get("annualized_return", "")
            max_drawdown = basic.get("max_drawdown", "")
            sharpe = basic.get("sharpe_ratio", "")
            dir_name = e.get("dir", "")
            bt_id = e.get("backtest_id", "")
            lines.append(
                f"| {e.get('strategy_name', '')} | {bt_id[:12]}... | "
                f"{time_range} | {total_return}% | {annualized_return}% | "
                f"{max_drawdown}% | {sharpe} | {dir_name} |"
            )
        with open(md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))